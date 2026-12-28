import sqlite3
import types
import unittest
from unittest.mock import Mock, patch

from redbot.v1.robot_pb2 import BenchSnapshot
from redbot_swarm.bus import SCHEMA_VERSION
from redbot_swarm_server.director import RangeLedDirector, range_brightness


class DirectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = Mock()
        self.output = Mock()
        self.bus_patch = patch(
            "redbot_swarm_server.director.open_bus", return_value=self.session
        )
        self.thread_patch = patch("redbot_swarm_server.director.threading.Thread")
        self.clock_patch = patch(
            "redbot_swarm_server.director.time.monotonic", return_value=100.0
        )
        self.clock = self.clock_patch.start()
        self.bus_patch.start()
        self.thread_patch.start()
        self.addCleanup(self.clock_patch.stop)
        self.addCleanup(self.bus_patch.stop)
        self.addCleanup(self.thread_patch.stop)
        self.director = RangeLedDirector("robot-01", "unused", self.output)
        self.addCleanup(self.director.close)

    def receive(self, index, uptime, age=0, distance=1010, status="ok", boot=1):
        message = BenchSnapshot(
            schema_version=SCHEMA_VERSION,
            robot_id="robot-01",
            boot_id=boot,
            snapshot_index=index,
            uptime_ms=uptime,
            range_status=status,
        )
        if status != "unknown":
            message.range_age_ms = age
        if status == "ok":
            message.range_mm = distance
        self.director._receive(
            types.SimpleNamespace(
                payload=types.SimpleNamespace(to_bytes=message.SerializeToString)
            )
        )

    def test_mapping_and_fresh_sample_deduplication(self):
        self.assertEqual(
            [range_brightness(x) for x in (20, 1010, 2000, 4000)], [255, 128, 0, 0]
        )
        self.receive(1, 100, distance=20)
        self.output.assert_called_once_with(
            "robot-01", dict.fromkeys(("left_a", "left_b", "right_a", "right_b"), 255)
        )
        self.receive(2, 120, age=20, distance=20)
        self.receive(1, 100, distance=20)
        self.assertEqual(self.output.call_count, 1)
        self.receive(3, 200, distance=2000)
        self.assertEqual(self.output.call_args.args[1]["left_a"], 0)

    def test_stale_and_invalid_readings_turn_off_and_recover(self):
        self.receive(1, 100, age=400, distance=20)
        self.clock.return_value = 100.61
        self.director._check()
        self.assertEqual(self.output.call_args.args[1]["left_a"], 0)
        count = self.output.call_count
        self.receive(2, 120, age=420, distance=20)
        self.assertEqual(self.output.call_count, count)
        self.receive(3, 200, distance=20)
        self.assertEqual(self.output.call_args.args[1]["left_a"], 255)
        self.receive(4, 300, status="timeout")
        self.assertEqual(self.output.call_args.args[1]["left_a"], 0)
        count = self.output.call_count
        self.receive(5, 320, age=20, status="timeout")
        self.assertEqual(self.output.call_count, count)
        self.receive(6, 400, age=1000, distance=20)
        self.assertEqual(self.output.call_count, count)

    def test_failed_publication_is_retried_and_expired_target_is_not_replayed(self):
        self.output.side_effect = [sqlite3.OperationalError("busy"), None]
        with self.assertLogs("redbot_swarm_server.director", level="ERROR"):
            self.receive(1, 100, distance=20)
        self.clock.return_value = 101.1
        self.director._check()
        self.assertEqual(self.output.call_count, 2)
        self.assertEqual(self.output.call_args.args[1]["left_a"], 0)
        self.output.side_effect = None

    def test_failed_publication_retries_while_reading_is_fresh(self):
        self.output.side_effect = [sqlite3.OperationalError("busy"), None]
        with self.assertLogs("redbot_swarm_server.director", level="ERROR"):
            self.receive(1, 100, distance=20)
        self.clock.return_value = 100.1
        self.director._check()
        self.assertEqual(self.output.call_args.args[1]["left_a"], 255)
        self.output.side_effect = None

    def test_invalid_or_other_robot_snapshot_does_not_command_leds(self):
        message = BenchSnapshot(
            schema_version=SCHEMA_VERSION,
            robot_id="other",
            range_status="ok",
            range_age_ms=0,
            range_mm=20,
        )
        sample = types.SimpleNamespace(
            payload=types.SimpleNamespace(to_bytes=message.SerializeToString)
        )
        with self.assertLogs("redbot_swarm_server.director", level="WARNING"):
            self.director._receive(sample)
        self.output.assert_not_called()

    def test_close_reports_failure_to_send_off(self):
        self.output.side_effect = sqlite3.OperationalError("locked")
        with self.assertLogs("redbot_swarm_server.director", level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "LED off"):
                self.director.close()
        self.output.side_effect = None

    def test_status_reports_worker_and_publication_failures(self):
        self.director._thread.is_alive.return_value = True
        self.output.side_effect = sqlite3.OperationalError("locked")
        with self.assertLogs("redbot_swarm_server.director", level="ERROR"):
            self.receive(1, 100, distance=20)
        self.assertEqual(self.director.status(), {"status": "error", "error": "locked"})
        self.output.side_effect = None
        self.director._check()
        self.assertEqual(self.director.status(), {"status": "active", "error": None})
        self.director._thread.is_alive.return_value = False
        self.assertEqual(self.director.status()["status"], "error")


if __name__ == "__main__":
    unittest.main()
