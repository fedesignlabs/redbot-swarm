import unittest

from redbot_swarm.remote.keys import velocity_command_key


class VelocityCommandKeyTests(unittest.TestCase):
    def test_builds_robot_scoped_key(self) -> None:
        self.assertEqual(
            velocity_command_key("robot-01"),
            "swarm/robot/robot-01/cmd/vel",
        )
        self.assertEqual(
            velocity_command_key("A"),
            "swarm/robot/A/cmd/vel",
        )
        self.assertEqual(
            velocity_command_key("robot_01-test"),
            "swarm/robot/robot_01-test/cmd/vel",
        )

    def test_rejects_invalid_robot_ids(self) -> None:
        for robot_id in (
            "",
            "../robot",
            "robot/01",
            "white space",
            "_robot",
            "robot-é",
            "a\n",
        ):
            with self.subTest(robot_id=robot_id):
                with self.assertRaises(ValueError):
                    velocity_command_key(robot_id)


if __name__ == "__main__":
    unittest.main()
