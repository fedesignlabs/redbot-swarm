import logging
import math
import subprocess
import threading
import time
from array import array
from operator import mul
from typing import Any

from redbot_swarm.audio import FRAME_SECONDS, AudioSession

LOGGER = logging.getLogger(__name__)
SAMPLE_RATE_HZ = 48000
CHANNELS = 2
BYTES_PER_SAMPLE = 4
CHUNK_BYTES = round(SAMPLE_RATE_HZ * FRAME_SECONDS) * CHANNELS * BYTES_PER_SAMPLE
CHUNKS_PER_LEVEL = round(1.0 / FRAME_SECONDS)
FULL_SCALE_SINE_POWER = 2**62 / 2
# Every 8th frame is enough for an RMS estimate and keeps CPU use low on a Zero W.
FRAME_STEP = 8
STALE_AFTER_SECONDS = 5.0
RETRY_SECONDS = 30.0
STOP_TIMEOUT_SECONDS = 5.0


def channel_levels(chunk: bytes) -> tuple[float | None, float | None]:
    """Return left/right RMS levels in dBFS, or None for a channel with no signal."""
    samples = array("i", chunk)
    levels = []
    for channel in range(CHANNELS):
        values = samples[channel :: CHANNELS * FRAME_STEP]
        mean = sum(values) / len(values)
        # Subtracting the mean removes the microphone's DC offset.
        power = sum(map(mul, values, values)) / len(values) - mean * mean
        levels.append(
            round(10.0 * math.log10(power / FULL_SCALE_SINE_POWER), 1)
            if power > 0.0
            else None
        )
    return levels[0], levels[1]


class MicrophoneMonitor:
    """Measures stereo sound levels from ALSA on a dedicated thread."""

    def __init__(self, device: str, audio: AudioSession | None = None) -> None:
        self._audio = audio
        self._command = [
            "arecord",
            "-q",
            "-D",
            device,
            "-t",
            "raw",
            "-f",
            "S32_LE",
            "-c",
            str(CHANNELS),
            "-r",
            str(SAMPLE_RATE_HZ),
            "--buffer-time=400000",
            "--period-time=40000",
        ]
        self._stop = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._levels: tuple[float, float | None, float | None] | None = None
        self._error: str | None = None
        self._thread = threading.Thread(
            target=self._run, name="redbot-microphones", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        process = self._process
        if process is not None:
            process.terminate()
        self._thread.join(timeout=STOP_TIMEOUT_SECONDS)

    def report(self, now: float) -> dict[str, Any]:
        error, levels = self._error, self._levels
        if error is not None:
            return {"status": "error", "error": error[:256]}
        if levels is None:
            return {"status": "unknown"}
        measured_at, left, right = levels
        if now - measured_at > STALE_AFTER_SECONDS:
            return {"status": "stale"}
        report = {"status": "ok", "left_dbfs": left, "right_dbfs": right}
        if self._audio is not None and self._audio.live:
            report["streaming"] = True
        return report

    def _run(self) -> None:
        while not self._stop.is_set():
            error = self._capture()
            if self._stop.is_set():
                return
            self._error = error
            LOGGER.warning("Microphones unavailable: %s", error)
            self._stop.wait(RETRY_SECONDS)

    def _capture(self) -> str:
        try:
            process = subprocess.Popen(
                self._command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE
            )
        except OSError as exc:
            return f"could not start arecord: {exc}"
        self._process = process
        assert process.stdout is not None
        pending: list[bytes] = []
        with process.stdout:
            while not self._stop.is_set():
                chunk = process.stdout.read(CHUNK_BYTES)
                if len(chunk) < CHUNK_BYTES:
                    break
                if self._audio is not None:
                    self._audio.handle_capture(chunk)
                pending.append(chunk)
                if len(pending) == CHUNKS_PER_LEVEL:
                    self._levels = (
                        time.monotonic(),
                        *channel_levels(b"".join(pending)),
                    )
                    self._error = None
                    pending.clear()
        if self._stop.is_set():
            process.terminate()
        try:
            code = process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.kill()
            code = process.wait()
        return f"arecord exited with status {code}"
