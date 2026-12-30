import io
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

from redbot_swarm.agent import (
    AgentStateStore,
    AgentUnavailableError,
    ZeroAgent,
    main,
)
from redbot_swarm.bus_errors import BusUnavailableError
from redbot_swarm.camera import CameraStream
from redbot_swarm.models import CameraSettings, LedLevels, TwistCommand, WheelTargets
from redbot_swarm.protocol import UartPacket, encode_packet
from redbot_swarm.remote.teleop import TeleopSample
from redbot_swarm.robot_config import CameraConfig, RobotConfig
from redbot_swarm.uart import (
    TEL_RANGE,
    TEL_SAFETY_IO,
    TEL_SNAPSHOT,
    BenchSnapshot,
    DropOffSample,
    EncoderSample,
    EnvironmentSample,
    FirmwareInfo,
    ImuSample,
    PicoHealth,
    PicoUartLink,
    PowerSample,
)


class FakePicoUartLink:
    def __init__(self) -> None:
        self.sent_led_levels: list[LedLevels] = []
        self.sent_wheel_targets: list[WheelTargets] = []
        self.invalid_frames = 0
        self.decode_errors = 0

    def set_snapshot_handler(self, handler) -> None:
        self.snapshot_handler = handler

    def set_imu_handler(self, handler) -> None:
        self.imu_handler = handler

    def set_environment_handler(self, handler) -> None:
        self.environment_handler = handler

    def set_power_handler(self, handler) -> None:
        self.power_handler = handler

    def set_drop_off_handler(self, handler) -> None:
        self.drop_off_handler = handler

    def set_encoder_handler(self, handler) -> None:
        self.encoder_handler = handler

    def set_info_handler(self, handler) -> None:
        self.info_handler = handler

    def set_health_handler(self, handler) -> None:
        self.health_handler = handler

    def read_frames(self) -> None:
        pass

    def send_led_levels(self, levels: LedLevels) -> None:
        self.sent_led_levels.append(levels)

    def send_wheel_targets(self, targets: WheelTargets) -> None:
        self.sent_wheel_targets.append(targets)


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

    def make_agent(self, bus=None, uart=None, store=None) -> ZeroAgent:
        bus = bus or Mock()
        bus.take_led_levels.return_value = None
        uart = uart or FakePicoUartLink()
        store = store or AgentStateStore(self.state_path, self.robot_id)
        return ZeroAgent(self.robot_id, store, 1.0, uart, bus)

    def test_snapshots_publish_and_update_reported_sensor_state(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = self.make_agent(bus=bus, uart=uart, store=store)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    1,
                    20,
                    True,
                    False,
                    False,
                    0,
                    0,
                    "ok",
                    387,
                )
            )
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.1):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    2,
                    40,
                    False,
                    True,
                    True,
                    1,
                    20,
                    "timeout",
                    None,
                )
            )
            agent._report_state()

        self.assertEqual(bus.publish_snapshot.call_count, 2)
        self.assertEqual(store.load_button_state(), (True, 1))
        sensors = bus.report_state.call_args.args[0]["sensors"]
        self.assertEqual(sensors["button"], {"pressed": True, "press_count": 1})
        self.assertEqual(
            sensors["bumpers"],
            {
                "front_pressed": False,
                "rear_pressed": True,
            },
        )
        self.assertEqual(
            (sensors["front_range_status"], sensors["front_range_m"]),
            ("timeout", None),
        )

    def test_snapshot_range_age_determines_range_freshness(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    950,
                    "ok",
                    234,
                )
            )
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.1):
            agent._report_state()
        sensors = bus.report_state.call_args.args[0]["sensors"]
        self.assertEqual(sensors["front_range_status"], "unknown")
        self.assertIsNone(sensors["front_range_m"])

    def test_imu_state_reports_units_errors_and_staleness(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.imu_handler(ImuSample((16384, -8192, 0), (131, -262, 0)))
        with patch("redbot_swarm.agent.time.monotonic", return_value=105.0):
            agent._report_state()
        self.assertEqual(
            bus.report_state.call_args.args[0]["sensors"]["imu"],
            {
                "status": "ok",
                "accel_g": {"x": 1.0, "y": -0.5, "z": 0.0},
                "gyro_dps": {"x": 1.0, "y": -2.0, "z": 0.0},
            },
        )
        with patch("redbot_swarm.agent.time.monotonic", return_value=113.0):
            agent._report_state()
            self.assertEqual(
                bus.report_state.call_args.args[0]["sensors"]["imu"],
                {"status": "unknown"},
            )
            uart.imu_handler(None)
            agent._report_state()
        self.assertEqual(
            bus.report_state.call_args.args[0]["sensors"]["imu"], {"status": "error"}
        )

    def test_pico_reboot_invalidates_old_imu_reading(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )
            uart.imu_handler(ImuSample((0, 0, 16384), (0, 0, 0)))
            uart.snapshot_handler(
                BenchSnapshot(
                    8,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )
            agent._report_state()
        self.assertEqual(
            bus.report_state.call_args.args[0]["sensors"]["imu"], {"status": "unknown"}
        )

    def test_environment_reports_units_errors_staleness_and_reboot(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)

        def report(now: float) -> dict:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                agent._report_state()
            return bus.report_state.call_args.args[0]["sensors"]["environment"]

        def receive(now: float, sample) -> None:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                uart.environment_handler(sample)

        def snapshot(boot_id: int) -> None:
            uart.snapshot_handler(
                BenchSnapshot(
                    boot_id,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )

        self.assertEqual(report(99.0), {"status": "unknown"})
        snapshot(7)
        receive(100.0, EnvironmentSample(26214, 26214))
        reading = report(105.0)
        self.assertEqual(reading["status"], "ok")
        self.assertAlmostEqual(reading["temperature_c"], 25.0)
        self.assertAlmostEqual(reading["relative_humidity_percent"], 44.0)
        self.assertEqual(report(113.0), {"status": "unknown"})
        for raw, percent in ((0, 0.0), (65535, 100.0)):
            receive(113.0, EnvironmentSample(0, raw))
            self.assertEqual(report(113.0)["relative_humidity_percent"], percent)
        receive(114.0, None)
        self.assertEqual(report(114.0), {"status": "error"})
        snapshot(8)
        self.assertEqual(report(114.0), {"status": "unknown"})

    # Verifies: TEL-001, TEL-002
    def test_power_reports_units_errors_staleness_and_reboot(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)

        def report(now: float) -> dict:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                agent._report_state()
            return bus.report_state.call_args.args[0]["sensors"]["power"]

        def receive(now: float, sample) -> None:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                uart.power_handler(sample)

        def snapshot(boot_id: int) -> None:
            uart.snapshot_handler(
                BenchSnapshot(
                    boot_id,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )

        self.assertEqual(report(99.0), {"status": "unknown"})
        snapshot(7)
        receive(100.0, PowerSample(5920, -400))
        self.assertEqual(
            report(100.5), {"status": "ok", "voltage_v": 7.4, "current_a": -0.5}
        )
        self.assertEqual(report(101.5), {"status": "unknown"})
        receive(102.0, None)
        self.assertEqual(report(102.0), {"status": "error"})
        snapshot(8)
        self.assertEqual(report(102.0), {"status": "unknown"})

    # Verifies: TEL-003, TEL-004
    def test_encoders_report_counts_staleness_and_reboot(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)

        def report(now: float) -> dict:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                agent._report_state()
            return bus.report_state.call_args.args[0]["sensors"]["encoders"]

        def snapshot(boot_id: int) -> None:
            uart.snapshot_handler(
                BenchSnapshot(
                    boot_id,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )

        self.assertEqual(report(99.0), {"status": "unknown"})
        snapshot(7)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.encoder_handler(EncoderSample(5000, 1200, -3))
        self.assertEqual(
            report(100.5), {"status": "ok", "left_count": 1200, "right_count": -3}
        )
        self.assertEqual(report(101.5), {"status": "unknown"})
        snapshot(8)
        self.assertEqual(report(100.5), {"status": "unknown"})

    def test_health_reports_pico_task_heap_link_and_staleness(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)

        def report(now: float) -> dict:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                agent._report_state()
            return bus.report_state.call_args.args[0]["health"]

        def receive(now: float, **changes) -> None:
            fields = {
                "uptime_ms": 5000,
                "free_heap_bytes": 20000,
                "min_free_heap_bytes": 18000,
                "rx_invalid_frames": 1,
                "rx_overflows": 0,
                "rx_unsupported": 0,
                "stack_free_words": (300, 150, 180, 260),
                "task_age_ms": (1, 10, 95, 4999),
            }
            fields.update(changes)
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                uart.health_handler(PicoHealth(**fields))

        self.assertEqual(
            report(100.0),
            {
                "status": "unknown",
                "reasons": ["Pico health telemetry not received"],
                "host": {"uart_invalid_frames": 0, "uart_decode_errors": 0},
            },
        )
        # Errors counted before the first report are a baseline, not recent.
        receive(100.0)
        health = report(100.5)
        self.assertEqual((health["status"], health["reasons"]), ("ok", []))
        self.assertEqual(health["pico"]["uptime_s"], 5.0)
        self.assertEqual(
            health["pico"]["tasks"]["imu"], {"stack_free_words": 260, "age_ms": 4999}
        )

        uart.decode_errors = 1
        receive(
            101.0,
            min_free_heap_bytes=1000,
            stack_free_words=(300, 150, 10, 260),
            task_age_ms=(1, 10, 95, 13000),
        )
        health = report(101.5)
        self.assertEqual(health["status"], "degraded")
        self.assertEqual(
            health["reasons"],
            [
                "Pico range task stack low (10 words free)",
                "Pico imu task late (13000 ms)",
                "Pico heap low (1000 bytes minimum free)",
                "UART link errors in the last 10 s",
            ],
        )
        self.assertEqual(health["host"]["uart_decode_errors"], 1)

        receive(111.5)
        self.assertEqual(report(111.6)["status"], "ok")
        receive(112.0, rx_overflows=1)
        self.assertEqual(
            report(112.5)["reasons"], ["UART link errors in the last 10 s"]
        )
        health = report(115.1)
        self.assertEqual(
            (health["status"], health["reasons"]),
            ("unknown", ["Pico health telemetry stale"]),
        )
        self.assertNotIn("pico", health)

    def test_firmware_info_is_forwarded_once_and_cleared_on_pico_reboot(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)
        info = FirmwareInfo(1, "pico2_w", "v0.2.0")
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )
            uart.info_handler(info)
            uart.info_handler(info)
            uart.health_handler(
                PicoHealth(
                    5000,
                    20000,
                    18000,
                    0,
                    0,
                    0,
                    (300, 150, 180, 260),
                    (1, 10, 95, 4999),
                )
            )
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    2,
                    40,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )
            self.assertEqual(
                bus.set_firmware_info.call_args_list, [call("v0.2.0", "pico2_w")]
            )
            uart.snapshot_handler(
                BenchSnapshot(
                    8,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )
            agent._report_state()
        self.assertEqual(
            bus.set_firmware_info.call_args_list,
            [call("v0.2.0", "pico2_w"), call("", "")],
        )
        self.assertEqual(
            bus.report_state.call_args.args[0]["health"]["status"], "unknown"
        )

    def test_safety_and_range_packets_do_not_override_snapshot_state(self) -> None:
        released = b"\x03\x00\x00\x00\x01\x00\x00"
        pressed = b"\x03\x01\x01\x00\x01\x00\x00"
        range_500_mm = b"\x00\xf4\x01\xff\xff"
        incoming = b"".join(
            (
                encode_packet(UartPacket(TEL_SAFETY_IO, 0, released)),
                encode_packet(UartPacket(TEL_RANGE, 1, range_500_mm)),
                encode_packet(UartPacket(TEL_SAFETY_IO, 2, pressed)),
                encode_packet(UartPacket(TEL_RANGE, 3, range_500_mm)),
                encode_packet(
                    UartPacket(
                        TEL_SNAPSHOT,
                        3,
                        struct.pack(
                            "<IBBHIQIH",
                            1200,
                            4,
                            0,
                            234,
                            950,
                            42,
                            3,
                            1,
                        ),
                    )
                ),
            )
        )

        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.incoming = incoming

            def read(self, size: int) -> bytes:
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            uart = PicoUartLink("/dev/ttyTEST")
        bus = Mock()
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = self.make_agent(bus=bus, uart=uart, store=store)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            agent._service_uart(100.0)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.1):
            agent._report_state()

        self.assertEqual(store.load_button_state(), (True, 1))
        sensors = bus.report_state.call_args.args[0]["sensors"]
        self.assertEqual(
            sensors["bumpers"],
            {
                "front_pressed": False,
                "rear_pressed": False,
            },
        )
        self.assertEqual(sensors["front_range_status"], "unknown")

    def test_buzzer_resumes_when_snapshots_return_after_stale_gap(self) -> None:
        buzzer = Mock()
        uart = FakePicoUartLink()
        bus = Mock()
        bus.take_led_levels.return_value = None
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(self.robot_id, store, 1.0, uart, bus, buzzer=buzzer)
        held = BenchSnapshot(7, 1, 20, False, False, True, 1, 0, "ok", 387)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.snapshot_handler(held)
        agent._service_uart(101.5)
        with patch("redbot_swarm.agent.time.monotonic", return_value=101.52):
            uart.snapshot_handler(held)

        self.assertEqual(
            [call.args[0] for call in buzzer.set_active.call_args_list],
            [True, False, True],
        )
        self.assertEqual(store.load_button_state(), (True, 1))

    # Verifies: TASK-001
    def test_agent_persists_task_before_acknowledging_it(self) -> None:
        store = AgentStateStore(self.state_path, self.robot_id)
        bus = Mock()
        bus.next_task.return_value = self.task
        failed = {**self.task, "status": "failed"}

        def acknowledge(task_id, status, progress, message):
            self.assertEqual(store.load_active_task()["task_id"], task_id)
            return failed

        bus.update_task_status.side_effect = acknowledge
        agent = self.make_agent(bus=bus, store=store)
        agent.step()

        self.assertIsNone(store.load_active_task())
        self.assertEqual(
            bus.update_task_status.call_args.args[:3],
            ("task-1", "failed", 0.0),
        )
        self.assertFalse(agent.needs_acknowledgement)
        bus.next_task.assert_called_once_with()

    # Verifies: TASK-002
    def test_unavailable_bus_retains_active_task_for_reannouncement(self) -> None:
        store = AgentStateStore(self.state_path, self.robot_id)
        store.save_active_task(self.task)
        bus = Mock()
        bus.update_task_status.side_effect = BusUnavailableError("offline")
        agent = self.make_agent(bus=bus, store=store)

        with self.assertRaises(AgentUnavailableError):
            agent.step()

        self.assertEqual(store.load_active_task(), self.task)
        self.assertTrue(agent.needs_acknowledgement)

    # Verifies: TEL-005, TEL-006
    def test_drop_off_reports_sensors_errors_staleness_and_reboot(self) -> None:
        bus = Mock()
        uart = FakePicoUartLink()
        agent = self.make_agent(bus=bus, uart=uart)

        def report(now: float) -> dict:
            with patch("redbot_swarm.agent.time.monotonic", return_value=now):
                agent._report_state()
            return bus.report_state.call_args.args[0]["sensors"]["drop_off"]

        def snapshot(boot_id: int) -> None:
            uart.snapshot_handler(
                BenchSnapshot(
                    boot_id,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "timeout",
                    None,
                )
            )

        self.assertEqual(report(99.0), {"status": "unknown"})
        snapshot(7)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.drop_off_handler(DropOffSample(5))
        self.assertEqual(
            report(100.5),
            {
                "status": "ok",
                "left_drop": True,
                "center_drop": False,
                "right_drop": True,
            },
        )
        self.assertEqual(report(101.5), {"status": "unknown"})
        with patch("redbot_swarm.agent.time.monotonic", return_value=102.0):
            uart.drop_off_handler(None)
        self.assertEqual(report(102.0), {"status": "error"})
        snapshot(8)
        self.assertEqual(report(102.0), {"status": "unknown"})

    # Verifies: SAF-005
    def test_forward_task_sends_bounded_targets_and_stops_at_obstacle(self) -> None:
        task = {
            "task_id": "drive-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {"speed_m_s": 0.04, "max_duration_s": 20},
            "status": "accepted",
        }
        store = AgentStateStore(self.state_path, self.robot_id)
        store.save_active_task(task)
        uart = FakePicoUartLink()
        bus = Mock()
        bus.take_led_levels.return_value = None
        config = RobotConfig(
            self.robot_id,
            ("front_range", "front_drop_off", "drive_open_loop"),
            "tcp/localhost:7447",
            0.03,
        )
        agent = ZeroAgent(self.robot_id, store, 1.0, uart, bus, robot_config=config)
        agent.active_task = {**task, "status": "running"}
        agent.needs_acknowledgement = False
        store.save_active_task(agent.active_task)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            uart.drop_off_handler(DropOffSample(0))
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    1,
                    20,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "ok",
                    200,
                )
            )
        agent._service_uart(100.0)
        self.assertAlmostEqual(uart.sent_wheel_targets[-1].left_rad_s, 0.04 / 0.03)

        with patch("redbot_swarm.agent.time.monotonic", return_value=100.1):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    2,
                    40,
                    False,
                    False,
                    False,
                    0,
                    0,
                    "ok",
                    50,
                )
            )
        agent._service_uart(100.1)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))
        self.assertEqual(agent.active_task["status"], "completed")
        self.assertEqual(agent.active_task["message"], "obstacle detected; stopped")

    def start_forward_task(self, max_duration_s: float = 20):
        task = {
            "task_id": "drive-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {"speed_m_s": 0.04, "max_duration_s": max_duration_s},
            "status": "running",
        }
        uart = FakePicoUartLink()
        agent = self.make_agent(uart=uart)
        agent.robot_config = RobotConfig(
            self.robot_id,
            ("front_range", "front_drop_off", "drive_open_loop"),
            "tcp/localhost:7447",
            0.03,
        )
        agent.active_task = task
        self.receive_drop_off(uart, 100.0)
        self.receive_snapshot(uart, 100.0)
        agent._service_uart(100.0)
        self.assertGreater(uart.sent_wheel_targets[-1].left_rad_s, 0.0)
        return agent, uart

    def receive_drop_off(self, uart, now, drop_mask: int = 0) -> None:
        with patch("redbot_swarm.agent.time.monotonic", return_value=now):
            uart.drop_off_handler(DropOffSample(drop_mask))

    def receive_snapshot(
        self,
        uart,
        now,
        *,
        front_bumper=False,
        range_age_ms=0,
        range_status="ok",
        range_mm=200,
    ) -> None:
        with patch("redbot_swarm.agent.time.monotonic", return_value=now):
            uart.snapshot_handler(
                BenchSnapshot(
                    7,
                    1,
                    20,
                    front_bumper,
                    False,
                    False,
                    0,
                    range_age_ms,
                    range_status,
                    range_mm,
                )
            )

    def assert_motion_finished(self, agent, uart, status, message) -> None:
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))
        self.assertEqual(agent.active_task["status"], status)
        self.assertEqual(agent.active_task["message"], message)
        sent = len(uart.sent_wheel_targets)
        self.receive_snapshot(uart, 130.0)
        agent._service_uart(130.0)
        self.assertEqual(len(uart.sent_wheel_targets), sent)

    # Verifies: SAF-002
    def test_forward_task_stops_when_front_bumper_is_pressed(self) -> None:
        agent, uart = self.start_forward_task()
        self.receive_snapshot(uart, 100.02, front_bumper=True)
        agent._service_uart(100.02)
        self.assert_motion_finished(agent, uart, "failed", "front bumper is pressed")

    # Verifies: SAF-013, SAF-015
    def test_forward_task_stops_when_front_drop_off_reports_drop(self) -> None:
        for sensor in (1, 2, 4):
            with self.subTest(sensor=sensor):
                agent, uart = self.start_forward_task()
                self.receive_drop_off(uart, 100.02, drop_mask=sensor)
                agent._service_uart(100.02)
                self.assert_motion_finished(
                    agent, uart, "failed", "front drop-off sensor detected a drop"
                )

    # Verifies: SAF-014
    def test_forward_task_stops_on_invalid_or_stale_drop_off(self) -> None:
        agent, uart = self.start_forward_task()
        self.receive_snapshot(uart, 101.05)
        agent._service_uart(101.05)
        self.assert_motion_finished(
            agent, uart, "failed", "front drop-off data is stale or invalid"
        )

        agent, uart = self.start_forward_task()
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.02):
            uart.drop_off_handler(None)
        agent._service_uart(100.02)
        self.assert_motion_finished(
            agent, uart, "failed", "front drop-off data is stale or invalid"
        )

    # Verifies: SAF-003
    def test_forward_task_stops_on_invalid_or_stale_range(self) -> None:
        for reading in (
            {"range_status": "timeout", "range_mm": None},
            {"range_status": "out_of_range", "range_mm": None},
            {"range_age_ms": 350},
        ):
            with self.subTest(reading=reading):
                agent, uart = self.start_forward_task()
                self.receive_snapshot(uart, 100.1, **reading)
                agent._service_uart(100.1)
                self.assert_motion_finished(
                    agent, uart, "failed", "front range data is stale or invalid"
                )

    # Verifies: SAF-003
    def test_forward_task_stops_when_snapshots_cease(self) -> None:
        agent, uart = self.start_forward_task()
        agent._service_uart(100.25)
        self.assertEqual(agent.active_task["status"], "running")
        agent._service_uart(100.35)
        self.assert_motion_finished(
            agent, uart, "failed", "front range data is stale or invalid"
        )

    # Verifies: SAF-004
    def test_forward_task_stops_at_maximum_duration(self) -> None:
        agent, uart = self.start_forward_task(max_duration_s=2)
        self.receive_drop_off(uart, 101.9)
        self.receive_snapshot(uart, 101.9)
        agent._service_uart(101.9)
        self.assertEqual(agent.active_task["status"], "running")
        self.receive_drop_off(uart, 102.0)
        self.receive_snapshot(uart, 102.0)
        agent._service_uart(102.0)
        self.assert_motion_finished(
            agent, uart, "completed", "maximum duration reached"
        )

    # Verifies: TASK-003
    def test_forward_task_is_marked_running_only_after_configuration_validation(
        self,
    ) -> None:
        task = {
            "task_id": "drive-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {},
            "status": "queued",
        }
        bus = Mock()
        bus.next_task.return_value = task
        bus.request_led_levels.return_value = None
        bus.update_task_status.side_effect = [
            {**task, "status": "accepted"},
            {**task, "status": "running"},
        ]
        config = RobotConfig(
            self.robot_id,
            ("front_range", "front_drop_off", "drive_open_loop"),
            "tcp/localhost:7447",
            0.03,
        )
        agent = self.make_agent(bus=bus)
        agent.robot_config = config

        agent.step(service_uart=False)

        self.assertEqual(
            [call.args[1] for call in bus.update_task_status.call_args_list],
            ["accepted", "running"],
        )
        self.assertEqual(agent.active_task["status"], "running")

    def test_announces_task_once_after_server_confirms_running(self) -> None:
        task = {
            "task_id": "drive-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {},
            "status": "queued",
        }
        bus = Mock()
        bus.next_task.return_value = task
        bus.request_led_levels.return_value = None

        def update_task_status(task_id, status, progress, message):
            return {**task, "status": status, "progress": progress, "message": message}

        bus.update_task_status.side_effect = update_task_status
        announcer = Mock()
        agent = ZeroAgent(
            self.robot_id,
            AgentStateStore(self.state_path, self.robot_id),
            1.0,
            FakePicoUartLink(),
            bus,
            robot_config=RobotConfig(
                self.robot_id,
                ("front_range", "front_drop_off", "drive_open_loop"),
                "tcp/localhost:7447",
                0.03,
            ),
            task_announcer=announcer,
        )

        agent.step(service_uart=False)
        agent.step(service_uart=False)

        announcer.announce_started.assert_called_once_with("forward_until_obstacle")

    # Verifies: SAF-007
    def test_server_cancellation_stops_wheels_and_clears_the_active_task(self) -> None:
        task = {
            "task_id": "drive-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {},
            "status": "accepted",
        }
        store = AgentStateStore(self.state_path, self.robot_id)
        store.save_active_task(task)
        uart = FakePicoUartLink()
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.update_task_status.return_value = {
            **task,
            "status": "cancelled",
        }
        config = RobotConfig(
            self.robot_id,
            ("front_range", "front_drop_off", "drive_open_loop"),
            "tcp/localhost:7447",
            0.03,
        )
        agent = ZeroAgent(self.robot_id, store, 1.0, uart, bus, robot_config=config)
        agent.active_task = {**task, "status": "running"}
        agent.needs_acknowledgement = False

        agent.step(service_uart=False)
        agent._service_uart(100.0)

        self.assertEqual(agent.active_task, None)
        self.assertIsNone(store.load_active_task())
        self.assertEqual(uart.sent_wheel_targets, [WheelTargets(0.0, 0.0)])

    # Verifies: SAF-008
    def test_agent_restart_fails_running_task_and_sends_zero_targets(self) -> None:
        task = {
            "task_id": "drive-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {},
            "status": "running",
        }
        store = AgentStateStore(self.state_path, self.robot_id)
        store.save_active_task(task)
        uart = FakePicoUartLink()
        bus = Mock()
        bus.take_led_levels.return_value = None
        agent = ZeroAgent(self.robot_id, store, 1.0, uart, bus)

        agent._service_uart(100.0)

        self.assertEqual(agent.active_task["status"], "failed")
        self.assertEqual(
            agent.active_task["message"],
            "agent restarted while task was running",
        )
        self.assertEqual(uart.sent_wheel_targets, [WheelTargets(0.0, 0.0)])

    # Verifies: COM-004
    def test_uart_service_continues_while_bus_request_is_blocked(self) -> None:
        class StreamingUart(FakePicoUartLink):
            def __init__(self) -> None:
                super().__init__()
                self.index = 0

            def read_frames(self) -> list[str]:
                self.index += 1
                self.snapshot_handler(
                    BenchSnapshot(
                        1,
                        self.index,
                        self.index * 20,
                        False,
                        False,
                        False,
                        0,
                        0,
                        "timeout",
                        None,
                    )
                )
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
        failed = {**self.task, "status": "failed"}
        agent = ZeroAgent(self.robot_id, store, 0.1, uart, bus)
        attempts = 0

        def update_status(*args):
            nonlocal attempts
            attempts += 1
            entered.set()
            if attempts == 1:
                if not release.wait(5):
                    raise TimeoutError("test did not release the bus request")
                raise BusUnavailableError("offline")
            recovered.set()
            return failed

        bus.update_task_status.side_effect = update_status

        def run() -> None:
            try:
                agent._run(stop)
            except BaseException as exc:
                errors.append(exc)

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                before = bus.publish_snapshot.call_count
                time.sleep(1.0)
                self.assertGreaterEqual(
                    bus.publish_snapshot.call_count - before,
                    45,
                )
                self.assertEqual(store.load_active_task(), self.task)
                release.set()
                self.assertTrue(recovered.wait(3))
            finally:
                stop.set()
                release.set()
                thread.join(6)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertIsNone(store.load_active_task())
        self.assertIsNone(agent.active_task)
        self.assertGreaterEqual(bus.request_led_levels.call_count, 1)

    def test_camera_status_reports_disabled_streaming_error_and_stale(self) -> None:
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.take_camera_command.return_value = None
        bus.next_task.return_value = None
        uart = FakePicoUartLink()
        published: list[bytes] = []
        statuses: list = []
        stream = CameraStream(
            Mock(side_effect=AssertionError("backend must not be opened")),
            published.append,
            lambda status, error: statuses.append((status, error)),
        )
        config = RobotConfig(
            self.robot_id,
            ("camera",),
            "tcp/127.0.0.1:7447",
            camera=CameraConfig(),
        )
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(
            self.robot_id,
            store,
            1.0,
            uart,
            bus,
            robot_config=config,
            camera_stream=stream,
        )

        def camera_sensor() -> dict:
            agent._report_state()
            return bus.report_state.call_args.args[0]["sensors"]["camera"]

        self.assertEqual(camera_sensor(), {"status": "disabled"})
        agent._camera_status_changed("streaming", None)
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            agent._publish_camera_frame(b"\xff\xd8\xff\xd9")
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.1):
            reported = camera_sensor()
        self.assertEqual(reported["status"], "streaming")
        self.assertIn("last_frame_age_s", reported)
        with patch("redbot_swarm.agent.time.monotonic", return_value=200.0):
            self.assertEqual(camera_sensor(), {"status": "stale"})
        agent._camera_status_changed("error", "no camera found")
        self.assertEqual(
            camera_sensor(), {"status": "error", "error": "no camera found"}
        )

    # Verifies: AUD-001
    def test_microphone_levels_are_reported_only_when_configured(self) -> None:
        levels = {"status": "ok", "left_dbfs": -40.0, "right_dbfs": None}
        for microphones in (None, Mock(**{"report.return_value": levels})):
            bus = Mock()
            agent = ZeroAgent(
                self.robot_id,
                AgentStateStore(self.state_path, self.robot_id),
                1.0,
                FakePicoUartLink(),
                bus,
                microphones=microphones,
            )
            agent._report_state()
            sensors = bus.report_state.call_args.args[0]["sensors"]
            self.assertEqual(
                sensors.get("microphones"), levels if microphones else None
            )

    def test_camera_command_applies_on_network_step_not_uart_loop(self) -> None:
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.next_task.return_value = None
        settings = CameraSettings(fps=2, width=640, height=480, quality=75)
        bus.take_camera_command.return_value = (True, settings)
        uart = FakePicoUartLink()
        stream = Mock()
        stream.enabled = True
        config = RobotConfig(
            self.robot_id,
            ("camera",),
            "tcp/127.0.0.1:7447",
            camera=CameraConfig(),
        )
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(
            self.robot_id,
            store,
            1.0,
            uart,
            bus,
            robot_config=config,
            camera_stream=stream,
        )

        agent._service_uart(time.monotonic())
        stream.configure.assert_not_called()

        agent.step(service_uart=False)
        stream.configure.assert_called_once_with(True, settings)
        self.assertEqual(agent._camera_status, "streaming")

    def test_camera_command_ignores_malformed_bus_values(self) -> None:
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.take_camera_command.return_value = Mock()  # bare Mock bus default
        uart = FakePicoUartLink()
        stream = Mock()
        config = RobotConfig(
            self.robot_id,
            ("camera",),
            "tcp/127.0.0.1:7447",
            camera=CameraConfig(),
        )
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(
            self.robot_id,
            store,
            1.0,
            uart,
            bus,
            robot_config=config,
            camera_stream=stream,
        )
        agent._service_camera()
        stream.configure.assert_not_called()

    def test_camera_stream_does_not_slow_uart_service(self) -> None:
        # Regression guard: JPEG capture/publish runs on its own thread; the
        # agent's UART service loop must keep its ~5 ms cadence in step().
        jpeg = b"\xff\xd8" + b"\x00" * 64 + b"\xff\xd9"

        class FastBackend:
            def open(self, settings) -> None:
                pass

            def capture_jpeg(self) -> bytes:
                return jpeg

            def close(self) -> None:
                pass

        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.take_camera_command.return_value = None
        uart = FakePicoUartLink()
        published: list[bytes] = []
        stream = CameraStream(FastBackend, published.append, lambda status, error: None)
        config = RobotConfig(
            self.robot_id,
            ("camera", "leds", "button", "bumpers", "front_range"),
            "tcp/127.0.0.1:7447",
            camera=CameraConfig(),
        )
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(
            self.robot_id,
            store,
            1.0,
            uart,
            bus,
            robot_config=config,
            camera_stream=stream,
        )
        stream.configure(True, CameraSettings(fps=5, width=640, height=480, quality=75))
        iterations = 0
        started = time.monotonic()
        try:
            while time.monotonic() - started < 1.0:
                agent._service_uart(time.monotonic())
                iterations += 1
                time.sleep(0.005)
        finally:
            stream.stop()
        # 200 iterations expected at 5 ms; allow generous scheduling slack
        # but fail loudly if camera work serialized the UART loop (a
        # serialized loop would manage only a handful of iterations).
        self.assertGreaterEqual(iterations, 40)
        self.assertGreaterEqual(len(published), 2)

    def test_state_database_migrates_button_fields(self) -> None:
        with sqlite3.connect(self.state_path) as connection:
            connection.execute(
                "CREATE TABLE agent_state (robot_id TEXT PRIMARY KEY, active_task_json TEXT)"
            )
            connection.execute(
                "INSERT INTO agent_state (robot_id, active_task_json) VALUES (?, NULL)",
                (self.robot_id,),
            )
        connection.close()
        store = AgentStateStore(self.state_path, self.robot_id)
        self.assertEqual(store.load_button_state(), (None, 0))
        self.assertEqual(store.record_button_state(True), 1)
        self.assertEqual(store.record_button_state(True), 1)
        self.assertEqual(store.record_button_state(False), 1)
        self.assertEqual(store.record_button_state(True), 2)
        self.assertEqual(
            AgentStateStore(self.state_path, self.robot_id).load_button_state(),
            (True, 2),
        )

    def teleop_agent(self):
        uart = FakePicoUartLink()
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.take_velocity_command.return_value = None
        config = RobotConfig(
            self.robot_id,
            ("front_range", "front_drop_off", "drive_open_loop"),
            "tcp/localhost:7447",
            wheel_radius_m=0.03,
            track_width_m=0.13,
        )
        store = AgentStateStore(self.state_path, self.robot_id)
        agent = ZeroAgent(self.robot_id, store, 1.0, uart, bus, robot_config=config)
        self.receive_snapshot(uart, 100.0)
        self.receive_drop_off(uart, 100.0)
        return agent, uart, bus

    # Verifies: TEL-008
    def test_teleop_velocity_drives_wheels_and_expires(self) -> None:
        agent, uart, bus = self.teleop_agent()
        bus.take_velocity_command.side_effect = [
            TeleopSample(TwistCommand(0.1, 0.0), 100.0),
            None,
            None,
            None,
            None,
        ]
        agent._service_uart(100.0)
        self.assertAlmostEqual(uart.sent_wheel_targets[-1].left_rad_s, 0.1 / 0.03)
        self.assertEqual(
            uart.sent_wheel_targets[-1].left_rad_s,
            uart.sent_wheel_targets[-1].right_rad_s,
        )

        # Refreshes continue while the command and sensor data are fresh.
        self.receive_snapshot(uart, 100.2)
        agent._service_uart(100.2)
        self.assertAlmostEqual(uart.sent_wheel_targets[-1].left_rad_s, 0.1 / 0.03)
        self.receive_snapshot(uart, 100.44)
        agent._service_uart(100.45)
        self.assertGreater(uart.sent_wheel_targets[-1].left_rad_s, 0.0)
        # Expiry sends zero once, then stays quiet.
        self.receive_snapshot(uart, 100.6)
        agent._service_uart(100.6)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))
        count = len(uart.sent_wheel_targets)
        agent._service_uart(100.8)
        self.assertEqual(len(uart.sent_wheel_targets), count)

    # Verifies: TEL-008
    def test_teleop_turn_and_reverse_use_kinematics(self) -> None:
        agent, uart, bus = self.teleop_agent()
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.0, 1.0), 100.0
        )
        agent._service_uart(100.0)
        self.assertAlmostEqual(
            uart.sent_wheel_targets[-1].left_rad_s, -0.13 / 2.0 / 0.03
        )
        self.assertAlmostEqual(
            uart.sent_wheel_targets[-1].right_rad_s, 0.13 / 2.0 / 0.03
        )

        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(-0.1, 0.0), 100.1
        )
        agent._service_uart(100.1)
        self.assertAlmostEqual(uart.sent_wheel_targets[-1].left_rad_s, -0.1 / 0.03)

    # Verifies: TEL-009
    def test_teleop_stops_for_stale_range_or_pressed_bumper(self) -> None:
        agent, uart, bus = self.teleop_agent()
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.0
        )
        self.receive_snapshot(uart, 100.0, front_bumper=True)
        agent._service_uart(100.0)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))

        self.receive_snapshot(uart, 100.1, range_status="timeout", range_mm=None)
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.1
        )
        agent._service_uart(100.1)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))

    # Verifies: TEL-009
    def test_teleop_refuses_forward_on_drop_off_and_allows_reverse(self) -> None:
        agent, uart, bus = self.teleop_agent()
        self.receive_snapshot(uart, 100.0)
        self.receive_drop_off(uart, 100.0, drop_mask=2)
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.0
        )
        agent._service_uart(100.0)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))

        self.receive_snapshot(uart, 100.1)
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(-0.1, 0.0), 100.1
        )
        agent._service_uart(100.1)
        self.assertLess(uart.sent_wheel_targets[-1].left_rad_s, 0.0)

    # Verifies: TEL-008
    def test_teleop_stop_command_and_zero_velocity_stop(self) -> None:
        agent, uart, bus = self.teleop_agent()
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.0
        )
        agent._service_uart(100.0)
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.0, 0.0), 100.1
        )
        agent._service_uart(100.1)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))

    # Verifies: TEL-009
    def test_active_task_takes_over_from_teleop_and_sends_zero(self) -> None:
        agent, uart, bus = self.teleop_agent()
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.0
        )
        agent._service_uart(100.0)
        self.assertGreater(uart.sent_wheel_targets[-1].left_rad_s, 0.0)

        agent.active_task = {
            "task_id": "task-1",
            "robot_id": self.robot_id,
            "task_type": "forward_until_obstacle",
            "parameters": {},
            "status": "accepted",
        }
        agent._service_uart(100.1)
        self.assertEqual(uart.sent_wheel_targets[-1], WheelTargets(0.0, 0.0))
        self.assertFalse(agent._teleop_active)

    # Verifies: TEL-009
    def test_teleop_blocks_motion_without_drive_configuration(self) -> None:
        uart = FakePicoUartLink()
        bus = Mock()
        bus.take_led_levels.return_value = None
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.0
        )
        agent = ZeroAgent(
            self.robot_id,
            AgentStateStore(self.state_path, self.robot_id),
            1.0,
            uart,
            bus,
        )
        agent._service_uart(100.0)
        self.assertTrue(
            all(
                target.left_rad_s == 0.0 and target.right_rad_s == 0.0
                for target in uart.sent_wheel_targets
            )
        )

    # Verifies: TEL-008
    def test_teleop_state_reports_mode_and_twist(self) -> None:
        agent, uart, bus = self.teleop_agent()
        bus.take_velocity_command.return_value = TeleopSample(
            TwistCommand(0.1, 0.0), 100.0
        )
        with patch("redbot_swarm.agent.time.monotonic", return_value=100.0):
            agent._service_uart(100.0)
            agent._report_state()
        report = bus.report_state.call_args.args[0]
        self.assertEqual(report["mode"], "teleoperating")
        self.assertEqual(report["motion"]["status"], "open_loop_teleop")
        self.assertEqual(report["motion"]["linear_m_s"], 0.1)

        with patch("redbot_swarm.agent.time.monotonic", return_value=101.0):
            agent._report_state()
        report = bus.report_state.call_args.args[0]
        self.assertEqual(report["mode"], "idle")
        self.assertEqual(report["motion"], {"status": "unknown"})

    def test_cli_no_longer_accepts_http_or_telemetry_opt_in_flags(self) -> None:
        for args in (
            ["--server-url", "http://localhost:8000"],
            ["--high-rate-telemetry"],
            ["--uart-protocol", "ascii"],
        ):
            stderr = io.StringIO()
            with (
                self.subTest(args=args),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as result,
            ):
                main(args)
            self.assertEqual(result.exception.code, 2)
            self.assertIn("unrecognized arguments", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
