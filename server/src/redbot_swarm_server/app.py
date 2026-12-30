import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import HTMLResponse
from redbot_swarm.audio import AUDIO_FRAME_BYTES
from redbot_swarm.motion.forward_task import (
    DEFAULT_FORWARD_DURATION_S,
    DEFAULT_FORWARD_SPEED_M_S,
    FORWARD_TASK_TYPE,
    MAX_FORWARD_DURATION_S,
    MAX_FORWARD_SPEED_M_S,
    ForwardTaskParameters,
)
from redbot_swarm.remote.keys import velocity_command_key
from redbot_swarm.remote.teleop import (
    TELEOP_DEFAULT_ANGULAR_RAD_S,
    TELEOP_DEFAULT_LINEAR_M_S,
    TELEOP_MAX_ANGULAR_RAD_S,
    TELEOP_MAX_LINEAR_M_S,
    TELEOP_STOP,
    validate_teleop_twist,
)

from redbot_swarm_server.bus import ServerBus
from redbot_swarm_server.director import (
    DIRECTOR_ID,
    DirectorConflictError,
    DirectorManager,
    RangeLedDirector,
)
from redbot_swarm_server.models import (
    CameraCommandRequest,
    CameraView,
    DirectorStart,
    DirectorStop,
    LedLevels,
    LedLevelsResponse,
    RobotView,
    TaskCreate,
    TaskView,
    VelocityRequest,
)
from redbot_swarm_server.store import (
    InvalidTaskTransitionError,
    ServerStore,
    TaskNotFoundError,
)

DEFAULT_STALE_AFTER_SECONDS = 5.0
AUDIO_RENEW_SECONDS = 1.0
AUDIO_CLIENT_TIMEOUT_SECONDS = 5.0
AUDIO_QUEUE_FRAMES = 10
_DASHBOARD_PATH = Path(__file__).parent / "static" / "index.html"


