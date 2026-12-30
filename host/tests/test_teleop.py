import math
import unittest

from redbot_swarm.models import TwistCommand
from redbot_swarm.motion.teleop import teleop_wheel_targets
from redbot_swarm.remote.teleop import (
    TELEOP_MAX_ANGULAR_RAD_S,
    TELEOP_MAX_LINEAR_M_S,
    teleop_action_twist,
    validate_teleop_twist,
)


class TeleopLimitTests(unittest.TestCase):
    def test_actions_map_to_bounded_twists(self) -> None:
        self.assertEqual(teleop_action_twist("forward", 0.1, 1.0), (0.1, 0.0))
        self.assertEqual(teleop_action_twist("backward", 0.1, 1.0), (-0.1, 0.0))
        self.assertEqual(teleop_action_twist("left", 0.1, 1.0), (0.0, 1.0))
        self.assertEqual(teleop_action_twist("right", 0.1, 1.0), (0.0, -1.0))
        self.assertEqual(teleop_action_twist("stop", 0.1, 1.0), (0.0, 0.0))

    # Verifies: TEL-007
    def test_rejects_out_of_range_or_unsupported_commands(self) -> None:
        for linear, angular in (
            (TELEOP_MAX_LINEAR_M_S + 0.01, 0.0),
            (-TELEOP_MAX_LINEAR_M_S - 0.01, 0.0),
            (0.0, TELEOP_MAX_ANGULAR_RAD_S + 0.01),
            (0.0, -TELEOP_MAX_ANGULAR_RAD_S - 0.01),
            (math.nan, 0.0),
            (0.0, math.inf),
            (True, 0.0),
        ):
            with (
                self.subTest(linear=linear, angular=angular),
                self.assertRaises(ValueError),
            ):
                validate_teleop_twist(linear, angular)

        with self.assertRaises(ValueError):
            teleop_action_twist("spin", 0.1, 1.0)
        with self.assertRaises(ValueError):
            teleop_action_twist("forward", 0.0, 1.0)


class TeleopKinematicsTests(unittest.TestCase):
    def test_turning_uses_track_width_and_respects_wheel_limit(self) -> None:
        targets = teleop_wheel_targets(
            TwistCommand(0.0, 2.0),
            wheel_radius_m=0.03,
            track_width_m=0.13,
        )
        self.assertAlmostEqual(targets.left_rad_s, -0.13 / 0.03)
        self.assertAlmostEqual(targets.right_rad_s, 0.13 / 0.03)

        limited = teleop_wheel_targets(
            TwistCommand(0.0, 2.0),
            wheel_radius_m=0.01,
            track_width_m=0.13,
            max_wheel_rad_s=5.0,
        )
        self.assertAlmostEqual(abs(limited.left_rad_s), 5.0)
        self.assertAlmostEqual(abs(limited.right_rad_s), 5.0)
        self.assertAlmostEqual(limited.left_rad_s, -limited.right_rad_s)


if __name__ == "__main__":
    unittest.main()
