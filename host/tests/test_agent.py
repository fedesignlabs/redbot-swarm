import io
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from redbot_swarm.agent import (
    AgentServerError,
    AgentStateError,
    AgentStateStore,
    AgentUnavailableError,
    ZeroAgent,
    main,
)
from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.models import LedLevels, WheelTargets
from redbot_swarm.uart import BenchSnapshot


class FakePicoUartLink:
    def __init__(
        self,
        button_states: list[bool] | None = None,
        range_frames: list[str] | None = None,
        bumper_frames: list[str] | None = None,
    ) -> None:
        self.frames = [
            f"B,{int(pressed)}" for pressed in (button_states or [])
        ] + (bumper_frames or []) + (range_frames or [])
        self.sent_targets: list[WheelTargets] = []
        self.sent_led_levels: list[LedLevels] = []

    def read_frames(self) -> list[str]:
        frames = self.frames
        self.frames = []
        return frames

    def send_wheel_targets(self, targets: WheelTargets) -> None:
        self.sent_targets.append(targets)

    def send_led_levels(self, levels: LedLevels) -> None:
        self.sent_led_levels.append(levels)


class FakeBuzzer:
    def __init__(self) -> None:
        self.active_states: list[bool] = []
        self.active = False

    def set_active(self, active: bool) -> None:
        if active != self.active:
            self.active_states.append(active)
            self.active = active


class ZeroAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "agent.sqlite3"
        self.robot_id = "robot-01"
        self.task = {
            "task_id": "task-1",
            "robot_id": self.robot_id,
            "task_type": "patrol",
            "parameters": {"zone": "north"},
            "status": "queued",
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_high_rate_uart_continues_while_http_is_blocked(self) -> None:
        class StreamingUart(FakePicoUartLink):
            def __init__(self) -> None:
                super().__init__()
                self.next_frame = time.monotonic()
                self.index = 0

            def set_snapshot_handler(self, handler) -> None:
                self.handler = handler

            def read_frames(self) -> list[str]:
                now = time.monotonic()
                if now >= self.next_frame:
                    self.index += 1
                    self.next_frame += 0.02
                    self.handler(BenchSnapshot(
                        1, self.index, self.index * 20,
                        False, False, False, 0, 0, "timeout", None,
                    ))
                return []

        uart = StreamingUart()
        bus = Mock()
        bus.take_led_levels.return_value = None
        entered = threading.Event()
        release = threading.Event()
        recovered = threading.Event()
        stop = threading.Event()
        errors: list[BaseException] = []
        store = AgentStateStore(self.state_path, self.robot_id)
        store.save_active_task(self.task)
        agent = ZeroAgent(
            "http://localhost:8000", self.robot_id, "test-token",
            store,
            interval_seconds=1.0, uart_link=uart, bus=bus, high_rate_telemetry=True,
        )

        attempts = 0

        def blocked_request(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            entered.set()
            if attempts == 1:
                if not release.wait(5):
                    raise TimeoutError("test did not release HTTP request")
                raise AgentUnavailableError("offline")
            recovered.set()
            return {**self.task, "status": "accepted"}

        def run() -> None:
            try:
                agent._run_high_rate(stop)
            except BaseException as exc:
                errors.append(exc)

        bus.update_task_status.side_effect = blocked_request
        with patch.object(agent, "_call") as http:
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                before = bus.publish_snapshot.call_count
                time.sleep(1.0)
                self.assertGreaterEqual(bus.publish_snapshot.call_count - before, 45)
                self.assertEqual(store.load_active_task(), self.task)
                release.set()
                self.assertTrue(recovered.wait(3))
            finally:
                stop.set()
                release.set()
                thread.join(6)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        http.assert_not_called()
        self.assertEqual(store.load_active_task()["status"], "accepted")
        self.assertGreaterEqual(bus.request_led_levels.call_count, 1)

    def test_missing_snapshots_warn_and_recovery_is_reported(self) -> None:
        class SnapshotUart(FakePicoUartLink):
            def set_snapshot_handler(self, handler) -> None:
                self.handler = handler

        uart = SnapshotUart()
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            agent = ZeroAgent(
                "http://localhost:8000", self.robot_id, "test-token",
                AgentStateStore(self.state_path, self.robot_id),
                interval_seconds=1.0, uart_link=uart, bus=Mock(),
                high_rate_telemetry=True,
            )
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            agent._check_snapshot_health(102.1)
            agent._check_snapshot_health(103.0)
        self.assertEqual(stderr.getvalue().count("snapshots missing"), 1)
        with patch("redbot_swarm.agent.time.monotonic", return_value=103.1):
            uart.handler(BenchSnapshot(
                1, 1, 20, False, False, False, 0, None, "unknown", None
            ))
        self.assertFalse(agent._snapshot_warning)

    def test_high_rate_state_records_button_changes_and_reports_sensors(self) -> None:
        class SnapshotUart(FakePicoUartLink):
            def set_snapshot_handler(self, handler) -> None:
                self.handler = handler

        uart = SnapshotUart([True, True, False], ["R,234"], ["C,1,0"])
        store = AgentStateStore(self.state_path, self.robot_id)
        bus = Mock()
        bus.take_led_levels.return_value = None
        agent = ZeroAgent(
            "http://localhost:8000", self.robot_id, "test-token", store,
            interval_seconds=1.0, uart_link=uart, bus=bus, high_rate_telemetry=True,
        )
        with patch.object(store, "record_button_state", wraps=store.record_button_state) as record:
            agent._service_uart(100.0)
        self.assertEqual(record.call_count, 2)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.1):
            agent._report_state(service_buzzer=False)
        sensors = bus.report_state.call_args.args[0]["sensors"]
        self.assertEqual(sensors["button"], {"pressed": False, "press_count": 1})
        self.assertEqual(sensors["bumpers"], {"front_pressed": True, "rear_pressed": False})
        self.assertEqual((sensors["front_range_status"], sensors["front_range_m"]),
                         ("ok", 0.234))

    def test_high_rate_cli_requires_binary_uart_and_robot_config(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as result:
            main([
                "--server-url", "http://localhost:8000",
                "--robot-id", "robot-01", "--high-rate-telemetry",
            ])
        self.assertEqual(result.exception.code, 2)
        self.assertIn("requires robot config and binary Pico UART", stderr.getvalue())

    def test_bus_mode_uses_no_http_for_state_leds_or_task_poll(self) -> None:
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.poll_led_levels.return_value = LedLevels(1, 2, 3, 4)
        bus.next_task.return_value = None
        uart = FakePicoUartLink()
        agent = ZeroAgent(
            None, self.robot_id, None,
            AgentStateStore(self.state_path, self.robot_id),
            interval_seconds=1.0, uart_link=uart, bus=bus,
        )
        with patch("redbot_swarm.agent._request_json") as http:
            agent.step()
        http.assert_not_called()
        bus.next_task.assert_called_once_with()
        self.assertEqual(bus.report_state.call_args.args[0]["mode"], "idle")
        self.assertEqual(uart.sent_led_levels, [LedLevels(1, 2, 3, 4)])

    def test_bus_mode_persists_polled_task_before_acknowledging_it(self) -> None:
        store = AgentStateStore(self.state_path, self.robot_id)
        accepted = {**self.task, "status": "accepted"}
        bus = Mock()
        bus.next_task.return_value = self.task

        def acknowledge(task_id, status, progress, message):
            self.assertEqual(store.load_active_task()["task_id"], "task-1")
            return accepted

        bus.update_task_status.side_effect = acknowledge
        agent = ZeroAgent(None, self.robot_id, None, store, interval_seconds=1.0, bus=bus)
        agent.step()
        self.assertEqual(bus.update_task_status.call_args.args[:3], ("task-1", "accepted", 0.0))
        self.assertEqual(store.load_active_task(), accepted)
        self.assertFalse(agent.needs_acknowledgement)

    def test_bus_mode_retains_task_and_reannounces_it_when_server_is_silent(self) -> None:
        store = AgentStateStore(self.state_path, self.robot_id)
        store.save_active_task(self.task)
        bus = Mock()
        bus.update_task_status.side_effect = BusUnavailableError("no server answered")
        agent = ZeroAgent(None, self.robot_id, None, store, interval_seconds=1.0, bus=bus)
        with self.assertRaises(AgentUnavailableError):
            agent.step()
        self.assertEqual(bus.report_state.call_args.args[0]["active_task_id"], "task-1")
        self.assertEqual(store.load_active_task()["task_id"], "task-1")
        self.assertTrue(agent.needs_acknowledgement)

    def test_bus_mode_reports_a_rejected_task_request_as_a_server_error(self) -> None:
        bus = Mock()
        bus.next_task.side_effect = BusRejectedError("unknown task")
        agent = ZeroAgent(
            None, self.robot_id, None,
            AgentStateStore(self.state_path, self.robot_id),
            interval_seconds=1.0, bus=bus,
        )
        with self.assertRaises(AgentServerError):
            agent.step()

    def test_http_mode_requires_a_server_url(self) -> None:
        with self.assertRaises(AgentStateError):
            ZeroAgent(
                None, self.robot_id, "test-token",
                AgentStateStore(self.state_path, self.robot_id),
                interval_seconds=1.0,
            )

    def test_bus_mode_needs_neither_server_url_nor_agent_token(self) -> None:
        config_path = Path(self.temp_dir.name) / "robot.toml"
        config_path.write_text(
            'robot_id = "robot-01"\ncapabilities = ["leds"]\n'
            '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
            encoding="utf-8",
        )
        fake_bus = MagicMock()
        fake_bus.AgentBus.return_value.__enter__.return_value = Mock()
        fake_bus.AgentBus.return_value.__exit__.return_value = False
        environment = {"REDBOT_SERVER_URL": "", "REDBOT_AGENT_TOKEN": ""}
        with (
            patch.dict(os.environ, environment),
            patch.dict(sys.modules, {"redbot_swarm.bus": fake_bus, "zenoh": Mock()}),
            patch("redbot_swarm.agent.ZeroAgent") as agent_class,
        ):
            exit_code = main([
                "--robot-config", str(config_path),
                "--state-file", str(Path(self.temp_dir.name) / "state.sqlite3"),
            ])
        self.assertEqual(exit_code, 0)
        self.assertEqual(agent_class.call_args.args[0], None)
        self.assertEqual(agent_class.call_args.args[2], None)
        agent_class.return_value.run.assert_called_once_with()

    def test_existing_state_database_migrates_button_fields(self) -> None:
        with sqlite3.connect(self.state_path) as connection:
            connection.execute(
                """
                CREATE TABLE agent_state (
                    robot_id TEXT PRIMARY KEY,
                    active_task_json TEXT
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_state (robot_id, active_task_json)
                VALUES (?, NULL)
                """,
                (self.robot_id,),
            )
        connection.close()

        state_store = AgentStateStore(self.state_path, self.robot_id)
        self.assertEqual(state_store.load_button_state(), (None, 0))
        self.assertEqual(state_store.record_button_state(True), 1)
        self.assertEqual(state_store.record_button_state(True), 1)
        self.assertEqual(state_store.record_button_state(False), 1)
        self.assertEqual(state_store.record_button_state(True), 2)
        self.assertEqual(
            AgentStateStore(self.state_path, self.robot_id).load_button_state(),
            (True, 2),
        )

    def test_agent_sends_uart_targets_and_reports_button_events(self) -> None:
        state_store = AgentStateStore(self.state_path, self.robot_id)
        uart_link = FakePicoUartLink(
            [True, False],
            ["R,125", "R,387"],
            ["C,1,0", "C,0,1"],
        )
        buzzer = FakeBuzzer()
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            agent = ZeroAgent(
                "http://localhost:8000",
                self.robot_id,
                "test-token",
                state_store,
                interval_seconds=1.0,
                uart_link=uart_link,
                test_wheel_targets=WheelTargets(2.0, -2.0),
                uart_test_duration_seconds=1.0,
                buzzer=buzzer,
            )

        agent._service_uart(100.0)
        agent._service_uart(100.05)
        agent._service_uart(100.11)
        agent._service_uart(101.0)
        self.assertEqual(
            uart_link.sent_targets,
            [
                WheelTargets(2.0, -2.0),
                WheelTargets(2.0, -2.0),
                WheelTargets(0.0, 0.0),
            ],
        )
        self.assertEqual(state_store.load_button_state(), (False, 1))
        self.assertEqual(buzzer.active_states[:2], [True, False])

        calls = []

        def fake_request(
            server_url: str,
            path: str,
            *,
            token: str,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            calls.append((path, method, body))
            if path.endswith("/tasks/next"):
                return {"task": None}
            if path.endswith("/leds"):
                return {"levels": None}
            return {}

        with patch("redbot_swarm.agent.time.monotonic", return_value=100.2):
            with patch(
                "redbot_swarm.agent._request_json",
                side_effect=fake_request,
            ):
                agent.step()

        state_report = next(
            body
            for path, _, body in calls
            if path.endswith("/state")
        )
        self.assertEqual(
            state_report["sensors"],
            {
                "button": {"pressed": False, "press_count": 1},
                "bumpers": {
                    "front_pressed": False,
                    "rear_pressed": True,
                },
                "front_range_m": 0.387,
                "front_range_status": "ok",
            },
        )

    def test_agent_sends_zero_targets_when_interrupted(self) -> None:
        state_store = AgentStateStore(self.state_path, self.robot_id)
        uart_link = FakePicoUartLink()
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            agent = ZeroAgent(
                "http://localhost:8000",
                self.robot_id,
                "test-token",
                state_store,
                interval_seconds=1.0,
                uart_link=uart_link,
                test_wheel_targets=WheelTargets(1.0, 1.0),
            )

        def fake_request(
            server_url: str,
            path: str,
            *,
            token: str,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            if path.endswith("/tasks/next"):
                return {"task": None}
            if path.endswith("/leds"):
                return {"levels": None}
            return {}

        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            with patch("redbot_swarm.agent.time.sleep", side_effect=KeyboardInterrupt):
                with patch(
                    "redbot_swarm.agent._request_json",
                    side_effect=fake_request,
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        agent.run()

        self.assertEqual(
            uart_link.sent_targets,
            [WheelTargets(1.0, 1.0), WheelTargets(0.0, 0.0)],
        )

    def test_agent_polls_server_led_levels_and_sends_them_to_the_pico(self) -> None:
        state_store = AgentStateStore(self.state_path, self.robot_id)
        uart_link = FakePicoUartLink()
        agent = ZeroAgent(
            "http://localhost:8000",
            self.robot_id,
            "test-token",
            state_store,
            interval_seconds=1.0,
            uart_link=uart_link,
        )
        calls = []
        target = {
            "left_a": 255,
            "left_b": 0,
            "right_a": 127,
            "right_b": 42,
        }

        def fake_request(
            server_url: str,
            path: str,
            *,
            token: str,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            calls.append((path, method))
            if path.endswith("/leds"):
                return {"levels": target}
            if path.endswith("/tasks/next"):
                return {"task": None}
            return {}

        with patch("redbot_swarm.agent._request_json", side_effect=fake_request):
            agent.step()

        self.assertIn(
            (f"/api/robots/{self.robot_id}/leds", "GET"),
            calls,
        )
        self.assertEqual(
            uart_link.sent_led_levels,
            [LedLevels(255, 0, 127, 42)],
        )

    def test_agent_marks_button_state_unknown_after_uart_stales(self) -> None:
        state_store = AgentStateStore(self.state_path, self.robot_id)
        uart_link = FakePicoUartLink([True], bumper_frames=["C,1,0"])
        buzzer = FakeBuzzer()
        with patch("redbot_swarm.agent.time.monotonic", return_value=200.0):
            agent = ZeroAgent(
                "http://localhost:8000",
                self.robot_id,
                "test-token",
                state_store,
                interval_seconds=1.0,
                uart_link=uart_link,
                buzzer=buzzer,
            )

        agent._service_uart(200.0)
        agent._service_uart(201.1)
        reports = []

        def capture_report(
            path: str,
            *,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            reports.append(body)
            return {}

        with patch("redbot_swarm.agent.time.monotonic", return_value=201.1):
            with patch.object(agent, "_call", side_effect=capture_report):
                agent._report_state()

        self.assertEqual(
            reports[0]["sensors"],
            {
                "button": {"status": "unknown", "press_count": 1},
                "bumpers": {"status": "unknown"},
                "front_range_m": None,
                "front_range_status": "unknown",
            },
        )
        self.assertEqual(buzzer.active_states, [True, False])

    def test_agent_reports_range_timeout_and_marks_stale_range_unknown(self) -> None:
        state_store = AgentStateStore(self.state_path, self.robot_id)
        uart_link = FakePicoUartLink(range_frames=["R,timeout"])
        with patch("redbot_swarm.agent.time.monotonic", return_value=300.0):
            agent = ZeroAgent(
                "http://localhost:8000",
                self.robot_id,
                "test-token",
                state_store,
                interval_seconds=1.0,
                uart_link=uart_link,
            )

        agent._service_uart(300.0)
        reports = []

        def capture_report(
            path: str,
            *,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            reports.append(body)
            return {}

        with patch("redbot_swarm.agent.time.monotonic", return_value=300.2):
            with patch.object(agent, "_call", side_effect=capture_report):
                agent._report_state()
        self.assertEqual(
            reports[-1]["sensors"]["front_range_status"],
            "timeout",
        )

        agent._service_uart(301.1)
        with patch("redbot_swarm.agent.time.monotonic", return_value=301.1):
            with patch.object(agent, "_call", side_effect=capture_report):
                agent._report_state()
        self.assertEqual(
            reports[-1]["sensors"]["front_range_status"],
            "unknown",
        )

    def test_agent_persists_task_before_acknowledging_and_reports_unknown_state(self) -> None:
        calls = []

        def fake_request(
            server_url: str,
            path: str,
            *,
            token: str,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            calls.append((path, method, body, token))
            if path.endswith("/tasks/next"):
                return {"task": self.task}
            if path.endswith("/status"):
                return {**self.task, "status": "accepted"}
            return {}

        state_store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(
            "http://localhost:8000",
            self.robot_id,
            "test-token",
            state_store,
            interval_seconds=1.0,
        )

        with patch("redbot_swarm.agent._request_json", side_effect=fake_request):
            agent.step()

        self.assertEqual(
            state_store.load_active_task(),
            {**self.task, "status": "accepted"},
        )
        status_updates = [
            call for call in calls if call[0].endswith("/status")
        ]
        self.assertEqual(len(status_updates), 1)
        self.assertEqual(status_updates[0][2]["status"], "accepted")
        self.assertEqual(status_updates[0][3], "test-token")

        state_reports = [
            call[2] for call in calls if call[0].endswith("/state")
        ]
        self.assertEqual(state_reports[-1]["active_task_id"], "task-1")
        self.assertEqual(state_reports[-1]["motion"], {"status": "unknown"})
        self.assertEqual(state_reports[-1]["health"], {"status": "unknown"})
        self.assertEqual(state_reports[-1]["sensors"], {"status": "unknown"})

    def test_agent_retains_and_reannounces_task_after_server_disconnect(self) -> None:
        state_store = AgentStateStore(self.state_path, self.robot_id)
        state_store.save_active_task(self.task)
        agent = ZeroAgent(
            "http://localhost:8000",
            self.robot_id,
            "test-token",
            state_store,
            interval_seconds=1.0,
        )

        with patch(
            "redbot_swarm.agent._request_json",
            side_effect=AgentUnavailableError("offline"),
        ):
            with self.assertRaises(AgentUnavailableError):
                agent.step()

        self.assertEqual(
            AgentStateStore(self.state_path, self.robot_id).load_active_task(),
            self.task,
        )

        calls = []

        def reconnected_request(
            server_url: str,
            path: str,
            *,
            token: str,
            method: str = "GET",
            body: dict[str, object] | None = None,
        ) -> dict[str, object]:
            calls.append((path, method, body))
            if path.endswith("/status"):
                return {**self.task, "status": "accepted"}
            return {}

        with patch(
            "redbot_swarm.agent._request_json",
            side_effect=reconnected_request,
        ):
            agent.step()

        self.assertTrue(any(path.endswith("/status") for path, _, _ in calls))
        self.assertTrue(any(path.endswith("/state") for path, _, _ in calls))
        self.assertFalse(any(path.endswith("/tasks/next") for path, _, _ in calls))
        self.assertEqual(
            state_store.load_active_task(),
            {**self.task, "status": "accepted"},
        )

    def test_binary_mode_rejects_motor_test(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as result:
            main([
                "--server-url", "http://localhost:8000",
                "--robot-id", "robot-01",
                "--serial-device", "/dev/ttyTEST",
                "--uart-protocol", "binary",
                "--wheel-radius-m", "0.05",
                "--track-width-m", "0.3",
                "--linear-m-s", "0.1",
                "--angular-rad-s", "0",
            ])
        self.assertEqual(result.exception.code, 2)
        self.assertIn("motor tests are disabled", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
