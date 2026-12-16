import argparse
import os
import sys
import time
from collections.abc import Sequence
from typing import Any

import zenoh

from redbot_swarm.bus_errors import BusRejectedError, BusUnavailableError
from redbot_swarm.robot_config import RobotConfig, validate_bus_endpoint
from redbot_swarm.remote.keys import velocity_command_key


class ServerUnavailableError(Exception):
    pass


class ServerRejectedRequestError(Exception):
    pass


class SimulatedRobot:
    def __init__(
        self,
        bus: Any,
        robot_id: str,
        interval_seconds: float,
        task_duration_seconds: float,
    ) -> None:
        self.bus = bus
        self.robot_id = robot_id
        self.interval_seconds = interval_seconds
        self.task_duration_seconds = task_duration_seconds
        self.active_task: dict[str, Any] | None = None
        self.task_started_at: float | None = None
        self.progress = 0.0
        self.last_queued_progress = 0.0
        self._last_task_id = ""
        self.pending_status_updates: list[dict[str, Any]] = []
        self.connected: bool | None = None

    def _queue_status(
        self,
        status: str,
        progress: float | None,
        message: str,
    ) -> None:
        update = {
            "status": status,
            "progress": progress,
            "message": message,
        }
        if (
            status == "running"
            and self.pending_status_updates
            and self.pending_status_updates[-1]["status"] == "running"
        ):
            self.pending_status_updates[-1] = update
        else:
            self.pending_status_updates.append(update)

    def _flush_status_updates(self) -> None:
        while self.pending_status_updates:
            update = self.pending_status_updates[0]
            task_id = (
                self.active_task["task_id"]
                if self.active_task is not None
                else self._last_task_id
            )
            try:
                self.bus.update_task_status(
                    task_id,
                    update["status"],
                    update["progress"],
                    update["message"],
                )
            except BusUnavailableError as exc:
                raise ServerUnavailableError(str(exc)) from exc
            except BusRejectedError as exc:
                raise ServerRejectedRequestError(str(exc)) from exc
            self.pending_status_updates.pop(0)

    def _advance_task(self) -> None:
        if self.active_task is None or self.task_started_at is None:
            return

        elapsed = time.monotonic() - self.task_started_at
        self.progress = min(1.0, elapsed / self.task_duration_seconds)
        if self.progress >= 1.0:
            self._queue_status(
                "completed",
                1.0,
                "simulated task completed",
            )
            self._last_task_id = self.active_task["task_id"]
            self.active_task = None
            self.task_started_at = None
            self.progress = 1.0
        elif self.progress - self.last_queued_progress >= 0.1:
            self._queue_status(
                "running",
                self.progress,
                "simulated task is running",
            )
            self.last_queued_progress = self.progress

    def _report_state(self) -> None:
        try:
            self.bus.report_state({
                "mode": "running" if self.active_task is not None else "idle",
                "motion": {
                    "task_progress": self.progress,
                    "linear_m_s": 0.05 if self.active_task is not None else 0.0,
                },
                "health": {"status": "ok", "reasons": []},
                "sensors": {
                    "simulated": True,
                    "battery_percent": 82.0,
                    "front_range_m": 1.2,
                },
                "active_task_id": (
                    self.active_task["task_id"]
                    if self.active_task is not None
                    else None
                ),
            })
        except BusUnavailableError as exc:
            raise ServerUnavailableError(str(exc)) from exc

    def _poll_for_task(self) -> None:
        try:
            task = self.bus.next_task()
        except BusUnavailableError as exc:
            raise ServerUnavailableError(str(exc)) from exc
        except BusRejectedError as exc:
            raise ServerRejectedRequestError(str(exc)) from exc
        if task is None:
            return

        self.active_task = task
        self._last_task_id = task["task_id"]
        self.task_started_at = time.monotonic()
        self.progress = 0.0
        self.last_queued_progress = 0.0
        self._queue_status(
            "accepted",
            0.0,
            "simulator accepted task",
        )

    def _set_connection(self, connected: bool, detail: str = "") -> None:
        if self.connected == connected:
            return
        self.connected = connected
        if connected:
            print(f"{self.robot_id}: server connection restored", flush=True)
        else:
            print(
                f"{self.robot_id}: server unavailable ({detail}); "
                "continuing local simulation",
                file=sys.stderr,
                flush=True,
            )

    def step(self) -> None:
        self._advance_task()
        try:
            self._flush_status_updates()
            self._report_state()
            if self.active_task is None:
                self._poll_for_task()
            self._set_connection(True)
        except ServerUnavailableError as exc:
            self._set_connection(False, str(exc))

    def run(self) -> None:
        print(
            f"Simulating {self.robot_id} over Zenoh; press Ctrl+C to stop.",
            flush=True,
        )
        while True:
            self.step()
            time.sleep(self.interval_seconds)


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be greater than zero")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a simulated RedBot robot.")
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("REDBOT_ZENOH_ENDPOINT", "tcp/127.0.0.1:7447"),
    )
    parser.add_argument("--robot-id", default="sim-01")
    parser.add_argument("--interval", type=_positive_float, default=1.0)
    parser.add_argument("--task-duration", type=_positive_float, default=8.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        velocity_command_key(args.robot_id)
        endpoint = validate_bus_endpoint(args.endpoint)
    except ValueError as exc:
        parser.error(str(exc))

    config = RobotConfig(args.robot_id, ("simulated",), endpoint)
    try:
        from redbot_swarm.bus import AgentBus

        with AgentBus(config) as bus:
            bus.set_firmware_info("simulated", "simulator")
            SimulatedRobot(
                bus,
                args.robot_id,
                args.interval,
                args.task_duration,
            ).run()
    except KeyboardInterrupt:
        print(f"{args.robot_id}: simulator stopped", flush=True)
    except zenoh.ZError as exc:
        print(f"{args.robot_id}: could not connect to Zenoh: {exc}", file=sys.stderr)
        return 1
    except ServerRejectedRequestError as exc:
        print(f"{args.robot_id}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
