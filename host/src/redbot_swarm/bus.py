import json
import logging
import time
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from queue import Empty, Full, Queue
from typing import Literal, TypeVar

import zenoh
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from redbot.v1.robot_pb2 import BenchSnapshot as BenchSnapshotMessage
from redbot.v1.robot_pb2 import (
    CameraCommand,
    LedCommand,
    NextTaskReply,
    RobotInfo,
    RobotState,
    Task,
    TaskStatusUpdate,
    VelocityCommand,
)

from redbot_swarm.audio import AUDIO_FRAME_BYTES
from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.models import CameraSettings, LedLevels, is_valid_jpeg
from redbot_swarm.remote.teleop import TeleopSample, validate_teleop_twist
from redbot_swarm.robot_config import (
    CAMERA_MAX_DIMENSION,
    CAMERA_MAX_FPS,
    CAMERA_MAX_QUALITY,
    CAMERA_MIN_DIMENSION,
    CAMERA_MIN_FPS,
    CAMERA_MIN_QUALITY,
    RobotConfig,
    validate_bus_endpoint,
)
from redbot_swarm.uart import BenchSnapshot

LOGGER = logging.getLogger(__name__)
SCHEMA_VERSION = 1
MAX_MESSAGE_BYTES = 65536
TASK_REQUEST_TIMEOUT_SECONDS = 3.0
AUDIO_CAPTURE_SUFFIX = "sensor/audio/pcm"
AUDIO_LISTEN_SUFFIX = "cmd/audio/listen"
AUDIO_TALK_SUFFIX = "cmd/audio/pcm"
BusMessage = TypeVar(
    "BusMessage",
    RobotInfo,
    RobotState,
    LedCommand,
    Task,
    NextTaskReply,
    TaskStatusUpdate,
    BenchSnapshotMessage,
    CameraCommand,
    VelocityCommand,
)


def open_bus(endpoint: str) -> zenoh.Session:
    validate_bus_endpoint(endpoint)
    config = zenoh.Config.from_json5(
        json.dumps(
            {
                "mode": "client",
                "connect": {
                    "endpoints": [endpoint],
                    "timeout_ms": 3000,
                    "exit_on_failure": True,
                },
                "scouting": {"multicast": {"enabled": False}},
            }
        )
    )
    return zenoh.open(config)


def robot_key(robot_id: str, suffix: str) -> str:
    from redbot_swarm.remote.keys import velocity_command_key

    velocity_command_key(robot_id)
    return f"swarm/robot/{robot_id}/{suffix}"


def validate_message(message: BusMessage, robot_id: str) -> None:
    if message.schema_version != SCHEMA_VERSION or message.robot_id != robot_id:
        raise ValueError("bus schema version or robot identity mismatch")
    if isinstance(message, NextTaskReply) and message.HasField("task"):
        validate_message(message.task, robot_id)
    robot_key(robot_id, "info")


def decode_message(
    message_type: type[BusMessage], payload: bytes, robot_id: str
) -> BusMessage:
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ValueError("bus message exceeds size limit")
    message = message_type.FromString(payload)
    validate_message(message, robot_id)
    return message


def state_message(robot_id: str, report: dict) -> RobotState:
    message = RobotState(
        schema_version=SCHEMA_VERSION,
        robot_id=robot_id,
        mode=report["mode"],
    )
    message.motion.update(report["motion"])
    message.health.update(report["health"])
    message.sensors.update(report["sensors"])
    if report["active_task_id"] is not None:
        message.active_task_id = report["active_task_id"]
    return message


def state_report(message: RobotState) -> dict:
    return {
        "mode": message.mode,
        "motion": MessageToDict(message.motion),
        "health": MessageToDict(message.health),
        "sensors": MessageToDict(message.sensors),
        "active_task_id": (
            message.active_task_id if message.HasField("active_task_id") else None
        ),
    }


def camera_message(
    robot_id: str, enabled: bool, settings: CameraSettings
) -> CameraCommand:
    return CameraCommand(
        schema_version=SCHEMA_VERSION,
        robot_id=robot_id,
        enabled=enabled,
        fps=settings.fps,
        width=settings.width,
        height=settings.height,
        quality=settings.quality,
    )


def validate_camera_settings(
    fps: int, width: int, height: int, quality: int
) -> CameraSettings:
    bounds = (
        ("fps", fps, CAMERA_MIN_FPS, CAMERA_MAX_FPS),
        ("width", width, CAMERA_MIN_DIMENSION, CAMERA_MAX_DIMENSION),
        ("height", height, CAMERA_MIN_DIMENSION, CAMERA_MAX_DIMENSION),
        ("quality", quality, CAMERA_MIN_QUALITY, CAMERA_MAX_QUALITY),
    )
    for name, value, minimum, maximum in bounds:
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(
                f"camera {name} must be an integer between {minimum} and {maximum}"
            )
    return CameraSettings(fps=fps, width=width, height=height, quality=quality)


