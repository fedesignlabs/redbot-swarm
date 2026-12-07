import math

from redbot_swarm.models import TwistCommand, WheelTargets


def differential_drive_targets(
    command: TwistCommand,
    wheel_radius_m: float,
    track_width_m: float,
) -> WheelTargets:
    """Convert body velocity to left/right wheel angular velocities."""
    if not math.isfinite(wheel_radius_m) or wheel_radius_m <= 0.0:
        raise ValueError("wheel_radius_m must be finite and greater than zero")
    if not math.isfinite(track_width_m) or track_width_m <= 0.0:
        raise ValueError("track_width_m must be finite and greater than zero")

    half_yaw_speed = command.angular_rad_s * track_width_m / 2.0
    left_rad_s = (command.linear_m_s - half_yaw_speed) / wheel_radius_m
    right_rad_s = (command.linear_m_s + half_yaw_speed) / wheel_radius_m
    if not math.isfinite(left_rad_s) or not math.isfinite(right_rad_s):
        raise ValueError("Wheel targets must be finite")

    return WheelTargets(left_rad_s=left_rad_s, right_rad_s=right_rad_s)
