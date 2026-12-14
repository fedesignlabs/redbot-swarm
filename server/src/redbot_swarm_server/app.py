import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect, status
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
    zenoh_endpoint: str | None = None,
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
    endpoint = zenoh_endpoint or os.environ.get("REDBOT_ZENOH_ENDPOINT")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.bus = None
        if endpoint:
            from redbot_swarm_server.bus import ServerBus

            app.state.bus = await asyncio.to_thread(ServerBus, store, endpoint)
        try:
            yield
        finally:
            if app.state.bus is not None:
                await asyncio.to_thread(app.state.bus.close)

    app = FastAPI(
        title="RedBot Swarm Server MVP",
        docs_url=None if configured_token else "/docs",
        redoc_url=None if configured_token else "/redoc",
        openapi_url=None if configured_token else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.bus = None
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

    @app.websocket("/api/robots/live")
    async def live_robots(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        if origin is not None and urlparse(origin).netloc != websocket.headers.get("host"):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            credentials = await asyncio.wait_for(websocket.receive_json(), timeout=5.0)
            token = credentials.get("token") if isinstance(credentials, dict) else None
            if configured_token and (
                not isinstance(token, str)
                or not hmac.compare_digest(token.encode(), configured_token.encode())
            ):
                await websocket.close(code=1008)
                return
            previous = None
            while True:
                robots = await asyncio.to_thread(store.list_robots, stale_after_seconds)
                encoded = json.dumps(robots, allow_nan=False)
                if encoded != previous:
                    await websocket.send_text(encoded)
                    previous = encoded
                try:
                    await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                except TimeoutError:
                    continue
        except (WebSocketDisconnect, TimeoutError):
            return
        except (ValueError, json.JSONDecodeError):
            await websocket.close(code=1008)

    @app.get(
        "/api/robots/{robot_id}/info",
        dependencies=[Depends(require_auth)],
    )
    def robot_info(robot_id: str) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        info = store.get_robot_info(robot_id)
        if info is None:
            raise HTTPException(status_code=404, detail="robot info not received")
        return info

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
        saved = store.set_led_levels(robot_id, levels.model_dump())
        if app.state.bus is not None:
            import zenoh

            try:
                app.state.bus.set_led_levels(robot_id, saved)
            except zenoh.ZError as exc:
                raise HTTPException(
                    status_code=503,
                    detail="LED target saved but bus publication failed; agent will retry",
                ) from exc
        return {"levels": saved}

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