def led_message(robot_id: str, levels: LedLevels) -> LedCommand:
    return LedCommand(
        schema_version=SCHEMA_VERSION,
        robot_id=robot_id,
        left_a=levels.left_a,
        left_b=levels.left_b,
        right_a=levels.right_a,
        right_b=levels.right_b,
    )


def velocity_message(
    robot_id: str, linear_m_s: float, angular_rad_s: float
) -> VelocityCommand:
    command = validate_teleop_twist(linear_m_s, angular_rad_s)
    return VelocityCommand(
        schema_version=SCHEMA_VERSION,
        robot_id=robot_id,
        linear_m_s=command.linear_m_s,
        angular_rad_s=command.angular_rad_s,
    )


def task_message(robot_id: str, task: dict) -> Task:
    message = Task(
        schema_version=SCHEMA_VERSION,
        robot_id=robot_id,
        task_id=task["task_id"],
        task_type=task["task_type"],
        parameters_json=json.dumps(
            task["parameters"], separators=(",", ":"), allow_nan=False
        ),
        status=task["status"],
        created_at=str(task["created_at"]),
        updated_at=str(task["updated_at"]),
    )
    if task["progress"] is not None:
        message.progress = task["progress"]
    if task["message"] is not None:
        message.message = task["message"]
    return message


def task_report(message: Task) -> dict:
    parameters = json.loads(message.parameters_json)
    if not isinstance(parameters, dict):
        raise ValueError("task parameters must be a JSON object")
    return {
        "task_id": message.task_id,
        "robot_id": message.robot_id,
        "task_type": message.task_type,
        "parameters": parameters,
        "status": message.status,
        "progress": message.progress if message.HasField("progress") else None,
        "message": message.message if message.HasField("message") else None,
        "created_at": message.created_at,
        "updated_at": message.updated_at,
    }


def host_version() -> str:
    try:
        return version("redbot-swarm-host")
    except PackageNotFoundError:
        return "unknown"


