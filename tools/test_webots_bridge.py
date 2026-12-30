"""Unit tests for the Webots-to-Pico sensor conversions."""

import math
import sys
import unittest
from pathlib import Path

CONTROLLER = (
    Path(__file__).resolve().parent / "webots" / "controllers" / "redbot_bridge"
)
sys.path.insert(0, str(CONTROLLER))

from sensors import distance_to_range_mm, imu_to_raw  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
