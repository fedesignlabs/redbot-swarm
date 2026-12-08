import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from redbot_swarm.cli import main


class HostCliTests(unittest.TestCase):
    def test_dry_run_prints_key_and_wheel_targets(self) -> None:
        output = io.StringIO()

        with redirect_stdout(output):
            result = main(
                [
                    "--robot-id",
                    "robot-01",
                    "--wheel-radius-m",
                    "0.05",
                    "--track-width-m",
                    "0.30",
                    "--linear-m-s",
                    "0.10",
                    "--angular-rad-s",
                    "1.0",
                ]
            )

        self.assertEqual(result, 0)
        self.assertIn("DRY RUN ONLY", output.getvalue())
        self.assertIn(
            "planned_velocity_command_key: swarm/robot/robot-01/cmd/vel",
            output.getvalue(),
        )
        self.assertIn(
            "wheel_targets: left_rad_s=-1, right_rad_s=5",
            output.getvalue(),
        )

    def test_invalid_geometry_exits_with_an_error(self) -> None:
        error = io.StringIO()

        with redirect_stderr(error):
            with self.assertRaises(SystemExit) as raised:
                main(
                    [
                        "--robot-id",
                        "robot-01",
                        "--wheel-radius-m",
                        "0",
                        "--track-width-m",
                        "0.30",
                        "--linear-m-s",
                        "0.10",
                        "--angular-rad-s",
                        "0",
                    ]
                )

        self.assertEqual(raised.exception.code, 2)
        self.assertIn(
            "wheel_radius_m must be finite and greater than zero",
            error.getvalue(),
        )


if __name__ == "__main__":
    unittest.main()
