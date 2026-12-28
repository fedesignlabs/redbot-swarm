import argparse
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass

import zenoh
from google.protobuf.message import DecodeError
from redbot.v1.robot_pb2 import BenchSnapshot

from redbot_swarm.bus import decode_message, open_bus, robot_key


@dataclass(frozen=True)
class MonitorCounts:
    received: int = 0
    gaps: int = 0
    duplicates: int = 0
    out_of_order: int = 0
    restarts: int = 0
    range_results: int = 0


@dataclass(frozen=True)
class RangeReading:
    status: str
    age_at_receive_ms: int | None


class SnapshotMonitor:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = MonitorCounts()
        self._boot_id: int | None = None
        self._index = 0
        self._range_time: int | None = None
        self._last_received_at: float | None = None
        self._latest_range: RangeReading | None = None

    def observe(self, message: BenchSnapshot, now: float) -> None:
        if (
            message.range_status not in ("unknown", "ok", "timeout", "out_of_range")
            or message.HasField("range_age_ms") == (message.range_status == "unknown")
            or message.HasField("range_mm") != (message.range_status == "ok")
            or (message.HasField("range_mm") and not 20 <= message.range_mm <= 4000)
            or message.button_count > 0xFFFF
            or (message.HasField("range_age_ms") and message.range_age_ms == 0xFFFFFFFF)
        ):
            raise ValueError("invalid snapshot range fields")

        with self._lock:
            c = self._counts
            gaps, duplicates, out_of_order, restarts = (
                c.gaps,
                c.duplicates,
                c.out_of_order,
                c.restarts,
            )
            accepted = True
            if self._boot_id is None:
                self._boot_id = message.boot_id
            elif self._boot_id != message.boot_id:
                restarts += 1
                self._boot_id = message.boot_id
                self._range_time = None
            else:
                delta = (message.snapshot_index - self._index) & 0xFFFFFFFF
                if delta == 0:
                    duplicates += 1
                    accepted = False
                elif delta >= 0x80000000:
                    out_of_order += 1
                    accepted = False
                else:
                    gaps += delta - 1
            range_results = c.range_results
            if accepted:
                self._index = message.snapshot_index
                self._last_received_at = now
                self._latest_range = RangeReading(
                    message.range_status,
                    message.range_age_ms if message.HasField("range_age_ms") else None,
                )
                if message.HasField("range_age_ms"):
                    sample_time = (
                        message.uptime_ms - message.range_age_ms
                    ) & 0xFFFFFFFF
                    if sample_time != self._range_time:
                        range_results += 1
                        self._range_time = sample_time
            self._counts = MonitorCounts(
                c.received + 1, gaps, duplicates, out_of_order, restarts, range_results
            )

    def read(self) -> tuple[MonitorCounts, float | None, RangeReading | None]:
        with self._lock:
            return self._counts, self._last_received_at, self._latest_range


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure received bench telemetry.")
    parser.add_argument("--robot-id", required=True)
    parser.add_argument("--endpoint", default="tcp/127.0.0.1:7447")
    parser.add_argument("--interval", type=float, default=10.0)
    args = parser.parse_args(argv)
    if not 0 < args.interval < float("inf"):
        parser.error("--interval must be finite and positive")
    try:
        key = robot_key(args.robot_id, "telemetry/bench")
        monitor = SnapshotMonitor()
        with open_bus(args.endpoint) as session:

            def receive(sample) -> None:
                try:
                    message = decode_message(
                        BenchSnapshot, sample.payload.to_bytes(), args.robot_id
                    )
                    monitor.observe(message, time.monotonic())
                except (DecodeError, ValueError) as exc:
                    print(
                        f"Discarded invalid snapshot: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )

            _subscriber = session.declare_subscriber(key, receive)
            print(f"Listening on {key}; Ctrl+C to stop.", flush=True)
            previous, _, _ = monitor.read()
            started = time.monotonic()
            while True:
                time.sleep(args.interval)
                now = time.monotonic()
                current, last, reading = monitor.read()
                elapsed = now - started
                print(
                    f"snapshots={current.received - previous.received} "
                    f"rate={(current.received - previous.received) / elapsed:.2f} Hz "
                    f"range_results={current.range_results - previous.range_results} "
                    f"range_rate={(current.range_results - previous.range_results) / elapsed:.2f} Hz "
                    f"gaps={current.gaps - previous.gaps} "
                    f"duplicates={current.duplicates - previous.duplicates} "
                    f"out_of_order={current.out_of_order - previous.out_of_order} "
                    f"restarts={current.restarts - previous.restarts} "
                    f"last_accepted_age_s={'none' if last is None else f'{now - last:.2f}'} "
                    f"range_status={'none' if reading is None else reading.status} "
                    f"range_age_at_receive_ms={'none' if reading is None or reading.age_at_receive_ms is None else reading.age_at_receive_ms}",
                    flush=True,
                )
                previous = current
                started = now
    except KeyboardInterrupt:
        return 0
    except (ValueError, zenoh.ZError) as exc:
        print(f"Telemetry monitor: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
