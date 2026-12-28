import logging
import sqlite3
import threading
import time
from collections.abc import Callable

import zenoh
from google.protobuf.message import DecodeError
from redbot.v1.robot_pb2 import BenchSnapshot
from redbot_swarm.bus import decode_message, open_bus, robot_key
from redbot_swarm.telemetry_monitor import SnapshotMonitor

LOGGER = logging.getLogger(__name__)
STALE_SECONDS = 1.0
NEAR_MM = 20
FAR_MM = 2000
DIRECTOR_ID = "range_to_led"


def range_brightness(distance_mm: int) -> int:
    distance_mm = min(FAR_MM, max(NEAR_MM, distance_mm))
    return round(255 * (FAR_MM - distance_mm) / (FAR_MM - NEAR_MM))


class RangeLedDirector:
    def __init__(
        self,
        robot_id: str,
        endpoint: str,
        set_led_levels: Callable[[str, dict[str, int]], None],
    ) -> None:
        key = robot_key(robot_id, "telemetry/bench")
        self.robot_id = robot_id
        self._set_led_levels = set_led_levels
        self._monitor = SnapshotMonitor()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last_sample: tuple[int, int] | None = None
        self._deadline: float | None = None
        self._off_requested = True
        self._state = "waiting"
        self._last_error: str | None = None
        self._pending: tuple[int, float, int | None, int | None, int | None] | None = (
            0,
            time.monotonic(),
            None,
            None,
            None,
        )
        self._session = open_bus(endpoint)
        try:
            self._subscriber = self._session.declare_subscriber(key, self._receive)
        except zenoh.ZError:
            self._session.close()
            raise
        self._thread = threading.Thread(target=self._run, name="range-led-director")
        self._thread.start()
        print(
            f"Range-to-LED director enabled for {robot_id}; waiting for range.",
            flush=True,
        )

    def _receive(self, sample: zenoh.Sample) -> None:
        received = time.monotonic()
        try:
            message = decode_message(
                BenchSnapshot, sample.payload.to_bytes(), self.robot_id
            )
            with self._lock:
                before, _, _ = self._monitor.read()
                self._monitor.observe(message, received)
                after, _, _ = self._monitor.read()
                if (
                    after.duplicates != before.duplicates
                    or after.out_of_order != before.out_of_order
                ):
                    return
                if message.range_status == "unknown":
                    self._invalidate(received, "range unknown")
                    return
                sample_id = (
                    message.boot_id,
                    (message.uptime_ms - message.range_age_ms) & 0xFFFFFFFF,
                )
                if sample_id == self._last_sample:
                    return
                self._last_sample = sample_id
                age = message.range_age_ms
                deadline = received + STALE_SECONDS - age / 1000.0
                if message.range_status != "ok" or time.monotonic() >= deadline:
                    self._invalidate(received, f"range {message.range_status} or stale")
                    return
                self._deadline = deadline
                self._off_requested = False
                self._state = "active"
                self._pending = (
                    range_brightness(message.range_mm),
                    received,
                    age,
                    message.range_mm,
                    message.snapshot_index,
                )
                self._flush()
        except (DecodeError, ValueError) as exc:
            LOGGER.warning(
                "Discarded invalid director snapshot for %s: %s", self.robot_id, exc
            )

    def _invalidate(self, now: float, reason: str) -> None:
        self._state = "stale"
        if not self._off_requested:
            LOGGER.warning(
                "Director turning LEDs off for %s: %s", self.robot_id, reason
            )
            self._pending = (0, now, None, None, None)
            self._off_requested = True
        self._deadline = None
        self._flush()

    def _flush(self) -> None:
        if self._pending is None:
            return
        brightness, received, age, distance, index = self._pending
        levels = dict.fromkeys(("left_a", "left_b", "right_a", "right_b"), brightness)
        try:
            self._set_led_levels(self.robot_id, levels)
        except (sqlite3.Error, zenoh.ZError) as exc:
            self._last_error = str(exc) or type(exc).__name__
            LOGGER.exception(
                "Director could not save or publish LED target; will retry"
            )
            return
        self._pending = None
        self._last_error = None
        if distance is not None:
            print(
                f"director robot={self.robot_id} range_mm={distance} "
                f"snapshot_index={index} brightness={brightness} "
                f"range_age_at_snapshot_ms={age} "
                f"receive_to_publish_ms={(time.monotonic() - received) * 1000:.3f}",
                flush=True,
            )

    def _run(self) -> None:
        while not self._stop.wait(0.1):
            self._check()

    def _check(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._deadline is not None and now >= self._deadline:
                self._invalidate(now, "range stale")
            else:
                self._flush()

    def status(self) -> dict[str, str | None]:
        with self._lock:
            if not self._thread.is_alive():
                return {
                    "status": "error",
                    "error": "director worker stopped unexpectedly",
                }
            return {
                "status": "error" if self._last_error else self._state,
                "error": self._last_error,
            }

    def close(self) -> None:
        self._stop.set()
        self._thread.join()
        self._session.close()
        with self._lock:
            self._pending = (0, time.monotonic(), None, None, None)
            self._flush()
            if self._pending is not None:
                raise RuntimeError("Could not send LED off target; see server logs")


class DirectorConflictError(Exception):
    pass


class DirectorManager:
    def __init__(
        self,
        endpoint: str,
        set_led_levels: Callable[[str, dict[str, int]], None],
        factory: Callable[..., RangeLedDirector] = RangeLedDirector,
        auto_start_robot_id: str | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._set_led_levels = set_led_levels
        self._factory = factory
        self._lock = threading.Lock()
        self._director: RangeLedDirector | None = None
        self._last_error: str | None = None
        self.auto_start_robot_id = auto_start_robot_id

    def start(self, director_id: str, robot_id: str) -> None:
        if director_id != DIRECTOR_ID:
            raise ValueError("unknown director")
        robot_key(robot_id, "telemetry/bench")
        with self._lock:
            if self._director is not None:
                raise DirectorConflictError("stop the active director first")
            self._director = self._factory(
                robot_id, self._endpoint, self._set_led_levels
            )
            self._last_error = None

    def stop(self) -> None:
        with self._lock:
            if self._director is None:
                raise DirectorConflictError("no director is running")
            director = self._director
            try:
                director.close()
                self._last_error = None
            except (RuntimeError, zenoh.ZError) as exc:
                self._last_error = str(exc)
                raise
            finally:
                self._director = None

    def set_manual_led_levels(self, robot_id: str, levels: dict[str, int]) -> None:
        with self._lock:
            if self._director is not None and self._director.robot_id == robot_id:
                raise DirectorConflictError(
                    "stop the director before setting LEDs manually"
                )
            self._set_led_levels(robot_id, levels)

    def status(self) -> dict:
        with self._lock:
            active = None
            if self._director is not None:
                active = {
                    "id": DIRECTOR_ID,
                    "robot_id": self._director.robot_id,
                    **self._director.status(),
                }
            return {
                "available": [{"id": DIRECTOR_ID, "name": "Range to LEDs"}],
                "active": active,
                "auto_start_robot_id": self.auto_start_robot_id,
                "error": self._last_error,
            }

    def close(self) -> None:
        with self._lock:
            if self._director is not None:
                try:
                    self._director.close()
                finally:
                    self._director = None
