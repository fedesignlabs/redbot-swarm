"""Run the real server, Zero agent and Pico controller code together on Linux."""

import json
import mmap
import os
import socket
import subprocess
import sys
import tempfile
import time
import tty
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import zenoh
from redbot_swarm.models import WheelTargets
from redbot_swarm.uart import encode_wheel_targets

PICO_SIM = os.environ.get("REDBOT_PICO_SIM")
ROBOT_ID = "robot-01"
WHEEL_RADIUS_M = 0.03
SPEED_M_S = 0.05
PWM_WRAP = 6249
FULL_SCALE_RAD_S = 5.0

# Pins from firmware/include/redbot/board_pins.h.
LEFT_ENABLE, RIGHT_ENABLE = 10, 11
LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4 = 12, 13, 18, 19
MOTOR_PINS = (LEFT_ENABLE, RIGHT_ENABLE, LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4)
FRONT_BUMPER = 1
BUTTON = 14
LED_LEFT_A = 0

TASKS_PATH = f"/api/robots/{ROBOT_ID}/tasks"
FULL_PWM = SPEED_M_S / WHEEL_RADIUS_M / FULL_SCALE_RAD_S * PWM_WRAP


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class PicoState:
    """Mirror of sim_state_t in firmware/sim/pico_sim.c."""

    GPIO_COUNT = 30
    IMU = 1 + 2 * GPIO_COUNT
    SHT41 = IMU + 7
    SIZE = 4 * (SHT41 + 4)

    def __init__(self, path: Path) -> None:
        path.write_bytes(bytes(self.SIZE))
        with path.open("r+b") as file:
            self._map = mmap.mmap(file.fileno(), self.SIZE)
        self._words = memoryview(self._map).cast("i")

    def close(self) -> None:
        self._words.release()
        self._map.close()

    def set_range_mm(self, distance: int) -> None:
        self._words[0] = distance

    def set_input(self, pin: int, high: bool) -> None:
        self._words[1 + pin] = int(high)

    def connect_imu(self, accel: tuple[int, ...], gyro: tuple[int, ...]) -> None:
        for index, value in enumerate((*accel, *gyro), self.IMU + 1):
            self._words[index] = value
        self._words[self.IMU] = 1

    def disconnect_imu(self) -> None:
        self._words[self.IMU] = 0

    def connect_sht41(
        self, temperature: int, humidity: int, corrupt: bool = False
    ) -> None:
        self._words[self.SHT41 + 1] = int(corrupt)
        self._words[self.SHT41 + 2] = temperature
        self._words[self.SHT41 + 3] = humidity
        self._words[self.SHT41] = 1

    def output(self, pin: int) -> int:
        return self._words[1 + self.GPIO_COUNT + pin]

    def motor_pwm(self) -> tuple[int, int]:
        return self.output(LEFT_ENABLE), self.output(RIGHT_ENABLE)

    def motors_off(self) -> bool:
        return not any(self.output(pin) for pin in MOTOR_PINS)


@unittest.skipUnless(PICO_SIM, "set REDBOT_PICO_SIM to the redbot_pico_sim binary")
class SoftwareInTheLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.processes: dict[str, subprocess.Popen[bytes]] = {}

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

        self.pico = PicoState(self.temp / "pico.state")
        self.addCleanup(self.pico.close)
        self.pico.set_range_mm(1000)
        self.pico_uart, self.host_uart = os.openpty()
        self.addCleanup(os.close, self.pico_uart)
        self.addCleanup(os.close, self.host_uart)
        tty.setraw(self.host_uart)
        self.start_pico(Path(str(PICO_SIM)))

        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.start(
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

        config = self.temp / "robot.toml"
        config.write_text(
            f'robot_id = "{ROBOT_ID}"\n'
            'capabilities = ["leds", "button", "bumpers", "front_range", '
            '"drive_open_loop"]\n'
            f"[drive]\nwheel_radius_m = {WHEEL_RADIUS_M}\n"
            f'[zenoh]\nendpoint = "{endpoint}"\n',
            encoding="utf-8",
        )
        self.start(
            "agent",
            [
                sys.executable,
                "-m",
                "redbot_swarm.agent",
                "--robot-config",
                str(config),
                "--serial-device",
                os.ttyname(self.host_uart),
                "--state-file",
                str(self.temp / "agent.sqlite3"),
                "--disable-buzzer",
            ],
        )

    def start(
        self,
        name: str,
        command: list[str],
        env: dict[str, str] | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> None:
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("REDBOT_")
        }
        environment.update(env or {}, PYTHONUNBUFFERED="1")
        with (self.temp / f"{name}.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=environment,
                pass_fds=pass_fds,
            )
        self.processes[name] = process
        self.addCleanup(self.stop, process)

    def start_pico(self, binary: Path) -> None:
        self.start(
            "pico",
            [str(binary), str(self.pico_uart), str(self.temp / "pico.state")],
            pass_fds=(self.pico_uart,),
        )

    @staticmethod
    def stop(process: subprocess.Popen[bytes]) -> None:
        process.kill()
        process.wait()

    def logs(self) -> str:
        return "\n".join(
            f"--- {path.stem}\n{path.read_text(errors='replace')[-3000:]}"
            for path in sorted(self.temp.glob("*.log"))
        )

    def wait_for(
        self, description: str, condition: Callable[[], bool], timeout: float = 15.0
    ) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for name, process in self.processes.items():
                if process.poll() is not None:
                    self.fail(f"{name} exited: {process.returncode}\n{self.logs()}")
            if condition():
                return
            time.sleep(0.01)
        self.fail(
            f"timed out waiting for {description}; "
            f"motor PWM {self.pico.motor_pwm()}\n{self.logs()}"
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
        self.stop(self.processes.pop("agent"))
        self.wait_for("stopped motors", self.pico.motors_off)
        elapsed = time.monotonic() - killed_at

        # The last command can precede the kill by one 100 ms interval.
        self.assertGreater(elapsed, 0.5)
        self.assertLess(elapsed, 1.5)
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
        self.stop(self.processes["pico"])
        self.start_pico(stall_build)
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
            os.write(self.host_uart, command)
            self.assert_motors_stay_off(0.1)

        self.stop(self.processes["pico"])
        self.start_pico(stall_build)

        def drives_again() -> bool:
            os.write(self.host_uart, command)
            return self.pwm_is(2.0 / FULL_SCALE_RAD_S * PWM_WRAP)

        self.wait_for("motors after manual reset", drives_again)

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


if __name__ == "__main__":
    unittest.main()
