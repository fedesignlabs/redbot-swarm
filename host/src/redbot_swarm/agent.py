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

from redbot_swarm.buzzer import BuzzerError, GpioBuzzer
from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.robot_config import RobotConfig
from redbot_swarm.uart import (
    PICO_TASKS,
    BenchSnapshot,
    FirmwareInfo,
    ImuSample,
    PicoHealth,
    PicoUartLink,
    UARTError,
)

if TYPE_CHECKING:
    from redbot_swarm.bus import AgentBus

UART_SERVICE_INTERVAL_SECONDS = 0.005
BUTTON_STATE_STALE_AFTER_SECONDS = 1.0
BUMPER_STATE_STALE_AFTER_SECONDS = 1.0
RANGE_STATE_STALE_AFTER_SECONDS = 1.0
IMU_STATE_STALE_AFTER_SECONDS = 12.0
HEALTH_STATE_STALE_AFTER_SECONDS = 3.0
LINK_ERROR_WINDOW_SECONDS = 10.0
MIN_FREE_STACK_WORDS = 32
MIN_FREE_HEAP_BYTES = 2048
# Each Pico task checks in once per loop; the IMU task loops every 5 s.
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
                row[1]
                for row in connection.execute("PRAGMA table_info(agent_state)")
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


class ZeroAgent:
    def __init__(
        self,
        robot_id: str,
        state_store: AgentStateStore,
        interval_seconds: float,
        uart_link: PicoUartLink,
        bus: "AgentBus",
        buzzer: GpioBuzzer | None = None,
    ) -> None:
        if not math.isfinite(interval_seconds) or interval_seconds <= 0.0:
            raise AgentStateError("report interval must be finite and positive")
        self.robot_id = robot_id
        self.state_store = state_store
        self.interval_seconds = interval_seconds
        self.uart_link = uart_link
        self.buzzer = buzzer
        self.bus = bus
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
        uart_link.set_info_handler(self._receive_info)
        uart_link.set_health_handler(self._receive_health)
        self._imu_received_at: float | None = None
        self._imu_sample: ImuSample | None = None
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
            if self._snapshot_boot_id is not None and snapshot.boot_id != self._snapshot_boot_id:
                self._imu_sample = None
                self._imu_received_at = None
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
                current > earlier for current, earlier in zip(counters, previous)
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
            PICO_TASKS, health.stack_free_words, health.task_age_ms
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
        task_id = (
            self.active_task["task_id"]
            if self.active_task is not None
            else None
        )
        now = time.monotonic()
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
            pico_health = self._pico_health
            pico_health_received_at = self._pico_health_received_at
            link_errors_at = self._link_errors_at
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
                "accel_g": dict(zip(
                    "xyz", (value / 16384.0 for value in imu_sample.accel_raw)
                )),
                "gyro_dps": dict(zip(
                    "xyz", (value / 131.0 for value in imu_sample.gyro_raw)
                )),
            }
        sensors = {
            "button": button_sensor,
            "bumpers": bumper_sensor,
            "front_range_m": (
                distance_mm / 1000.0 if distance_mm is not None else None
            ),
            "front_range_status": range_status,
            "imu": imu_sensor,
        }
        report = {
            "mode": "task_accepted" if task_id is not None else "idle",
            "motion": {"status": "unknown"},
            "health": self._health_report(
                now, pico_health, pico_health_received_at, link_errors_at
            ),
            "sensors": sensors,
            "active_task_id": task_id,
        }
        self._bus_request(lambda: self.bus.report_state(report))

    def _service_uart(self, now: float) -> None:
        levels = self.bus.take_led_levels()
        if levels is not None:
            self.uart_link.send_led_levels(levels)

        # Snapshots and IMU packets update sensor state. read_frames() returns
        # the redundant safety I/O and range frames after it has handled the
        # snapshots in the same read, so applying them could reorder state.
        self.uart_link.read_frames()

        if self.buzzer is not None and (
            self._button_state_received_at is None
            or now - self._button_state_received_at
            > BUTTON_STATE_STALE_AFTER_SECONDS
        ):
            self.buzzer.set_active(False)


    def _acknowledge_active_task(self) -> None:
        if self.active_task is None:
            return
        task_id = self.active_task["task_id"]
        message = "accepted and retained locally; execution is not enabled"
        response = self._bus_request(
            lambda: self.bus.update_task_status(
                task_id, "accepted", 0.0, message
            )
        )
        if response.get("task_id") != task_id or response.get("status") != "accepted":
            raise AgentServerError("server did not confirm task acceptance")
        self.state_store.save_active_task(response)
        self.active_task = response
        self.needs_acknowledgement = False

    def _poll_for_task(self) -> None:
        task = self._bus_request(self.bus.next_task)
        if task is None:
            return
        if not isinstance(task, dict):
            raise AgentServerError("task poll response must contain an object or null")
        if task.get("robot_id") != self.robot_id:
            raise AgentServerError("server returned a task for a different robot")

        self.state_store.save_active_task(task)
        self.active_task = task
        self.needs_acknowledgement = True

    def step(self, *, service_uart: bool = True) -> None:
        if service_uart:
            self._service_uart(time.monotonic())
        self._bus_request(self.bus.request_led_levels)
        self._report_state(service_buzzer=service_uart)
        if self.active_task is None:
            self._poll_for_task()

        if self.active_task is not None:
            if self.needs_acknowledgement:
                self._acknowledge_active_task()

    def _set_connection(self, connected: bool, detail: str = "") -> None:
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
                "retaining accepted task locally",
                file=sys.stderr,
                flush=True,
            )

    def run(self) -> None:
        print(
            f"RedBot agent {self.robot_id} using Zenoh with binary Pico UART "
            "and 50 Hz snapshots; task execution is disabled.",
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
        raise argparse.ArgumentTypeError(
            "value must be finite and greater than zero"
        )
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
            "and motor commands are disabled."
        )
    )
    parser.add_argument(
        "--robot-config", type=Path, default=os.environ.get("REDBOT_ROBOT_CONFIG"),
        help="robot.toml containing this robot's identity, capabilities and Zenoh endpoint",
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
                from redbot_swarm.bus import AgentBus
                import zenoh
            except ImportError as exc:
                raise AgentError("Zenoh runtime dependencies are not installed") from exc
            try:
                bus = stack.enter_context(AgentBus(robot_config))
            except zenoh.ZError as exc:
                raise AgentError(f"could not open Zenoh bus: {exc}") from exc
            uart_link = stack.enter_context(
                PicoUartLink(args.serial_device, protocol="binary")
            )
            buzzer_context = (
                GpioBuzzer(args.buzzer_gpio)
                if not args.disable_buzzer
                else nullcontext()
            )
            with buzzer_context as buzzer:
                agent = ZeroAgent(
                    robot_config.robot_id,
                    AgentStateStore(state_file, robot_config.robot_id),
                    args.interval,
                    uart_link,
                    bus,
                    buzzer=buzzer,
                )
                agent.run()
    except KeyboardInterrupt:
        print(f"{robot_config.robot_id}: agent stopped", flush=True)
    except (AgentError, BuzzerError, UARTError) as exc:
        print(f"{robot_config.robot_id}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
