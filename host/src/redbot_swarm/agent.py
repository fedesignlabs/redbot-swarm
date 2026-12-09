import argparse
import ipaddress
import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from redbot_swarm.remote.keys import velocity_command_key


class AgentError(Exception):
    pass


class AgentUnavailableError(AgentError):
    pass


class AgentAuthenticationError(AgentError):
    pass


class AgentServerError(AgentError):
    pass


class AgentStateError(AgentError):
    pass


def _request_json(
    server_url: str,
    path: str,
    *,
    token: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    encoded_body = None if body is None else json.dumps(
        body,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if encoded_body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(
        f"{server_url.rstrip('/')}{path}",
        data=encoded_body,
        headers=headers,
        method=method,
    )

    try:
        with urlopen(request, timeout=3.0) as response:
            response_body = response.read()
    except HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        if exc.code in (401, 403):
            raise AgentAuthenticationError(
                "server rejected the bearer token"
            ) from exc
        raise AgentServerError(
            f"server returned HTTP {exc.code}: {response_body}"
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise AgentUnavailableError(str(exc)) from exc

    if not response_body:
        return {}
    try:
        result = json.loads(response_body)
    except json.JSONDecodeError as exc:
        raise AgentServerError("server returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise AgentServerError("server response must be a JSON object")
    return result


class AgentStateStore:
    def __init__(self, path: str | Path, robot_id: str) -> None:
        self.path = Path(path)
        self.robot_id = robot_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5.0)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_state (
                    robot_id TEXT PRIMARY KEY,
                    active_task_json TEXT
                )
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO agent_state (robot_id, active_task_json)
                VALUES (?, NULL)
                """,
                (self.robot_id,),
            )

    def load_active_task(self) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT active_task_json FROM agent_state WHERE robot_id = ?",
                (self.robot_id,),
            ).fetchone()

        if row is None or row[0] is None:
            return None
        try:
            task = json.loads(row[0])
        except json.JSONDecodeError as exc:
            raise AgentStateError("stored active task is not valid JSON") from exc
        if not isinstance(task, dict) or task.get("robot_id") != self.robot_id:
            raise AgentStateError("stored active task does not match this robot")
        return task

    def save_active_task(self, task: dict[str, Any]) -> None:
        if task.get("robot_id") != self.robot_id:
            raise AgentStateError("task is addressed to a different robot")
        if not isinstance(task.get("task_id"), str) or not task["task_id"]:
            raise AgentStateError("task is missing a valid task_id")
        try:
            task_json = json.dumps(task, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise AgentStateError("task cannot be stored as JSON") from exc

        with self._connection() as connection:
            connection.execute(
                """
                UPDATE agent_state SET active_task_json = ?
                WHERE robot_id = ?
                """,
                (task_json, self.robot_id),
            )


class ZeroAgent:
    def __init__(
        self,
        server_url: str,
        robot_id: str,
        token: str,
        state_store: AgentStateStore,
        interval_seconds: float,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.robot_id = robot_id
        self.token = token
        self.state_store = state_store
        self.interval_seconds = interval_seconds
        self.active_task = state_store.load_active_task()
        self.needs_acknowledgement = self.active_task is not None
        self.connected: bool | None = None

    def _call(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _request_json(
            self.server_url,
            path,
            token=self.token,
            method=method,
            body=body,
        )

    def _report_state(self) -> None:
        task_id = (
            self.active_task["task_id"]
            if self.active_task is not None
            else None
        )
        self._call(
            f"/api/robots/{self.robot_id}/state",
            method="POST",
            body={
                "mode": "task_accepted" if task_id is not None else "idle",
                "motion": {"status": "unknown"},
                "health": {"status": "unknown"},
                "sensors": {"status": "unknown"},
                "active_task_id": task_id,
            },
        )

    def _acknowledge_active_task(self) -> None:
        if self.active_task is None:
            return
        task_id = self.active_task["task_id"]
        response = self._call(
            (
                f"/api/robots/{self.robot_id}/tasks/"
                f"{task_id}/status"
            ),
            method="POST",
            body={
                "status": "accepted",
                "progress": 0.0,
                "message": "accepted and retained locally; execution is not enabled",
            },
        )
        if response.get("task_id") != task_id or response.get("status") != "accepted":
            raise AgentServerError("server did not confirm task acceptance")
        self.state_store.save_active_task(response)
        self.active_task = response
        self.needs_acknowledgement = False

    def _poll_for_task(self) -> None:
        response = self._call(f"/api/robots/{self.robot_id}/tasks/next")
        if "task" not in response:
            raise AgentServerError("task poll response is missing the task field")
        task = response["task"]
        if task is None:
            return
        if not isinstance(task, dict):
            raise AgentServerError("task poll response must contain an object or null")
        if task.get("robot_id") != self.robot_id:
            raise AgentServerError("server returned a task for a different robot")

        self.state_store.save_active_task(task)
        self.active_task = task
        self.needs_acknowledgement = True

    def step(self) -> None:
        if self.active_task is None:
            self._report_state()
            self._poll_for_task()

        if self.active_task is not None:
            if self.needs_acknowledgement:
                self._acknowledge_active_task()
            self._report_state()

    def _set_connection(self, connected: bool, detail: str = "") -> None:
        if not connected and self.active_task is not None:
            self.needs_acknowledgement = True
        if self.connected == connected:
            return
        self.connected = connected
        if connected:
            print(f"{self.robot_id}: connected to server", flush=True)
        else:
            print(
                f"{self.robot_id}: server unavailable ({detail}); "
                "retaining accepted task locally",
                file=sys.stderr,
                flush=True,
            )

    def run(self) -> None:
        print(
            f"RedBot agent {self.robot_id} reporting to {self.server_url}; "
            "task execution is disabled.",
            flush=True,
        )
        while True:
            try:
                self.step()
                self._set_connection(True)
            except AgentUnavailableError as exc:
                self._set_connection(False, str(exc))
            time.sleep(self.interval_seconds)


def _url_is_loopback(server_url: str) -> bool:
    hostname = urlparse(server_url).hostname
    if hostname is None:
        return False
    if hostname.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("value must be a number") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be greater than zero")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Report robot state and accept tasks without executing them."
    )
    parser.add_argument("--server-url", default=os.environ.get("REDBOT_SERVER_URL"))
    parser.add_argument("--robot-id", default=os.environ.get("REDBOT_ROBOT_ID"))
    parser.add_argument("--interval", type=_positive_float, default=1.0)
    parser.add_argument("--state-file", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.server_url:
        parser.error("--server-url or REDBOT_SERVER_URL is required")
    if not args.robot_id:
        parser.error("--robot-id or REDBOT_ROBOT_ID is required")
    parsed_url = urlparse(args.server_url)
    if parsed_url.scheme not in ("http", "https") or parsed_url.hostname is None:
        parser.error("--server-url must be an HTTP(S) URL with a hostname")
    try:
        velocity_command_key(args.robot_id)
    except ValueError as exc:
        parser.error(str(exc))

    token = os.environ.get("REDBOT_AGENT_TOKEN", "").strip()
    if not _url_is_loopback(args.server_url) and len(token) < 32:
        parser.error(
            "REDBOT_AGENT_TOKEN must be at least 32 characters for a non-local server"
        )

    state_file = args.state_file or (
        Path.home() / ".redbot-swarm" / f"{args.robot_id}.sqlite3"
    )
    try:
        agent = ZeroAgent(
            args.server_url,
            args.robot_id,
            token,
            AgentStateStore(state_file, args.robot_id),
            args.interval,
        )
        agent.run()
    except KeyboardInterrupt:
        print(f"{args.robot_id}: agent stopped", flush=True)
    except AgentError as exc:
        print(f"{args.robot_id}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
