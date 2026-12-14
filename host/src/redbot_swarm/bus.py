import json
import logging
from queue import Empty, Full, Queue
from typing import TypeVar

from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
import zenoh

from redbot.v1.robot_pb2 import BenchSnapshot as BenchSnapshotMessage
from redbot.v1.robot_pb2 import LedCommand, RobotInfo, RobotState
from redbot_swarm.models import LedLevels
from redbot_swarm.robot_config import RobotConfig, validate_bus_endpoint
from redbot_swarm.uart import BenchSnapshot

LOGGER = logging.getLogger(__name__)
SCHEMA_VERSION = 1
MAX_MESSAGE_BYTES = 65536
BusMessage = TypeVar("BusMessage", RobotInfo, RobotState, LedCommand, BenchSnapshotMessage)


def open_bus(endpoint: str) -> zenoh.Session:
    validate_bus_endpoint(endpoint)
    config = zenoh.Config.from_json5(json.dumps({
        "mode": "client",
        "connect": {
            "endpoints": [endpoint],
            "timeout_ms": 3000,
            "exit_on_failure": True,
        },
        "scouting": {"multicast": {"enabled": False}},
    }))
    return zenoh.open(config)


def robot_key(robot_id: str, suffix: str) -> str:
    from redbot_swarm.remote.keys import velocity_command_key

    velocity_command_key(robot_id)
    return f"swarm/robot/{robot_id}/{suffix}"


def validate_message(
    message: RobotInfo | RobotState | LedCommand | BenchSnapshotMessage, robot_id: str
) -> None:
    if message.schema_version != SCHEMA_VERSION or message.robot_id != robot_id:
        raise ValueError("bus schema version or robot identity mismatch")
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


def led_message(robot_id: str, levels: LedLevels) -> LedCommand:
    return LedCommand(
        schema_version=SCHEMA_VERSION,
        robot_id=robot_id,
        left_a=levels.left_a,
        left_b=levels.left_b,
        right_a=levels.right_a,
        right_b=levels.right_b,
    )


class AgentBus:
    def __init__(self, config: RobotConfig) -> None:
        self.config = config
        self._levels: Queue[LedLevels] = Queue(maxsize=1)
        self._session = open_bus(config.endpoint)
        try:
            self._subscriber = self._session.declare_subscriber(
                robot_key(config.robot_id, "cmd/leds"), self._receive_leds
            )
            self._info = RobotInfo(
                schema_version=SCHEMA_VERSION,
                robot_id=config.robot_id,
                capabilities=config.capabilities,
            )
            self._queryable = self._session.declare_queryable(
                robot_key(config.robot_id, "info"), self._reply_info
            )
        except zenoh.ZError:
            self._session.close()
            raise

    def __enter__(self) -> "AgentBus":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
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
                LOGGER.warning("Discarded concurrent LED update; next query will recover it")
        except (DecodeError, ValueError) as exc:
            LOGGER.warning("Discarded invalid LED bus command: %s", exc)

    def _receive_reply(self, reply: zenoh.Reply) -> None:
        if reply.ok is not None:
            self._receive_leds(reply.ok)
        else:
            LOGGER.warning("LED bus query failed: %s", reply.err)

    def report_state(self, report: dict) -> None:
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

    def poll_led_levels(self) -> LedLevels | None:
        self.request_led_levels()
        return self.take_led_levels()

    def request_led_levels(self) -> None:
        self._session.get(
            robot_key(self.config.robot_id, "cmd/leds"),
            self._receive_reply,
            timeout=1.0,
        )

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
        self._session.put(
            robot_key(self.config.robot_id, "telemetry/bench"),
            message.SerializeToString(),
            encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
            congestion_control=zenoh.CongestionControl.DROP,
            express=True,
        )

    def take_led_levels(self) -> LedLevels | None:
        try:
            return self._levels.get_nowait()
        except Empty:
            return None
