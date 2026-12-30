import argparse
import json
import math
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from redbot_swarm.audio import AudioSession, Speaker
from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.buzzer import BuzzerError, GpioBuzzer
from redbot_swarm.camera import CameraStream, Picamera2Backend
from redbot_swarm.microphones import MicrophoneMonitor
from redbot_swarm.models import CameraSettings, TwistCommand, WheelTargets
from redbot_swarm.motion.forward_task import (
    FORWARD_TASK_TYPE,
    OBSTACLE_STOP_DISTANCE_MM,
    RANGE_FRESHNESS_SECONDS,
    ForwardTaskParameters,
)
from redbot_swarm.motion.teleop import teleop_wheel_targets
from redbot_swarm.remote.teleop import (
    TELEOP_COMMAND_TTL_SECONDS,
    TeleopSample,
    validate_teleop_twist,
)
from redbot_swarm.robot_config import RobotConfig
from redbot_swarm.task_audio import TaskAnnouncementError, TaskAnnouncer
from redbot_swarm.uart import (
    PICO_TASKS,
    BenchSnapshot,
    DropOffSample,
    EncoderSample,
    EnvironmentSample,
    FirmwareInfo,
    ImuSample,
    PicoHealth,
    PicoUartLink,
    PowerSample,
    UARTError,
)

if TYPE_CHECKING:
    from redbot_swarm.bus import AgentBus

UART_SERVICE_INTERVAL_SECONDS = 0.005
MOTION_COMMAND_INTERVAL_SECONDS = 0.1
BUTTON_STATE_STALE_AFTER_SECONDS = 1.0
BUMPER_STATE_STALE_AFTER_SECONDS = 1.0
RANGE_STATE_STALE_AFTER_SECONDS = 1.0
DROP_OFF_STATE_STALE_AFTER_SECONDS = 1.0
IMU_STATE_STALE_AFTER_SECONDS = 12.0
ENVIRONMENT_STATE_STALE_AFTER_SECONDS = 12.0
POWER_STATE_STALE_AFTER_SECONDS = 1.0
ENCODER_STATE_STALE_AFTER_SECONDS = 1.0
HEALTH_STATE_STALE_AFTER_SECONDS = 3.0
CAMERA_FRAME_STALE_AFTER_SECONDS = 5.0
LINK_ERROR_WINDOW_SECONDS = 10.0
MIN_FREE_STACK_WORDS = 32
MIN_FREE_HEAP_BYTES = 2048
# The IMU task looped every 5 s in firmware without power telemetry.
PICO_TASK_LATE_AFTER_MS = {"uart": 250, "inputs": 250, "range": 1000, "imu": 12000}
DEFAULT_BUZZER_GPIO = 17
T = TypeVar("T")


class AgentError(Exception):
    pass


class AgentUnavailableError(AgentError):
    pass


class AgentServerError(AgentError):
    pass


class AgentStateError(AgentError):
    pass


class AgentStateStore:
    def __init__(self, path: str | Path, robot_id: str) -> None:
        self.path = Path(path)
        self.robot_id = robot_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5.0)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_state (
                    robot_id TEXT PRIMARY KEY,
                    active_task_json TEXT,
                    button_known INTEGER NOT NULL DEFAULT 0,
                    button_pressed INTEGER NOT NULL DEFAULT 0,
                    button_press_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(agent_state)")
            }
            if "button_known" not in columns:
                connection.execute(
                    """
                    ALTER TABLE agent_state
                    ADD COLUMN button_known INTEGER NOT NULL DEFAULT 0
                    """
                )
            if "button_pressed" not in columns:
                connection.execute(
                    """
                    ALTER TABLE agent_state
                    ADD COLUMN button_pressed INTEGER NOT NULL DEFAULT 0
                    """
                )
            if "button_press_count" not in columns:
                connection.execute(
                    """
                    ALTER TABLE agent_state
                    ADD COLUMN button_press_count INTEGER NOT NULL DEFAULT 0
                    """
                )
            connection.execute(
                """
                INSERT OR IGNORE INTO agent_state (
                    robot_id, active_task_json, button_known, button_pressed,
                    button_press_count
                )
                VALUES (?, NULL, 0, 0, 0)
                """,
                (self.robot_id,),
            )

    def load_active_task(self) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT active_task_json FROM agent_state WHERE robot_id = ?",
                (self.robot_id,),
            ).fetchone()

        if row is None or row[0] is None:
            return None
        try:
            task = json.loads(row[0])
        except json.JSONDecodeError as exc:
            raise AgentStateError("stored active task is not valid JSON") from exc
        if not isinstance(task, dict) or task.get("robot_id") != self.robot_id:
            raise AgentStateError("stored active task does not match this robot")
        return task

    def load_button_state(self) -> tuple[bool | None, int]:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT button_known, button_pressed, button_press_count
                FROM agent_state
                WHERE robot_id = ?
                """,
                (self.robot_id,),
            ).fetchone()

        if row is None:
            raise AgentStateError("button state is missing for this robot")
        pressed = bool(row[1]) if row[0] else None
        return pressed, int(row[2])

    def record_button_state(self, pressed: bool) -> int:
        if not isinstance(pressed, bool):
            raise AgentStateError("button state must be a boolean")

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT button_known, button_pressed, button_press_count
                FROM agent_state
                WHERE robot_id = ?
                """,
                (self.robot_id,),
            ).fetchone()
            if row is None:
                raise AgentStateError("button state is missing for this robot")

            button_known = bool(row[0])
            previous_pressed = bool(row[1])
            press_count = int(row[2])
            if button_known and pressed == previous_pressed:
                return press_count
            if pressed and (not button_known or not previous_pressed):
                press_count += 1
            connection.execute(
                """
                UPDATE agent_state
                SET button_known = 1, button_pressed = ?,
                    button_press_count = ?
                WHERE robot_id = ?
                """,
                (int(pressed), press_count, self.robot_id),
            )

        return press_count

    def save_active_task(self, task: dict[str, Any]) -> None:
        if task.get("robot_id") != self.robot_id:
            raise AgentStateError("task is addressed to a different robot")
        if not isinstance(task.get("task_id"), str) or not task["task_id"]:
            raise AgentStateError("task is missing a valid task_id")
        try:
            task_json = json.dumps(task, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise AgentStateError("task cannot be stored as JSON") from exc

        with self._connection() as connection:
            connection.execute(
                """
                UPDATE agent_state SET active_task_json = ?
                WHERE robot_id = ?
                """,
                (task_json, self.robot_id),
            )

    def clear_active_task(self) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE agent_state SET active_task_json = NULL WHERE robot_id = ?",
                (self.robot_id,),
            )


