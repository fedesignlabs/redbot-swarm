import threading
import time
import unittest
from array import array
from unittest.mock import Mock, patch

from redbot_swarm.audio import (
    AUDIO_FRAME_BYTES,
    FRAME_SAMPLES,
    MAX_QUEUED_FRAMES,
    MIC_GAIN,
    AudioSession,
    Speaker,
    SpeechDownmixer,
)
from redbot_swarm.microphones import CHUNK_BYTES


def square_chunk(amplitude: int, offset: int = 0) -> bytes:
    samples = array("i")
    for index in range(CHUNK_BYTES // 8):
        value = offset + (amplitude if index // 48 % 2 else -amplitude)
        samples.extend((value, value))
    return samples.tobytes()


def wait_until(condition) -> None:
    deadline = time.monotonic() + 5.0
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.01)


class SpeechDownmixerTests(unittest.TestCase):
    def test_downsamples_applies_gain_and_removes_offset(self) -> None:
        frame = array(
            "h",
            SpeechDownmixer().convert(square_chunk(100 * 65536, offset=500 * 65536)),
        )
        self.assertEqual(len(frame), FRAME_SAMPLES)
        self.assertAlmostEqual(max(frame), 100 * MIC_GAIN, delta=2)
        self.assertAlmostEqual(min(frame), -100 * MIC_GAIN, delta=2)

    def test_clips_loud_audio(self) -> None:
        frame = array("h", SpeechDownmixer().convert(square_chunk(2**30)))
        self.assertEqual((min(frame), max(frame)), (-32768, 32767))


class AudioSessionTests(unittest.TestCase):
    # Verifies: AUD-003, AUD-004
    def test_streams_only_while_lease_is_live(self) -> None:
        published: list[bytes] = []
        session = AudioSession(published.append, None)
        chunk = square_chunk(65536)
        with patch("redbot_swarm.audio.time.monotonic") as clock:
            clock.return_value = 100.0
            session.handle_capture(chunk)
            self.assertEqual(published, [])
            with self.assertLogs("redbot_swarm.audio", "WARNING"):
                session.renew(True)
            session.handle_capture(chunk)
            self.assertEqual([len(frame) for frame in published], [AUDIO_FRAME_BYTES])
            clock.return_value = 103.1
            session.handle_capture(chunk)
            self.assertEqual(len(published), 1)
            with self.assertLogs("redbot_swarm.audio", "WARNING"):
                session.renew(True)
            session.renew(False)
            session.handle_capture(chunk)
            self.assertEqual(len(published), 1)

    # Verifies: AUD-006
    def test_chimes_once_mutes_during_playback_and_ignores_talk_when_off(self) -> None:
        speaker = Mock(active=False)
        publish = Mock()
        session = AudioSession(publish, speaker)
        session.receive_talk(bytes(AUDIO_FRAME_BYTES))
        speaker.play.assert_not_called()
        with self.assertLogs("redbot_swarm.audio", "WARNING"):
            session.renew(True)
        chimes = speaker.play.call_count
        self.assertGreater(chimes, 0)
        session.renew(True)
        self.assertEqual(speaker.play.call_count, chimes)
        session.receive_talk(bytes(AUDIO_FRAME_BYTES))
        self.assertEqual(speaker.play.call_count, chimes + 1)
        speaker.active = True
        session.handle_capture(square_chunk(65536))
        publish.assert_not_called()


class SpeakerTests(unittest.TestCase):
    def test_plays_a_burst_and_releases_the_speaker(self) -> None:
        process = Mock()
        process.wait.return_value = 0
        lock = threading.Lock()
        speaker = Speaker(lock)
        with patch("redbot_swarm.audio.subprocess.Popen", return_value=process):
            speaker.start()
            try:
                speaker.play(b"one")
                speaker.play(b"two")
                self.assertTrue(speaker.active)
                wait_until(lambda: not speaker.active)
            finally:
                speaker.stop()
        self.assertEqual(
            [call.args[0] for call in process.stdin.write.call_args_list],
            [b"one", b"two"],
        )
        self.assertFalse(lock.locked())

    def test_playback_failure_is_logged_and_recovers(self) -> None:
        speaker = Speaker(threading.Lock())
        with (
            patch(
                "redbot_swarm.audio.subprocess.Popen",
                side_effect=FileNotFoundError("aplay"),
            ),
            self.assertLogs("redbot_swarm.audio", "WARNING"),
        ):
            speaker.start()
            try:
                speaker.play(b"one")
                wait_until(lambda: not speaker.active)
                self.assertTrue(speaker._thread.is_alive())
            finally:
                speaker.stop()

    def test_full_queue_drops_oldest_frames(self) -> None:
        speaker = Speaker(threading.Lock())
        for index in range(MAX_QUEUED_FRAMES + 2):
            speaker.play(bytes([index]))
        self.assertEqual(speaker._frames.qsize(), MAX_QUEUED_FRAMES)
        self.assertEqual(speaker._frames.get_nowait(), bytes([2]))


if __name__ == "__main__":
    unittest.main()
