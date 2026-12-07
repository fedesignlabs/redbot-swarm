import math
import unittest

from redbot_swarm.models import TwistCommand
from redbot_swarm.motion.kinematics import differential_drive_targets


class DifferentialDriveKinematicsTests(unittest.TestCase):
    def test_forward_command_sets_equal_wheel_speeds(self) -> None:
        targets = differential_drive_targets(
            TwistCommand(linear_m_s=0.2, angular_rad_s=0.0),
            wheel_radius_m=0.05,
            track_width_m=0.3,
        )

        self.assertAlmostEqual(targets.left_rad_s, 4.0)
        self.assertAlmostEqual(targets.right_rad_s, 4.0)

    def test_turn_command_differentiates_wheel_speeds(self) -> None:
        targets = differential_drive_targets(
            TwistCommand(linear_m_s=0.0, angular_rad_s=2.0),
            wheel_radius_m=0.05,
            track_width_m=0.3,
        )

        self.assertAlmostEqual(targets.left_rad_s, -6.0)
        self.assertAlmostEqual(targets.right_rad_s, 6.0)

    def test_rejects_nonphysical_geometry_and_nonfinite_commands(self) -> None:
        command = TwistCommand(linear_m_s=0.1, angular_rad_s=0.0)
        for radius, width in ((0.0, 0.3), (0.05, -0.3), (math.inf, 0.3)):
            with self.subTest(radius=radius, width=width):
                with self.assertRaises(ValueError):
                    differential_drive_targets(command, radius, width)

        with self.assertRaises(ValueError):
            TwistCommand(linear_m_s=math.nan, angular_rad_s=0.0)


if __name__ == "__main__":
    unittest.main()
