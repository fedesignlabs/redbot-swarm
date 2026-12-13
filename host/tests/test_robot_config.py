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
