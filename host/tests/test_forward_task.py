import unittest

from redbot_swarm.motion.forward_task import ForwardTaskParameters


class ForwardTaskParameterTests(unittest.TestCase):
    def test_defaults_are_bounded_and_produce_equal_forward_wheel_targets(self) -> None:
        parameters = ForwardTaskParameters.parse({})
        self.assertEqual(parameters.speed_m_s, 0.05)
        self.assertEqual(parameters.max_duration_s, 30.0)
        targets = parameters.wheel_targets(0.03)
        self.assertAlmostEqual(targets.left_rad_s, 0.05 / 0.03)
        self.assertEqual(targets.left_rad_s, targets.right_rad_s)

    # Verifies: SAF-009
    def test_rejects_unsafe_or_misspelled_parameters(self) -> None:
        for values in (
            {"speed_m_s": 0.251},  # this should point to where the max speed is defined
            {"speed_m_s": 0.0},
            {"max_duration_s": 60.1},
            {"max_duration_s": True},
            {"speed": 0.02},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                ForwardTaskParameters.parse(values)

    def test_rejects_targets_above_motor_full_scale(self) -> None:
        parameters = ForwardTaskParameters.parse({"speed_m_s": 0.05})
        with self.assertRaisesRegex(ValueError, "exceeds"):
            parameters.wheel_targets(0.005)
