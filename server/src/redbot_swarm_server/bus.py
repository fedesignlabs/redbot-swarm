import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any

import zenoh
from google.protobuf.message import DecodeError
from pydantic import ValidationError
from redbot.v1.robot_pb2 import (
    NextTaskReply,
    RobotInfo,
    RobotState,
)
from redbot.v1.robot_pb2 import TaskStatusUpdate as TaskStatusMessage
from redbot_swarm.audio import AUDIO_FRAME_BYTES
from redbot_swarm.bus import (
    AUDIO_CAPTURE_SUFFIX,
    AUDIO_LISTEN_SUFFIX,
    AUDIO_TALK_SUFFIX,
    SCHEMA_VERSION,
    camera_message,
    decode_message,
    led_message,
    open_bus,
    robot_key,
    state_report,
    task_message,
    velocity_message,
)
from redbot_swarm.models import (
    CameraSettings,
    LedLevels,
    is_valid_jpeg,
)
from redbot_swarm.robot_config import validate_capabilities

from redbot_swarm_server.models import RobotStateReport, TaskStatusUpdate
from redbot_swarm_server.store import (
    InvalidTaskTransitionError,
    ServerStore,
    TaskNotFoundError,
    UnknownActiveTaskError,
)

LOGGER = logging.getLogger(__name__)
MAX_ERROR_REPLY_CHARACTERS = 256
MAX_SOFTWARE_VERSION_CHARACTERS = 64
SOFTWARE_FIELDS = ("host_version", "firmware_version", "firmware_board")
CAMERA_FRAME_STALE_AFTER_SECONDS = 5.0


@dataclass(frozen=True)
class LatestCameraFrame:
    jpeg: bytes
    received_at: datetime


def software_versions(message: RobotInfo) -> dict[str, str]:
    software = {}
    for field in SOFTWARE_FIELDS:
        value = getattr(message, field)
        if not value:
            continue
        if len(value) > MAX_SOFTWARE_VERSION_CHARACTERS or any(
            not "!" <= character <= "~" for character in value
        ):
            raise ValueError(f"invalid {field}")
        software[field] = value
    return software


class AudioChannel:
    """One operator's live audio link to one robot."""

    def __init__(
        self,
        session: zenoh.Session,
        robot_id: str,
        receive: Callable[[bytes], None],
        release: Callable[[], None],
    ) -> None:
        self._session = session
        self._release = release
        self._listen_key = robot_key(robot_id, AUDIO_LISTEN_SUFFIX)
        self._talk_key = robot_key(robot_id, AUDIO_TALK_SUFFIX)

        def receive_sample(sample: zenoh.Sample) -> None:
            frame = sample.payload.to_bytes()
            if len(frame) == AUDIO_FRAME_BYTES:
                receive(frame)

        self._subscriber = session.declare_subscriber(
            robot_key(robot_id, AUDIO_CAPTURE_SUFFIX), receive_sample
        )

    def renew(self) -> None:
        self._session.put(self._listen_key, b"1")

    def talk(self, frame: bytes) -> None:
        self._session.put(
            self._talk_key,
            frame,
            congestion_control=zenoh.CongestionControl.DROP,
            express=True,
        )

    def close(self) -> None:
        try:
            self._session.put(self._listen_key, b"0")
            self._subscriber.undeclare()
        except zenoh.ZError as exc:
            LOGGER.warning(
                "Audio stop not sent; the robot's lease will expire: %s", exc
            )
        finally:
            self._release()


