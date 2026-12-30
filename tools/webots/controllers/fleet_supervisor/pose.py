"""Pose helpers for the Webots fleet supervisor overlay."""

from __future__ import annotations

import math


def heading_rad(orientation: list[float]) -> float:
    """Return the yaw (rad) of a flat robot from its 3x3 orientation matrix.

    Webots returns the orientation as a row-major matrix where the first
    column is the world direction of the node's local x axis (robot forward):
    [R[0] R[1] R[2]
     R[3] R[4] R[5]
     R[6] R[7] R[8]]
    """
    if len(orientation) != 9 or not all(math.isfinite(v) for v in orientation):
        return 0.0
    return math.atan2(orientation[3], orientation[0])


def format_pose(robot_id: str, x: float, y: float, heading: float) -> str:
    """Return a short one-line label for a robot pose."""
    return f"{robot_id}  x={x:.2f} y={y:.2f} yaw={math.degrees(heading):.0f}deg"
