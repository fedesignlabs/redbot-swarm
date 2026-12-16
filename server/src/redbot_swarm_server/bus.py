import logging
import sqlite3
from threading import Lock

from google.protobuf.message import DecodeError
from pydantic import ValidationError
import zenoh

from redbot.v1.robot_pb2 import (
    NextTaskReply, RobotInfo, RobotState, TaskStatusUpdate as TaskStatusMessage,
)
from redbot_swarm.bus import (
    SCHEMA_VERSION, decode_message, led_message, open_bus, robot_key,
    state_report, task_message,
)
from redbot_swarm.models import LedLevels
from redbot_swarm.robot_config import validate_capabilities
from redbot_swarm_server.models import RobotStateReport, TaskStatusUpdate
from redbot_swarm_server.store import (
    InvalidTaskTransitionError, ServerStore, TaskNotFoundError,
    UnknownActiveTaskError,
)

LOGGER = logging.getLogger(__name__)
MAX_ERROR_REPLY_CHARACTERS = 256
MAX_SOFTWARE_VERSION_CHARACTERS = 64
SOFTWARE_FIELDS = ("host_version", "firmware_version", "firmware_board")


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


class ServerBus:
    def __init__(self, store: ServerStore, endpoint: str) -> None:
        self.store = store
        self._callback_lock = Lock()
        self._led_lock = Lock()
        self._closed = False
        self._session = open_bus(endpoint)
        try:
            self._states = self._session.declare_subscriber(
                "swarm/robot/*/state", self._receive_state
            )
            self._infos = self._session.declare_subscriber(
                "swarm/robot/*/info", self._receive_info
            )
            self._leds = self._session.declare_queryable(
                "swarm/robot/*/cmd/leds", self._reply_leds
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
        except (DecodeError, ValueError, ValidationError, UnknownActiveTaskError) as exc:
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
            LOGGER.warning("Discarded LED query without an exact robot key: %s", query.key_expr)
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
                        key, message.SerializeToString(),
                        encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
                    )
        except (ValueError, sqlite3.Error, zenoh.ZError):
            LOGGER.exception("Could not reply to LED bus query")

    def _task_query_robot_id(self, query: zenoh.Query, suffix: str) -> str | None:
        parts = str(query.key_expr).split("/")
        if len(parts) != 5:
            LOGGER.warning("Discarded task query without an exact robot key: %s", query.key_expr)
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
                query.key_expr, reply.SerializeToString(),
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
            validated = TaskStatusUpdate(
                status=update.status,
                progress=update.progress if update.HasField("progress") else None,
                message=update.message if update.HasField("message") else None,
            )
            task = self.store.update_task_status(
                robot_id, update.task_id, validated.status,
                validated.progress, validated.message,
            )
            query.reply(
                query.key_expr,
                task_message(robot_id, task).SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
        except (
            DecodeError, ValueError, TaskNotFoundError, InvalidTaskTransitionError,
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
                key, message.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
