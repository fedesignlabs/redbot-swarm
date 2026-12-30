"""Unit conversions between Webots sensor values and the simulated Pico."""

from __future__ import annotations

import math

# MPU-6050 defaults used by firmware/drivers/mpu6050.c: +/-2 g, +/-250 deg/s.
ACCEL_COUNTS_PER_G = 16384.0
GYRO_COUNTS_PER_DPS = 131.0
# Same valid window as firmware/include/redbot/obstacle_guard.h.
MIN_RANGE_MM = 20
MAX_RANGE_MM = 4000
GRAVITY_M_S2 = 9.81
# Placeholder until the encoder is selected and measured as described in
# docs/WIRING.md; the PIO counter counts every edge of both channels.
ENCODER_COUNTS_PER_REV = 24


def distance_to_range_mm(value: float) -> int:
    """Convert the range sensor's millimetre value to the Pico's input.

    The RedBot proto lookup table maps metres to millimetres, and an
    out-of-range or non-finite value is reported as no echo (-1).
    """
    if not math.isfinite(value) or not MIN_RANGE_MM <= value <= MAX_RANGE_MM:
        return -1
    return int(value)


def imu_to_raw(accel: list[float], gyro: list[float]) -> tuple[int, ...]:
    """Convert Webots accelerometer (m/s2) and gyro (rad/s) to MPU-6050 raw."""
    if not all(math.isfinite(v) for v in (*accel, *gyro)):
        return tuple(0 for _ in range(6))
    accel_raw = tuple(
        round(value / GRAVITY_M_S2 * ACCEL_COUNTS_PER_G) for value in accel
    )
    gyro_raw = tuple(round(math.degrees(value) * GYRO_COUNTS_PER_DPS) for value in gyro)
    return (*accel_raw, *gyro_raw)


def wheel_angle_to_counts(radians: float) -> int:
    """Convert a Webots hinge-joint angle (rad) to quadrature edge counts.

    The position sensor reports the accumulated joint angle, the same
    quantity the Pico's PIO counter accumulates from boot.
    """
    if not math.isfinite(radians):
        return 0
    return round(radians / (2.0 * math.pi) * ENCODER_COUNTS_PER_REV)


def cliff_to_drop_off_mask(left: float, center: float, right: float) -> int:
    """Convert Webots cliff sensor values to the Pico's 3-bit drop mask.

    A cliff sensor's lookup table returns 1 when its ray finds no floor, which
    is a detected drop, and 0 over the floor. Bit 0 is left, bit 1 center and
    bit 2 right, matching the MCP23017 GPA0-GPA2 wiring in docs/WIRING.md. A
    non-finite value is treated as a drop, as a disconnected sensor is
    electrically.
    """
    mask = 0
    for bit, value in enumerate((left, center, right)):
        if not math.isfinite(value) or value > 0:
            mask |= 1 << bit
    return mask
