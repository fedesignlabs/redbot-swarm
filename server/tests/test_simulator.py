import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

from redbot_swarm_server.simulator import (
    ServerUnavailableError,
    SimulatedRobot,
)


class SimulatedRobotTests(unittest.TestCase):
    def test_active_task_continues_offline_and_reports_after_reconnect(self) -> None:
        robot = SimulatedRobot(
            "http://localhost:8000",
            "sim-01",
            interval_seconds=0.1,
            task_duration_seconds=1.0,
        )
        robot.active_task = {"task_id": "task-1"}
        robot._last_task_id = "task-1"
        robot.task_started_at = 0.0
        robot.pending_status_updates.append(
            {
                "status": "accepted",
                "progress": 0.0,
                "message": "accepted",
            }
        )

        with (
            patch(
                "redbot_swarm_server.simulator.time.monotonic",
                return_value=0.5,
            ),
            patch(
                "redbot_swarm_server.simulator._request_json",
                side_effect=ServerUnavailableError("offline"),
            ),
            redirect_stderr(StringIO()),
            redirect_stdout(StringIO()),
        ):
            robot.step()

        self.assertIsNotNone(robot.active_task)
        self.assertEqual(robot.progress, 0.5)
        self.assertFalse(robot.connected)

        requests = []

        def online_request(
            base_url: str,
            path: str,
            *,
            method: str = "GET",
            body: dict[str, object] | None = None,
            token: str | None = None,
        ) -> dict[str, object]:
            requests.append((path, method, body))
            if path.endswith("/tasks/next"):
                return {"task": None}
            return {}

        with (
            patch(
                "redbot_swarm_server.simulator.time.monotonic",
                return_value=1.5,
            ),
            patch(
                "redbot_swarm_server.simulator._request_json",
                side_effect=online_request,
            ),
            redirect_stderr(StringIO()),
            redirect_stdout(StringIO()),
        ):
            robot.step()

        statuses = [
            body["status"]
            for path, method, body in requests
            if path.endswith("/status") and body is not None
        ]
        self.assertEqual(statuses, ["accepted", "running", "completed"])
        self.assertIsNone(robot.active_task)
        self.assertEqual(robot.pending_status_updates, [])
        self.assertTrue(robot.connected)


if __name__ == "__main__":
    unittest.main()
