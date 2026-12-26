import subprocess
import threading
import unittest
from unittest.mock import patch

from redbot_swarm.task_audio import TaskAnnouncer, TaskAnnouncementError


class TaskAnnouncerTests(unittest.TestCase):
    def test_speaks_a_readable_task_name(self) -> None:
        with (
            patch(
                "redbot_swarm.task_audio.shutil.which",
                return_value="/usr/bin/espeak-ng",
            ),
            patch("redbot_swarm.task_audio.subprocess.run") as run,
        ):
            announcer = TaskAnnouncer()
            announcer.announce_started("forward_until_obstacle")

        run.assert_called_once_with(
            [
                "/usr/bin/espeak-ng",
                "Starting task: forward until obstacle",
            ],
            check=True,
            timeout=15,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_requires_espeak_ng(self) -> None:
        with patch("redbot_swarm.task_audio.shutil.which", return_value=None):
            with self.assertRaisesRegex(TaskAnnouncementError, "require.*espeak-ng"):
                TaskAnnouncer()

    def test_skips_announcement_while_speaker_is_in_use(self) -> None:
        lock = threading.Lock()
        with (
            patch("redbot_swarm.task_audio.shutil.which", return_value="espeak-ng"),
            patch("redbot_swarm.task_audio.subprocess.run") as run,
        ):
            announcer = TaskAnnouncer(lock)
            with lock, self.assertRaisesRegex(TaskAnnouncementError, "in use"):
                announcer.announce_started("patrol")
            run.assert_not_called()
            announcer.announce_started("patrol")
            run.assert_called_once()
        self.assertFalse(lock.locked())

    def test_reports_speech_process_failure(self) -> None:
        with (
            patch(
                "redbot_swarm.task_audio.shutil.which",
                return_value="/usr/bin/espeak-ng",
            ),
            patch(
                "redbot_swarm.task_audio.subprocess.run",
                side_effect=subprocess.CalledProcessError(
                    1, "espeak-ng", stderr="audio device unavailable"
                ),
            ),
        ):
            announcer = TaskAnnouncer()
            with self.assertRaisesRegex(
                TaskAnnouncementError, "audio device unavailable"
            ):
                announcer.announce_started("forward_until_obstacle")


if __name__ == "__main__":
    unittest.main()
