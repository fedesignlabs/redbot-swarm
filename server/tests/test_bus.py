import importlib.util
import json
from pathlib import Path
import sqlite3
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

BUS_INSTALLED = importlib.util.find_spec("zenoh") is not None
if BUS_INSTALLED:
    import zenoh
    from google.protobuf.message import DecodeError
    from redbot.v1.robot_pb2 import RobotState, TaskStatusUpdate
    from redbot_swarm.agent import AgentStateStore, AgentUnavailableError, ZeroAgent
    from redbot_swarm.bus import (
        AgentBus, MAX_MESSAGE_BYTES, SCHEMA_VERSION, decode_message,
        robot_key, state_report,
    )
    from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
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
            lambda: self.store.list_robots(5)[0]["active_task_id"] == created["task_id"],
        )
        running = self.agent.update_task_status(created["task_id"], "running", 0.5, None)
        self.assertEqual((running["status"], running["progress"]), ("running", 0.5))
        completed = self.agent.update_task_status(created["task_id"], "completed", None, None)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["progress"], 0.5)
        self.assertEqual(completed["message"], "accepted by agent")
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
            schema_version=SCHEMA_VERSION, robot_id="other-robot",
            task_id=created["task_id"], status="accepted",
        )
        replies = list(self.agent._session.get(
            robot_key("robot-01", "task/status"),
            payload=spoofed.SerializeToString(), timeout=3.0,
        ))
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

    def test_zero_agent_accepts_a_task_over_the_bus_without_url_or_token(self) -> None:
        created = self.store.create_task("robot-01", "patrol", {"zone": "north"})
        agent_store = AgentStateStore(Path(self.temp.name) / "agent.sqlite3", "robot-01")
        zero_agent = ZeroAgent(None, "robot-01", None, agent_store, 1.0, bus=self.agent)

        def step_when_server_answers() -> None:
            try:
                zero_agent.step()
            except AgentUnavailableError:
                pass

        self.eventually(
            step_when_server_answers,
            lambda: self.store.list_tasks("robot-01")[0]["status"] == "accepted",
        )
        self.assertEqual(agent_store.load_active_task()["task_id"], created["task_id"])
        self.assertFalse(zero_agent.needs_acknowledgement)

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
