import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import HTMLResponse
from redbot_swarm.remote.keys import velocity_command_key

from redbot_swarm_server.models import (
    LedLevels,
    LedLevelsResponse,
    NextTaskResponse,
    RobotStateReport,
    RobotView,
    TaskCreate,
    TaskStatusUpdate,
    TaskView,
)
from redbot_swarm_server.store import (
    InvalidTaskTransitionError,
    ServerStore,
    TaskNotFoundError,
    UnknownActiveTaskError,
)

DEFAULT_STALE_AFTER_SECONDS = 5.0
_DASHBOARD_PATH = Path(__file__).parent / "static" / "index.html"


def _validate_robot_id(robot_id: str) -> None:
    try:
        velocity_command_key(robot_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _auth_dependency(token: str | None):
    def require_bearer_token(
        authorization: str | None = Header(default=None),
    ) -> None:
        if token is None:
            return
        expected = f"Bearer {token}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return require_bearer_token


def create_app(
    database_path: str | Path | None = None,
    *,
    stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
    auth_token: str | None = None,
) -> FastAPI:
    if stale_after_seconds < 0:
        raise ValueError("stale_after_seconds must be zero or greater")

    configured_token = auth_token
    if configured_token is None:
        configured_token = os.environ.get("REDBOT_SERVER_TOKEN")
    if configured_token is not None:
        configured_token = configured_token.strip() or None

    selected_database_path = database_path or os.environ.get(
        "REDBOT_SERVER_DB",
        "server/data/redbot_server.sqlite3",
    )
    store = ServerStore(selected_database_path)
    app = FastAPI(
        title="RedBot Swarm Server MVP",
        docs_url=None if configured_token else "/docs",
        redoc_url=None if configured_token else "/redoc",
        openapi_url=None if configured_token else "/openapi.json",
    )
    app.state.store = store
    require_auth = _auth_dependency(configured_token)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(_DASHBOARD_PATH.read_text(encoding="utf-8"))

    @app.get("/healthz", dependencies=[Depends(require_auth)])
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/api/robots",
        response_model=list[RobotView],
        dependencies=[Depends(require_auth)],
    )
    def list_robots() -> list[dict[str, Any]]:
        return store.list_robots(stale_after_seconds)

    @app.get(
        "/api/robots/{robot_id}/leds",
        response_model=LedLevelsResponse,
        dependencies=[Depends(require_auth)],
    )
    def get_led_levels(robot_id: str) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        return {"levels": store.get_led_levels(robot_id)}

    @app.put(
        "/api/robots/{robot_id}/leds",
        response_model=LedLevelsResponse,
        dependencies=[Depends(require_auth)],
    )
    def set_led_levels(robot_id: str, levels: LedLevels) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        return {
            "levels": store.set_led_levels(robot_id, levels.model_dump()),
        }

    @app.post(
        "/api/robots/{robot_id}/state",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_auth)],
    )
    def report_state(robot_id: str, report: RobotStateReport) -> dict[str, str]:
        _validate_robot_id(robot_id)
        try:
            last_seen = store.report_state(robot_id, report.model_dump())
        except UnknownActiveTaskError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"active_task_id is not a task for robot {robot_id}",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"last_seen": last_seen}

    @app.post(
        "/api/robots/{robot_id}/tasks",
        response_model=TaskView,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_auth)],
    )
    def create_task(robot_id: str, request: TaskCreate) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        task_type = request.task_type.strip()
        if not task_type:
            raise HTTPException(
                status_code=422,
                detail="task_type must not be blank",
            )
        try:
            return store.create_task(
                robot_id,
                task_type,
                request.parameters,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get(
        "/api/robots/{robot_id}/tasks/next",
        response_model=NextTaskResponse,
        dependencies=[Depends(require_auth)],
    )
    def next_task(robot_id: str) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        return {"task": store.next_task(robot_id)}

    @app.get(
        "/api/robots/{robot_id}/tasks",
        response_model=list[TaskView],
        dependencies=[Depends(require_auth)],
    )
    def list_tasks(robot_id: str) -> list[dict[str, Any]]:
        _validate_robot_id(robot_id)
        return store.list_tasks(robot_id)

    @app.post(
        "/api/robots/{robot_id}/tasks/{task_id}/status",
        response_model=TaskView,
        dependencies=[Depends(require_auth)],
    )
    def update_task_status(
        robot_id: str,
        task_id: str,
        update: TaskStatusUpdate,
    ) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        try:
            return store.update_task_status(
                robot_id,
                task_id,
                update.status,
                update.progress,
                update.message,
            )
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail="task not found") from exc
        except InvalidTaskTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return app


app = create_app()