class ZeroAgent:
    def __init__(
        self,
        robot_id: str,
        state_store: AgentStateStore,
        interval_seconds: float,
        uart_link: PicoUartLink,
        bus: "AgentBus",
        buzzer: GpioBuzzer | None = None,
        robot_config: RobotConfig | None = None,
        task_announcer: TaskAnnouncer | None = None,
        camera_stream: CameraStream | None = None,
        microphones: MicrophoneMonitor | None = None,
    ) -> None:
        if not math.isfinite(interval_seconds) or interval_seconds <= 0.0:
            raise AgentStateError("report interval must be finite and positive")
        self.robot_id = robot_id
        self.state_store = state_store
        self.interval_seconds = interval_seconds
        self.uart_link = uart_link
        self.buzzer = buzzer
        self.task_announcer = task_announcer
        self.bus = bus
        self.robot_config = robot_config
        self.camera_stream = camera_stream
        self.microphones = microphones
        self._camera_status = "unknown"
        self._camera_error: str | None = None
        self._camera_last_frame_at: float | None = None
        if camera_stream is not None:
            self._camera_status = "disabled"
        self._last_snapshot_at: float | None = None
        self._snapshot_warning = False
        self._snapshot_started_at = time.monotonic()
        self._sensor_lock = threading.Lock()
        (
            self._persisted_button_pressed,
            self._persisted_button_count,
        ) = state_store.load_button_state()
        uart_link.set_snapshot_handler(self._publish_snapshot)
        uart_link.set_imu_handler(self._receive_imu)
        uart_link.set_environment_handler(self._receive_environment)
        uart_link.set_power_handler(self._receive_power)
        uart_link.set_drop_off_handler(self._receive_drop_off)
        uart_link.set_encoder_handler(self._receive_encoders)
        uart_link.set_info_handler(self._receive_info)
        uart_link.set_health_handler(self._receive_health)
        self._imu_received_at: float | None = None
        self._imu_sample: ImuSample | None = None
        self._environment_received_at: float | None = None
        self._environment_sample: EnvironmentSample | None = None
        self._power_received_at: float | None = None
        self._power_sample: PowerSample | None = None
        self._drop_off_received_at: float | None = None
        self._drop_off_sample: DropOffSample | None = None
        self._encoder_received_at: float | None = None
        self._encoder_sample: EncoderSample | None = None
        self._firmware_info: FirmwareInfo | None = None
        self._pico_health: PicoHealth | None = None
        self._pico_health_received_at: float | None = None
        self._link_error_counters: tuple[int, ...] | None = None
        self._link_errors_at: float | None = None
        self._snapshot_boot_id: int | None = None
        self._button_state_received_at: float | None = None
        self._bumper_state_received_at: float | None = None
        self._front_bumper_pressed: bool | None = None
        self._rear_bumper_pressed: bool | None = None
        self._range_state_received_at: float | None = None
        self._range_status = "unknown"
        self._range_distance_mm: int | None = None
        self.active_task = state_store.load_active_task()
        self.needs_acknowledgement = self.active_task is not None
        self._task_lock = threading.RLock()
        self._motion_task_id: str | None = None
        self._motion_started_at: float | None = None
        self._last_motion_command_at: float | None = None
        self._motion_targets: WheelTargets | None = None
        self._force_motor_stop = False
        self._teleop_lock = threading.Lock()
        self._teleop_sample: TeleopSample | None = None
        self._teleop_active = False
        self._teleop_last_sent_at: float | None = None
        if self.active_task is not None and self.active_task.get("status") == "running":
            self.active_task = {
                **self.active_task,
                "status": "failed",
                "message": "agent restarted while task was running",
            }
            self.state_store.save_active_task(self.active_task)
            self._force_motor_stop = True
        self.connected: bool | None = None

    def _bus_request(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except BusUnavailableError as exc:
            raise AgentUnavailableError(str(exc)) from exc
        except BusRejectedError as exc:
            raise AgentServerError(str(exc)) from exc

    def _publish_snapshot(self, snapshot: BenchSnapshot) -> None:
        self.bus.publish_snapshot(snapshot)
        now = time.monotonic()
        firmware_cleared = False
        with self._sensor_lock:
            if (
                self._snapshot_boot_id is not None
                and snapshot.boot_id != self._snapshot_boot_id
            ):
                self._imu_sample = None
                self._imu_received_at = None
                self._environment_sample = None
                self._environment_received_at = None
                self._power_sample = None
                self._power_received_at = None
                self._drop_off_sample = None
                self._drop_off_received_at = None
                self._encoder_sample = None
                self._encoder_received_at = None
                self._pico_health = None
                self._pico_health_received_at = None
                self._link_error_counters = None
                self._link_errors_at = None
                firmware_cleared = self._firmware_info is not None
                self._firmware_info = None
            self._snapshot_boot_id = snapshot.boot_id
            if snapshot.button_pressed != self._persisted_button_pressed:
                self._persisted_button_count = self.state_store.record_button_state(
                    snapshot.button_pressed
                )
                self._persisted_button_pressed = snapshot.button_pressed
            self._button_state_received_at = now
            self._bumper_state_received_at = now
            self._front_bumper_pressed = snapshot.front_bumper_pressed
            self._rear_bumper_pressed = snapshot.rear_bumper_pressed
            self._range_state_received_at = (
                now - snapshot.range_age_ms / 1000.0
                if snapshot.range_age_ms is not None
                else None
            )
            self._range_status = snapshot.range_status
            self._range_distance_mm = snapshot.range_mm
        if firmware_cleared:
            # The reflashed image may not report a version; never show a stale one.
            self.bus.set_firmware_info("", "")
        if self.buzzer is not None:
            self.buzzer.set_active(snapshot.button_pressed)
        self._last_snapshot_at = now
        if self._snapshot_warning:
            print("Pico high-rate snapshots received again.", flush=True)
            self._snapshot_warning = False

    def _check_snapshot_health(self, now: float) -> None:
        last = self._last_snapshot_at
        if last is None:
            last = self._snapshot_started_at
        if now - last > 2.0 and not self._snapshot_warning:
            print(
                "Pico high-rate snapshots missing; check firmware, UART and bus.",
                file=sys.stderr,
                flush=True,
            )
            self._snapshot_warning = True

    def _receive_imu(self, sample: ImuSample | None) -> None:
        with self._sensor_lock:
            self._imu_sample = sample
            self._imu_received_at = time.monotonic()

    def _receive_environment(self, sample: EnvironmentSample | None) -> None:
        with self._sensor_lock:
            self._environment_sample = sample
            self._environment_received_at = time.monotonic()

    def _receive_power(self, sample: PowerSample | None) -> None:
        with self._sensor_lock:
            self._power_sample = sample
            self._power_received_at = time.monotonic()

    def _receive_drop_off(self, sample: DropOffSample | None) -> None:
        with self._sensor_lock:
            self._drop_off_sample = sample
            self._drop_off_received_at = time.monotonic()

    def _receive_encoders(self, sample: EncoderSample) -> None:
        with self._sensor_lock:
            self._encoder_sample = sample
            self._encoder_received_at = time.monotonic()

    def _receive_info(self, info: FirmwareInfo) -> None:
        with self._sensor_lock:
            changed = info != self._firmware_info
            self._firmware_info = info
        if changed:
            self.bus.set_firmware_info(info.version, info.board)

    def _receive_health(self, health: PicoHealth) -> None:
        now = time.monotonic()
        counters = (
            health.rx_invalid_frames,
            health.rx_overflows,
            health.rx_unsupported,
            self.uart_link.invalid_frames,
            self.uart_link.decode_errors,
        )
        with self._sensor_lock:
            previous = self._link_error_counters
            # The first report is the baseline, so frames cut short when the
            # agent or Pico starts mid-stream do not count as recent errors.
            if previous is not None and any(
                current > earlier
                for current, earlier in zip(counters, previous, strict=True)
            ):
                self._link_errors_at = now
            self._link_error_counters = counters
            self._pico_health = health
            self._pico_health_received_at = now

    def _health_report(
        self,
        now: float,
        health: PicoHealth | None,
        received_at: float | None,
        link_errors_at: float | None,
    ) -> dict[str, Any]:
        host = {
            "uart_invalid_frames": self.uart_link.invalid_frames,
            "uart_decode_errors": self.uart_link.decode_errors,
        }
        if health is None or received_at is None:
            return {
                "status": "unknown",
                "reasons": ["Pico health telemetry not received"],
                "host": host,
            }
        if now - received_at > HEALTH_STATE_STALE_AFTER_SECONDS:
            return {
                "status": "unknown",
                "reasons": ["Pico health telemetry stale"],
                "host": host,
            }

        reasons = []
        tasks = {}
        for name, free_words, age_ms in zip(
            PICO_TASKS,
            health.stack_free_words,
            health.task_age_ms,
            strict=True,
        ):
            tasks[name] = {"stack_free_words": free_words, "age_ms": age_ms}
            if free_words < MIN_FREE_STACK_WORDS:
                reasons.append(f"Pico {name} task stack low ({free_words} words free)")
            if age_ms > PICO_TASK_LATE_AFTER_MS[name]:
                reasons.append(f"Pico {name} task late ({age_ms} ms)")
        if health.min_free_heap_bytes < MIN_FREE_HEAP_BYTES:
            reasons.append(
                f"Pico heap low ({health.min_free_heap_bytes} bytes minimum free)"
            )
        if (
            link_errors_at is not None
            and now - link_errors_at <= LINK_ERROR_WINDOW_SECONDS
        ):
            reasons.append(
                f"UART link errors in the last {LINK_ERROR_WINDOW_SECONDS:g} s"
            )
        return {
            "status": "degraded" if reasons else "ok",
            "reasons": reasons,
            "pico": {
                "uptime_s": health.uptime_ms / 1000.0,
                "free_heap_bytes": health.free_heap_bytes,
                "min_free_heap_bytes": health.min_free_heap_bytes,
                "tasks": tasks,
                "uart_rx_invalid_frames": health.rx_invalid_frames,
                "uart_rx_overflows": health.rx_overflows,
                "uart_rx_unsupported": health.rx_unsupported,
            },
            "host": host,
        }

    def _report_state(self, *, service_buzzer: bool = True) -> None:
        with self._task_lock:
            active_task = (
                dict(self.active_task) if self.active_task is not None else None
            )
        now = time.monotonic()
        with self._teleop_lock:
            teleop_sample = (
                self._teleop_sample
                if self._teleop_active and active_task is None
                else None
            )
        teleop_active = (
            teleop_sample is not None
            and now - teleop_sample.received_at <= TELEOP_COMMAND_TTL_SECONDS
        )
        task_id = active_task["task_id"] if active_task is not None else None
        with self._sensor_lock:
            button_received_at = self._button_state_received_at
            bumper_received_at = self._bumper_state_received_at
            front_bumper_pressed = self._front_bumper_pressed
            rear_bumper_pressed = self._rear_bumper_pressed
            range_received_at = self._range_state_received_at
            range_status = self._range_status
            distance_mm = self._range_distance_mm
            button_pressed = self._persisted_button_pressed
            button_press_count = self._persisted_button_count
            imu_received_at = self._imu_received_at
            imu_sample = self._imu_sample
            environment_received_at = self._environment_received_at
            environment_sample = self._environment_sample
            power_received_at = self._power_received_at
            power_sample = self._power_sample
            drop_off_received_at = self._drop_off_received_at
            drop_off_sample = self._drop_off_sample
            encoder_received_at = self._encoder_received_at
            encoder_sample = self._encoder_sample
            pico_health = self._pico_health
            pico_health_received_at = self._pico_health_received_at
            link_errors_at = self._link_errors_at
        button_sensor: dict[str, Any]
        if (
            button_pressed is None
            or button_received_at is None
            or now - button_received_at > BUTTON_STATE_STALE_AFTER_SECONDS
        ):
            if service_buzzer and self.buzzer is not None:
                self.buzzer.set_active(False)
            button_sensor = {
                "status": "unknown",
                "press_count": button_press_count,
            }
        else:
            button_sensor = {
                "pressed": button_pressed,
                "press_count": button_press_count,
            }

        bumper_sensor: dict[str, Any]
        if (
            bumper_received_at is None
            or now - bumper_received_at > BUMPER_STATE_STALE_AFTER_SECONDS
        ):
            bumper_sensor = {"status": "unknown"}
        else:
            bumper_sensor = {
                "front_pressed": front_bumper_pressed,
                "rear_pressed": rear_bumper_pressed,
            }

        if (
            range_received_at is None
            or now - range_received_at > RANGE_STATE_STALE_AFTER_SECONDS
        ):
            range_status = "unknown"
            distance_mm = None
        imu_sensor: dict[str, Any]
        if (
            imu_received_at is None
            or now - imu_received_at > IMU_STATE_STALE_AFTER_SECONDS
        ):
            imu_sensor = {"status": "unknown"}
        elif imu_sample is None:
            imu_sensor = {"status": "error"}
        else:
            imu_sensor = {
                "status": "ok",
                "accel_g": dict(
                    zip(
                        "xyz",
                        (value / 16384.0 for value in imu_sample.accel_raw),
                        strict=True,
                    )
                ),
                "gyro_dps": dict(
                    zip(
                        "xyz",
                        (value / 131.0 for value in imu_sample.gyro_raw),
                        strict=True,
                    )
                ),
            }
        environment_sensor: dict[str, Any]
        if (
            environment_received_at is None
            or now - environment_received_at > ENVIRONMENT_STATE_STALE_AFTER_SECONDS
        ):
            environment_sensor = {"status": "unknown"}
        elif environment_sample is None:
            environment_sensor = {"status": "error"}
        else:
            humidity = -6.0 + 125.0 * environment_sample.humidity_raw / 65535.0
            environment_sensor = {
                "status": "ok",
                "temperature_c": (
                    -45.0 + 175.0 * environment_sample.temperature_raw / 65535.0
                ),
                "relative_humidity_percent": min(max(humidity, 0.0), 100.0),
            }
        power_sensor: dict[str, Any]
        if (
            power_received_at is None
            or now - power_received_at > POWER_STATE_STALE_AFTER_SECONDS
        ):
            power_sensor = {"status": "unknown"}
        elif power_sample is None:
            power_sensor = {"status": "error"}
        else:
            power_sensor = {
                "status": "ok",
                "voltage_v": power_sample.voltage_raw / 800.0,
                "current_a": power_sample.current_raw / 800.0,
            }
        drop_off_sensor: dict[str, Any]
        if (
            drop_off_received_at is None
            or now - drop_off_received_at > DROP_OFF_STATE_STALE_AFTER_SECONDS
        ):
            drop_off_sensor = {"status": "unknown"}
        elif drop_off_sample is None:
            drop_off_sensor = {"status": "error"}
        else:
            drop_off_sensor = {
                "status": "ok",
                "left_drop": bool(drop_off_sample.drop_mask & 1),
                "center_drop": bool(drop_off_sample.drop_mask & 2),
                "right_drop": bool(drop_off_sample.drop_mask & 4),
            }
        encoder_sensor: dict[str, Any]
        if (
            encoder_sample is None
            or encoder_received_at is None
            or now - encoder_received_at > ENCODER_STATE_STALE_AFTER_SECONDS
        ):
            encoder_sensor = {"status": "unknown"}
        else:
            encoder_sensor = {
                "status": "ok",
                "left_count": encoder_sample.left_count,
                "right_count": encoder_sample.right_count,
            }
        sensors = {
            "button": button_sensor,
            "bumpers": bumper_sensor,
            "front_range_m": (
                distance_mm / 1000.0 if distance_mm is not None else None
            ),
            "front_range_status": range_status,
            "imu": imu_sensor,
            "environment": environment_sensor,
            "power": power_sensor,
            "drop_off": drop_off_sensor,
            "encoders": encoder_sensor,
            "camera": self._camera_report(now),
        }
        if self.microphones is not None:
            sensors["microphones"] = self.microphones.report(now)
        motion: dict[str, Any] = {"status": "unknown"}
        if teleop_active and teleop_sample is not None:
            motion = {
                "status": "open_loop_teleop",
                "linear_m_s": teleop_sample.command.linear_m_s,
                "angular_rad_s": teleop_sample.command.angular_rad_s,
            }
        report = {
            "mode": (
                "task_running"
                if active_task is not None and active_task.get("status") == "running"
                else "task_accepted"
                if task_id is not None
                else "teleoperating"
                if teleop_active
                else "idle"
            ),
            "motion": motion,
            "health": self._health_report(
                now, pico_health, pico_health_received_at, link_errors_at
            ),
            "sensors": sensors,
            "active_task_id": task_id,
        }
        self._bus_request(lambda: self.bus.report_state(report))

    def _camera_report(self, now: float) -> dict[str, Any]:
        if (
            self.robot_config is not None
            and "camera" in self.robot_config.capabilities
            and self.camera_stream is None
        ):
            return {"status": "unknown"}
        if self.camera_stream is None:
            return {"status": "unknown"}
        status = self._camera_status
        if status == "streaming" and (
            self._camera_last_frame_at is None
            or now - self._camera_last_frame_at > CAMERA_FRAME_STALE_AFTER_SECONDS
        ):
            status = "stale"
        report: dict[str, Any] = {"status": status}
        if status == "error" and self._camera_error:
            report["error"] = self._camera_error[:256]
        if self._camera_last_frame_at is not None and status == "streaming":
            report["last_frame_age_s"] = round(now - self._camera_last_frame_at, 3)
        return report

    def _camera_status_changed(self, status: str, error: str | None) -> None:
        self._camera_status = status
        self._camera_error = error

    def _publish_camera_frame(self, jpeg: bytes) -> None:
        self._camera_last_frame_at = time.monotonic()
        self.bus.publish_camera_frame(jpeg)

    def _service_camera(self) -> None:
        # Runs on the network step, never the UART service loop: opening the
        # camera (sensor warm-up) can block for about a second.
        if self.camera_stream is None:
            return
        try:
            command = self.bus.take_camera_command()
        except Exception:
            return
        if command is None:
            return
        try:
            enabled, settings = command
        except (TypeError, ValueError):
            return
        if type(enabled) is not bool or not isinstance(settings, CameraSettings):
            return
        try:
            self.camera_stream.configure(enabled, settings)
        except Exception as exc:  # never let camera setup kill the agent loop
            print(
                f"{self.robot_id}: camera configure failed: {exc}",
                file=sys.stderr,
                flush=True,
            )
            self._camera_status_changed("error", str(exc))
            return
        if not enabled:
            self._camera_status_changed("disabled", None)
        elif self.camera_stream.enabled:
            self._camera_status_changed("streaming", None)
        else:
            # configure() already reported the backend error via on_status.
            if self._camera_status == "streaming":
                self._camera_status_changed("error", "camera failed to start")

    def _service_uart(self, now: float) -> None:
        levels = self.bus.take_led_levels()
        if levels is not None:
            self.uart_link.send_led_levels(levels)

        self.uart_link.read_frames()

        if self.buzzer is not None and (
            self._button_state_received_at is None
            or now - self._button_state_received_at > BUTTON_STATE_STALE_AFTER_SECONDS
        ):
            self.buzzer.set_active(False)
        task_controls_motion = self._service_motion_task(now)
        self._service_teleop(now, task_controls_motion)

    def _forward_task_plan(
        self, task: dict[str, Any]
    ) -> tuple[ForwardTaskParameters, WheelTargets]:
        config = self.robot_config
        if (
            config is None
            or "drive_open_loop" not in config.capabilities
            or "front_drop_off" not in config.capabilities
            or config.wheel_radius_m is None
        ):
            raise ValueError(
                "forward task requires drive_open_loop and front_drop_off "
                "capabilities and drive.wheel_radius_m"
            )
        parameters = ForwardTaskParameters.parse(task.get("parameters", {}))
        return parameters, parameters.wheel_targets(config.wheel_radius_m)

    def _set_active_task(self, task: dict[str, Any] | None, *, needs_ack: bool) -> None:
        with self._task_lock:
            if task is None:
                self.state_store.clear_active_task()
            else:
                self.state_store.save_active_task(task)
            self.active_task = task
            self.needs_acknowledgement = needs_ack

    def _update_active_task_status(
        self,
        task: dict[str, Any],
        status: str,
        progress: float | None,
        message: str | None,
    ) -> dict[str, Any] | None:
        task_id = task["task_id"]
        response = self._bus_request(
            lambda: self.bus.update_task_status(task_id, status, progress, message)
        )
        if response.get("task_id") != task_id:
            raise AgentServerError("server returned a different task")
        response_status = response.get("status")
        terminal_statuses = {"completed", "failed", "cancelled"}
        if response_status in terminal_statuses:
            with self._task_lock:
                if (
                    self.active_task is not None
                    and self.active_task.get("task_id") == task_id
                ):
                    self.state_store.clear_active_task()
                    self.active_task = None
                    self.needs_acknowledgement = False
                    if response_status == "cancelled":
                        self._force_motor_stop = True
            return None
        if response_status != status and not (
            status == "accepted" and response_status == "running"
        ):
            raise AgentServerError(f"server did not confirm task status {status!r}")
        with self._task_lock:
            if (
                self.active_task is not None
                and self.active_task.get("task_id") == task_id
            ):
                if self.active_task.get("status") != task.get("status"):
                    self.needs_acknowledgement = True
                    return dict(self.active_task)
                self.state_store.save_active_task(response)
                self.active_task = response
                self.needs_acknowledgement = False
        return response

    def _announce_task_started(self, task: dict[str, Any]) -> None:
        if self.task_announcer is None:
            return
        try:
            self.task_announcer.announce_started(task["task_type"])
        except TaskAnnouncementError as exc:
            print(
                f"{self.robot_id}: task audio announcement failed: {exc}",
                file=sys.stderr,
                flush=True,
            )

    def _poll_for_task(self) -> None:
        task = self._bus_request(self.bus.next_task)
        if task is None:
            return
        if not isinstance(task, dict):
            raise AgentServerError("task poll response must contain an object or null")
        if task.get("robot_id") != self.robot_id:
            raise AgentServerError("server returned a task for a different robot")

        self._set_active_task(task, needs_ack=True)

    def _service_motion_task(self, now: float) -> bool:
        with self._task_lock:
            task = dict(self.active_task) if self.active_task is not None else None
            force_stop = self._force_motor_stop
            self._force_motor_stop = False

        if force_stop:
            self.uart_link.send_wheel_targets(WheelTargets(0.0, 0.0))
            self._last_motion_command_at = now
            self._motion_task_id = None
            self._motion_started_at = None
            self._motion_targets = None

        if (
            task is None
            or task.get("task_type") != FORWARD_TASK_TYPE
            or task.get("status") != "running"
        ):
            return task is not None or force_stop

        try:
            parameters, targets = self._forward_task_plan(task)
        except ValueError as exc:
            self._finish_motion_task(task, "failed", str(exc))
            return True

        if self._motion_task_id != task["task_id"]:
            self._motion_task_id = task["task_id"]
            self._motion_started_at = now
            self._last_motion_command_at = None
            self._motion_targets = targets

        with self._sensor_lock:
            range_status = self._range_status
            distance_mm = self._range_distance_mm
            range_received_at = self._range_state_received_at
            bumper_received_at = self._bumper_state_received_at
            front_bumper_pressed = self._front_bumper_pressed
            drop_off_received_at = self._drop_off_received_at
            drop_off_sample = self._drop_off_sample

        if (
            range_received_at is None
            and self._motion_started_at is not None
            and now - self._motion_started_at <= RANGE_FRESHNESS_SECONDS
        ):
            return True
        if (
            range_status != "ok"
            or distance_mm is None
            or range_received_at is None
            or now - range_received_at > RANGE_FRESHNESS_SECONDS
        ):
            self._finish_motion_task(
                task, "failed", "front range data is stale or invalid"
            )
            return True
        if (
            bumper_received_at is None
            or now - bumper_received_at > BUMPER_STATE_STALE_AFTER_SECONDS
            or front_bumper_pressed is None
        ):
            self._finish_motion_task(
                task, "failed", "front bumper data is stale or invalid"
            )
            return True
        if front_bumper_pressed:
            self._finish_motion_task(task, "failed", "front bumper is pressed")
            return True
        if (
            drop_off_received_at is None
            or now - drop_off_received_at > DROP_OFF_STATE_STALE_AFTER_SECONDS
            or drop_off_sample is None
        ):
            self._finish_motion_task(
                task, "failed", "front drop-off data is stale or invalid"
            )
            return True
        if drop_off_sample.drop_mask:
            self._finish_motion_task(
                task, "failed", "front drop-off sensor detected a drop"
            )
            return True
        if distance_mm <= OBSTACLE_STOP_DISTANCE_MM:
            self._finish_motion_task(task, "completed", "obstacle detected; stopped")
            return True
        if (
            self._motion_started_at is not None
            and now - self._motion_started_at >= parameters.max_duration_s
        ):
            self._finish_motion_task(task, "completed", "maximum duration reached")
            return True

        if (
            self._last_motion_command_at is None
            or now - self._last_motion_command_at >= MOTION_COMMAND_INTERVAL_SECONDS
        ):
            self.uart_link.send_wheel_targets(self._motion_targets or targets)
            self._last_motion_command_at = now
        return True

    def _take_velocity_command(self) -> TeleopSample | None:
        take = getattr(self.bus, "take_velocity_command", None)
        if take is None:
            return None
        try:
            sample = take()
        except Exception:
            return None
        return sample if isinstance(sample, TeleopSample) else None

    def _teleop_wheel_targets(self, command: TwistCommand, now: float) -> WheelTargets:
        config = self.robot_config
        if (
            config is None
            or "drive_open_loop" not in config.capabilities
            or "front_range" not in config.capabilities
            or "front_drop_off" not in config.capabilities
            or config.wheel_radius_m is None
        ):
            raise ValueError(
                "teleoperation requires drive_open_loop, front_range, "
                "front_drop_off and drive.wheel_radius_m"
            )
        targets = teleop_wheel_targets(
            command, config.wheel_radius_m, config.track_width_m
        )
        forward_wheels = targets.left_rad_s > 0.0 or targets.right_rad_s > 0.0
        reverse_wheels = targets.left_rad_s < 0.0 or targets.right_rad_s < 0.0
        if not forward_wheels and not reverse_wheels:
            return targets
        with self._sensor_lock:
            range_status = self._range_status
            distance_mm = self._range_distance_mm
            range_received_at = self._range_state_received_at
            bumper_received_at = self._bumper_state_received_at
            front_bumper_pressed = self._front_bumper_pressed
            rear_bumper_pressed = self._rear_bumper_pressed
            drop_off_received_at = self._drop_off_received_at
            drop_off_sample = self._drop_off_sample
        bumpers_fresh = (
            bumper_received_at is not None
            and now - bumper_received_at <= BUMPER_STATE_STALE_AFTER_SECONDS
        )
        if forward_wheels:
            if (
                range_status != "ok"
                or distance_mm is None
                or range_received_at is None
                or now - range_received_at > RANGE_FRESHNESS_SECONDS
            ):
                raise ValueError("front range data is stale or invalid")
            if not bumpers_fresh or front_bumper_pressed is None:
                raise ValueError("front bumper data is stale or invalid")
            if front_bumper_pressed:
                raise ValueError("front bumper is pressed")
            if (
                drop_off_received_at is None
                or now - drop_off_received_at > DROP_OFF_STATE_STALE_AFTER_SECONDS
                or drop_off_sample is None
            ):
                raise ValueError("front drop-off data is stale or invalid")
            if drop_off_sample.drop_mask:
                raise ValueError("front drop-off sensor detected a drop")
            if distance_mm <= OBSTACLE_STOP_DISTANCE_MM:
                raise ValueError("obstacle detected")
        if reverse_wheels:
            if not bumpers_fresh or rear_bumper_pressed is None:
                raise ValueError("rear bumper data is stale or invalid")
            if rear_bumper_pressed:
                raise ValueError("rear bumper is pressed")
        return targets

    def _stop_teleop(self) -> None:
        with self._teleop_lock:
            was_active = self._teleop_active or self._teleop_last_sent_at is not None
            self._teleop_active = False
            self._teleop_sample = None
            self._teleop_last_sent_at = None
        if was_active:
            self.uart_link.send_wheel_targets(WheelTargets(0.0, 0.0))

    def _service_teleop(self, now: float, task_controls_motion: bool) -> None:
        sample = self._take_velocity_command()
        if task_controls_motion:
            with self._teleop_lock:
                was_active = (
                    self._teleop_active or self._teleop_last_sent_at is not None
                )
                self._teleop_active = False
                self._teleop_sample = None
                self._teleop_last_sent_at = None
            if was_active and self._motion_task_id is None:
                self.uart_link.send_wheel_targets(WheelTargets(0.0, 0.0))
            return
        if sample is not None:
            try:
                command = validate_teleop_twist(
                    sample.command.linear_m_s, sample.command.angular_rad_s
                )
            except ValueError:
                self._stop_teleop()
                return
            if command.linear_m_s == 0.0 and command.angular_rad_s == 0.0:
                self._stop_teleop()
                return
            with self._teleop_lock:
                self._teleop_sample = TeleopSample(command, sample.received_at)
                self._teleop_active = True
                self._teleop_last_sent_at = None
        with self._teleop_lock:
            if not self._teleop_active or self._teleop_sample is None:
                return
            teleop = self._teleop_sample
        if now - teleop.received_at > TELEOP_COMMAND_TTL_SECONDS:
            self._stop_teleop()
            return
        try:
            targets = self._teleop_wheel_targets(teleop.command, now)
        except ValueError:
            self._stop_teleop()
            return
        if (
            self._teleop_last_sent_at is None
            or now - self._teleop_last_sent_at >= MOTION_COMMAND_INTERVAL_SECONDS
        ):
            self.uart_link.send_wheel_targets(targets)
            self._teleop_last_sent_at = now

    def _finish_motion_task(
        self, task: dict[str, Any], status: str, message: str
    ) -> None:
        self.uart_link.send_wheel_targets(WheelTargets(0.0, 0.0))
        with self._task_lock:
            if (
                self.active_task is None
                or self.active_task.get("task_id") != task["task_id"]
            ):
                return
            terminal_task = {
                **self.active_task,
                "status": status,
                "progress": 1.0 if status == "completed" else 0.0,
                "message": message,
            }
            self.state_store.save_active_task(terminal_task)
            self.active_task = terminal_task
            self.needs_acknowledgement = True
        self._motion_task_id = None
        self._motion_started_at = None
        self._motion_targets = None
        self._last_motion_command_at = None

    def step(self, *, service_uart: bool = True) -> None:
        if service_uart:
            self._service_uart(time.monotonic())
        self._bus_request(self.bus.request_led_levels)
        # Recovery query mirrors LED levels: a robot restarted while the
        # operator left the preview on resumes streaming without a new click.
        if self.robot_config is not None and "camera" in self.robot_config.capabilities:
            self._bus_request(self.bus.request_camera_command)
            self._service_camera()
        self._report_state(service_buzzer=service_uart)
        with self._task_lock:
            has_active_task = self.active_task is not None
        with self._teleop_lock:
            teleop_active = self._teleop_active
        if not has_active_task and not teleop_active:
            self._poll_for_task()

        with self._task_lock:
            task = dict(self.active_task) if self.active_task is not None else None
            needs_ack = self.needs_acknowledgement
        if task is None:
            return

        if needs_ack:
            requested_status = task.get("status", "queued")
            message: str | None
            if requested_status == "queued":
                if task.get("task_type") != FORWARD_TASK_TYPE:
                    requested_status = "failed"
                    message = f"unsupported task type: {task.get('task_type')!r}"
                else:
                    try:
                        self._forward_task_plan(task)
                    except ValueError as exc:
                        requested_status = "failed"
                        message = str(exc)
                    else:
                        requested_status = "accepted"
                        message = "accepted by Zero; forward task ready"
            elif (
                requested_status == "accepted"
                and task.get("task_type") != FORWARD_TASK_TYPE
            ):
                requested_status = "failed"
                message = f"unsupported task type: {task.get('task_type')!r}"
            else:
                message = task.get("message")
            task = self._update_active_task_status(
                task, requested_status, task.get("progress", 0.0), message
            )
            if task is None:
                return

        if (
            task.get("status") == "accepted"
            and task.get("task_type") == FORWARD_TASK_TYPE
        ):
            try:
                self._forward_task_plan(task)
            except ValueError as exc:
                self._update_active_task_status(task, "failed", 0.0, str(exc))
                return
            task = self._update_active_task_status(
                task, "running", 0.0, "forward task running"
            )
            if task is not None and task.get("status") == "running":
                self._announce_task_started(task)
        elif (
            task.get("status") == "running"
            and task.get("task_type") == FORWARD_TASK_TYPE
        ):
            self._update_active_task_status(
                task, "running", task.get("progress", 0.0), task.get("message")
            )

    def _set_connection(self, connected: bool, detail: str = "") -> None:
        with self._task_lock:
            if not connected and self.active_task is not None:
                self.needs_acknowledgement = True
        if self.connected == connected:
            return
        self.connected = connected
        if connected:
            print(f"{self.robot_id}: connected to server", flush=True)
        else:
            print(
                f"{self.robot_id}: server unavailable ({detail}); "
                "continuing bounded local task; status will sync after reconnect",
                file=sys.stderr,
                flush=True,
            )

    def run(self) -> None:
        print(
            f"RedBot agent {self.robot_id} using Zenoh with binary Pico UART "
            "and 50 Hz snapshots; forward task execution is enabled when configured.",
            flush=True,
        )
        self._run()

    def _run(self, stop: threading.Event | None = None) -> None:
        next_report_at = time.monotonic()
        future: Future[None] | None = None
        stop = stop or threading.Event()

        def network_step() -> None:
            try:
                self.step(service_uart=False)
            except AgentUnavailableError as exc:
                self._set_connection(False, str(exc))
            else:
                self._set_connection(True)

        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="redbot-network"
        ) as pool:
            while not stop.is_set():
                now = time.monotonic()
                self._service_uart(now)
                self._check_snapshot_health(now)
                if future is not None and future.done():
                    future.result()
                    future = None
                if future is None and now >= next_report_at:
                    future = pool.submit(network_step)
                    next_report_at = now + self.interval_seconds
                stop.wait(UART_SERVICE_INTERVAL_SECONDS)
        if future is not None:
            future.result()


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("value must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("value must be finite and greater than zero")
    return parsed


def _bcm_gpio_pin(value: str) -> int:
    try:
        pin = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("GPIO pin must be an integer") from exc
    if not 0 <= pin <= 27:
        raise argparse.ArgumentTypeError("BCM GPIO pin must be from 0 to 27")
    return pin


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Report robot state and accept tasks over Zenoh; task execution "
            "is limited to configured forward obstacle-guarded tasks."
        )
    )
    parser.add_argument(
        "--robot-config",
        type=Path,
        default=os.environ.get("REDBOT_ROBOT_CONFIG"),
        help=(
            "robot.toml containing this robot's identity, capabilities and "
            "Zenoh endpoint; speaker_i2s enables task voice announcements"
        ),
    )
    parser.add_argument("--interval", type=_positive_float, default=1.0)
    parser.add_argument("--state-file", type=Path)
    parser.add_argument(
        "--serial-device",
        default=os.environ.get("REDBOT_SERIAL_DEVICE"),
    )
    parser.add_argument(
        "--buzzer-gpio",
        type=_bcm_gpio_pin,
        default=os.environ.get(
            "REDBOT_BUZZER_GPIO",
            str(DEFAULT_BUZZER_GPIO),
        ),
        help="Zero BCM GPIO for the Pico-button buzzer (default: 17)",
    )
    parser.add_argument(
        "--disable-buzzer",
        action="store_true",
        help="do not use a Zero GPIO buzzer",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.robot_config is None:
            parser.error("--robot-config or REDBOT_ROBOT_CONFIG is required")
        robot_config = RobotConfig.load(Path(args.robot_config))
    except (OSError, ValueError) as exc:
        parser.error(f"invalid robot configuration: {exc}")
    if not args.serial_device:
        parser.error("--serial-device or REDBOT_SERIAL_DEVICE is required")

    state_file = args.state_file or (
        Path.home() / ".redbot-swarm" / f"{robot_config.robot_id}.sqlite3"
    )
    try:
        with ExitStack() as stack:
            try:
                import zenoh

                from redbot_swarm.bus import AgentBus
            except ImportError as exc:
                raise AgentError(
                    "Zenoh runtime dependencies are not installed"
                ) from exc
            try:
                bus = stack.enter_context(AgentBus(robot_config))
            except zenoh.ZError as exc:
                raise AgentError(f"could not open Zenoh bus: {exc}") from exc
            uart_link = stack.enter_context(PicoUartLink(args.serial_device))
            speaker_lock = threading.Lock()
            task_announcer = (
                TaskAnnouncer(speaker_lock)
                if "speaker_i2s" in robot_config.capabilities
                else None
            )
            buzzer_context = (
                GpioBuzzer(args.buzzer_gpio)
                if not args.disable_buzzer
                else nullcontext()
            )
            camera_stream = None
            if "camera" in robot_config.capabilities:

                def _camera_status(status: str, error: str | None) -> None:
                    if agent.camera_stream is not None:
                        agent._camera_status_changed(status, error)

                def _publish_frame(jpeg: bytes) -> None:
                    try:
                        agent._publish_camera_frame(jpeg)
                    except Exception as exc:
                        print(
                            f"{robot_config.robot_id}: camera frame publish failed: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )

                camera_stream = CameraStream(
                    Picamera2Backend, _publish_frame, _camera_status
                )
            microphones = None
            if robot_config.mic_device is not None:
                speaker = None
                if "speaker_i2s" in robot_config.capabilities:
                    speaker = Speaker(speaker_lock)
                    speaker.start()
                    stack.callback(speaker.stop)
                audio = AudioSession(bus.publish_audio, speaker)
                bus.open_audio(audio.renew, audio.receive_talk)
                microphones = MicrophoneMonitor(robot_config.mic_device, audio)
                microphones.start()
                stack.callback(microphones.stop)
            with buzzer_context as buzzer:
                agent = ZeroAgent(
                    robot_config.robot_id,
                    AgentStateStore(state_file, robot_config.robot_id),
                    args.interval,
                    uart_link,
                    bus,
                    buzzer=buzzer,
                    robot_config=robot_config,
                    task_announcer=task_announcer,
                    camera_stream=camera_stream,
                    microphones=microphones,
                )
                try:
                    agent.run()
                finally:
                    if camera_stream is not None:
                        camera_stream.stop()
    except KeyboardInterrupt:
        print(f"{robot_config.robot_id}: agent stopped", flush=True)
    except (AgentError, BuzzerError, TaskAnnouncementError, UARTError) as exc:
        print(f"{robot_config.robot_id}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
