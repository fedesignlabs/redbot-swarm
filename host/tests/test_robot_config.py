from pathlib import Path
import tempfile
import unittest

from redbot_swarm.robot_config import RobotConfig, validate_bus_endpoint


class RobotConfigTests(unittest.TestCase):
    def test_loads_robot_identity_and_installed_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "robot.toml"
            path.write_text(
                'robot_id = "robot-01"\ncapabilities = ["leds", "front_range"]\n'
                '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                encoding="utf-8",
            )
            config = RobotConfig.load(path)
        self.assertEqual(config.robot_id, "robot-01")
        self.assertEqual(config.capabilities, ("leds", "front_range"))
        self.assertIsNone(config.wheel_radius_m)

    def test_drive_capability_requires_front_range_and_wheel_radius(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "robot.toml"
            path.write_text(
                'robot_id = "robot-01"\n'
                'capabilities = ["front_range", "drive_open_loop"]\n'
                '[drive]\nwheel_radius_m = 0.03\n'
                '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                encoding="utf-8",
            )
            config = RobotConfig.load(path)
        self.assertEqual(config.wheel_radius_m, 0.03)

        for content in (
            'capabilities = ["drive_open_loop"]\n',
            'capabilities = ["front_range", "drive_open_loop"]\n',
        ):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    'robot_id = "robot-01"\n'
                    + content
                    + '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    RobotConfig.load(path)

    def test_rejects_invalid_wheel_radius(self) -> None:
        for radius in ("0", "-0.03", "nan", "inf", '"not-a-number"'):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    'robot_id = "robot-01"\ncapabilities = ["front_range"]\n'
                    f'[drive]\nwheel_radius_m = {radius}\n'
                    '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    RobotConfig.load(path)

    def test_rejects_unsafe_endpoints(self) -> None:
        for endpoint in (
            "tcp/0.0.0.0:7447", "tcp/192.168.1.2:7447",
            "tcp/localhost:0", "tcp/localhost:65536", "udp/localhost:7447",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                validate_bus_endpoint(endpoint)

    def test_rejects_invalid_id_and_duplicate_capabilities(self) -> None:
        for robot_id, capabilities in (
            ("robot/*", '["leds"]'),
            ("robot-01", '["leds", "leds"]'),
            ("robot-01", '[""]'),
            ("robot-01", '["Uppercase"]'),
            ("robot-01", str([f"cap_{i}" for i in range(65)]).replace("'", '"')),
        ):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    f'robot_id = "{robot_id}"\ncapabilities = {capabilities}\n'
                    '[zenoh]\nendpoint = "tcp/localhost:7447"\n',
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    RobotConfig.load(path)
