import importlib.util
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

BUS_INSTALLED = importlib.util.find_spec("zenoh") is not None
if BUS_INSTALLED:
    import zenoh
    from google.protobuf.message import DecodeError
    from redbot.v1.robot_pb2 import BenchSnapshot, RobotState
    from redbot_swarm.bus import (
        AgentBus, MAX_MESSAGE_BYTES, SCHEMA_VERSION, decode_message,
        open_bus, robot_key, state_report,
    )
    from redbot_swarm.models import LedLevels
    from redbot_swarm.protocol import UartPacket, encode_packet
    from redbot_swarm.robot_config import RobotConfig
    from redbot_swarm.telemetry_monitor import SnapshotMonitor
    from redbot_swarm.uart import PicoUartLink
    from redbot_swarm_server.bus import ServerBus
    from redbot_swarm_server.store import ServerStore


@unittest.skipUnless(BUS_INSTALLED, "requires host[bus]")
class BusContractTests(unittest.TestCase):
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
                schema_version=SCHEMA_VERSION, robot_id="robot-01",
                boot_id=boot, snapshot_index=index, uptime_ms=uptime,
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
        self.assertEqual((counts.out_of_order, counts.restarts, counts.range_results),
                         (1, 1, 2))
        self.assertEqual(reading.status, "unknown")
        with self.assertRaises(ValueError):
            observe(2, 2, 40, 0, "unknown")


@unittest.skipUnless(BUS_INSTALLED, "requires host[bus]")
class ZenohIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.endpoint = f"tcp/127.0.0.1:{port}"
        self.router_config = zenoh.Config.from_json5(json.dumps({
            "mode": "router",
            "listen": {"endpoints": [self.endpoint]},
            "scouting": {"multicast": {"enabled": False}},
        }))
        self.router = zenoh.open(self.router_config)
        self.addCleanup(lambda: self.router.close())
        self.store = ServerStore(Path(self.temp.name) / "bus.sqlite3")
        self.bridge = ServerBus(self.store, self.endpoint)
        self.addCleanup(lambda: self.bridge.close())
        self.agent = AgentBus(RobotConfig(
            "robot-01", ("leds", "button", "front_range"), self.endpoint
        ))
        self.addCleanup(lambda: self.agent.__exit__(None, None, None))
        self.report = {
            "mode": "idle", "motion": {"status": "unknown"},
            "health": {"status": "unknown"},
            "sensors": {
                "button": {"pressed": False, "press_count": 3},
                "front_range_m": 0.234, "front_range_status": "ok",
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
            Serial=FakeSerialPort, SerialException=OSError,
            EIGHTBITS=8, PARITY_NONE="N", STOPBITS_ONE=1,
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

        subscriber = listener.declare_subscriber(
            robot_key("robot-01", "telemetry/bench"), receive
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST", protocol="binary")
            self.addCleanup(link.close)
            link.set_snapshot_handler(self.agent.publish_snapshot)

            def send(boot_id, index, age):
                link._port.incoming += encode_packet(UartPacket(
                    0x87, index & 0xFF,
                    struct.pack("<IBBHIQIH", index * 20, 5, 0, 234, age,
                                boot_id, index, 8),
                ))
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
        self.assertEqual([message.snapshot_index for message in received], list(range(1, 51)))
        monitor = SnapshotMonitor()
        for message in received:
            monitor.observe(message, time.monotonic())
        counts, _, _ = monitor.read()
        self.assertEqual((counts.received, counts.gaps, counts.range_results), (50, 0, 10))
        message = received[0]
        self.assertEqual((message.boot_id, message.snapshot_index, message.uptime_ms),
                         (42, 1, 20))
        self.assertEqual((message.range_status, message.range_mm, message.range_age_ms),
                         ("ok", 234, 0))
        self.assertTrue(message.front_bumper_pressed)
        self.assertTrue(message.button_pressed)
        self.assertEqual(message.button_count, 8)
        self.assertEqual(self.store.list_robots(5), [])

    def test_state_capabilities_and_led_targets_survive_restart(self) -> None:
        self.eventually(
            lambda: self.agent.report_state(self.report),
            lambda: bool(self.store.list_robots(5)) and
            self.store.get_robot_info("robot-01") is not None,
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
        with TestClient(create_app(
            Path(self.temp.name) / "bus.sqlite3", zenoh_endpoint=self.endpoint
        )) as client:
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

    def test_state_decoder_preserves_absent_task_and_rejects_wrong_identity(self) -> None:
        message = RobotState(schema_version=SCHEMA_VERSION, robot_id="robot-01", mode="idle")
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
