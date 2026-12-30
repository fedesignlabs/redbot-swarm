import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from redbot_swarm.remote.keys import validate_robot_id


def _is_finite_number(value: object) -> TypeGuard[int | float]:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


CAMERA_MIN_FPS = 1
CAMERA_MAX_FPS = 5
CAMERA_MIN_DIMENSION = 160
CAMERA_MAX_DIMENSION = 1920
CAMERA_MIN_QUALITY = 10
CAMERA_MAX_QUALITY = 95
CAMERA_DEFAULT_FPS = 2
CAMERA_DEFAULT_WIDTH = 640
CAMERA_DEFAULT_HEIGHT = 480
CAMERA_DEFAULT_QUALITY = 75
# ALSA card name created by the googlevoicehat-soundcard overlay.
MIC_DEFAULT_DEVICE = "plughw:CARD=sndrpigooglevoi"


def _camera_integer(data: dict, name: str, default: int) -> int:
    value = data.get(name, default)
    if type(value) is not int:
        raise ValueError(f"camera.{name} must be an integer")
    return value


def validate_bus_endpoint(endpoint: str) -> str:
    match = re.fullmatch(r"tcp/(127\.0\.0\.1|localhost):([0-9]{1,5})", endpoint)
    if match is None or not 1 <= int(match.group(2)) <= 65535:
        raise ValueError(
            "Zenoh endpoint must be tcp/127.0.0.1:<port> or tcp/localhost:<port>; "
            "use an authenticated SSH tunnel for remote routers"
        )
    return endpoint


def validate_capabilities(capabilities: object) -> tuple[str, ...]:
    if (
        not isinstance(capabilities, list)
        or len(capabilities) > 64
        or any(
            not isinstance(item, str)
            or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", item) is None
            for item in capabilities
        )
        or len(set(capabilities)) != len(capabilities)
    ):
        raise ValueError(
            "capabilities must be up to 64 unique lowercase capability names"
        )
    return tuple(capabilities)


@dataclass(frozen=True)
class CameraConfig:
    fps: int = CAMERA_DEFAULT_FPS
    width: int = CAMERA_DEFAULT_WIDTH
    height: int = CAMERA_DEFAULT_HEIGHT
    quality: int = CAMERA_DEFAULT_QUALITY

    def __post_init__(self) -> None:
        bounds = (
            ("fps", self.fps, CAMERA_MIN_FPS, CAMERA_MAX_FPS),
            ("width", self.width, CAMERA_MIN_DIMENSION, CAMERA_MAX_DIMENSION),
            ("height", self.height, CAMERA_MIN_DIMENSION, CAMERA_MAX_DIMENSION),
            ("quality", self.quality, CAMERA_MIN_QUALITY, CAMERA_MAX_QUALITY),
        )
        for name, value, minimum, maximum in bounds:
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(
                    f"camera.{name} must be an integer between {minimum} and {maximum}"
                )

    @classmethod
    def from_table(cls, data: object) -> "CameraConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("camera configuration must be a table")
        return cls(
            fps=_camera_integer(data, "fps", CAMERA_DEFAULT_FPS),
            width=_camera_integer(data, "width", CAMERA_DEFAULT_WIDTH),
            height=_camera_integer(data, "height", CAMERA_DEFAULT_HEIGHT),
            quality=_camera_integer(data, "quality", CAMERA_DEFAULT_QUALITY),
        )


@dataclass(frozen=True)
class RobotConfig:
    robot_id: str
    capabilities: tuple[str, ...]
    endpoint: str
    wheel_radius_m: float | None = None
    camera: CameraConfig | None = None
    mic_device: str | None = None
    track_width_m: float = 0.13

    @classmethod
    def load(cls, path: Path) -> "RobotConfig":
        with path.open("rb") as source:
            data = tomllib.load(source)
        robot_id = data.get("robot_id")
        if not isinstance(robot_id, str):
            raise ValueError("robot configuration requires robot_id")
        validate_robot_id(robot_id)
        capabilities = validate_capabilities(data.get("capabilities"))
        bus = data.get("zenoh")
        if not isinstance(bus, dict) or not isinstance(bus.get("endpoint"), str):
            raise ValueError("robot configuration requires zenoh.endpoint")
        drive = data.get("drive")
        wheel_radius_m = None
        track_width_m = 0.13
        if drive is not None:
            if not isinstance(drive, dict):
                raise ValueError("drive configuration must be a table")
            radius = drive.get("wheel_radius_m")
            if not _is_finite_number(radius) or radius <= 0.0:
                raise ValueError(
                    "drive.wheel_radius_m must be finite and greater than zero"
                )
            wheel_radius_m = float(radius)
            width = drive.get("track_width_m", track_width_m)
            if not _is_finite_number(width) or width <= 0.0:
                raise ValueError(
                    "drive.track_width_m must be finite and greater than zero"
                )
            track_width_m = float(width)
        if "drive_open_loop" in capabilities:
            if "front_range" not in capabilities:
                raise ValueError("drive_open_loop requires the front_range capability")
            if "front_drop_off" not in capabilities:
                raise ValueError(
                    "drive_open_loop requires the front_drop_off capability"
                )
            if wheel_radius_m is None:
                raise ValueError("drive_open_loop requires drive.wheel_radius_m")
        camera = None
        if "camera" in capabilities:
            camera = CameraConfig.from_table(data.get("camera"))
        elif "camera" in data:
            raise ValueError("camera configuration requires the camera capability")
        mic_device = None
        if "mic" in capabilities:
            mic = data.get("mic", {})
            if not isinstance(mic, dict):
                raise ValueError("mic configuration must be a table")
            mic_device = mic.get("device", MIC_DEFAULT_DEVICE)
            if not isinstance(mic_device, str) or not mic_device.strip():
                raise ValueError("mic.device must be a non-empty ALSA device name")
        elif "mic" in data:
            raise ValueError("mic configuration requires the mic capability")
        return cls(
            robot_id,
            capabilities,
            validate_bus_endpoint(bus["endpoint"]),
            wheel_radius_m,
            camera,
            mic_device,
            track_width_m,
        )
