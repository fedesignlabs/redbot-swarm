import argparse
import ipaddress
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
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from redbot_swarm.buzzer import BuzzerError, GpioBuzzer
from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.models import LedLevels, TwistCommand, WheelTargets
from redbot_swarm.motion.kinematics import differential_drive_targets
from redbot_swarm.remote.keys import velocity_command_key
from redbot_swarm.robot_config import RobotConfig
from redbot_swarm.uart import (
    BenchSnapshot,
    PicoUartLink,
    UARTError,
    parse_button_state_frame,
    parse_bumper_frame,
    parse_range_frame,
)

if TYPE_CHECKING:
    from redbot_swarm.bus import AgentBus

UART_SERVICE_INTERVAL_SECONDS = 0.02
HIGH_RATE_UART_SERVICE_INTERVAL_SECONDS = 0.005
UART_TARGET_INTERVAL_SECONDS = 0.1
BUTTON_STATE_STALE_AFTER_SECONDS = 1.0
BUMPER_STATE_STALE_AFTER_SECONDS = 1.0
RANGE_STATE_STALE_AFTER_SECONDS = 1.0
DEFAULT_BUZZER_GPIO = 17
T = TypeVar("T")


class AgentError(Exception):
    pass


class AgentUnavailableError(AgentError):
    pass


class AgentAuthenticationError(AgentError):
    pass


class AgentServerError(AgentError):
    pass


class AgentStateError(AgentError):
    pass