class ServerBus:
    def __init__(self, store: ServerStore, endpoint: str) -> None:
        self.store = store
        self._callback_lock = Lock()
        self._led_lock = Lock()
        self._camera_lock = Lock()
        self._camera_frames: dict[str, LatestCameraFrame] = {}
        self._audio_lock = Lock()
        self._audio_robots: set[str] = set()
        self._closed = False
        self._session = open_bus(endpoint)
        try:
            self._states = self._session.declare_subscriber(
                "swarm/robot/*/state", self._receive_state
            )
            self._infos = self._session.declare_subscriber(
                "swarm/robot/*/info", self._receive_info
            )
            self._camera_frames_subscriber = self._session.declare_subscriber(
                "swarm/robot/*/sensor/camera/jpeg", self._receive_camera_frame
            )
            self._leds = self._session.declare_queryable(
                "swarm/robot/*/cmd/leds", self._reply_leds
            )
            self._camera_commands = self._session.declare_queryable(
                "swarm/robot/*/cmd/camera", self._reply_camera
            )
            self._next_tasks = self._session.declare_queryable(
                "swarm/robot/*/task/next", self._reply_next_task
            )
            self._task_statuses = self._session.declare_queryable(
                "swarm/robot/*/task/status", self._reply_task_status
            )
        except zenoh.ZError:
            self._session.close()
            raise

    def close(self) -> None:
        with self._callback_lock:
            self._closed = True
        self._session.close()

    def open_audio(
        self, robot_id: str, receive: Callable[[bytes], None]
    ) -> AudioChannel | None:
        """Return a channel, or None if another operator is using the robot."""
        with self._audio_lock:
            if robot_id in self._audio_robots:
                return None
            self._audio_robots.add(robot_id)

        def release() -> None:
            with self._audio_lock:
                self._audio_robots.discard(robot_id)

        try:
            return AudioChannel(self._session, robot_id, receive, release)
        except zenoh.ZError:
            release()
            raise

    def _receive_state(self, sample: zenoh.Sample) -> None:
        with self._callback_lock:
            if not self._closed:
                self._store_state(sample)

    def _store_state(self, sample: zenoh.Sample) -> None:
        try:
            robot_id = str(sample.key_expr).split("/")[2]
            message = decode_message(RobotState, sample.payload.to_bytes(), robot_id)
            report = RobotStateReport.model_validate(state_report(message))
            self.store.report_state(robot_id, report.model_dump())
        except (
            DecodeError,
            ValueError,
            ValidationError,
            UnknownActiveTaskError,
        ) as exc:
            LOGGER.warning("Discarded invalid robot state from bus: %s", exc)
        except sqlite3.Error:
            LOGGER.exception("Could not persist robot state from bus")

    def _receive_info(self, sample: zenoh.Sample) -> None:
        with self._callback_lock:
            if not self._closed:
                self._store_info(sample)

    def _store_info(self, sample: zenoh.Sample) -> None:
        try:
            robot_id = str(sample.key_expr).split("/")[2]
            message = decode_message(RobotInfo, sample.payload.to_bytes(), robot_id)
            capabilities = validate_capabilities(list(message.capabilities))
            self.store.set_robot_info(
                robot_id, list(capabilities), software_versions(message)
            )
        except (DecodeError, ValueError) as exc:
            LOGGER.warning("Discarded invalid robot info from bus: %s", exc)
        except sqlite3.Error:
            LOGGER.exception("Could not persist robot info from bus")

    def _reply_leds(self, query: zenoh.Query) -> None:
        with self._callback_lock:
            if not self._closed:
                self._send_led_reply(query)

    def _send_led_reply(self, query: zenoh.Query) -> None:
        parts = str(query.key_expr).split("/")
        if len(parts) != 5:
            LOGGER.warning(
                "Discarded LED query without an exact robot key: %s", query.key_expr
            )
            return
        robot_id = parts[2]
        try:
            key = robot_key(robot_id, "cmd/leds")
            if str(query.key_expr) != key:
                raise ValueError("LED query must name one robot")
            with self._led_lock:
                levels = self.store.get_led_levels(robot_id)
                if levels is not None:
                    message = led_message(robot_id, LedLevels(**levels))
                    query.reply(
                        key,
                        message.SerializeToString(),
                        encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
                    )
        except (ValueError, sqlite3.Error, zenoh.ZError):
            LOGGER.exception("Could not reply to LED bus query")

    def _receive_camera_frame(self, sample: zenoh.Sample) -> None:
        with self._camera_lock:
            if self._closed:
                return
            try:
                robot_id = str(sample.key_expr).split("/")[2]
                key = robot_key(robot_id, "sensor/camera/jpeg")
                if str(sample.key_expr) != key:
                    return
                jpeg = sample.payload.to_bytes()
                if not is_valid_jpeg(jpeg):
                    LOGGER.warning("Discarded invalid camera frame from %s", robot_id)
                    return
                self._camera_frames[robot_id] = LatestCameraFrame(
                    bytes(jpeg), datetime.now(UTC)
                )
            except Exception:
                LOGGER.exception("Could not store camera frame")

    def latest_camera_frame(self, robot_id: str) -> LatestCameraFrame | None:
        with self._camera_lock:
            return self._camera_frames.get(robot_id)

    def _reply_camera(self, query: zenoh.Query) -> None:
        with self._callback_lock:
            if not self._closed:
                self._send_camera_reply(query)

    def _send_camera_reply(self, query: zenoh.Query) -> None:
        parts = str(query.key_expr).split("/")
        if len(parts) != 5:
            LOGGER.warning(
                "Discarded camera query without an exact robot key: %s", query.key_expr
            )
            return
        robot_id = parts[2]
        try:
            key = robot_key(robot_id, "cmd/camera")
            if str(query.key_expr) != key:
                raise ValueError("camera query must name one robot")
            with self._camera_lock:
                command = self.store.get_camera_command(robot_id)
                if command is not None:
                    message = camera_message(
                        robot_id,
                        bool(command["enabled"]),
                        CameraSettings(
                            fps=int(command["fps"]) if command.get("fps") else 0,
                            width=int(command["width"]) if command.get("width") else 0,
                            height=int(command["height"])
                            if command.get("height")
                            else 0,
                            quality=int(command["quality"])
                            if command.get("quality")
                            else 0,
                        ),
                    )
                    query.reply(
                        key,
                        message.SerializeToString(),
                        encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
                    )
        except (ValueError, KeyError, sqlite3.Error, zenoh.ZError):
            LOGGER.exception("Could not reply to camera bus query")

    def _task_query_robot_id(self, query: zenoh.Query, suffix: str) -> str | None:
        parts = str(query.key_expr).split("/")
        if len(parts) != 5:
            LOGGER.warning(
                "Discarded task query without an exact robot key: %s", query.key_expr
            )
            return None
        try:
            if str(query.key_expr) != robot_key(parts[2], suffix):
                raise ValueError("task query must name one robot")
        except ValueError as exc:
            LOGGER.warning("Discarded invalid task query %s: %s", query.key_expr, exc)
            return None
        return parts[2]

    def _reply_next_task(self, query: zenoh.Query) -> None:
        with self._callback_lock:
            if not self._closed:
                self._send_next_task(query)

    def _send_next_task(self, query: zenoh.Query) -> None:
        robot_id = self._task_query_robot_id(query, "task/next")
        if robot_id is None:
            return
        try:
            task = self.store.next_task(robot_id)
            reply = NextTaskReply(schema_version=SCHEMA_VERSION, robot_id=robot_id)
            if task is not None:
                reply.task.CopyFrom(task_message(robot_id, task))
            query.reply(
                query.key_expr,
                reply.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
        except (ValueError, sqlite3.Error):
            LOGGER.exception("Could not reply to task poll for robot %s", robot_id)
            self._reply_error(query, "server could not retrieve the queued task")
        except zenoh.ZError:
            LOGGER.exception("Could not reply to task poll for robot %s", robot_id)

    def _reply_task_status(self, query: zenoh.Query) -> None:
        with self._callback_lock:
            if not self._closed:
                self._send_task_status(query)

    def _send_task_status(self, query: zenoh.Query) -> None:
        robot_id = self._task_query_robot_id(query, "task/status")
        if robot_id is None:
            return
        try:
            if query.payload is None:
                raise ValueError("task status request requires a payload")
            update = decode_message(
                TaskStatusMessage, query.payload.to_bytes(), robot_id
            )
            validated = TaskStatusUpdate.model_validate(
                {
                    "status": update.status,
                    "progress": update.progress
                    if update.HasField("progress")
                    else None,
                    "message": update.message if update.HasField("message") else None,
                }
            )
            task = self.store.update_task_status(
                robot_id,
                update.task_id,
                validated.status,
                validated.progress,
                validated.message,
            )
            query.reply(
                query.key_expr,
                task_message(robot_id, task).SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
        except (
            DecodeError,
            ValueError,
            TaskNotFoundError,
            InvalidTaskTransitionError,
        ) as exc:
            LOGGER.warning("Rejected task status from robot %s: %s", robot_id, exc)
            self._reply_error(query, str(exc) or type(exc).__name__)
        except sqlite3.Error:
            LOGGER.exception("Could not persist task status for robot %s", robot_id)
            self._reply_error(query, "server could not store the task status")
        except zenoh.ZError:
            LOGGER.exception("Could not reply to task status for robot %s", robot_id)

    def _reply_error(self, query: zenoh.Query, detail: str) -> None:
        try:
            query.reply_err(" ".join(detail.split())[:MAX_ERROR_REPLY_CHARACTERS])
        except zenoh.ZError:
            LOGGER.exception("Could not send bus error reply")

    def set_led_levels(self, robot_id: str, levels: dict[str, int]) -> None:
        message = led_message(robot_id, LedLevels(**levels))
        key = robot_key(robot_id, "cmd/leds")
        with self._led_lock:
            self.store.set_led_levels(robot_id, levels)
            self._session.put(
                key,
                message.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )

    def set_camera_command(self, robot_id: str, command: dict[str, Any]) -> None:
        message = camera_message(
            robot_id,
            bool(command["enabled"]),
            CameraSettings(
                fps=int(command["fps"]) if command.get("fps") else 0,
                width=int(command["width"]) if command.get("width") else 0,
                height=int(command["height"]) if command.get("height") else 0,
                quality=int(command["quality"]) if command.get("quality") else 0,
            ),
        )
        key = robot_key(robot_id, "cmd/camera")
        with self._camera_lock:
            self.store.set_camera_command(robot_id, command)
            if not command["enabled"]:
                self._camera_frames.pop(robot_id, None)
            self._session.put(
                key,
                message.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )

    def publish_velocity(
        self, robot_id: str, linear_m_s: float, angular_rad_s: float
    ) -> None:
        message = velocity_message(robot_id, linear_m_s, angular_rad_s)
        self._session.put(
            robot_key(robot_id, "cmd/vel"),
            message.SerializeToString(),
            encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            congestion_control=zenoh.CongestionControl.DROP,
            express=True,
        )
