import io
import math
import threading
import time
import unittest
from array import array
from unittest.mock import Mock, patch

from redbot_swarm.microphones import (
    CHUNK_BYTES,
    SAMPLE_RATE_HZ,
    MicrophoneMonitor,
    channel_levels,
)


def stereo_chunk(
    left_amplitude: float, right_amplitude: float, offset: int = 0
) -> bytes:
    samples = array("i")
    for index in range(SAMPLE_RATE_HZ):
        wave = math.sin(2.0 * math.pi * 440.0 * index / SAMPLE_RATE_HZ)
        for amplitude in (left_amplitude, right_amplitude):
            samples.append(int(wave * amplitude * (2**31 - 1)) + offset)
    return samples.tobytes()


def wait_for_status(monitor: MicrophoneMonitor, status: str) -> dict:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        report = monitor.report(time.monotonic())
        if report["status"] == status:
            return report
        time.sleep(0.01)
    raise AssertionError(f"status {status!r} not reported")


class ChannelLevelTests(unittest.TestCase):
    # Verifies: AUD-001
    def test_keeps_left_and_right_separate(self) -> None:
        left, right = channel_levels(stereo_chunk(1.0, 0.1))
        self.assertAlmostEqual(left, 0.0, delta=0.1)
        self.assertAlmostEqual(right, -20.0, delta=0.1)

    def test_ignores_dc_offset(self) -> None:
        left, _ = channel_levels(stereo_chunk(0.01, 0.01, offset=50_000_000))
        self.assertAlmostEqual(left, -40.0, delta=0.1)

    def test_constant_channel_has_no_signal(self) -> None:
        left, right = channel_levels(stereo_chunk(0.1, 0.0))
        self.assertIsNotNone(left)
        self.assertIsNone(right)


class MicrophoneMonitorTests(unittest.TestCase):
    # Verifies: AUD-001, AUD-002
    def test_reports_levels_then_stale(self) -> None:
        released = threading.Event()
        audio = stereo_chunk(0.1, 0.01)
        chunks = [
            audio[start : start + CHUNK_BYTES]
            for start in range(0, len(audio), CHUNK_BYTES)
        ]
        session = Mock(live=True)

        def read(size: int) -> bytes:
            self.assertEqual(size, CHUNK_BYTES)
            if chunks:
                return chunks.pop(0)
            released.wait(5.0)
            return b""

        process = Mock()
        process.stdout = _Stdout(read)
        process.terminate.side_effect = released.set
        process.wait.return_value = 0
        with patch(
            "redbot_swarm.microphones.subprocess.Popen", return_value=process
        ) as popen:
            monitor = MicrophoneMonitor("plughw:1", session)
            self.assertEqual(monitor.report(0.0), {"status": "unknown"})
            monitor.start()
            try:
                report = wait_for_status(monitor, "ok")
                self.assertEqual(
                    monitor.report(time.monotonic() + 10.0), {"status": "stale"}
                )
            finally:
                monitor.stop()
        self.assertAlmostEqual(report["left_dbfs"], -20.0, delta=0.1)
        self.assertAlmostEqual(report["right_dbfs"], -40.0, delta=0.1)
        self.assertTrue(report["streaming"])
        self.assertEqual(session.handle_capture.call_count, 25)
        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("-D") + 1], "plughw:1")
        self.assertFalse(monitor._thread.is_alive())

    # Verifies: AUD-002
    def test_reports_missing_and_failed_arecord(self) -> None:
        failed = Mock(stdout=io.BytesIO(b""))
        failed.wait.return_value = 1
        for popen, message in (
            (Mock(side_effect=FileNotFoundError("arecord")), "could not start"),
            (Mock(return_value=failed), "status 1"),
        ):
            with (
                self.subTest(message=message),
                patch("redbot_swarm.microphones.subprocess.Popen", popen),
                self.assertLogs("redbot_swarm.microphones", "WARNING"),
            ):
                monitor = MicrophoneMonitor("plughw:1")
                monitor.start()
                try:
                    report = wait_for_status(monitor, "error")
                finally:
                    monitor.stop()
                self.assertIn(message, report["error"])


class _Stdout:
    def __init__(self, read) -> None:
        self.read = read

    def __enter__(self) -> "_Stdout":
        return self

    def __exit__(self, *_: object) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
