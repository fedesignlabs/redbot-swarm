"""Run the real server, Zero agent and Pico controller code together on Linux."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import zenoh
from redbot_swarm.models import WheelTargets
from redbot_swarm.uart import encode_wheel_targets

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from virtual_robot import (  # noqa: E402
    BUTTON,
    FRONT_BUMPER,
    FULL_SCALE_RAD_S,
    LED_LEFT_A,
    LEFT_IN1,
    LEFT_IN2,
    PWM_WRAP,
    RIGHT_IN3,
    RIGHT_IN4,
    WHEEL_RADIUS_M,
    StraightLineWorld,
    VirtualRobot,
)

PICO_SIM = os.environ.get("REDBOT_PICO_SIM")
ROBOT_ID = "robot-01"
SPEED_M_S = 0.05
TELEOP_SPEED_M_S = 0.10
TASKS_PATH = f"/api/robots/{ROBOT_ID}/tasks"
VELOCITY_PATH = f"/api/robots/{ROBOT_ID}/velocity"
FULL_PWM = SPEED_M_S / WHEEL_RADIUS_M / FULL_SCALE_RAD_S * PWM_WRAP
TELEOP_PWM = TELEOP_SPEED_M_S / WHEEL_RADIUS_M / FULL_SCALE_RAD_S * PWM_WRAP


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(PICO_SIM, "set REDBOT_PICO_SIM to the redbot_pico_sim binary")
class SoftwareInTheLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)

        endpoint = f"tcp/127.0.0.1:{free_port()}"
        self.router_config = zenoh.Config.from_json5(
            json.dumps(
                {
                    "mode": "router",
                    "listen": {"endpoints": [endpoint]},
                    "scouting": {"multicast": {"enabled": False}},
                }
            )
        )
        self.router = zenoh.open(self.router_config)
        self.addCleanup(lambda: self.router.close())

        self.endpoint = endpoint
        self.robot = VirtualRobot(ROBOT_ID, endpoint, Path(str(PICO_SIM)), self.temp)
        self.addCleanup(self.robot.close)
        self.pico = self.robot.pico
        self.pico.set_range_mm(1000)
        self.pico.connect_drop_off(0)

        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.robot.start_process(
            "server",
            [
                sys.executable,
                "-m",
                "redbot_swarm_server",
                "--port",
                str(port),
                "--database",
                str(self.temp / "server.sqlite3"),
            ],
            env={"REDBOT_ZENOH_ENDPOINT": endpoint},
        )

    def wait_for(
        self, description: str, condition: Callable[[], bool], timeout: float = 15.0
    ) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            failure = self.robot.failure()
            if failure is not None:
                self.fail(failure)
            if condition():
                return
            time.sleep(0.01)
        self.fail(
            f"timed out waiting for {description}; "
            f"motor PWM {self.pico.motor_pwm()}\n{self.robot.logs()}"
        )

    def api(
        self, path: str, body: dict[str, Any] | None = None, method: str | None = None
    ) -> Any:
        request = urllib.request.Request(
            self.url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)

    def robot_sees_range(self, distance_m: float) -> bool:
        try:
            robots = self.api("/api/robots")
        except (urllib.error.URLError, ConnectionError):
            return False
        return any(
            robot["robot_id"] == ROBOT_ID
            and robot["online"]
            and robot["sensors"].get("front_range_m") == distance_m
            for robot in robots
        )

    def sensor(self, name: str) -> dict[str, Any]:
        return self.api("/api/robots")[0]["sensors"][name]

    def task(self) -> dict[str, Any]:
        return self.api(TASKS_PATH)[0]

    def pwm_is(self, expected: float) -> bool:
        return all(abs(level - expected) <= 2 for level in self.pico.motor_pwm())

    def start_driving(self) -> None:
        self.wait_for("robot telemetry", lambda: self.robot_sees_range(1.0), 30)
        self.assertTrue(self.pico.motors_off())
        self.api(
            TASKS_PATH,
            {
                "task_type": "forward_until_obstacle",
                "parameters": {"speed_m_s": SPEED_M_S, "max_duration_s": 60},
            },
        )
        self.wait_for("requested motor speed", lambda: self.pwm_is(FULL_PWM))
        self.wait_for("running task", lambda: self.task()["status"] == "running")

    def wait_for_zero_command(self) -> None:
        # The Pico watchdog also stops the motors, so check the command itself.
        self.wait_for(
            "zero wheel command",
            lambda: (
                "CMD: wheel targets left=0.00 right=0.00"
                in (self.temp / "pico.log").read_text(errors="replace")
            ),
        )

    def assert_motors_stay_off(self, duration_s: float = 1.0) -> None:
        deadline = time.monotonic() + duration_s
        while time.monotonic() < deadline:
            self.assertTrue(self.pico.motors_off())
            time.sleep(0.005)

    # Verifies: SAF-005, SAF-006
    def test_forward_task_slows_and_stops_at_obstacle(self) -> None:
        self.start_driving()
        directions = [
            self.pico.output(pin) for pin in (LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4)
        ]
        self.assertEqual(directions, [1, 0, 1, 0])

        self.pico.set_range_mm(90)
        self.wait_for("reduced motor speed", lambda: self.pwm_is(FULL_PWM * 0.8))

        self.pico.set_range_mm(40)
        self.wait_for("stopped motors", self.pico.motors_off)
        self.wait_for("completed task", lambda: self.task()["status"] == "completed")
        self.assertEqual(self.task()["message"], "obstacle detected; stopped")

        self.pico.set_range_mm(1000)
        self.wait_for("cleared obstacle", lambda: self.robot_sees_range(1.0))
        self.assert_motors_stay_off()

    # Verifies: SAF-001
    def test_motors_stop_when_agent_is_killed(self) -> None:
        self.start_driving()

        killed_at = time.monotonic()
        self.robot.stop_process("agent")
        self.wait_for("stopped motors", self.pico.motors_off)
        elapsed = time.monotonic() - killed_at

        # The last command can precede the kill by one 100 ms interval.
        self.assertGreater(elapsed, 0.5)
        self.assertLess(elapsed, 1.5)
        self.assert_motors_stay_off()

    # Verifies: SAF-013, SAF-015
    def test_forward_task_stops_when_drop_off_is_detected(self) -> None:
        self.start_driving()

        self.pico.connect_drop_off(2)
        self.wait_for("stopped motors", self.pico.motors_off)
        self.wait_for_zero_command()
        self.wait_for("failed task", lambda: self.task()["status"] == "failed")
        self.assertEqual(
            self.task()["message"], "front drop-off sensor detected a drop"
        )

        self.pico.connect_drop_off(0)
        self.assert_motors_stay_off()

    # Verifies: SAF-002
    def test_forward_task_fails_when_front_bumper_is_pressed(self) -> None:
        self.start_driving()

        self.pico.set_input(FRONT_BUMPER, True)
        self.wait_for("stopped motors", self.pico.motors_off)
        self.wait_for_zero_command()
        self.wait_for("failed task", lambda: self.task()["status"] == "failed")
        self.assertEqual(self.task()["message"], "front bumper is pressed")

        self.pico.set_input(FRONT_BUMPER, False)
        self.assert_motors_stay_off()

    # Verifies: SAF-003, SAF-006
    def test_forward_task_fails_when_range_sensor_stops_responding(self) -> None:
        self.start_driving()

        self.pico.set_range_mm(-1)
        self.wait_for("stopped motors", self.pico.motors_off)
        self.wait_for_zero_command()
        self.wait_for("failed task", lambda: self.task()["status"] == "failed")
        self.assertEqual(self.task()["message"], "front range data is stale or invalid")

        self.pico.set_range_mm(1000)
        self.wait_for("restored range", lambda: self.robot_sees_range(1.0))
        self.assert_motors_stay_off()

    # Verifies: SAF-007
    def test_motors_stop_when_task_is_cancelled(self) -> None:
        self.start_driving()

        self.api(f"{TASKS_PATH}/{self.task()['task_id']}/cancel", method="POST")
        self.wait_for("stopped motors", self.pico.motors_off)
        self.wait_for_zero_command()
        self.assert_motors_stay_off()
        self.assertEqual(self.task()["status"], "cancelled")

    # Verifies: TASK-002
    def test_task_continues_during_router_outage_and_syncs_afterwards(self) -> None:
        self.start_driving()

        self.router.close()
        self.wait_for("offline robot", lambda: not self.api("/api/robots")[0]["online"])
        self.assertTrue(self.pwm_is(FULL_PWM))

        self.pico.set_range_mm(40)
        self.wait_for("stopped motors", self.pico.motors_off)
        self.wait_for_zero_command()
        self.assertEqual(self.task()["status"], "running")

        self.router = zenoh.open(self.router_config)
        self.wait_for(
            "completed task", lambda: self.task()["status"] == "completed", 30
        )
        self.assertEqual(self.task()["message"], "obstacle detected; stopped")

    # Verifies: TEL-008
    def test_dashboard_velocity_teleoperation_drives_and_expires(self) -> None:
        self.wait_for("robot telemetry", lambda: self.robot_sees_range(1.0), 30)
        self.assertTrue(self.pico.motors_off())

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            self.api(
                VELOCITY_PATH,
                {"linear_m_s": TELEOP_SPEED_M_S, "angular_rad_s": 0.0},
            )
            self.wait_for("teleop motor speed", lambda: self.pwm_is(TELEOP_PWM))
            if time.monotonic() < deadline:
                time.sleep(0.15)
        self.assertTrue(self.pwm_is(TELEOP_PWM))

        self.wait_for("motors stop after teleop expiry", self.pico.motors_off, 3.0)
        self.assert_motors_stay_off()

    # Verifies: SAF-011
    def test_motors_stay_off_after_boot_until_wheel_command(self) -> None:
        def telemetry_with_motors_off() -> bool:
            self.assertTrue(self.pico.motors_off())
            return self.robot_sees_range(1.0)

        self.wait_for("robot telemetry", telemetry_with_motors_off, 30)
        self.api(
            f"/api/robots/{ROBOT_ID}/leds",
            {"left_a": 200, "left_b": 0, "right_a": 0, "right_b": 0},
            method="PUT",
        )
        self.wait_for("LED command", lambda: self.pico.output(LED_LEFT_A) == 200)
        self.assert_motors_stay_off(2.0)

        self.start_driving()

    # Verifies: SAF-012
    def test_stalled_uart_task_resets_pico_and_keeps_motors_off(self) -> None:
        stall_build = Path(str(PICO_SIM)).with_name("redbot_pico_sim_stall")
        self.robot.stop_process("pico")
        self.robot.start_pico(stall_build)
        self.start_driving()

        pressed_at = time.monotonic()
        self.pico.set_input(BUTTON, True)
        self.wait_for("stopped motors", self.pico.motors_off)
        elapsed = time.monotonic() - pressed_at
        self.assertGreater(elapsed, 0.4)
        self.assertLess(elapsed, 1.5)
        self.wait_for(
            "halt after watchdog reset",
            lambda: (
                "FATAL: hardware watchdog reset"
                in (self.temp / "pico.log").read_text(errors="replace")
            ),
        )
        self.wait_for("failed task", lambda: self.task()["status"] == "failed")
        self.pico.set_input(BUTTON, False)

        # The agent no longer sends motion commands, so send them directly.
        command = encode_wheel_targets(WheelTargets(2.0, 2.0), 0)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            os.write(self.robot.host_uart, command)
            self.assert_motors_stay_off(0.1)

        self.robot.stop_process("pico")
        self.robot.start_pico(stall_build)

        def drives_again() -> bool:
            os.write(self.robot.host_uart, command)
            return self.pwm_is(2.0 / FULL_SCALE_RAD_S * PWM_WRAP)

        self.wait_for("motors after manual reset", drives_again)

    # Verifies: TEL-003
    def test_encoder_counts_reach_server(self) -> None:
        self.wait_for("robot telemetry", lambda: self.robot_sees_range(1.0), 30)
        self.assertEqual(
            self.sensor("encoders"),
            {"status": "ok", "left_count": 0, "right_count": 0},
        )
        self.pico.set_encoder_counts(1234, -56)
        self.wait_for(
            "encoder counts",
            lambda: (
                self.sensor("encoders")
                == {"status": "ok", "left_count": 1234, "right_count": -56}
            ),
        )

    def test_i2c_sensor_readings_and_faults_reach_server(self) -> None:
        def environment_is(temperature_c: float, humidity: float) -> bool:
            reading = self.sensor("environment")
            return (
                reading["status"] == "ok"
                and abs(reading["temperature_c"] - temperature_c) < 0.01
                and abs(reading["relative_humidity_percent"] - humidity) < 0.01
            )

        self.pico.connect_imu(accel=(8192, -4096, 16384), gyro=(131, -262, 393))
        self.pico.connect_sht41(temperature=26214, humidity=29360)
        self.wait_for("robot telemetry", lambda: self.robot_sees_range(1.0), 30)
        imu = {
            "status": "ok",
            "accel_g": {"x": 0.5, "y": -0.25, "z": 1.0},
            "gyro_dps": {"x": 1.0, "y": -2.0, "z": 3.0},
        }
        self.wait_for("IMU reading", lambda: self.sensor("imu") == imu)
        self.wait_for("SHT41 reading", lambda: environment_is(25.0, 50.0))

        self.pico.disconnect_imu()
        self.pico.connect_sht41(temperature=26214, humidity=29360, corrupt=True)
        self.wait_for("IMU error", lambda: self.sensor("imu") == {"status": "error"})
        self.wait_for(
            "SHT41 error", lambda: self.sensor("environment") == {"status": "error"}
        )

        self.pico.connect_imu(accel=(0, 0, -16384), gyro=(0, 0, 0))
        self.pico.connect_sht41(temperature=13107, humidity=16777)
        imu = {
            "status": "ok",
            "accel_g": {"x": 0.0, "y": 0.0, "z": -1.0},
            "gyro_dps": {"x": 0.0, "y": 0.0, "z": 0.0},
        }
        self.wait_for("IMU recovery", lambda: self.sensor("imu") == imu)
        self.wait_for("SHT41 recovery", lambda: environment_is(-10.0, 26.0))

    def test_launcher_runs_second_robot_against_same_server(self) -> None:
        launcher = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "tools" / "virtual_robot.py"),
                "--robot-id",
                "virtual-02",
                "--endpoint",
                self.endpoint,
                "--pico-sim",
                str(PICO_SIM),
                "--range-mm",
                "200",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
        )
        self.addCleanup(launcher.wait, 10)
        self.addCleanup(launcher.terminate)
        assert launcher.stdin is not None
        self.addCleanup(launcher.stdin.close)

        def second_robot() -> dict[str, Any]:
            robots = {robot["robot_id"]: robot for robot in self.api("/api/robots")}
            return robots.get("virtual-02", {"sensors": {}})

        self.wait_for("first robot", lambda: self.robot_sees_range(1.0), 30)
        self.wait_for(
            "second robot",
            lambda: second_robot()["sensors"].get("front_range_m") == 0.2,
            30,
        )
        tasks_path = "/api/robots/virtual-02/tasks"
        self.api(
            tasks_path,
            {
                "task_type": "forward_until_obstacle",
                "parameters": {"speed_m_s": 0.1, "max_duration_s": 30},
            },
        )
        self.wait_for(
            "second robot at obstacle",
            lambda: self.api(tasks_path)[0]["status"] == "completed",
            25,
        )
        self.assertEqual(
            self.api(tasks_path)[0]["message"], "obstacle detected; stopped"
        )
        self.assertTrue(self.pico.motors_off())

        launcher.stdin.write(b"front on\nrange 500\n")
        launcher.stdin.flush()
        self.wait_for(
            "typed sensor values",
            lambda: (
                second_robot()["sensors"]["front_range_m"] == 0.5
                and second_robot()["sensors"]["bumpers"]["front_pressed"]
            ),
        )
        launcher.stdin.write(b"quit\n")
        launcher.stdin.flush()
        self.assertEqual(launcher.wait(10), 0)


class StraightLineWorldTests(unittest.TestCase):
    def test_range_follows_average_forward_speed(self) -> None:
        world = StraightLineWorld(200)
        world.step(0.5, 2.0, 2.0)
        self.assertAlmostEqual(world.range_mm, 170)
        world.step(1.0, 2.0, -2.0)
        self.assertAlmostEqual(world.range_mm, 170)
        world.step(1.0, -1.0, -1.0)
        self.assertAlmostEqual(world.range_mm, 200)
        world.step(0.5, 0.0, 0.0)
        self.assertAlmostEqual(world.range_mm, 200)
        world.step(100.0, 5.0, 5.0)
        self.assertEqual(world.range_mm, 0)


if __name__ == "__main__":
    unittest.main()
