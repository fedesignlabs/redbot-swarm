import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from redbot_swarm.bus_errors import BusUnavailableError
from redbot_swarm_server.simulator import (
    SimulatedRobot,
)


class SimulatedRobotTests(unittest.TestCase):
    def test_active_task_continues_offline_and_reports_after_reconnect(self) -> None:
        bus = Mock()
        bus.update_task_status.side_effect = BusUnavailableError("offline")
        robot = SimulatedRobot(
            bus,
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
            redirect_stderr(StringIO()),
            redirect_stdout(StringIO()),
        ):
            robot.step()

        self.assertIsNotNone(robot.active_task)
        self.assertEqual(robot.progress, 0.5)
        self.assertFalse(robot.connected)

        bus.update_task_status.side_effect = None
        bus.update_task_status.return_value = {}
        bus.next_task.return_value = None
        with (
            patch(
                "redbot_swarm_server.simulator.time.monotonic",
                return_value=1.5,
            ),
            redirect_stderr(StringIO()),
            redirect_stdout(StringIO()),
        ):
            robot.step()

        statuses = [call.args[1] for call in bus.update_task_status.call_args_list[1:]]
        self.assertEqual(statuses, ["accepted", "running", "completed"])
        self.assertIsNone(robot.active_task)
        self.assertEqual(robot.pending_status_updates, [])
        self.assertTrue(robot.connected)

    def test_unavailable_task_poll_is_reported_as_disconnected(self) -> None:
        bus = Mock()
        bus.next_task.side_effect = BusUnavailableError("no server answered")
        robot = SimulatedRobot(
            bus,
            "sim-01",
            interval_seconds=0.1,
            task_duration_seconds=1.0,
        )
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            robot.step()
        self.assertFalse(robot.connected)
        bus.report_state.assert_called_once()

    def test_unavailable_state_publication_is_reported_as_disconnected(self) -> None:
        bus = Mock()
        bus.report_state.side_effect = BusUnavailableError("router disconnected")
        robot = SimulatedRobot(
            bus,
            "sim-01",
            interval_seconds=0.1,
            task_duration_seconds=1.0,
        )
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            robot.step()
        self.assertFalse(robot.connected)
        bus.next_task.assert_not_called()

    # Verifies: TEL-008
    def test_simulator_reports_teleop_twist_and_expires_it(self) -> None:
        from redbot_swarm.models import TwistCommand
        from redbot_swarm.remote.teleop import TeleopSample

        bus = Mock()
        bus.next_task.return_value = None
        robot = SimulatedRobot(
            bus,
            "sim-01",
            interval_seconds=0.1,
            task_duration_seconds=1.0,
        )
        bus.take_velocity_command.side_effect = [
            TeleopSample(TwistCommand(0.1, -0.5), 10.0),
            None,
        ]
        with patch("redbot_swarm_server.simulator.time.monotonic", return_value=10.0):
            robot.step()
        report = bus.report_state.call_args.args[0]
        self.assertEqual(report["mode"], "teleoperating")
        self.assertEqual(report["motion"]["linear_m_s"], 0.1)
        self.assertEqual(report["motion"]["angular_rad_s"], -0.5)

        with patch("redbot_swarm_server.simulator.time.monotonic", return_value=11.0):
            robot.step()
        report = bus.report_state.call_args.args[0]
        self.assertEqual(report["mode"], "idle")
        self.assertEqual(report["motion"]["linear_m_s"], 0.0)


if __name__ == "__main__":
    unittest.main()
