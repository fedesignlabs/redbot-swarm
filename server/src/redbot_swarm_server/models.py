from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from redbot_swarm.remote.teleop import (
    TELEOP_MAX_ANGULAR_RAD_S,
    TELEOP_MAX_LINEAR_M_S,
)

TaskStatus = Literal[
    "queued", "accepted", "running", "completed", "failed", "cancelled"
]


class RobotStateReport(BaseModel):
    mode: str = Field(default="unknown", min_length=1, max_length=64)
    motion: dict[str, Any] = Field(default_factory=dict)
    health: dict[str, Any] = Field(default_factory=dict)
    sensors: dict[str, Any] = Field(default_factory=dict)
    active_task_id: str | None = None


class TaskCreate(BaseModel):
    task_type: str = Field(min_length=1, max_length=64)
    parameters: dict[str, Any] = Field(default_factory=dict)


class DirectorStart(BaseModel):
    director_id: str = Field(min_length=1, max_length=64)
    robot_id: str = Field(min_length=1, max_length=64)


class DirectorStop(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskStatusUpdate(BaseModel):
    status: Literal["accepted", "running", "completed", "failed"]
    progress: FiniteFloat | None = Field(default=None, ge=0.0, le=1.0)
    message: str | None = Field(default=None, max_length=512)


class LedLevels(BaseModel):
    left_a: int = Field(ge=0, le=255, strict=True)
    left_b: int = Field(ge=0, le=255, strict=True)
    right_a: int = Field(ge=0, le=255, strict=True)
    right_b: int = Field(ge=0, le=255, strict=True)


class LedLevelsResponse(BaseModel):
    levels: LedLevels | None


class VelocityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    linear_m_s: FiniteFloat = Field(ge=-TELEOP_MAX_LINEAR_M_S, le=TELEOP_MAX_LINEAR_M_S)
    angular_rad_s: FiniteFloat = Field(
        ge=-TELEOP_MAX_ANGULAR_RAD_S, le=TELEOP_MAX_ANGULAR_RAD_S
    )


class CameraCommandRequest(BaseModel):
    enabled: bool
    fps: int | None = Field(default=None, ge=1, le=5, strict=True)
    width: int | None = Field(default=None, ge=160, le=1920, strict=True)
    height: int | None = Field(default=None, ge=160, le=1920, strict=True)
    quality: int | None = Field(default=None, ge=10, le=95, strict=True)


class CameraView(BaseModel):
    robot_id: str
    enabled: bool
    fps: int | None
    width: int | None
    height: int | None
    quality: int | None
    latest_frame_at: datetime | None
    frame_age_seconds: float | None


class TaskView(BaseModel):
    task_id: str
    robot_id: str
    task_type: str
    parameters: dict[str, Any]
    status: TaskStatus
    progress: float | None
    message: str | None
    created_at: datetime
    updated_at: datetime


class RobotView(BaseModel):
    robot_id: str
    online: bool
    last_seen: datetime | None
    mode: str
    motion: dict[str, Any]
    health: dict[str, Any]
    sensors: dict[str, Any]
    capabilities: list[str] = Field(default_factory=list)
    # Versions the robot reported; a missing key means not reported.
    software: dict[str, str] = Field(default_factory=dict)
    active_task_id: str | None
    latest_task: TaskView | None
