import tempfile
import unittest
from pathlib import Path

from redbot_swarm.robot_config import (
    MIC_DEFAULT_DEVICE,
    RobotConfig,
    validate_bus_endpoint,
)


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

    # Verifies: SAF-010
    def test_drive_capability_requires_front_range_and_wheel_radius(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "robot.toml"
            path.write_text(
                'robot_id = "robot-01"\n'
                'capabilities = ["front_range", "front_drop_off", '
                '"drive_open_loop"]\n'
                "[drive]\nwheel_radius_m = 0.03\ntrack_width_m = 0.13\n"
                '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                encoding="utf-8",
            )
            config = RobotConfig.load(path)
        self.assertEqual(config.wheel_radius_m, 0.03)
        self.assertEqual(config.track_width_m, 0.13)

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

    def test_default_track_width_and_invalid_track_width(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "robot.toml"
            path.write_text(
                'robot_id = "robot-01"\n'
                'capabilities = ["front_range", "front_drop_off", '
                '"drive_open_loop"]\n'
                "[drive]\nwheel_radius_m = 0.03\n"
                '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                encoding="utf-8",
            )
            self.assertEqual(RobotConfig.load(path).track_width_m, 0.13)

        for width in ("0", "-0.13", "nan", '"wide"'):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    'robot_id = "robot-01"\ncapabilities = ["front_range"]\n'
                    f"[drive]\nwheel_radius_m = 0.03\ntrack_width_m = {width}\n"
                    '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                    encoding="utf-8",
                )
                with self.subTest(width=width), self.assertRaises(ValueError):
                    RobotConfig.load(path)

    def test_rejects_invalid_wheel_radius(self) -> None:
        for radius in ("0", "-0.03", "nan", "inf", '"not-a-number"'):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    'robot_id = "robot-01"\ncapabilities = ["front_range"]\n'
                    f"[drive]\nwheel_radius_m = {radius}\n"
                    '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    RobotConfig.load(path)

    def test_camera_capability_loads_defaults_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "robot.toml"
            path.write_text(
                'robot_id = "robot-01"\ncapabilities = ["camera"]\n'
                '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                encoding="utf-8",
            )
            config = RobotConfig.load(path)
        self.assertEqual(
            (
                config.camera.fps,
                config.camera.width,
                config.camera.height,
                config.camera.quality,
            ),
            (2, 640, 480, 75),
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "robot.toml"
            path.write_text(
                'robot_id = "robot-01"\ncapabilities = ["camera"]\n'
                "[camera]\nfps = 5\nwidth = 320\nheight = 240\nquality = 60\n"
                '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                encoding="utf-8",
            )
            config = RobotConfig.load(path)
        self.assertEqual(
            (
                config.camera.fps,
                config.camera.width,
                config.camera.height,
                config.camera.quality,
            ),
            (5, 320, 240, 60),
        )

        for camera_table, capabilities in (
            ("[camera]\nfps = 6\n", '["camera"]'),
            ("[camera]\nfps = 0\n", '["camera"]'),
            ("[camera]\nwidth = 159\n", '["camera"]'),
            ("[camera]\nheight = 1921\n", '["camera"]'),
            ("[camera]\nquality = 9\n", '["camera"]'),
            ("[camera]\nquality = 96\n", '["camera"]'),
            ("[camera]\nfps = 2.5\n", '["camera"]'),
            ("[camera]\nfps = 2\n", '["leds"]'),
            ("camera = 3\n", '["camera"]'),
        ):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    'robot_id = "robot-01"\n'
                    f"capabilities = {capabilities}\n"
                    + camera_table
                    + '[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                    encoding="utf-8",
                )
                with self.subTest(camera_table=camera_table, capabilities=capabilities):
                    with self.assertRaises(ValueError):
                        RobotConfig.load(path)

    def test_mic_capability_loads_and_validates_device(self) -> None:
        def load(capability: str, table: str) -> RobotConfig:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "robot.toml"
                path.write_text(
                    f'robot_id = "robot-01"\ncapabilities = ["{capability}"]\n'
                    f'{table}[zenoh]\nendpoint = "tcp/127.0.0.1:7447"\n',
                    encoding="utf-8",
                )
                return RobotConfig.load(path)

        self.assertIsNone(load("leds", "").mic_device)
        self.assertEqual(load("mic", "").mic_device, MIC_DEFAULT_DEVICE)
        self.assertEqual(
            load("mic", '[mic]\ndevice = "plughw:1"\n').mic_device, "plughw:1"
        )
        for capability, table in (
            ("mic", '[mic]\ndevice = ""\n'),
            ("mic", "[mic]\ndevice = 1\n"),
            ("mic", "mic = 1\n"),
            ("leds", '[mic]\ndevice = "plughw:1"\n'),
        ):
            with self.subTest(capability=capability, table=table):
                with self.assertRaises(ValueError):
                    load(capability, table)

    # Verifies: SEC-003
    def test_rejects_unsafe_endpoints(self) -> None:
        for endpoint in (
            "tcp/0.0.0.0:7447",
            "tcp/192.168.1.2:7447",
            "tcp/localhost:0",
            "tcp/localhost:65536",
            "udp/localhost:7447",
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
