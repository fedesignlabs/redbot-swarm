import logging
import sqlite3
from threading import Lock

from google.protobuf.message import DecodeError
from pydantic import ValidationError
import zenoh

from redbot.v1.robot_pb2 import RobotInfo, RobotState
from redbot_swarm.bus import (
    decode_message, led_message, open_bus, robot_key, state_report,
)
from redbot_swarm.models import LedLevels
from redbot_swarm.robot_config import validate_capabilities
from redbot_swarm_server.models import RobotStateReport
from redbot_swarm_server.store import ServerStore, UnknownActiveTaskError

LOGGER = logging.getLogger(__name__)


class ServerBus:
    def __init__(self, store: ServerStore, endpoint: str) -> None:
        self.store = store
        self._callback_lock = Lock()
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
            self.store.set_robot_info(robot_id, list(capabilities))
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
            levels = self.store.get_led_levels(robot_id)
            if levels is not None:
                message = led_message(robot_id, LedLevels(**levels))
                query.reply(
                    key, message.SerializeToString(),
                    encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
                )
        except (ValueError, sqlite3.Error, zenoh.ZError):
            LOGGER.exception("Could not reply to LED bus query")

    def set_led_levels(self, robot_id: str, levels: dict[str, int]) -> None:
        message = led_message(robot_id, LedLevels(**levels))
        self._session.put(
            robot_key(robot_id, "cmd/leds"), message.SerializeToString(),
            encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
        )
