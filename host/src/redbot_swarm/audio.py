import logging
import math
import subprocess
import threading
import time
from array import array
from collections.abc import Callable
from queue import Empty, Full, Queue

LOGGER = logging.getLogger(__name__)
SPEECH_RATE_HZ = 16000
FRAME_SAMPLES = 640
FRAME_SECONDS = FRAME_SAMPLES / SPEECH_RATE_HZ
AUDIO_FRAME_BYTES = FRAME_SAMPLES * 2
SESSION_LEASE_SECONDS = 3.0
# Speech is about -55 dBFS at these microphones, so lift it by 24 dB.
MIC_GAIN = 16
# Six 32-bit samples (three stereo frames) become one 16-bit sample.
DOWNMIX_DIVISOR = 6 * 65536 // MIC_GAIN
PLAYBACK_IDLE_SECONDS = 0.3
MAX_QUEUED_FRAMES = 10


def chime_frames() -> list[bytes]:
    samples = array(
        "h",
        (
            int(6000 * math.sin(2.0 * math.pi * 880.0 * index / SPEECH_RATE_HZ))
            for index in range(FRAME_SAMPLES * 5)
        ),
    ).tobytes()
    return [
        samples[start : start + AUDIO_FRAME_BYTES]
        for start in range(0, len(samples), AUDIO_FRAME_BYTES)
    ]


class SpeechDownmixer:
    """Converts 48 kHz stereo S32 chunks to 16 kHz mono S16 frames."""

    def __init__(self) -> None:
        self._offset: float | None = None

    def convert(self, chunk: bytes) -> bytes:
        samples = array("i", chunk)
        sums = [
            a + b + c + d + e + f
            for a, b, c, d, e, f in zip(
                *(samples[start::6] for start in range(6)), strict=False
            )
        ]
        mean = sum(sums) / len(sums)
        # A slow average removes DC offset without steps between frames.
        self._offset = (
            mean
            if self._offset is None
            else self._offset + 0.05 * (mean - self._offset)
        )
        offset = int(self._offset)
        return array(
            "h",
            [
                value
                if -32768 <= (value := (total - offset) // DOWNMIX_DIVISOR) <= 32767
                else (32767 if value > 0 else -32768)
                for total in sums
            ],
        ).tobytes()


class Speaker:
    """Plays speech frames through the default ALSA output on its own thread."""

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self._frames: Queue[bytes] = Queue(maxsize=MAX_QUEUED_FRAMES)
        self._active = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="redbot-speaker", daemon=True
        )

    @property
    def active(self) -> bool:
        return self._active.is_set()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)

    def play(self, frame: bytes) -> None:
        self._active.set()
        while True:
            try:
                self._frames.put_nowait(frame)
                return
            except Full:
                # Dropping the oldest audio keeps the delay bounded.
                try:
                    self._frames.get_nowait()
                except Empty:
                    pass

    def _next_frame(self) -> bytes | None:
        try:
            return self._frames.get(timeout=PLAYBACK_IDLE_SECONDS)
        except Empty:
            return None

    def _run(self) -> None:
        while not self._stop.is_set():
            frame = self._next_frame()
            if frame is None:
                continue
            self._active.set()
            try:
                with self._lock:
                    self._play_burst(frame)
            except (OSError, subprocess.SubprocessError) as exc:
                LOGGER.warning("Speaker playback failed: %s", exc)
                # Discard the rest of this burst instead of retrying every frame.
                while not self._stop.is_set() and self._next_frame() is not None:
                    pass
            finally:
                self._active.clear()

    def _play_burst(self, frame: bytes | None) -> None:
        process = subprocess.Popen(
            [
                "aplay",
                "-q",
                "-t",
                "raw",
                "-f",
                "S16_LE",
                "-c",
                "1",
                "-r",
                str(SPEECH_RATE_HZ),
                "--buffer-time=200000",
                "--period-time=40000",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            bufsize=0,
            # The default 64 KiB pipe would hide two seconds of delay.
            pipesize=4096,
        )
        assert process.stdin is not None
        try:
            while frame is not None and not self._stop.is_set():
                process.stdin.write(frame)
                frame = self._next_frame()
            process.stdin.close()
            code = process.wait(timeout=2.0)
        except BaseException:
            process.kill()
            process.wait()
            raise
        if code != 0:
            raise OSError(f"aplay exited with status {code}")


class AudioSession:
    """Streams microphone audio only while the server keeps renewing the lease."""

    def __init__(
        self, publish: Callable[[bytes], None], speaker: Speaker | None
    ) -> None:
        self._publish = publish
        self._speaker = speaker
        self._downmixer = SpeechDownmixer()
        self._live_until = 0.0

    @property
    def live(self) -> bool:
        return time.monotonic() < self._live_until

    def renew(self, active: bool) -> None:
        starting = active and not self.live
        self._live_until = time.monotonic() + SESSION_LEASE_SECONDS if active else 0.0
        if starting:
            LOGGER.warning("Live audio session started")
            if self._speaker is not None:
                for frame in chime_frames():
                    self._speaker.play(frame)

    def receive_talk(self, frame: bytes) -> None:
        if self.live and self._speaker is not None:
            self._speaker.play(frame)

    def handle_capture(self, chunk: bytes) -> None:
        # Muting during playback stops the operator hearing their own voice.
        if self.live and not (self._speaker is not None and self._speaker.active):
            self._publish(self._downmixer.convert(chunk))
