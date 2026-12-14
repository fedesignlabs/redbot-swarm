import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import time
import unittest

BUS_INSTALLED = importlib.util.find_spec("zenoh") is not None
if BUS_INSTALLED:
    import zenoh
    from google.protobuf.message import DecodeError
    from redbot.v1.robot_pb2 import RobotState
    from redbot_swarm.bus import (
        AgentBus, MAX_MESSAGE_BYTES, SCHEMA_VERSION, decode_message,
        robot_key, state_report,
    )
    from redbot_swarm.models import LedLevels
    from redbot_swarm.robot_config import RobotConfig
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
