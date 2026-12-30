import json
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ALLOWED_TRANSITIONS = {
    "queued": {"accepted", "failed", "cancelled"},
    "accepted": {"accepted", "running", "failed", "cancelled"},
    "running": {"running", "completed", "failed", "cancelled"},
    "completed": {"completed"},
    "failed": {"failed"},
    "cancelled": {"cancelled"},
}
_ACTIVE_STATUSES = {"accepted", "running"}


class TaskNotFoundError(Exception):
    pass


class InvalidTaskTransitionError(Exception):
    pass


class UnknownActiveTaskError(Exception):
    pass


def utc_now() -> datetime:
    return datetime.now(UTC)


def _encode_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _decode_json(value: str) -> Any:
    return json.loads(value)


def _task_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "task_id": row["task_id"],
        "robot_id": row["robot_id"],
        "task_type": row["task_type"],
        "parameters": _decode_json(row["parameters_json"]),
        "status": row["status"],
        "progress": row["progress"],
        "message": row["message"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class ServerStore:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS robots (
                    robot_id TEXT PRIMARY KEY,
                    last_seen TEXT,
                    mode TEXT NOT NULL,
                    motion_json TEXT NOT NULL,
                    health_json TEXT NOT NULL,
                    sensors_json TEXT NOT NULL,
                    active_task_id TEXT
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    robot_id TEXT NOT NULL REFERENCES robots(robot_id),
                    task_type TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'queued', 'accepted', 'running', 'completed',
                            'failed', 'cancelled'
                        )
                    ),
                    progress REAL,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS led_commands (
                    robot_id TEXT PRIMARY KEY REFERENCES robots(robot_id),
                    levels_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS camera_commands (
                    robot_id TEXT PRIMARY KEY REFERENCES robots(robot_id),
                    command_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS robot_info (
                    robot_id TEXT PRIMARY KEY,
                    capabilities_json TEXT NOT NULL,
                    software_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS tasks_by_robot_created
                    ON tasks(robot_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS queued_tasks_by_robot
                    ON tasks(robot_id, status, created_at);
                """
            )
            task_schema = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
            ).fetchone()
            if task_schema is not None and "'cancelled'" not in task_schema["sql"]:
                connection.execute(
                    """
                    CREATE TABLE tasks_with_cancellation (
                        task_id TEXT PRIMARY KEY,
                        robot_id TEXT NOT NULL REFERENCES robots(robot_id),
                        task_type TEXT NOT NULL,
                        parameters_json TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (
                            status IN (
                                'queued', 'accepted', 'running', 'completed',
                                'failed', 'cancelled'
                            )
                        ),
                        progress REAL,
                        message TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO tasks_with_cancellation
                    SELECT task_id, robot_id, task_type, parameters_json, status,
                           progress, message, created_at, updated_at
                    FROM tasks
                    """
                )
                connection.execute("DROP TABLE tasks")
                connection.execute(
                    "ALTER TABLE tasks_with_cancellation RENAME TO tasks"
                )
                connection.execute(
                    """
                    CREATE INDEX tasks_by_robot_created
                    ON tasks(robot_id, created_at DESC)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX queued_tasks_by_robot
                    ON tasks(robot_id, status, created_at)
                    """
                )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(robot_info)")
            }
            if "software_json" not in columns:
                connection.execute(
                    "ALTER TABLE robot_info ADD COLUMN "
                    "software_json TEXT NOT NULL DEFAULT '{}'"
                )

    def set_robot_info(
        self, robot_id: str, capabilities: list[str], software: dict[str, str]
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO robot_info (robot_id, capabilities_json, software_json)
                VALUES (?, ?, ?)
                ON CONFLICT(robot_id) DO UPDATE SET
                    capabilities_json = excluded.capabilities_json,
                    software_json = excluded.software_json
                """,
                (robot_id, _encode_json(capabilities), _encode_json(software)),
            )

    def get_robot_info(self, robot_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT capabilities_json, software_json FROM robot_info
                WHERE robot_id = ?
                """,
                (robot_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "robot_id": robot_id,
            "capabilities": _decode_json(row["capabilities_json"]),
            "software": _decode_json(row["software_json"]),
        }

    def report_state(self, robot_id: str, report: dict[str, Any]) -> str:
        timestamp = utc_now().isoformat()
        encoded_motion = _encode_json(report["motion"])
        encoded_health = _encode_json(report["health"])
        encoded_sensors = _encode_json(report["sensors"])
        active_task_id = report["active_task_id"]

        with self._connection() as connection:
            if active_task_id is not None:
                task = connection.execute(
                    """
                    SELECT task_id, status FROM tasks
                    WHERE task_id = ? AND robot_id = ?
                    """,
                    (active_task_id, robot_id),
                ).fetchone()
                if task is None or task["status"] not in _ACTIVE_STATUSES:
                    raise UnknownActiveTaskError(active_task_id)

            connection.execute(
                """
                INSERT INTO robots (
                    robot_id, last_seen, mode, motion_json, health_json,
                    sensors_json, active_task_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(robot_id) DO UPDATE SET
                    last_seen = excluded.last_seen,
                    mode = excluded.mode,
                    motion_json = excluded.motion_json,
                    health_json = excluded.health_json,
                    sensors_json = excluded.sensors_json,
                    active_task_id = excluded.active_task_id
                """,
                (
                    robot_id,
                    timestamp,
                    report["mode"],
                    encoded_motion,
                    encoded_health,
                    encoded_sensors,
                    active_task_id,
                ),
            )

        return timestamp

    def set_led_levels(
        self,
        robot_id: str,
        levels: dict[str, int],
    ) -> dict[str, int]:
        levels_json = _encode_json(levels)
        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO robots (
                    robot_id, mode, motion_json, health_json, sensors_json
                )
                VALUES (?, 'unknown', '{}', '{}', '{}')
                """,
                (robot_id,),
            )
            connection.execute(
                """
                INSERT INTO led_commands (robot_id, levels_json)
                VALUES (?, ?)
                ON CONFLICT(robot_id) DO UPDATE SET
                    levels_json = excluded.levels_json
                """,
                (robot_id, levels_json),
            )

        return levels

    def get_led_levels(self, robot_id: str) -> dict[str, int] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT levels_json FROM led_commands WHERE robot_id = ?",
                (robot_id,),
            ).fetchone()

        return _decode_json(row["levels_json"]) if row is not None else None

    def set_camera_command(
        self,
        robot_id: str,
        command: dict[str, Any],
    ) -> dict[str, Any]:
        command_json = _encode_json(command)
        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO robots (
                    robot_id, mode, motion_json, health_json, sensors_json
                )
                VALUES (?, 'unknown', '{}', '{}', '{}')
                """,
                (robot_id,),
            )
            connection.execute(
                """
                INSERT INTO camera_commands (robot_id, command_json)
                VALUES (?, ?)
                ON CONFLICT(robot_id) DO UPDATE SET
                    command_json = excluded.command_json
                """,
                (robot_id, command_json),
            )

        return command

    def get_camera_command(self, robot_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT command_json FROM camera_commands WHERE robot_id = ?",
                (robot_id,),
            ).fetchone()

        return _decode_json(row["command_json"]) if row is not None else None

    def list_robots(self, stale_after_seconds: float) -> list[dict[str, Any]]:
        now = utc_now()
        with self._connection() as connection:
            robot_rows = connection.execute(
                """
                SELECT robots.*, robot_info.capabilities_json,
                       robot_info.software_json
                FROM robots
                LEFT JOIN robot_info ON robot_info.robot_id = robots.robot_id
                ORDER BY robots.robot_id
                """
            ).fetchall()

            robots = []
            for row in robot_rows:
                latest_task_row = connection.execute(
                    """
                    SELECT * FROM tasks
                    WHERE robot_id = ?
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (row["robot_id"],),
                ).fetchone()
                last_seen = row["last_seen"]
                online = False
                if last_seen is not None:
                    observed_at = datetime.fromisoformat(last_seen)
                    online = (now - observed_at).total_seconds() <= stale_after_seconds

                robots.append(
                    {
                        "robot_id": row["robot_id"],
                        "online": online,
                        "last_seen": last_seen,
                        "mode": row["mode"],
                        "motion": _decode_json(row["motion_json"]),
                        "health": _decode_json(row["health_json"]),
                        "sensors": _decode_json(row["sensors_json"]),
                        "capabilities": (
                            _decode_json(row["capabilities_json"])
                            if row["capabilities_json"] is not None
                            else []
                        ),
                        "software": (
                            _decode_json(row["software_json"])
                            if row["software_json"] is not None
                            else {}
                        ),
                        "active_task_id": row["active_task_id"],
                        "latest_task": (
                            _task_from_row(latest_task_row)
                            if latest_task_row is not None
                            else None
                        ),
                    }
                )

        return robots

    def create_task(
        self,
        robot_id: str,
        task_type: str,
        parameters: dict[str, Any],
    ) -> dict[str, Any]:
        task_id = str(uuid.uuid4())
        timestamp = utc_now().isoformat()
        parameters_json = _encode_json(parameters)

        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO robots (
                    robot_id, mode, motion_json, health_json, sensors_json
                )
                VALUES (?, 'unknown', '{}', '{}', '{}')
                """,
                (robot_id,),
            )
            connection.execute(
                """
                INSERT INTO tasks (
                    task_id, robot_id, task_type, parameters_json, status,
                    progress, message, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'queued', NULL, NULL, ?, ?)
                """,
                (task_id, robot_id, task_type, parameters_json, timestamp, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()

        return _task_from_row(row)

    def next_task(self, robot_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM tasks
                WHERE robot_id = ? AND status = 'queued'
                ORDER BY created_at, task_id
                LIMIT 1
                """,
                (robot_id,),
            ).fetchone()

        return _task_from_row(row) if row is not None else None

    def list_tasks(self, robot_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM tasks
                WHERE robot_id = ?
                ORDER BY created_at DESC
                """,
                (robot_id,),
            ).fetchall()

        return [_task_from_row(row) for row in rows]

    def update_task_status(
        self,
        robot_id: str,
        task_id: str,
        status: str,
        progress: float | None,
        message: str | None,
    ) -> dict[str, Any]:
        timestamp = utc_now().isoformat()
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM tasks
                WHERE task_id = ? AND robot_id = ?
                """,
                (task_id, robot_id),
            ).fetchone()
            if row is None:
                raise TaskNotFoundError(task_id)

            current_status = row["status"]
            if current_status == "cancelled" and status != "cancelled":
                return _task_from_row(row)
            if current_status == "running" and status == "accepted":
                return _task_from_row(row)
            if status not in _ALLOWED_TRANSITIONS[current_status]:
                raise InvalidTaskTransitionError(
                    f"cannot change task from {current_status} to {status}"
                )

            updated_progress = progress
            if updated_progress is None:
                updated_progress = row["progress"]
            if status == "completed" and updated_progress is None:
                updated_progress = 1.0
            updated_message = message if message is not None else row["message"]

            connection.execute(
                """
                UPDATE tasks SET status = ?, progress = ?, message = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (status, updated_progress, updated_message, timestamp, task_id),
            )

            if status in _ACTIVE_STATUSES:
                connection.execute(
                    """
                    UPDATE robots SET active_task_id = ?
                    WHERE robot_id = ?
                    """,
                    (task_id, robot_id),
                )
            elif current_status in _ACTIVE_STATUSES:
                connection.execute(
                    """
                    UPDATE robots SET active_task_id = NULL
                    WHERE robot_id = ? AND active_task_id = ?
                    """,
                    (robot_id, task_id),
                )

            updated_row = connection.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()

        return _task_from_row(updated_row)