def _request_json(
    server_url: str,
    path: str,
    *,
    token: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    encoded_body = None if body is None else json.dumps(
        body,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if encoded_body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(
        f"{server_url.rstrip('/')}{path}",
        data=encoded_body,
        headers=headers,
        method=method,
    )

    try:
        with urlopen(request, timeout=3.0) as response:
            response_body = response.read()
    except HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        if exc.code in (401, 403):
            raise AgentAuthenticationError(
                "server rejected the bearer token"
            ) from exc
        raise AgentServerError(
            f"server returned HTTP {exc.code}: {response_body}"
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise AgentUnavailableError(str(exc)) from exc

    if not response_body:
        return {}
    try:
        result = json.loads(response_body)
    except json.JSONDecodeError as exc:
        raise AgentServerError("server returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise AgentServerError("server response must be a JSON object")
    return result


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
        server_url: str | None,
        robot_id: str,
        token: str | None,
        state_store: AgentStateStore,
        interval_seconds: float,
        uart_link: PicoUartLink | None = None,
        test_wheel_targets: WheelTargets | None = None,
        uart_test_duration_seconds: float = 5.0,
        buzzer: GpioBuzzer | None = None,
        bus: "AgentBus | None" = None,
        high_rate_telemetry: bool = False,
    ) -> None:
        if bus is None and (not server_url or token is None):
            raise AgentStateError("HTTP mode requires a server URL and token")
        self.server_url = server_url.rstrip("/") if server_url else None
        self.robot_id = robot_id
        self.token = token
        self.state_store = state_store
        self.interval_seconds = interval_seconds
        if test_wheel_targets is not None and uart_link is None:
            raise AgentStateError("Pico UART is required for a UART motor test")
        if buzzer is not None and uart_link is None:
            raise AgentStateError("Pico UART is required for button buzzer control")
        if high_rate_telemetry and (uart_link is None or bus is None):
            raise AgentStateError("high-rate telemetry requires Pico UART and Zenoh")
        if high_rate_telemetry and test_wheel_targets is not None:
            raise AgentStateError("high-rate bench telemetry does not allow motor tests")
        if (
            not math.isfinite(uart_test_duration_seconds)
            or uart_test_duration_seconds <= 0.0
        ):
            raise AgentStateError(
                "UART test duration must be finite and greater than zero"
            )
        self.uart_link = uart_link
        self.buzzer = buzzer
        self.bus = bus
        self.high_rate_telemetry = high_rate_telemetry
        self._last_snapshot_at: float | None = None
        self._snapshot_warning = False
        self._snapshot_started_at = time.monotonic()
        self._sensor_lock = threading.Lock()
        self._persisted_button_pressed: bool | None = None
        self._persisted_button_count = 0
        if high_rate_telemetry:
            (
                self._persisted_button_pressed,
                self._persisted_button_count,
            ) = state_store.load_button_state()
            assert uart_link is not None
            uart_link.set_snapshot_handler(self._publish_snapshot)
        self._button_state_received_at: float | None = None
        self._bumper_state_received_at: float | None = None
        self._front_bumper_pressed: bool | None = None
        self._rear_bumper_pressed: bool | None = None
        self._range_state_received_at: float | None = None
        self._range_status = "unknown"
        self._range_distance_mm: int | None = None
        self.test_wheel_targets = test_wheel_targets
        test_started_at = time.monotonic()
        self._uart_test_deadline = (
            test_started_at + uart_test_duration_seconds
            if test_wheel_targets is not None
            else None
        )
        self._next_uart_target_at = test_started_at
        self._uart_stop_sent = False
        self.active_task = state_store.load_active_task()
        self.needs_acknowledgement = self.active_task is not None
        self.connected: bool | None = None

    def _call(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.server_url is None or self.token is None:
            raise AgentStateError("HTTP transport is not configured")
        return _request_json(
            self.server_url,
            path,
            token=self.token,
            method=method,
            body=body,
        )

    def _bus_request(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except BusUnavailableError as exc:
            raise AgentUnavailableError(str(exc)) from exc
        except BusRejectedError as exc:
            raise AgentServerError(str(exc)) from exc

    def _publish_snapshot(self, snapshot: BenchSnapshot) -> None:
        if self.bus is None:
            raise AgentStateError("snapshot received without a Zenoh bus")
        self.bus.publish_snapshot(snapshot)
        self._last_snapshot_at = time.monotonic()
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

    def _report_state(self, *, service_buzzer: bool = True) -> None:
        task_id = (
            self.active_task["task_id"]
            if self.active_task is not None
            else None
        )
        if self.uart_link is None:
            sensors: dict[str, Any] = {"status": "unknown"}
        else:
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
            if not self.high_rate_telemetry:
                button_pressed, button_press_count = (
                    self.state_store.load_button_state()
                )
            if (
                button_pressed is None
                or button_received_at is None
                or now - button_received_at
                > BUTTON_STATE_STALE_AFTER_SECONDS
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
                or now - bumper_received_at
                > BUMPER_STATE_STALE_AFTER_SECONDS
            ):
                bumper_sensor = {"status": "unknown"}
            else:
                bumper_sensor = {
                    "front_pressed": front_bumper_pressed,
                    "rear_pressed": rear_bumper_pressed,
                }

            if (
                range_received_at is None
                or now - range_received_at
                > RANGE_STATE_STALE_AFTER_SECONDS
            ):
                range_status = "unknown"
                distance_mm = None
            sensors = {
                "button": button_sensor,
                "bumpers": bumper_sensor,
                "front_range_m": (
                    distance_mm / 1000.0 if distance_mm is not None else None
                ),
                "front_range_status": range_status,
            }
        report = {
            "mode": "task_accepted" if task_id is not None else "idle",
            "motion": {"status": "unknown"},
            "health": {"status": "unknown"},
            "sensors": sensors,
            "active_task_id": task_id,
        }
        if self.bus is not None:
            self.bus.report_state(report)
        else:
            self._call(
                f"/api/robots/{self.robot_id}/state",
                method="POST",
                body=report,
            )

    def _service_uart(self, now: float) -> None:
        if self.uart_link is None:
            return

        if self.bus is not None:
            levels = self.bus.take_led_levels()
            if levels is not None:
                self.uart_link.send_led_levels(levels)

        for frame in self.uart_link.read_frames():
            if frame.startswith("B,"):
                try:
                    pressed = parse_button_state_frame(frame)
                except ValueError as exc:
                    print(
                        f"discarded Pico UART frame {frame!r}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    if not self.high_rate_telemetry or (
                        pressed != self._persisted_button_pressed
                    ):
                        press_count = self.state_store.record_button_state(pressed)
                    else:
                        press_count = self._persisted_button_count
                    with self._sensor_lock:
                        self._persisted_button_pressed = pressed
                        self._persisted_button_count = press_count
                        self._button_state_received_at = now
                    if self.buzzer is not None:
                        self.buzzer.set_active(pressed)
            elif frame.startswith("C,"):
                try:
                    front_pressed, rear_pressed = parse_bumper_frame(frame)
                except ValueError as exc:
                    print(
                        f"discarded Pico UART frame {frame!r}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    with self._sensor_lock:
                        self._bumper_state_received_at = now
                        self._front_bumper_pressed = front_pressed
                        self._rear_bumper_pressed = rear_pressed
            elif frame.startswith("R,"):
                try:
                    range_status, distance_mm = parse_range_frame(frame)
                except ValueError as exc:
                    print(
                        f"discarded Pico UART frame {frame!r}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    with self._sensor_lock:
                        self._range_state_received_at = now
                        self._range_status = range_status
                        self._range_distance_mm = distance_mm
            else:
                print(
                    f"discarded unknown Pico UART frame {frame!r}",
                    file=sys.stderr,
                    flush=True,
                )

        if self.buzzer is not None and (
            self._button_state_received_at is None
            or now - self._button_state_received_at
            > BUTTON_STATE_STALE_AFTER_SECONDS
        ):
            self.buzzer.set_active(False)

        if self.test_wheel_targets is None or self._uart_stop_sent:
            return
        deadline = self._uart_test_deadline
        if deadline is None:
            raise AgentStateError("UART test deadline is missing")
        if now >= deadline:
            self.uart_link.send_wheel_targets(WheelTargets(0.0, 0.0))
            self._uart_stop_sent = True
            print("UART motor test finished; zero target sent.", flush=True)
            return
        if now >= self._next_uart_target_at:
            self.uart_link.send_wheel_targets(self.test_wheel_targets)
            self._next_uart_target_at = now + UART_TARGET_INTERVAL_SECONDS

    def _acknowledge_active_task(self) -> None:
        if self.active_task is None:
            return
        task_id = self.active_task["task_id"]
        message = "accepted and retained locally; execution is not enabled"
        if self.bus is not None:
            bus = self.bus
            response = self._bus_request(
                lambda: bus.update_task_status(task_id, "accepted", 0.0, message)
            )
        else:
            response = self._call(
                (
                    f"/api/robots/{self.robot_id}/tasks/"
                    f"{task_id}/status"
                ),
                method="POST",
                body={
                    "status": "accepted",
                    "progress": 0.0,
                    "message": message,
                },
            )
        if response.get("task_id") != task_id or response.get("status") != "accepted":
            raise AgentServerError("server did not confirm task acceptance")
        self.state_store.save_active_task(response)
        self.active_task = response
        self.needs_acknowledgement = False

    def _poll_led_levels(self) -> None:
        if self.uart_link is None:
            return

        if self.bus is not None:
            levels = self.bus.poll_led_levels()
            if levels is not None:
                self.uart_link.send_led_levels(levels)
            return

        response = self._call(f"/api/robots/{self.robot_id}/leds")
        if "levels" not in response:
            raise AgentServerError("LED poll response is missing the levels field")
        raw_levels = response["levels"]
        if raw_levels is None:
            return
        if not isinstance(raw_levels, dict):
            raise AgentServerError("LED poll response must contain an object or null")
        try:
            levels = LedLevels(**raw_levels)
        except (TypeError, ValueError) as exc:
            raise AgentServerError("server returned invalid LED levels") from exc

        self.uart_link.send_led_levels(levels)

    def _poll_for_task(self) -> None:
        if self.bus is not None:
            task = self._bus_request(self.bus.next_task)
        else:
            response = self._call(f"/api/robots/{self.robot_id}/tasks/next")
            if "task" not in response:
                raise AgentServerError("task poll response is missing the task field")
            task = response["task"]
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
        if self.bus is not None:
            if service_uart:
                self._poll_led_levels()
            else:
                self.bus.request_led_levels()
            self._report_state(service_buzzer=service_uart)
        if self.active_task is None:
            if self.bus is None:
                self._report_state()
            self._poll_for_task()

        if self.active_task is not None:
            if self.needs_acknowledgement:
                self._acknowledge_active_task()
            if self.bus is None:
                self._report_state()
        if self.bus is None:
            self._poll_led_levels()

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
        if self.bus is not None:
            print(
                f"RedBot agent {self.robot_id} using the Zenoh/Protobuf transport "
                "for state, LEDs and tasks; HTTP is not used. "
                "Task execution is disabled.",
                flush=True,
            )
        else:
            print(
                f"RedBot agent {self.robot_id} reporting to {self.server_url}; "
                "task execution is disabled.",
                flush=True,
            )
        if self.uart_link is not None:
            print("Pico UART enabled; agent is the serial-port owner.", flush=True)
        if self.test_wheel_targets is not None:
            deadline = self._uart_test_deadline
            if deadline is None:
                raise AgentStateError("UART test deadline is missing")
            print(
                f"Sending UART motor-test targets for "
                f"{deadline - time.monotonic():.2f}s; keep the wheels raised.",
                flush=True,
            )

        if self.high_rate_telemetry:
            self._run_high_rate()
            return

        next_report_at = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                try:
                    self._service_uart(now)
                    if now >= next_report_at:
                        self.step()
                        self._set_connection(True)
                        next_report_at = (
                            time.monotonic() + self.interval_seconds
                        )
                except AgentUnavailableError as exc:
                    self._set_connection(False, str(exc))
                    next_report_at = time.monotonic() + self.interval_seconds
                sleep_seconds = max(0.0, next_report_at - time.monotonic())
                if self.uart_link is not None:
                    sleep_seconds = min(
                        sleep_seconds,
                        UART_SERVICE_INTERVAL_SECONDS,
                    )
                time.sleep(sleep_seconds)
        finally:
            if (
                self.uart_link is not None
                and self.test_wheel_targets is not None
                and not self._uart_stop_sent
            ):
                self.uart_link.send_wheel_targets(WheelTargets(0.0, 0.0))
                self._uart_stop_sent = True

    def _run_high_rate(self, stop: threading.Event | None = None) -> None:
        print(
            "High-rate snapshots enabled; expecting 50 Hz Pico firmware.",
            flush=True,
        )

        def network_step() -> None:
            try:
                self.step(service_uart=False)
            except AgentUnavailableError as exc:
                self._set_connection(False, str(exc))
            else:
                self._set_connection(True)

        next_report_at = time.monotonic()
        future: Future[None] | None = None
        stop = stop or threading.Event()
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="redbot-network") as pool:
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
                stop.wait(HIGH_RATE_UART_SERVICE_INTERVAL_SECONDS)
        if future is not None:
            future.result()


def _url_is_loopback(server_url: str) -> bool:
    hostname = urlparse(server_url).hostname
    if hostname is None:
        return False
    if hostname.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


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
            "Report robot state and accept tasks without executing them; "
            "optionally run a bounded Pico UART motor test."
        )
    )
    parser.add_argument("--server-url", default=os.environ.get("REDBOT_SERVER_URL"))
    parser.add_argument("--robot-id", default=os.environ.get("REDBOT_ROBOT_ID"))
    parser.add_argument(
        "--robot-config", type=Path, default=os.environ.get("REDBOT_ROBOT_CONFIG"),
        help=(
            "robot.toml enables the Zenoh/Protobuf transport for state, LEDs and "
            "tasks; no HTTP server URL or token is used"
        ),
    )
    parser.add_argument("--interval", type=_positive_float, default=1.0)
    parser.add_argument("--state-file", type=Path)
    parser.add_argument(
        "--serial-device",
        default=os.environ.get("REDBOT_SERIAL_DEVICE"),
    )
    parser.add_argument(
        "--uart-protocol",
        choices=("ascii", "binary"),
        default=os.environ.get("REDBOT_UART_PROTOCOL", "ascii"),
        help="Pico UART protocol (default: ascii; binary is static bench only)",
    )
    parser.add_argument(
        "--high-rate-telemetry",
        action="store_true",
        help="publish 50 Hz bench snapshots (requires binary UART, Zenoh and matching firmware)",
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
    parser.add_argument("--wheel-radius-m", type=float)
    parser.add_argument("--track-width-m", type=float)
    parser.add_argument("--linear-m-s", type=float)
    parser.add_argument("--angular-rad-s", type=float)
    parser.add_argument("--duration-seconds", type=_positive_float)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    high_rate_env = os.environ.get("REDBOT_HIGH_RATE_TELEMETRY", "0")
    if high_rate_env not in ("0", "1"):
        parser.error("REDBOT_HIGH_RATE_TELEMETRY must be 0 or 1")
    args.high_rate_telemetry = args.high_rate_telemetry or high_rate_env == "1"
    robot_config = None
    if args.robot_config is not None:
        try:
            robot_config = RobotConfig.load(Path(args.robot_config))
        except (OSError, ValueError) as exc:
            parser.error(f"invalid robot configuration: {exc}")
        if args.robot_id is not None and args.robot_id != robot_config.robot_id:
            parser.error("robot ID does not match robot configuration")
        args.robot_id = robot_config.robot_id
    if robot_config is None:
        if not args.server_url:
            parser.error("--server-url or REDBOT_SERVER_URL is required")
        parsed_url = urlparse(args.server_url)
        if parsed_url.scheme not in ("http", "https") or parsed_url.hostname is None:
            parser.error("--server-url must be an HTTP(S) URL with a hostname")
    if not args.robot_id:
        parser.error("--robot-id or REDBOT_ROBOT_ID is required")
    if args.high_rate_telemetry and (
        robot_config is None or not args.serial_device or args.uart_protocol != "binary"
    ):
        parser.error("high-rate telemetry requires robot config and binary Pico UART")
    try:
        velocity_command_key(args.robot_id)
    except ValueError as exc:
        parser.error(str(exc))

    motion_arguments = (
        args.wheel_radius_m,
        args.track_width_m,
        args.linear_m_s,
        args.angular_rad_s,
    )
    has_motion_argument = any(value is not None for value in motion_arguments)
    if has_motion_argument and not all(
        value is not None for value in motion_arguments
    ):
        parser.error(
            "--wheel-radius-m, --track-width-m, --linear-m-s, and "
            "--angular-rad-s must be supplied together"
        )
    if has_motion_argument and not args.serial_device:
        parser.error("--serial-device is required for the UART motor test")
    if has_motion_argument and args.uart_protocol == "binary":
        parser.error("UART motor tests are disabled in binary bench mode")
    if args.duration_seconds is not None and not has_motion_argument:
        parser.error("--duration-seconds requires the UART motor-test arguments")

    test_wheel_targets = None
    if has_motion_argument:
        try:
            command = TwistCommand(
                linear_m_s=args.linear_m_s,
                angular_rad_s=args.angular_rad_s,
            )
            test_wheel_targets = differential_drive_targets(
                command,
                wheel_radius_m=args.wheel_radius_m,
                track_width_m=args.track_width_m,
            )
        except ValueError as exc:
            parser.error(str(exc))

    token = None
    if robot_config is None:
        token = os.environ.get("REDBOT_AGENT_TOKEN", "").strip()
        if not _url_is_loopback(args.server_url) and len(token) < 32:
            parser.error(
                "REDBOT_AGENT_TOKEN must be at least 32 characters for a non-local server"
            )

    state_file = args.state_file or (
        Path.home() / ".redbot-swarm" / f"{args.robot_id}.sqlite3"
    )
    try:
        with ExitStack() as stack:
            bus = None
            if robot_config is not None:
                try:
                    from redbot_swarm.bus import AgentBus
                    import zenoh
                except ImportError as exc:
                    raise AgentError("Zenoh requires the host [bus] extra") from exc
                try:
                    bus = stack.enter_context(AgentBus(robot_config))
                except zenoh.ZError as exc:
                    raise AgentError(f"could not open Zenoh bus: {exc}") from exc
            uart_link = stack.enter_context(
                PicoUartLink(args.serial_device, protocol=args.uart_protocol)
                if args.serial_device else nullcontext()
            )
            buzzer_context = (
                GpioBuzzer(args.buzzer_gpio)
                if args.serial_device and not args.disable_buzzer
                else nullcontext()
            )
            with buzzer_context as buzzer:
                agent = ZeroAgent(
                    args.server_url if robot_config is None else None,
                    args.robot_id,
                    token,
                    AgentStateStore(state_file, args.robot_id),
                    args.interval,
                    uart_link=uart_link,
                    test_wheel_targets=test_wheel_targets,
                    uart_test_duration_seconds=args.duration_seconds or 5.0,
                    buzzer=buzzer,
                    bus=bus,
                    high_rate_telemetry=args.high_rate_telemetry,
                )
                agent.run()
    except KeyboardInterrupt:
        print(f"{args.robot_id}: agent stopped", flush=True)
    except (AgentError, BuzzerError, UARTError) as exc:
        print(f"{args.robot_id}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
