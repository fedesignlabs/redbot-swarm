"""Unit tests for the Webots-to-Pico sensor conversions."""

import math
import sys
import unittest
from pathlib import Path

CONTROLLER = (
    Path(__file__).resolve().parent / "webots" / "controllers" / "redbot_bridge"
)
SUPERVISOR = (
    Path(__file__).resolve().parent / "webots" / "controllers" / "fleet_supervisor"
)
sys.path.insert(0, str(CONTROLLER))
sys.path.insert(0, str(SUPERVISOR))

from pose import format_pose, heading_rad  # noqa: E402
from sensors import (  # noqa: E402
    ENCODER_COUNTS_PER_REV,
    cliff_to_drop_off_mask,
    distance_to_range_mm,
    imu_to_raw,
    wheel_angle_to_counts,
)


class DistanceConversionTests(unittest.TestCase):
    def test_valid_range_passes_through(self) -> None:
        self.assertEqual(distance_to_range_mm(20.0), 20)
        self.assertEqual(distance_to_range_mm(1000.0), 1000)
        self.assertEqual(distance_to_range_mm(4000.0), 4000)

    def test_out_of_window_or_non_finite_is_no_echo(self) -> None:
        self.assertEqual(distance_to_range_mm(19.9), -1)
        self.assertEqual(distance_to_range_mm(4000.4), -1)
        self.assertEqual(distance_to_range_mm(math.inf), -1)
        self.assertEqual(distance_to_range_mm(math.nan), -1)


class ImuConversionTests(unittest.TestCase):
    def test_stationary_accelerometer_is_one_g(self) -> None:
        raw = imu_to_raw([0.0, 0.0, 9.81], [0.0, 0.0, 0.0])
        self.assertEqual(raw, (0, 0, 16384, 0, 0, 0))

    def test_gyro_uses_degrees_per_second(self) -> None:
        raw = imu_to_raw([0.0, 0.0, 0.0], [0.0, 0.0, math.pi / 2])
        self.assertEqual(raw, (0, 0, 0, 0, 0, round(90.0 * 131.0)))

    def test_non_finite_values_become_zero(self) -> None:
        raw = imu_to_raw([math.nan, 0.0, 9.81], [0.0, 0.0, 0.0])
        self.assertEqual(raw, (0, 0, 0, 0, 0, 0))


class EncoderConversionTests(unittest.TestCase):
    def test_one_revolution_is_counts_per_rev(self) -> None:
        self.assertEqual(wheel_angle_to_counts(2 * math.pi), ENCODER_COUNTS_PER_REV)
        self.assertEqual(wheel_angle_to_counts(-2 * math.pi), -ENCODER_COUNTS_PER_REV)
        self.assertEqual(wheel_angle_to_counts(0.0), 0)

    def test_non_finite_angle_is_zero(self) -> None:
        self.assertEqual(wheel_angle_to_counts(math.nan), 0)
        self.assertEqual(wheel_angle_to_counts(math.inf), 0)


class CliffConversionTests(unittest.TestCase):
    def test_floor_is_clear(self) -> None:
        self.assertEqual(cliff_to_drop_off_mask(0.0, 0.0, 0.0), 0)

    def test_each_sensor_sets_its_bit(self) -> None:
        self.assertEqual(cliff_to_drop_off_mask(1.0, 0.0, 0.0), 1)
        self.assertEqual(cliff_to_drop_off_mask(0.0, 1.0, 0.0), 2)
        self.assertEqual(cliff_to_drop_off_mask(0.0, 0.0, 1.0), 4)
        self.assertEqual(cliff_to_drop_off_mask(1.0, 1.0, 1.0), 7)

    def test_non_finite_value_is_a_drop(self) -> None:
        self.assertEqual(cliff_to_drop_off_mask(math.nan, 0.0, 0.0), 1)
        self.assertEqual(cliff_to_drop_off_mask(0.0, math.inf, 0.0), 2)


class PoseTests(unittest.TestCase):
    def test_identity_heading_is_zero(self) -> None:
        self.assertAlmostEqual(heading_rad([1, 0, 0, 0, 1, 0, 0, 0, 1]), 0.0)

    def test_turned_left_is_positive_yaw(self) -> None:
        # Local x points to world +y after a +90 deg yaw.
        orientation = [0, -1, 0, 1, 0, 0, 0, 0, 1]
        self.assertAlmostEqual(heading_rad(orientation), math.pi / 2)

    def test_invalid_orientation_is_zero(self) -> None:
        self.assertEqual(heading_rad([math.nan] * 9), 0.0)
        self.assertEqual(heading_rad([]), 0.0)

    def test_label_format(self) -> None:
        self.assertEqual(
            format_pose("robot-01", 1.0, -0.5, math.pi / 2),
            "robot-01  x=1.00 y=-0.50 yaw=90deg",
        )


if __name__ == "__main__":
    unittest.main()
