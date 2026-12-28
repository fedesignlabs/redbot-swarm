import logging
import time
from collections.abc import Callable
from threading import Event, Thread
from typing import Any, Protocol

from redbot_swarm.models import CameraSettings, is_valid_jpeg

LOGGER = logging.getLogger(__name__)
STOP_TIMEOUT_SECONDS = 5.0


class CameraError(Exception):
    pass


class CaptureBackend(Protocol):
    def open(self, settings: CameraSettings) -> None: ...
    def capture_jpeg(self) -> bytes: ...
    def close(self) -> None: ...


class Picamera2Backend:
    """Picamera2 stills captured to arrays and JPEG-encoded with Pillow.

    This is the capture path from Picamera2's documented preview examples.
    ``capture_array`` blocks until a frame completes; the stream thread owns
    the camera, so the agent's UART loop never waits on it.
    """

    def __init__(self) -> None:
        self._camera = None
        self._quality = 75

    def open(self, settings: CameraSettings) -> None:
        try:
            from picamera2 import Picamera2
        except ImportError as exc:
            raise CameraError(
                "camera capture requires Picamera2; install python3-picamera2 "
                "on the Raspberry Pi OS host image"
            ) from exc
        camera = Picamera2()
        try:
            config = camera.create_still_configuration(
                main={"size": (settings.width, settings.height)}
            )
            camera.configure(config)
            camera.start()
            # Warm up the sensor/AEC so the first preview frame is exposed.
            camera.capture_array()
        except Exception as exc:
            try:
                camera.close()
            except Exception:
                pass
            raise CameraError(f"could not open camera: {exc}") from exc
        self._camera = camera
        self._quality = settings.quality

    def capture_jpeg(self) -> bytes:
        camera = self._camera
        if camera is None:
            raise CameraError("camera is not open")
        try:
            import io

            from PIL import Image

            image = Image.fromarray(camera.capture_array())
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=self._quality)
            return buffer.getvalue()
        except ImportError as exc:
            raise CameraError(
                "camera JPEG encoding requires Pillow; install python3-pil "
                "on the Raspberry Pi OS host image"
            ) from exc
        except CameraError:
            raise
        except Exception as exc:
            raise CameraError(f"camera capture failed: {exc}") from exc

    def close(self) -> None:
        camera, self._camera = self._camera, None
        if camera is None:
            return
        try:
            camera.stop()
        except Exception:
            pass
        try:
            camera.close()
        except Exception:
            pass


class CameraStream:
    """Publishes JPEG frames from a capture thread.

    The thread never calls into the agent's UART service loop: frames are
    handed off through a non-blocking latest-only slot, and a slow consumer
    drops frames instead of blocking capture. Failures are reported through
    ``on_status`` and degrade the stream without raising into the agent.
    """

    def __init__(
        self,
        backend_factory: Callable[[], CaptureBackend],
        publish: Callable[[bytes], None],
        on_status: Callable[[str, str | None], None],
        *,
        thread_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._backend_factory = backend_factory
        self._publish = publish
        self._on_status = on_status
        self._thread_factory = thread_factory
        self._settings: CameraSettings | None = None
        self._backend: CaptureBackend | None = None
        # The default is a threading.Thread; tests may inject a stand-in.
        self._thread: Any = None
        self._stop: Event | None = None
        self._latest: bytes | None = None
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def configure(self, enabled: bool, settings: CameraSettings) -> None:
        if enabled and self._enabled and self._settings == settings:
            return
        self.stop()
        if not enabled:
            self._settings = settings
            self._on_status("disabled", None)
            return
        self._settings = settings
        backend = self._backend_factory()
        try:
            backend.open(settings)
        except CameraError as exc:
            self._on_status("error", str(exc))
            LOGGER.warning("Camera unavailable: %s", exc)
            return
        except Exception as exc:  # backend bugs must not kill the agent
            self._on_status("error", str(exc))
            LOGGER.warning("Camera unavailable: %s", exc)
            return
        self._backend = backend
        self._stop = Event()
        factory = self._thread_factory or Thread
        self._thread = factory(
            target=self._run,
            kwargs={"backend": backend, "settings": settings, "stop": self._stop},
            name="redbot-camera",
            daemon=True,
        )
        self._enabled = True
        self._thread.start()
        self._on_status("streaming", None)

    def _run(self, backend: CaptureBackend, settings: CameraSettings, stop) -> None:
        interval = 1.0 / settings.fps
        next_frame_at = time.monotonic()
        while not stop.is_set():
            frame_start = time.monotonic()
            try:
                jpeg = backend.capture_jpeg()
            except Exception as exc:
                LOGGER.warning("Camera capture failed, stopping stream: %s", exc)
                self._enabled = False
                self._on_status("error", str(exc))
                return
            if not is_valid_jpeg(jpeg):
                LOGGER.warning("Camera produced an invalid JPEG, stopping stream")
                self._enabled = False
                self._on_status("error", "invalid JPEG frame")
                return
            self._latest = jpeg
            try:
                self._publish(jpeg)
            except Exception as exc:
                LOGGER.warning("Camera frame publication failed: %s", exc)
            next_frame_at = max(next_frame_at + interval, frame_start + interval)
            remaining = next_frame_at - time.monotonic()
            if remaining > 0:
                stop.wait(remaining)

    def latest_frame(self) -> bytes | None:
        return self._latest

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        stop, self._stop = self._stop, None
        backend, self._backend = self._backend, None
        self._enabled = False
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=STOP_TIMEOUT_SECONDS)
        if backend is not None:
            try:
                backend.close()
            except Exception as exc:
                LOGGER.warning("Camera close failed: %s", exc)
