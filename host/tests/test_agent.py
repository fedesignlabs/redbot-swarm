import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from redbot_swarm.agent import (
    AgentStateStore,
    AgentUnavailableError,
    ZeroAgent,
)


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


if __name__ == "__main__":
    unittest.main()
