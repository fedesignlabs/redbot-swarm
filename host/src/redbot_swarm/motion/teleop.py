"""Wheel-target conversion for live teleoperation."""

import math

from redbot_swarm.models import TwistCommand, WheelTargets
from redbot_swarm.motion.forward_task import MAX_WHEEL_TARGET_RAD_S
from redbot_swarm.motion.kinematics import differential_drive_targets


def teleop_wheel_targets(
    command: TwistCommand,
    wheel_radius_m: float,
    track_width_m: float,
    max_wheel_rad_s: float = MAX_WHEEL_TARGET_RAD_S,
) -> WheelTargets:
    """Convert a body velocity to wheel targets, scaling down to the motor limit."""
    if not math.isfinite(max_wheel_rad_s) or max_wheel_rad_s <= 0.0:
        raise ValueError("max_wheel_rad_s must be finite and greater than zero")
    targets = differential_drive_targets(command, wheel_radius_m, track_width_m)
    peak = max(abs(targets.left_rad_s), abs(targets.right_rad_s))
    if peak > max_wheel_rad_s:
        scale = max_wheel_rad_s / peak
        return WheelTargets(
            left_rad_s=targets.left_rad_s * scale,
            right_rad_s=targets.right_rad_s * scale,
        )
    return targets