class AgentBus:
    def __init__(self, config: RobotConfig) -> None:
        self.config = config
        self._levels: Queue[LedLevels] = Queue(maxsize=1)
        self._camera_commands: Queue[tuple[bool, CameraSettings]] = Queue(maxsize=1)
        self._velocity_commands: Queue[TeleopSample] = Queue(maxsize=1)
        self._camera_frames_dropped = 0
        self._snapshot_publish_failed = False
        self._session = open_bus(config.endpoint)
        try:
            self._subscriber = self._session.declare_subscriber(
                robot_key(config.robot_id, "cmd/leds"), self._receive_leds
            )
            if "drive_open_loop" in config.capabilities:
                self._velocity_subscriber = self._session.declare_subscriber(
                    robot_key(config.robot_id, "cmd/vel"), self._receive_velocity
                )
            if "camera" in config.capabilities:
                self._camera_subscriber = self._session.declare_subscriber(
                    robot_key(config.robot_id, "cmd/camera"), self._receive_camera
                )
            self._info = RobotInfo(
                schema_version=SCHEMA_VERSION,
                robot_id=config.robot_id,
                capabilities=config.capabilities,
                host_version=host_version(),
            )
            self._queryable = self._session.declare_queryable(
                robot_key(config.robot_id, "info"), self._reply_info
            )
        except zenoh.ZError:
            self._session.close()
            raise

    def __enter__(self) -> "AgentBus":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> Literal[False]:
        self._session.close()
        return False

    def _reply_info(self, query: zenoh.Query) -> None:
        try:
            query.reply(
                robot_key(self.config.robot_id, "info"),
                self._info.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
        except zenoh.ZError:
            LOGGER.exception("Could not reply to robot info query")

    def set_firmware_info(self, firmware_version: str, firmware_board: str) -> None:
        # Replace rather than mutate: queries and state reports serialize
        # self._info from other threads.
        info = RobotInfo()
        info.CopyFrom(self._info)
        info.firmware_version = firmware_version
        info.firmware_board = firmware_board
        self._info = info

    def _receive_leds(self, sample: zenoh.Sample) -> None:
        try:
            message = decode_message(
                LedCommand, sample.payload.to_bytes(), self.config.robot_id
            )
            levels = LedLevels(
                message.left_a, message.left_b, message.right_a, message.right_b
            )
            try:
                self._levels.get_nowait()
            except Empty:
                pass
            try:
                self._levels.put_nowait(levels)
            except Full:
                LOGGER.warning(
                    "Discarded concurrent LED update; next query will recover it"
                )
        except (DecodeError, ValueError) as exc:
            LOGGER.warning("Discarded invalid LED bus command: %s", exc)

    def _receive_reply(self, reply: zenoh.Reply) -> None:
        if reply.ok is not None:
            self._receive_leds(reply.ok)
        else:
            LOGGER.warning("LED bus query failed: %s", reply.err)

    def _receive_velocity(self, sample: zenoh.Sample) -> None:
        try:
            message = decode_message(
                VelocityCommand, sample.payload.to_bytes(), self.config.robot_id
            )
            command = validate_teleop_twist(message.linear_m_s, message.angular_rad_s)
            try:
                self._velocity_commands.get_nowait()
            except Empty:
                pass
            try:
                self._velocity_commands.put_nowait(
                    TeleopSample(command, time.monotonic())
                )
            except Full:
                LOGGER.warning("Discarded concurrent teleop update")
        except (DecodeError, ValueError) as exc:
            LOGGER.warning("Discarded invalid velocity bus command: %s", exc)

    def take_velocity_command(self) -> TeleopSample | None:
        try:
            return self._velocity_commands.get_nowait()
        except Empty:
            return None

    def _receive_camera(self, sample: zenoh.Sample) -> None:
        try:
            command = self._decode_camera(sample.key_expr, sample.payload.to_bytes())
            if command is None:
                return
            try:
                self._camera_commands.get_nowait()
            except Empty:
                pass
            try:
                self._camera_commands.put_nowait(command)
            except Full:
                LOGGER.warning(
                    "Discarded concurrent camera update; next query will recover it"
                )
        except (DecodeError, ValueError) as exc:
            LOGGER.warning("Discarded invalid camera bus command: %s", exc)

    def _decode_camera(
        self, key_expr: object, payload: bytes
    ) -> tuple[bool, CameraSettings] | None:
        try:
            key = robot_key(self.config.robot_id, "cmd/camera")
        except ValueError:
            return None
        if str(key_expr) != key or len(payload) > MAX_MESSAGE_BYTES:
            return None
        message = decode_message(CameraCommand, payload, self.config.robot_id)
        defaults = self.config.camera
        if defaults is None:
            return None

        def choose(value: int, fallback: int) -> int:
            return fallback if value == 0 else value

        settings = validate_camera_settings(
            choose(message.fps, defaults.fps),
            choose(message.width, defaults.width),
            choose(message.height, defaults.height),
            choose(message.quality, defaults.quality),
        )
        return message.enabled, settings

    def _receive_camera_reply(self, reply: zenoh.Reply) -> None:
        if reply.ok is not None:
            self._receive_camera(reply.ok)
        else:
            LOGGER.warning("Camera bus query failed: %s", reply.err)

    def request_camera_command(self) -> None:
        if "camera" not in self.config.capabilities:
            return
        try:
            self._session.get(
                robot_key(self.config.robot_id, "cmd/camera"),
                self._receive_camera_reply,
                timeout=1.0,
            )
        except zenoh.ZError as exc:
            raise BusUnavailableError(
                f"could not request camera command: {exc}"
            ) from exc

    def take_camera_command(self) -> tuple[bool, CameraSettings] | None:
        try:
            return self._camera_commands.get_nowait()
        except Empty:
            return None

    def publish_camera_frame(self, jpeg: bytes) -> None:
        if not is_valid_jpeg(jpeg):
            self._camera_frames_dropped += 1
            raise ValueError("camera frame is not a bounded JPEG")
        try:
            self._session.put(
                robot_key(self.config.robot_id, "sensor/camera/jpeg"),
                bytes(jpeg),
                encoding=zenoh.Encoding.IMAGE_JPEG,
                congestion_control=zenoh.CongestionControl.DROP,
                express=True,
            )
        except zenoh.ZError as exc:
            raise BusUnavailableError(f"could not publish camera frame: {exc}") from exc

    def open_audio(
        self, renew: Callable[[bool], None], talk: Callable[[bytes], None]
    ) -> None:
        def receive_lease(sample: zenoh.Sample) -> None:
            payload = sample.payload.to_bytes()
            if payload in (b"0", b"1"):
                renew(payload == b"1")

        def receive_talk(sample: zenoh.Sample) -> None:
            frame = sample.payload.to_bytes()
            if len(frame) == AUDIO_FRAME_BYTES:
                talk(frame)

        robot_id = self.config.robot_id
        self._audio_subscribers = [
            self._session.declare_subscriber(robot_key(robot_id, suffix), handler)
            for suffix, handler in (
                (AUDIO_LISTEN_SUFFIX, receive_lease),
                (AUDIO_TALK_SUFFIX, receive_talk),
            )
        ]

    def publish_audio(self, frame: bytes) -> None:
        try:
            self._session.put(
                robot_key(self.config.robot_id, AUDIO_CAPTURE_SUFFIX),
                frame,
                congestion_control=zenoh.CongestionControl.DROP,
                express=True,
            )
        except zenoh.ZError as exc:
            LOGGER.debug("Dropped audio frame: %s", exc)

    def report_state(self, report: dict) -> None:
        try:
            self._session.put(
                robot_key(self.config.robot_id, "state"),
                state_message(self.config.robot_id, report).SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
            self._session.put(
                robot_key(self.config.robot_id, "info"),
                self._info.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            )
        except zenoh.ZError as exc:
            raise BusUnavailableError(f"could not publish robot state: {exc}") from exc

    def poll_led_levels(self) -> LedLevels | None:
        self.request_led_levels()
        return self.take_led_levels()

    def request_led_levels(self) -> None:
        try:
            self._session.get(
                robot_key(self.config.robot_id, "cmd/leds"),
                self._receive_reply,
                timeout=1.0,
            )
        except zenoh.ZError as exc:
            raise BusUnavailableError(f"could not request LED levels: {exc}") from exc

    def publish_snapshot(self, snapshot: BenchSnapshot) -> None:
        message = BenchSnapshotMessage(
            schema_version=SCHEMA_VERSION,
            robot_id=self.config.robot_id,
            boot_id=snapshot.boot_id,
            snapshot_index=snapshot.snapshot_index,
            uptime_ms=snapshot.uptime_ms,
            front_bumper_pressed=snapshot.front_bumper_pressed,
            rear_bumper_pressed=snapshot.rear_bumper_pressed,
            button_pressed=snapshot.button_pressed,
            button_count=snapshot.button_count,
            range_status=snapshot.range_status,
        )
        if snapshot.range_age_ms is not None:
            message.range_age_ms = snapshot.range_age_ms
        if snapshot.range_mm is not None:
            message.range_mm = snapshot.range_mm
        try:
            self._session.put(
                robot_key(self.config.robot_id, "telemetry/bench"),
                message.SerializeToString(),
                encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
                congestion_control=zenoh.CongestionControl.DROP,
                express=True,
            )
        except zenoh.ZError as exc:
            if not self._snapshot_publish_failed:
                LOGGER.warning("Could not publish bench telemetry; will retry: %s", exc)
                self._snapshot_publish_failed = True
            return
        if self._snapshot_publish_failed:
            LOGGER.info("Bench telemetry publication recovered")
            self._snapshot_publish_failed = False

    def take_led_levels(self) -> LedLevels | None:
        try:
            return self._levels.get_nowait()
        except Empty:
            return None

    def _request(self, suffix: str, payload: bytes | None = None) -> bytes:
        try:
            replies = list(
                self._session.get(
                    robot_key(self.config.robot_id, suffix),
                    payload=payload,
                    encoding=(
                        zenoh.Encoding.APPLICATION_PROTOBUF
                        if payload is not None
                        else None
                    ),
                    timeout=TASK_REQUEST_TIMEOUT_SECONDS,
                )
            )
        except zenoh.ZError as exc:
            raise BusUnavailableError(f"bus request {suffix} failed: {exc}") from exc
        if not replies:
            raise BusUnavailableError(f"no server answered the {suffix} request")
        reply = replies[0]
        if reply.ok is None:
            detail = (
                reply.err.payload.to_string()
                if reply.err is not None
                else "unknown error"
            )
            raise BusRejectedError(f"server rejected the {suffix} request: {detail}")
        return reply.ok.payload.to_bytes()

    def next_task(self) -> dict | None:
        payload = self._request("task/next")
        try:
            reply = decode_message(NextTaskReply, payload, self.config.robot_id)
            return task_report(reply.task) if reply.HasField("task") else None
        except (DecodeError, ValueError) as exc:
            raise BusRejectedError(f"invalid task poll reply: {exc}") from exc

    def update_task_status(
        self,
        task_id: str,
        status: str,
        progress: float | None,
        message: str | None,
    ) -> dict:
        update = TaskStatusUpdate(
            schema_version=SCHEMA_VERSION,
            robot_id=self.config.robot_id,
            task_id=task_id,
            status=status,
        )
        if progress is not None:
            update.progress = progress
        if message is not None:
            update.message = message
        payload = self._request("task/status", update.SerializeToString())
        try:
            return task_report(decode_message(Task, payload, self.config.robot_id))
        except (DecodeError, ValueError) as exc:
            raise BusRejectedError(f"invalid task status reply: {exc}") from exc