def server_version() -> str:
    try:
        return version("redbot-swarm-server")
    except PackageNotFoundError:
        return "unknown"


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
    director_robot_id: str | None = None,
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
    endpoint = (
        zenoh_endpoint
        or os.environ.get("REDBOT_ZENOH_ENDPOINT")
        or "tcp/127.0.0.1:7447"
    )
    director_id = director_robot_id or os.environ.get("REDBOT_DIRECTOR_ROBOT_ID")
    if director_id is not None:
        velocity_command_key(director_id)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.bus = await asyncio.to_thread(ServerBus, store, endpoint)
        manager = DirectorManager(
            endpoint, app.state.bus.set_led_levels, RangeLedDirector, director_id
        )
        app.state.director_manager = manager
        try:
            if director_id is not None:
                await asyncio.to_thread(manager.start, DIRECTOR_ID, director_id)
            yield
        finally:
            try:
                await asyncio.to_thread(manager.close)
            finally:
                if app.state.bus is not None:
                    await asyncio.to_thread(app.state.bus.close)

    app = FastAPI(
        title="RedBot Swarm Server MVP",
        version=server_version(),
        docs_url=None if configured_token else "/docs",
        redoc_url=None if configured_token else "/redoc",
        openapi_url=None if configured_token else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.bus = None
    app.state.director_manager = None
    require_auth = _auth_dependency(configured_token)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(_DASHBOARD_PATH.read_text(encoding="utf-8"))

    @app.get("/healthz", dependencies=[Depends(require_auth)])
    def health_check() -> dict[str, str]:
        return {"status": "ok", "version": app.version}

    @app.get(
        "/api/robots",
        response_model=list[RobotView],
        dependencies=[Depends(require_auth)],
    )
    def list_robots() -> list[dict[str, Any]]:
        return store.list_robots(stale_after_seconds)

    async def accept_operator(websocket: WebSocket) -> bool:
        origin = websocket.headers.get("origin")
        if origin is not None and urlparse(origin).netloc != websocket.headers.get(
            "host"
        ):
            await websocket.close(code=1008)
            return False
        await websocket.accept()
        credentials = await asyncio.wait_for(websocket.receive_json(), timeout=5.0)
        token = credentials.get("token") if isinstance(credentials, dict) else None
        if configured_token and (
            not isinstance(token, str)
            or not hmac.compare_digest(token.encode(), configured_token.encode())
        ):
            await websocket.close(code=1008, reason="Missing or invalid bearer token")
            return False
        return True

    @app.websocket("/api/robots/live")
    async def live_robots(websocket: WebSocket) -> None:
        try:
            if not await accept_operator(websocket):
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

    def audio_capabilities(robot_id: str) -> list[str]:
        velocity_command_key(robot_id)
        if not any(
            robot["robot_id"] == robot_id and robot["online"]
            for robot in store.list_robots(stale_after_seconds)
        ):
            raise ValueError("robot is offline or unknown")
        info = store.get_robot_info(robot_id)
        if info is None or "mic" not in info["capabilities"]:
            raise ValueError("robot must report the mic capability")
        return info["capabilities"]

    @app.websocket("/api/robots/{robot_id}/audio")
    async def robot_audio(websocket: WebSocket, robot_id: str) -> None:
        import zenoh

        loop = asyncio.get_running_loop()
        frames: asyncio.Queue[bytes] = asyncio.Queue(AUDIO_QUEUE_FRAMES)

        def enqueue(frame: bytes) -> None:
            if frames.full():
                frames.get_nowait()
            frames.put_nowait(frame)

        try:
            if not await accept_operator(websocket):
                return
            capabilities = await asyncio.to_thread(audio_capabilities, robot_id)
            channel = await asyncio.to_thread(
                app.state.bus.open_audio,
                robot_id,
                lambda frame: loop.call_soon_threadsafe(enqueue, frame),
            )
        except (WebSocketDisconnect, TimeoutError):
            return
        except ValueError as exc:
            await websocket.close(code=1008, reason=str(exc)[:120])
            return
        except zenoh.ZError:
            await websocket.close(code=1011, reason="audio could not connect to Zenoh")
            return
        if channel is None:
            await websocket.close(
                code=1008, reason="another operator is using this robot's audio"
            )
            return

        can_talk = "speaker_i2s" in capabilities

        async def renew() -> None:
            while True:
                await asyncio.to_thread(channel.renew)
                await asyncio.sleep(AUDIO_RENEW_SECONDS)

        async def send() -> None:
            await websocket.send_json({"type": "ready", "talk": can_talk})
            while True:
                await websocket.send_bytes(await frames.get())

        async def receive() -> None:
            while True:
                message = await asyncio.wait_for(
                    websocket.receive(), AUDIO_CLIENT_TIMEOUT_SECONDS
                )
                if message["type"] == "websocket.disconnect":
                    return
                frame = message.get("bytes")
                if frame is None:
                    continue
                if len(frame) != AUDIO_FRAME_BYTES:
                    return
                if can_talk:
                    await asyncio.to_thread(channel.talk, frame)

        tasks = [asyncio.create_task(step()) for step in (renew, send, receive)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.to_thread(channel.close)
        try:
            await websocket.close()
        except (RuntimeError, WebSocketDisconnect):
            pass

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

    @app.get("/api/directors", dependencies=[Depends(require_auth)])
    def directors() -> dict[str, Any]:
        return app.state.director_manager.status()

    @app.post("/api/directors/start", dependencies=[Depends(require_auth)])
    def start_director(request: DirectorStart) -> dict[str, Any]:
        _validate_robot_id(request.robot_id)
        if request.director_id != DIRECTOR_ID:
            raise HTTPException(status_code=422, detail="unknown director")
        robot = next(
            (
                item
                for item in store.list_robots(stale_after_seconds)
                if item["robot_id"] == request.robot_id
            ),
            None,
        )
        info = store.get_robot_info(request.robot_id)
        if robot is None or not robot["online"]:
            raise HTTPException(status_code=409, detail="robot is offline or unknown")
        if info is None or not {"leds", "front_range"}.issubset(info["capabilities"]):
            raise HTTPException(
                status_code=409,
                detail="robot must report leds and front_range capabilities",
            )
        import zenoh

        try:
            app.state.director_manager.start(request.director_id, request.robot_id)
        except DirectorConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except zenoh.ZError as exc:
            raise HTTPException(
                status_code=503, detail="director could not connect to Zenoh"
            ) from exc
        return app.state.director_manager.status()

    @app.post("/api/directors/stop", dependencies=[Depends(require_auth)])
    def stop_director(request: DirectorStop) -> dict[str, Any]:
        import zenoh

        try:
            app.state.director_manager.stop()
        except DirectorConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (RuntimeError, zenoh.ZError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return app.state.director_manager.status()

    @app.get("/api/task-types", dependencies=[Depends(require_auth)])
    def task_types() -> list[dict[str, Any]]:
        return [
            {
                "id": FORWARD_TASK_TYPE,
                "name": "Forward until obstacle",
                "capabilities": ["drive_open_loop", "front_range", "front_drop_off"],
                "parameters": [
                    {
                        "name": "speed_m_s",
                        "label": "Speed (m/s)",
                        "default": DEFAULT_FORWARD_SPEED_M_S,
                        "minimum": 0.0,
                        "exclusive_minimum": True,
                        "maximum": MAX_FORWARD_SPEED_M_S,
                    },
                    {
                        "name": "max_duration_s",
                        "label": "Maximum duration (seconds)",
                        "default": DEFAULT_FORWARD_DURATION_S,
                        "minimum": 1.0,
                        "exclusive_minimum": False,
                        "maximum": MAX_FORWARD_DURATION_S,
                    },
                ],
            }
        ]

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
        saved = levels.model_dump()
        import zenoh

        try:
            app.state.director_manager.set_manual_led_levels(robot_id, saved)
        except DirectorConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except zenoh.ZError as exc:
            raise HTTPException(
                status_code=503,
                detail="LED target saved but bus publication failed; agent will retry",
            ) from exc
        return {"levels": saved}

    @app.post(
        "/api/robots/{robot_id}/velocity",
        dependencies=[Depends(require_auth)],
    )
    def set_velocity(robot_id: str, request: VelocityRequest) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        try:
            command = validate_teleop_twist(request.linear_m_s, request.angular_rad_s)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        robot = next(
            (
                item
                for item in store.list_robots(stale_after_seconds)
                if item["robot_id"] == robot_id
            ),
            None,
        )
        if robot is None or not robot["online"]:
            raise HTTPException(status_code=409, detail="robot is offline or unknown")
        info = store.get_robot_info(robot_id)
        if info is None or not {
            "drive_open_loop",
            "front_range",
            "front_drop_off",
        }.issubset(info["capabilities"]):
            raise HTTPException(
                status_code=409,
                detail=(
                    "robot must report drive_open_loop, front_range, and "
                    "front_drop_off capabilities"
                ),
            )
        if robot.get("active_task_id") is not None:
            raise HTTPException(
                status_code=409, detail="robot has an active task; cancel it first"
            )
        import zenoh

        try:
            app.state.bus.publish_velocity(
                robot_id, command.linear_m_s, command.angular_rad_s
            )
        except zenoh.ZError as exc:
            raise HTTPException(
                status_code=503, detail="velocity command could not reach the bus"
            ) from exc
        return {
            "robot_id": robot_id,
            "linear_m_s": command.linear_m_s,
            "angular_rad_s": command.angular_rad_s,
        }

    @app.get("/api/teleop-config", dependencies=[Depends(require_auth)])
    def teleop_config() -> dict[str, Any]:
        return {
            "max_linear_m_s": TELEOP_MAX_LINEAR_M_S,
            "max_angular_rad_s": TELEOP_MAX_ANGULAR_RAD_S,
            "default_linear_m_s": TELEOP_DEFAULT_LINEAR_M_S,
            "default_angular_rad_s": TELEOP_DEFAULT_ANGULAR_RAD_S,
            "stop_action": TELEOP_STOP,
        }

    @app.get(
        "/api/robots/{robot_id}/camera",
        response_model=CameraView,
        dependencies=[Depends(require_auth)],
    )
    def get_camera(robot_id: str) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        command = store.get_camera_command(robot_id) or {
            "enabled": False,
            "fps": None,
            "width": None,
            "height": None,
            "quality": None,
        }
        frame = app.state.bus.latest_camera_frame(robot_id) if app.state.bus else None
        frame_age = None
        if frame is not None:
            frame_age = max(
                0.0,
                (datetime.now(UTC) - frame.received_at).total_seconds(),
            )
        return {
            "robot_id": robot_id,
            "enabled": bool(command["enabled"]),
            "fps": command.get("fps"),
            "width": command.get("width"),
            "height": command.get("height"),
            "quality": command.get("quality"),
            "latest_frame_at": frame.received_at if frame is not None else None,
            "frame_age_seconds": frame_age,
        }

    @app.put(
        "/api/robots/{robot_id}/camera",
        response_model=CameraView,
        dependencies=[Depends(require_auth)],
    )
    def set_camera(robot_id: str, request: CameraCommandRequest) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        import zenoh

        try:
            online = any(
                item["robot_id"] == robot_id and item["online"]
                for item in store.list_robots(stale_after_seconds)
            )
        except Exception:
            online = False
        info = store.get_robot_info(robot_id)
        if info is None or "camera" not in info["capabilities"]:
            raise HTTPException(
                status_code=409, detail="robot must report the camera capability"
            )
        if not online:
            raise HTTPException(status_code=409, detail="robot is offline or unknown")
        command = request.model_dump()
        try:
            app.state.bus.set_camera_command(robot_id, command)
        except zenoh.ZError as exc:
            raise HTTPException(
                status_code=503,
                detail="camera command saved but bus publication failed; agent will retry",
            ) from exc
        return get_camera(robot_id)

    @app.get(
        "/api/robots/{robot_id}/camera.jpg",
        dependencies=[Depends(require_auth)],
    )
    def get_camera_frame(robot_id: str) -> Response:
        _validate_robot_id(robot_id)
        frame = app.state.bus.latest_camera_frame(robot_id) if app.state.bus else None
        if frame is None:
            raise HTTPException(status_code=404, detail="no camera frame received")
        age = (datetime.now(UTC) - frame.received_at).total_seconds()
        if age > 5.0:
            raise HTTPException(status_code=404, detail="camera frame is stale")
        return Response(
            content=frame.jpeg,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Received-At": frame.received_at.isoformat(),
            },
        )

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
        if task_type == FORWARD_TASK_TYPE:
            try:
                ForwardTaskParameters.parse(request.parameters)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            return store.create_task(
                robot_id,
                task_type,
                request.parameters,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get(
        "/api/robots/{robot_id}/tasks",
        response_model=list[TaskView],
        dependencies=[Depends(require_auth)],
    )
    def list_tasks(robot_id: str) -> list[dict[str, Any]]:
        _validate_robot_id(robot_id)
        return store.list_tasks(robot_id)

    @app.post(
        "/api/robots/{robot_id}/tasks/{task_id}/cancel",
        response_model=TaskView,
        dependencies=[Depends(require_auth)],
    )
    def cancel_task(robot_id: str, task_id: str) -> dict[str, Any]:
        _validate_robot_id(robot_id)
        try:
            return store.update_task_status(
                robot_id, task_id, "cancelled", None, "cancelled by operator"
            )
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail="task not found") from exc
        except InvalidTaskTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return app


app = create_app()
