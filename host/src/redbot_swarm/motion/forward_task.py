import math
from dataclasses import dataclass
from typing import Any

from redbot_swarm.models import WheelTargets

FORWARD_TASK_TYPE = "forward_until_obstacle"
DEFAULT_FORWARD_SPEED_M_S = 0.05
MAX_FORWARD_SPEED_M_S = 0.05
DEFAULT_FORWARD_DURATION_S = 30.0
MAX_FORWARD_DURATION_S = 60.0
MAX_WHEEL_TARGET_RAD_S = 5.0
OBSTACLE_STOP_DISTANCE_MM = 50
RANGE_FRESHNESS_SECONDS = 0.3


def _is_finite_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class ForwardTaskParameters:
    speed_m_s: float
    max_duration_s: float

    @classmethod
    def parse(cls, parameters: Any) -> "ForwardTaskParameters":
        if not isinstance(parameters, dict):
            raise ValueError("parameters must be an object")
        extra = set(parameters) - {"speed_m_s", "max_duration_s"}
        if extra:
            raise ValueError(f"unsupported parameters: {', '.join(sorted(extra))}")

        speed = parameters.get("speed_m_s", DEFAULT_FORWARD_SPEED_M_S)
        duration = parameters.get("max_duration_s", DEFAULT_FORWARD_DURATION_S)
        if (
            not _is_finite_number(speed)
            or not 0.0 < speed <= MAX_FORWARD_SPEED_M_S
        ):
            raise ValueError(
                f"speed_m_s must be greater than zero and at most "
                f"{MAX_FORWARD_SPEED_M_S:g}"
            )
        if (
            not _is_finite_number(duration)
            or not 1.0 <= duration <= MAX_FORWARD_DURATION_S
        ):
            raise ValueError(
                f"max_duration_s must be from 1 to {MAX_FORWARD_DURATION_S:g}"
            )
        return cls(float(speed), float(duration))

    def wheel_targets(self, wheel_radius_m: float) -> WheelTargets:
        if not math.isfinite(wheel_radius_m) or wheel_radius_m <= 0.0:
            raise ValueError("wheel_radius_m must be finite and greater than zero")
        angular_speed = self.speed_m_s / wheel_radius_m
        if not math.isfinite(angular_speed) or angular_speed > MAX_WHEEL_TARGET_RAD_S:
            raise ValueError(
                f"forward target exceeds {MAX_WHEEL_TARGET_RAD_S:g} rad/s"
            )
        return WheelTargets(angular_speed, angular_speed)
