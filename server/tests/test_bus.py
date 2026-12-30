import json
import socket
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import zenoh
from google.protobuf.message import DecodeError
from redbot.v1.robot_pb2 import BenchSnapshot, RobotInfo, RobotState, TaskStatusUpdate
from redbot_swarm.agent import AgentStateStore, AgentUnavailableError, ZeroAgent
from redbot_swarm.audio import AUDIO_FRAME_BYTES
from redbot_swarm.bus import (
    MAX_MESSAGE_BYTES,
    SCHEMA_VERSION,
    AgentBus,
    decode_message,
    host_version,
    open_bus,
    robot_key,
    state_report,
)
from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.models import LedLevels
from redbot_swarm.protocol import UartPacket, encode_packet
from redbot_swarm.robot_config import RobotConfig
from redbot_swarm.telemetry_monitor import SnapshotMonitor
from redbot_swarm.uart import PicoUartLink
from redbot_swarm_server.bus import ServerBus, software_versions
from redbot_swarm_server.director import RangeLedDirector
from redbot_swarm_server.store import ServerStore


class BusContractTests(unittest.TestCase):
    def test_led_target_remains_saved_if_publication_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = ServerStore(Path(temp) / "leds.sqlite3")
            bridge = ServerBus.__new__(ServerBus)
            bridge.store = store
            bridge._led_lock = threading.Lock()
            bridge._session = Mock()
            bridge._session.put.side_effect = zenoh.ZError("disconnected")
            levels = {"left_a": 1, "left_b": 2, "right_a": 3, "right_b": 4}
            with self.assertRaises(zenoh.ZError):
                bridge.set_led_levels("robot-01", levels)
            self.assertEqual(store.get_led_levels("robot-01"), levels)

    def test_camera_command_persists_and_clears_cached_frame(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = ServerStore(Path(temp) / "camera.sqlite3")
            bridge = ServerBus.__new__(ServerBus)
            bridge.store = store
            bridge._camera_lock = threading.Lock()
            bridge._camera_frames = {}
            bridge._closed = False
            bridge._session = Mock()
            command = {
                "enabled": True,
                "fps": 3,
                "width": 320,
                "height": 240,
                "quality": 60,
            }
            bridge.set_camera_command("robot-01", command)
            self.assertEqual(store.get_camera_command("robot-01"), command)

            jpeg = b"\xff\xd8" + b"\x00" * 8 + b"\xff\xd9"

            class Sample:
                key_expr = "swarm/robot/robot-01/sensor/camera/jpeg"

                class payload:
                    @staticmethod
                    def to_bytes() -> bytes:
                        return jpeg

            bridge._receive_camera_frame(Sample())
            self.assertEqual(bridge.latest_camera_frame("robot-01").jpeg, jpeg)

            invalid = Sample()
            invalid.payload = type(
                "P",
                (),
                {
                    "to_bytes": staticmethod(lambda: b"not a jpeg"),
                },
            )()
            bridge._receive_camera_frame(invalid)
            self.assertEqual(bridge.latest_camera_frame("robot-01").jpeg, jpeg)

            off = {
                "enabled": False,
                "fps": None,
                "width": None,
                "height": None,
                "quality": None,
            }
            bridge.set_camera_command("robot-01", off)
            self.assertIsNone(bridge.latest_camera_frame("robot-01"))
            self.assertEqual(store.get_camera_command("robot-01"), off)

    def test_software_versions_are_optional_and_validated(self) -> None:
        self.assertEqual(
            software_versions(
                RobotInfo(host_version="0.2.0", firmware_board="pico2_w")
            ),
            {"host_version": "0.2.0", "firmware_board": "pico2_w"},
        )
        for info in (
            RobotInfo(firmware_version="v0.2.0 dirty"),
            RobotInfo(host_version="1" * 65),
        ):
            with self.subTest(info=info), self.assertRaises(ValueError):
                software_versions(info)

    # Verifies: COM-003
    def test_rejects_wrong_version_malformed_and_oversized_messages(self) -> None:
        message = RobotState(schema_version=2, robot_id="robot-01", mode="idle")
        for payload, error in (
            (message.SerializeToString(), ValueError),
            (b"\xff", DecodeError),
            (b"x" * (MAX_MESSAGE_BYTES + 1), ValueError),
        ):
            with self.subTest(error=error), self.assertRaises(error):
                decode_message(RobotState, payload, "robot-01")

    def test_monitor_counts_repeats_gaps_wrap_and_reboots(self) -> None:
        monitor = SnapshotMonitor()

        def observe(boot, index, uptime, age=None, status="unknown"):
            message = BenchSnapshot(
                schema_version=SCHEMA_VERSION,
                robot_id="robot-01",
                boot_id=boot,
                snapshot_index=index,
                uptime_ms=uptime,
                range_status=status,
            )
            if age is not None:
                message.range_age_ms = age
            monitor.observe(message, 1.0)

        observe(1, 0xFFFFFFFE, 100)
        observe(1, 0xFFFFFFFF, 120, 0, "timeout")
        observe(1, 1, 160, 40, "timeout")
        observe(1, 1, 160, 40, "timeout")
        observe(1, 0, 140, 20, "timeout")
        observe(1, 2, 220, 0, "timeout")
        observe(2, 1, 20)
        counts, _, reading = monitor.read()
        self.assertEqual((counts.received, counts.gaps, counts.duplicates), (7, 1, 1))
        self.assertEqual(
            (counts.out_of_order, counts.restarts, counts.range_results), (1, 1, 2)
        )
        self.assertEqual(reading.status, "unknown")
        with self.assertRaises(ValueError):
            observe(2, 2, 40, 0, "unknown")

    def test_snapshot_publish_failure_is_logged_and_retried(self) -> None:
        agent = AgentBus.__new__(AgentBus)
        agent.config = RobotConfig("robot-01", (), "tcp/127.0.0.1:7447")
        agent._session = Mock()
        agent._snapshot_publish_failed = False
        agent._session.put.side_effect = zenoh.ZError("router unavailable")
        snapshot = BenchSnapshot(boot_id=1, snapshot_index=1)

        with self.assertLogs("redbot_swarm.bus", level="WARNING") as captured:
            agent.publish_snapshot(snapshot)
        self.assertIn(
            "Could not publish bench telemetry; will retry", captured.output[0]
        )
        self.assertTrue(agent._snapshot_publish_failed)

        agent._session.put.side_effect = None
        with self.assertLogs("redbot_swarm.bus", level="INFO") as captured:
            agent.publish_snapshot(snapshot)
        self.assertTrue(
            any(
                "Bench telemetry publication recovered" in line
                for line in captured.output
            )
        )
        self.assertFalse(agent._snapshot_publish_failed)


class ZenohIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.endpoint = f"tcp/127.0.0.1:{port}"
        self.router_config = zenoh.Config.from_json5(
            json.dumps(
                {
                    "mode": "router",
                    "listen": {"endpoints": [self.endpoint]},
                    "scouting": {"multicast": {"enabled": False}},
                }
            )
        )
        self.router = zenoh.open(self.router_config)
        self.addCleanup(lambda: self.router.close())
        self.store = ServerStore(Path(self.temp.name) / "bus.sqlite3")
        self.bridge = ServerBus(self.store, self.endpoint)
        self.addCleanup(lambda: self.bridge.close())
        self.agent = AgentBus(
            RobotConfig("robot-01", ("leds", "button", "front_range"), self.endpoint)
        )
        self.addCleanup(lambda: self.agent.__exit__(None, None, None))
        self.report = {
            "mode": "idle",
            "motion": {"status": "unknown"},
            "health": {"status": "unknown"},
            "sensors": {
                "button": {"pressed": False, "press_count": 3},
                "front_range_m": 0.234,
                "front_range_status": "ok",
            },
            "active_task_id": None,
        }

    def eventually(self, action, predicate, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            action()
            if predicate():
                return
            time.sleep(0.05)
        self.fail("Zenoh condition did not converge before timeout")

    # Verifies: AUD-004, AUD-005
    def test_audio_lease_and_frames_cross_the_bus(self) -> None:
        leases, talked, heard = [], [], []
        self.agent.open_audio(leases.append, talked.append)
        channel = self.bridge.open_audio("robot-01", heard.append)
        self.assertIsNone(self.bridge.open_audio("robot-01", heard.append))
        frame = b"\x01\x02" * (AUDIO_FRAME_BYTES // 2)
        self.eventually(channel.renew, lambda: True in leases)
        self.eventually(lambda: channel.talk(frame), lambda: frame in talked)
        self.eventually(lambda: self.agent.publish_audio(frame), lambda: frame in heard)
        channel.close()
        self.eventually(lambda: None, lambda: leases[-1] is False)
        reopened = self.bridge.open_audio("robot-01", heard.append)
        self.assertIsNotNone(reopened)
        reopened.close()

    def test_imu_uart_to_server_state_and_sensor_failure(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs):
                self.incoming = b""

            def read(self, size):
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

            def close(self):
                pass

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST")
        self.addCleanup(link.close)
        store = AgentStateStore(Path(self.temp.name) / "agent.sqlite3", "robot-01")
        robot = ZeroAgent("robot-01", store, 1.0, link, self.agent)
        link._port.incoming = encode_packet(
            UartPacket(
                0x83,
                1,
                struct.pack("<B6h", 0, 0, -8192, 16384, 131, -262, 0),
            )
        )
        link.read_frames()

        def imu_state():
            robots = self.store.list_robots(5)
            return robots[0]["sensors"].get("imu") if robots else None

        expected = {
            "status": "ok",
            "accel_g": {"x": 0.0, "y": -0.5, "z": 1.0},
            "gyro_dps": {"x": 1.0, "y": -2.0, "z": 0.0},
        }
        self.eventually(robot._report_state, lambda: imu_state() == expected)
        link._port.incoming = encode_packet(UartPacket(0x83, 2, bytes([1]) + bytes(12)))
        link.read_frames()
        self.eventually(robot._report_state, lambda: imu_state() == {"status": "error"})

    def test_uart_firmware_info_and_health_reach_server(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs):
                self.incoming = b""

            def read(self, size):
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

            def close(self):
                pass

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST")
        self.addCleanup(link.close)
        store = AgentStateStore(Path(self.temp.name) / "agent.sqlite3", "robot-01")
        robot = ZeroAgent("robot-01", store, 1.0, link, self.agent)

        def report_status() -> None:
            # Resend like the Pico's 1 Hz status so health never goes stale.
            link._port.incoming = encode_packet(
                UartPacket(0x81, 1, b"\x01\x02v0.2.0-1-g7b20b34")
            ) + encode_packet(
                UartPacket(
                    0x88,
                    2,
                    struct.pack(
                        "<6I8H",
                        5000,
                        20000,
                        18000,
                        0,
                        0,
                        0,
                        300,
                        150,
                        180,
                        260,
                        1,
                        10,
                        95,
                        4999,
                    ),
                )
            )
            link.read_frames()
            robot._report_state()

        def reported():
            robots = self.store.list_robots(5)
            return (
                (robots[0]["software"], robots[0]["health"]["status"])
                if robots
                else None
            )

        self.eventually(
            report_status,
            lambda: (
                reported()
                == (
                    {
                        "host_version": host_version(),
                        "firmware_version": "v0.2.0-1-g7b20b34",
                        "firmware_board": "pico2_w",
                    },
                    "ok",
                )
            ),
        )
        health = self.store.list_robots(5)[0]["health"]
        self.assertEqual(
            health["pico"]["tasks"]["imu"], {"stack_free_words": 260, "age_ms": 4999}
        )
        self.assertEqual(
            self.store.get_robot_info("robot-01")["software"]["firmware_board"],
            "pico2_w",
        )

    def test_uart_snapshot_reaches_zenoh_without_state_database_writes(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs):
                self.incoming = b""

            def read(self, size):
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

            def close(self):
                pass

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        received = []
        arrived = threading.Event()
        listener = open_bus(self.endpoint)
        self.addCleanup(listener.close)

        def receive(sample):
            message = decode_message(
                BenchSnapshot, sample.payload.to_bytes(), "robot-01"
            )
            if message.boot_id == 42:
                received.append(message)
            else:
                arrived.set()

        _subscriber = listener.declare_subscriber(
            robot_key("robot-01", "telemetry/bench"), receive
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST")
            self.addCleanup(link.close)
            link.set_snapshot_handler(self.agent.publish_snapshot)

            def send(boot_id, index, age):
                link._port.incoming += encode_packet(
                    UartPacket(
                        0x87,
                        index & 0xFF,
                        struct.pack(
                            "<IBBHIQIH", index * 20, 5, 0, 234, age, boot_id, index, 8
                        ),
                    )
                )
                link.read_frames()

            self.eventually(lambda: send(1, 0, 0), arrived.is_set)
            start = time.monotonic()
            for index in range(1, 51):
                time.sleep(max(0.0, start + (index - 1) * 0.02 - time.monotonic()))
                send(42, index, ((index - 1) % 5) * 20)
            send_rate = 49 / (time.monotonic() - start)
            self.assertGreaterEqual(send_rate, 47.5)
            self.assertLessEqual(send_rate, 52.5)
            self.eventually(lambda: None, lambda: len(received) == 50)
        self.assertEqual(
            [message.snapshot_index for message in received], list(range(1, 51))
        )
        monitor = SnapshotMonitor()
        for message in received:
            monitor.observe(message, time.monotonic())
        counts, _, _ = monitor.read()
        self.assertEqual(
            (counts.received, counts.gaps, counts.range_results), (50, 0, 10)
        )
        message = received[0]
        self.assertEqual(
            (message.boot_id, message.snapshot_index, message.uptime_ms), (42, 1, 20)
        )
        self.assertEqual(
            (message.range_status, message.range_mm, message.range_age_ms),
            ("ok", 234, 0),
        )
        self.assertTrue(message.front_bumper_pressed)
        self.assertTrue(message.button_pressed)
        self.assertEqual(message.button_count, 8)
        self.assertEqual(self.store.list_robots(5), [])

    # Verifies: COM-005
    def test_state_capabilities_and_led_targets_survive_restart(self) -> None:
        self.eventually(
            lambda: self.agent.report_state(self.report),
            lambda: (
                bool(self.store.list_robots(5))
                and self.store.get_robot_info("robot-01") is not None
            ),
        )
        robot = self.store.list_robots(5)[0]
        self.assertEqual(robot["sensors"], self.report["sensors"])
        self.assertEqual(
            self.store.get_robot_info("robot-01")["capabilities"],
            ["leds", "button", "front_range"],
        )
        target = {"left_a": 1, "left_b": 2, "right_a": 3, "right_b": 255}
        self.store.set_led_levels("robot-01", target)
        self.bridge.set_led_levels("robot-01", target)
        received = []

        def poll():
            levels = self.agent.poll_led_levels()
            if levels is not None:
                received.append(levels)

        self.eventually(poll, lambda: LedLevels(**target) in received)
        self.bridge.close()
        self.bridge = ServerBus(self.store, self.endpoint)
        self.agent.__exit__(None, None, None)
        self.agent = AgentBus(RobotConfig("robot-01", ("leds",), self.endpoint))
        received.clear()
        self.eventually(poll, lambda: LedLevels(**target) in received)

    def test_director_routes_snapshots_to_persisted_leds_and_expires(self) -> None:
        director = RangeLedDirector(
            "robot-01", self.endpoint, self.bridge.set_led_levels
        )
        self.addCleanup(director.close)
        sequence = 0

        def publish():
            nonlocal sequence
            sequence += 1
            message = BenchSnapshot(
                schema_version=SCHEMA_VERSION,
                robot_id="robot-01",
                boot_id=123,
                snapshot_index=sequence,
                uptime_ms=sequence * 100,
                range_status="ok",
                range_age_ms=0,
                range_mm=20,
            )
            self.agent._session.put(
                robot_key("robot-01", "telemetry/bench"),
                message.SerializeToString(),
            )

        bright = dict.fromkeys(("left_a", "left_b", "right_a", "right_b"), 255)
        self.eventually(
            publish, lambda: self.store.get_led_levels("robot-01") == bright
        )
        received = []

        def poll():
            levels = self.agent.poll_led_levels()
            if levels is not None:
                received.append(levels)

        self.eventually(poll, lambda: LedLevels(**bright) in received)
        dark = dict.fromkeys(bright, 0)
        self.eventually(
            lambda: None, lambda: self.store.get_led_levels("robot-01") == dark
        )
        self.eventually(poll, lambda: LedLevels(**dark) in received)

    # Verifies: COM-005
    def test_router_restart_recovers_state_publication(self) -> None:
        self.eventually(
            lambda: self.agent.report_state(self.report),
            lambda: bool(self.store.list_robots(5)),
        )
        self.router.close()
        self.router = zenoh.open(self.router_config)
        self.report["mode"] = "reconnected"
        self.eventually(
            lambda: self.agent.report_state(self.report),
            lambda: self.store.list_robots(5)[0]["mode"] == "reconnected",
        )

    def test_http_led_target_reaches_bus_and_capabilities_api(self) -> None:
        from fastapi.testclient import TestClient
        from redbot_swarm_server.app import create_app

        self.bridge.close()
        with TestClient(
            create_app(
                Path(self.temp.name) / "bus.sqlite3", zenoh_endpoint=self.endpoint
            )
        ) as client:
            self.eventually(
                lambda: self.agent.report_state(self.report),
                lambda: client.get("/api/robots/robot-01/info").status_code == 200,
            )
            self.assertEqual(
                client.get("/api/robots/robot-01/info").json()["capabilities"],
                ["leds", "button", "front_range"],
            )
            target = {"left_a": 1, "left_b": 2, "right_a": 3, "right_b": 255}
            response = client.put("/api/robots/robot-01/leds", json=target)
            self.assertEqual(response.status_code, 200)
            self.eventually(
                lambda: None,
                lambda: self.agent.take_led_levels() == LedLevels(**target),
            )

    # Verifies: TEL-008
    def test_teleop_velocity_command_crosses_the_bus(self) -> None:
        drive_agent = AgentBus(
            RobotConfig(
                "robot-01",
                ("drive_open_loop", "front_range", "front_drop_off"),
                self.endpoint,
                wheel_radius_m=0.03,
            )
        )
        self.addCleanup(lambda: drive_agent.__exit__(None, None, None))
        received = []
        self.eventually(
            lambda: self.bridge.publish_velocity("robot-01", 0.12, -0.5),
            lambda: (
                (sample := drive_agent.take_velocity_command()) is not None
                and (received.append(sample) or True)
            ),
        )
        self.assertAlmostEqual(received[-1].command.linear_m_s, 0.12)
        self.assertAlmostEqual(received[-1].command.angular_rad_s, -0.5)

    def test_camera_preview_command_and_frame_over_zenoh(self) -> None:
        from redbot.v1.robot_pb2 import CameraCommand
        from redbot_swarm.robot_config import CameraConfig

        camera_agent = AgentBus(
            RobotConfig("robot-01", ("camera",), self.endpoint, camera=CameraConfig())
        )
        self.addCleanup(lambda: camera_agent.__exit__(None, None, None))

        # Defaults flow from the stored command with zero = robot default.
        self.bridge.set_camera_command(
            "robot-01",
            {"enabled": True, "fps": 3, "width": None, "height": None, "quality": None},
        )
        taken: list = []

        def take_once() -> bool:
            command = camera_agent.take_camera_command()
            if command is not None:
                taken.append(command)
            return bool(taken)

        self.eventually(lambda: camera_agent.request_camera_command(), take_once)
        enabled, settings = taken[0]
        self.assertTrue(enabled)
        self.assertEqual(
            (settings.fps, settings.width, settings.height, settings.quality),
            (3, 640, 480, 75),
        )

        jpeg = b"\xff\xd8" + b"\x00" * 32 + b"\xff\xd9"
        # Republish until cached: like the real stream, a single frame can be
        # lost if it races subscription declaration on a cold router.
        self.eventually(
            lambda: camera_agent.publish_camera_frame(jpeg),
            lambda: (
                (frame := self.bridge.latest_camera_frame("robot-01")) is not None
                and frame.jpeg == jpeg
            ),
        )

        # Invalid frames are rejected by the publisher...
        with self.assertRaises(ValueError):
            camera_agent.publish_camera_frame(b"not a jpeg")

        # ...and a stop command clears the server cache. Re-issuing the stop
        # (idempotent) until the cache reads empty absorbs a frame that was
        # already in flight from the publish loop above, which can otherwise
        # land after a single clear and repopulate it.
        stop_command = {
            "enabled": False,
            "fps": None,
            "width": None,
            "height": None,
            "quality": None,
        }
        self.eventually(
            lambda: self.bridge.set_camera_command("robot-01", stop_command),
            lambda: self.bridge.latest_camera_frame("robot-01") is None,
        )
        taken.clear()
        self.eventually(
            lambda: camera_agent.request_camera_command(),
            lambda: take_once() and taken[-1][0] is False,
        )

        # Drain any duplicate recovery replies queued by the polling loop.
        while camera_agent.take_camera_command() is not None:
            pass

        # A malformed command from another publisher is discarded, not applied.
        camera_agent._session.put(
            "swarm/robot/robot-01/cmd/camera",
            CameraCommand(
                schema_version=1,
                robot_id="robot-01",
                enabled=True,
                fps=99,
            ).SerializeToString(),
            encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
        )
        time.sleep(0.3)
        # The malformed publish must not enable streaming. (A duplicate of
        # the earlier stop command may still be queued by the polling loop;
        # what matters is that nothing enabled arrives.)
        applied = []
        while (command := camera_agent.take_camera_command()) is not None:
            applied.append(command)
        self.assertTrue(all(not enabled for enabled, _ in applied))

    def poll_task_when_server_answers(self):
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                return self.agent.next_task()
            except BusUnavailableError:
                time.sleep(0.05)
        self.fail("server never answered the task poll")

    def test_task_is_claimed_and_progressed_over_the_bus_without_http(self) -> None:
        self.assertIsNone(self.poll_task_when_server_answers())
        parameters = {"zone": "north", "laps": 3, "nested": {"speed": 0.5}}
        created = self.store.create_task("robot-01", "patrol", parameters)

        task = self.agent.next_task()
        self.assertEqual(task, created)
        self.assertIsInstance(task["parameters"]["laps"], int)

        accepted = self.agent.update_task_status(
            created["task_id"], "accepted", 0.0, "accepted by agent"
        )
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual(accepted["message"], "accepted by agent")
        self.assertEqual(self.store.list_tasks("robot-01")[0]["status"], "accepted")
        self.assertIsNone(self.agent.next_task())

        self.report["active_task_id"] = created["task_id"]
        self.eventually(
            lambda: self.agent.report_state(self.report),
            lambda: (
                self.store.list_robots(5)[0]["active_task_id"] == created["task_id"]
            ),
        )
        running = self.agent.update_task_status(
            created["task_id"], "running", 0.5, None
        )
        self.assertEqual((running["status"], running["progress"]), ("running", 0.5))
        completed = self.agent.update_task_status(
            created["task_id"], "completed", None, None
        )
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["progress"], 0.5)
        self.assertEqual(completed["message"], "accepted by agent")
        self.assertIsNone(self.store.list_robots(5)[0]["active_task_id"])

    # Verifies: SAF-007
    def test_running_status_heartbeat_observes_server_cancellation(self) -> None:
        self.assertIsNone(self.poll_task_when_server_answers())
        created = self.store.create_task("robot-01", "forward_until_obstacle", {})
        task = self.agent.next_task()
        self.assertEqual(task["task_id"], created["task_id"])
        self.agent.update_task_status(created["task_id"], "accepted", 0.0, None)
        self.agent.update_task_status(created["task_id"], "running", 0.0, None)
        self.store.update_task_status(
            "robot-01",
            created["task_id"],
            "cancelled",
            None,
            "cancelled by operator",
        )

        response = self.agent.update_task_status(
            created["task_id"], "running", 0.0, None
        )

        self.assertEqual(response["status"], "cancelled")
        self.assertIsNone(self.store.list_robots(5)[0]["active_task_id"])

    def test_task_status_requests_are_rejected_without_changing_state(self) -> None:
        self.assertIsNone(self.poll_task_when_server_answers())
        created = self.store.create_task("robot-01", "patrol", {})
        for task_id, status, progress in (
            (created["task_id"], "completed", None),
            ("missing-task", "accepted", None),
            (created["task_id"], "accepted", 2.0),
            (created["task_id"], "queued", None),
        ):
            with self.subTest(task_id=task_id, status=status, progress=progress):
                with self.assertRaises(BusRejectedError):
                    self.agent.update_task_status(task_id, status, progress, None)
        self.assertEqual(self.store.list_tasks("robot-01")[0]["status"], "queued")

        spoofed = TaskStatusUpdate(
            schema_version=SCHEMA_VERSION,
            robot_id="other-robot",
            task_id=created["task_id"],
            status="accepted",
        )
        replies = list(
            self.agent._session.get(
                robot_key("robot-01", "task/status"),
                payload=spoofed.SerializeToString(),
                timeout=3.0,
            )
        )
        self.assertEqual(len(replies), 1)
        self.assertIsNone(replies[0].ok)
        self.assertEqual(self.store.list_tasks("robot-01")[0]["status"], "queued")

    def test_task_poll_without_a_server_is_unavailable(self) -> None:
        self.assertIsNone(self.poll_task_when_server_answers())
        self.bridge.close()
        with self.assertRaises(BusUnavailableError):
            self.agent.next_task()

    def test_task_poll_reports_a_server_store_failure(self) -> None:
        with patch.object(
            self.store, "next_task", side_effect=sqlite3.OperationalError("locked")
        ):
            with self.assertRaisesRegex(BusRejectedError, "retrieve the queued task"):
                self.agent.next_task()

    # Verifies: TASK-004
    def test_zero_agent_fails_unsupported_task_over_the_bus(self) -> None:
        self.store.create_task("robot-01", "patrol", {"zone": "north"})
        agent_store = AgentStateStore(
            Path(self.temp.name) / "agent.sqlite3", "robot-01"
        )
        uart = Mock(invalid_frames=0, decode_errors=0)
        zero_agent = ZeroAgent("robot-01", agent_store, 1.0, uart, self.agent)

        def step_when_server_answers() -> None:
            try:
                zero_agent.step()
            except AgentUnavailableError:
                pass

        self.eventually(
            step_when_server_answers,
            lambda: self.store.list_tasks("robot-01")[0]["status"] == "failed",
        )
        self.assertIsNone(agent_store.load_active_task())
        self.assertEqual(
            self.store.list_tasks("robot-01")[0]["message"],
            "unsupported task type: 'patrol'",
        )
        self.assertFalse(zero_agent.needs_acknowledgement)

    # Verifies: COM-003
    def test_state_decoder_preserves_absent_task_and_rejects_wrong_identity(
        self,
    ) -> None:
        message = RobotState(
            schema_version=SCHEMA_VERSION, robot_id="robot-01", mode="idle"
        )
        self.assertIsNone(state_report(message)["active_task_id"])
        self.eventually(
            lambda: self.agent.report_state(self.report),
            lambda: bool(self.store.list_robots(5)),
        )
        message.robot_id = "other-robot"
        with self.assertLogs("redbot_swarm_server.bus", level="WARNING") as logs:
            self.eventually(
                lambda: self.agent._session.put(
                    robot_key("robot-01", "state"),
                    message.SerializeToString(),
                    encoding=zenoh.Encoding.APPLICATION_PROTOBUF,
                ),
                lambda: bool(logs.output),
            )
        self.assertEqual(self.store.list_robots(5)[0]["mode"], "idle")
