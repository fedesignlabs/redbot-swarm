import threading
import time
import unittest

from redbot_swarm.camera import CameraError, CameraStream
from redbot_swarm.models import CameraSettings, is_valid_jpeg

SETTINGS = CameraSettings(fps=50, width=64, height=48, quality=75)
JPEG = b"\xff\xd8" + b"\x00" * 16 + b"\xff\xd9"


class FakeBackend:
    def __init__(self, frames=None, fail_open=False, fail_capture=False):
        self.frames = list(frames) if frames is not None else [JPEG]
        self.fail_open = fail_open
        self.fail_capture = fail_capture
        self.opened = None
        self.closed = False
        self.captures = 0

    def open(self, settings):
        if self.fail_open:
            raise CameraError("no camera")
        self.opened = settings

    def capture_jpeg(self):
        self.captures += 1
        if self.fail_capture:
            raise CameraError("capture failed")
        if len(self.frames) > 1:
            return self.frames.pop(0)
        return self.frames[0]

    def close(self):
        self.closed = True


def make_stream(backend, published, statuses):
    return CameraStream(
        lambda: backend,
        published.append,
        lambda status, error: statuses.append((status, error)),
    )


class CameraStreamTests(unittest.TestCase):
    def test_jpeg_validation_bounds(self) -> None:
        self.assertTrue(is_valid_jpeg(JPEG))
        self.assertFalse(is_valid_jpeg(b""))
        self.assertFalse(is_valid_jpeg(b"\xff\xd8\x00"))
        self.assertFalse(is_valid_jpeg(JPEG[:-2] + b"\x00\x00"))
        self.assertFalse(is_valid_jpeg(b"\xff\xd8" + b"\x00" * 300000 + b"\xff\xd9"))
        self.assertFalse(is_valid_jpeg("not bytes"))  # type: ignore[arg-type]

    def test_stream_publishes_and_stops(self) -> None:
        backend = FakeBackend()
        published: list[bytes] = []
        statuses: list = []
        stream = make_stream(backend, published, statuses)
        stream.configure(True, SETTINGS)
        self.assertTrue(stream.enabled)
        deadline = time.monotonic() + 2.0
        while len(published) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(len(published), 3)
        self.assertTrue(all(is_valid_jpeg(frame) for frame in published))
        self.assertIsNotNone(stream.latest_frame())
        stream.stop()
        self.assertFalse(stream.enabled)
        self.assertTrue(backend.closed)
        self.assertIn(("streaming", None), statuses)

    def test_open_failure_reports_error_without_thread(self) -> None:
        backend = FakeBackend(fail_open=True)
        statuses: list = []
        stream = make_stream(backend, [], statuses)
        stream.configure(True, SETTINGS)
        self.assertFalse(stream.enabled)
        self.assertEqual(statuses, [("error", "no camera")])

    def test_capture_failure_reports_error_and_stops(self) -> None:
        backend = FakeBackend(fail_capture=True)
        statuses: list = []
        stream = make_stream(backend, [], statuses)
        stream.configure(True, SETTINGS)
        deadline = time.monotonic() + 2.0
        while (
            time.monotonic() < deadline and ("error", "capture failed") not in statuses
        ):
            time.sleep(0.01)
        self.assertIn(("error", "capture failed"), statuses)
        self.assertFalse(stream.enabled)
        stream.stop()

    def test_disable_reports_disabled(self) -> None:
        backend = FakeBackend()
        statuses: list = []
        stream = make_stream(backend, [], statuses)
        stream.configure(False, SETTINGS)
        self.assertFalse(stream.enabled)
        self.assertEqual(statuses, [("disabled", None)])
        self.assertIsNone(backend.opened)

    def test_reconfigure_same_settings_is_noop(self) -> None:
        backend = FakeBackend()
        stream = make_stream(backend, [], [])
        stream.configure(True, SETTINGS)
        thread = stream._thread
        stream.configure(True, SETTINGS)
        self.assertIs(stream._thread, thread)
        stream.stop()

    def test_capture_runs_on_own_thread_and_stop_is_prompt(self) -> None:
        caller = threading.get_ident()
        backend = FakeBackend()
        published: list[bytes] = []
        capture_threads: list[int] = []

        original_capture = backend.capture_jpeg

        def capture() -> bytes:
            capture_threads.append(threading.get_ident())
            return original_capture()

        backend.capture_jpeg = capture  # type: ignore[method-assign]
        stream = CameraStream(lambda: backend, published.append, lambda s, e: None)
        stream.configure(True, SETTINGS)
        deadline = time.monotonic() + 2.0
        while not published and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(published)
        self.assertTrue(capture_threads)
        self.assertNotIn(caller, capture_threads)
        started = time.monotonic()
        stream.stop()
        self.assertLess(time.monotonic() - started, 2.0)
