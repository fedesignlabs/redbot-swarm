"""Live teleoperation command limits, conversion and expiry rules."""

import math
from dataclasses import dataclass
from typing import TypeGuard

from redbot_swarm.models import TwistCommand

TELEOP_MAX_LINEAR_M_S = 0.25
TELEOP_MAX_ANGULAR_RAD_S = 2.0
TELEOP_COMMAND_TTL_SECONDS = 0.5
TELEOP_DEFAULT_LINEAR_M_S = 0.10
TELEOP_DEFAULT_ANGULAR_RAD_S = 1.0

TELEOP_FORWARD = "forward"
TELEOP_BACKWARD = "backward"
TELEOP_TURN_LEFT = "left"
TELEOP_TURN_RIGHT = "right"
TELEOP_STOP = "stop"
TELEOP_ACTIONS = (
    TELEOP_FORWARD,
    TELEOP_BACKWARD,
    TELEOP_TURN_LEFT,
    TELEOP_TURN_RIGHT,
    TELEOP_STOP,
)


def _finite(value: object) -> TypeGuard[int | float]:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def validate_teleop_twist(linear_m_s: object, angular_rad_s: object) -> TwistCommand:
    if not _finite(linear_m_s) or not (
        -TELEOP_MAX_LINEAR_M_S <= linear_m_s <= TELEOP_MAX_LINEAR_M_S
    ):
        raise ValueError(
            "linear_m_s must be finite and between "
            f"-{TELEOP_MAX_LINEAR_M_S:g} and {TELEOP_MAX_LINEAR_M_S:g}"
        )
    if not _finite(angular_rad_s) or not (
        -TELEOP_MAX_ANGULAR_RAD_S <= angular_rad_s <= TELEOP_MAX_ANGULAR_RAD_S
    ):
        raise ValueError(
            "angular_rad_s must be finite and between "
            f"-{TELEOP_MAX_ANGULAR_RAD_S:g} and {TELEOP_MAX_ANGULAR_RAD_S:g}"
        )
    return TwistCommand(float(linear_m_s), float(angular_rad_s))


@dataclass(frozen=True)
class TeleopSample:
    """Latest robot-received velocity command and its local receive time."""

    command: TwistCommand
    received_at: float


def teleop_action_twist(
    action: str, speed: float, turn_speed: float
) -> tuple[float, float]:
    """Return (linear_m_s, angular_rad_s) for a dashboard action."""
    if not _finite(speed) or not 0.0 < speed <= TELEOP_MAX_LINEAR_M_S:
        raise ValueError(
            f"speed must be greater than zero and at most {TELEOP_MAX_LINEAR_M_S:g} m/s"
        )
    if not _finite(turn_speed) or not 0.0 < turn_speed <= TELEOP_MAX_ANGULAR_RAD_S:
        raise ValueError(
            "turn_speed must be greater than zero and at most "
            f"{TELEOP_MAX_ANGULAR_RAD_S:g} rad/s"
        )
    match action:
        case "forward":
            return float(speed), 0.0
        case "backward":
            return -float(speed), 0.0
        case "left":
            return 0.0, float(turn_speed)
        case "right":
            return 0.0, -float(turn_speed)
        case "stop":
            return 0.0, 0.0
        case _:
            raise ValueError(f"unsupported teleop action: {action!r}")
