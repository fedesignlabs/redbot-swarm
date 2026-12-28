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

PICO_SIM = os.environ.get("REDBOT_PICO_SIM")
ROBOT_ID = "robot-01"
WHEEL_RADIUS_M = 0.03
SPEED_M_S = 0.05
PWM_WRAP = 6249
FULL_SCALE_RAD_S = 5.0

# Pins from firmware/include/redbot/board_pins.h.
LEFT_ENABLE, RIGHT_ENABLE = 10, 11
LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4 = 12, 13, 18, 19


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class PicoState:
    """Mirror of sim_state_t in firmware/sim/pico_sim.c."""

    GPIO_COUNT = 30
    SIZE = 4 * (1 + 2 * GPIO_COUNT)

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

    def output(self, pin: int) -> int:
        return self._words[1 + self.GPIO_COUNT + pin]

    def motor_pwm(self) -> tuple[int, int]:
        return self.output(LEFT_ENABLE), self.output(RIGHT_ENABLE)


@unittest.skipUnless(PICO_SIM, "set REDBOT_PICO_SIM to the redbot_pico_sim binary")
class SoftwareInTheLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.processes: dict[str, subprocess.Popen[bytes]] = {}

        endpoint = f"tcp/127.0.0.1:{free_port()}"
        router = zenoh.open(
            zenoh.Config.from_json5(
                json.dumps(
                    {
                        "mode": "router",
                        "listen": {"endpoints": [endpoint]},
                        "scouting": {"multicast": {"enabled": False}},
                    }
                )
            )
        )
        self.addCleanup(router.close)

        self.pico = PicoState(self.temp / "pico.state")
        self.addCleanup(self.pico.close)
        self.pico.set_range_mm(1000)
        master, slave = os.openpty()
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        serial_device = os.ttyname(slave)
        try:
            self.start(
                "pico",
                [str(PICO_SIM), str(master), str(self.temp / "pico.state")],
                pass_fds=(master,),
            )
        finally:
            os.close(master)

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
                serial_device,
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

    @staticmethod
    def stop(process: subprocess.Popen[bytes]) -> None:
        process.kill()
        process.wait()

    def logs(self) -> str:
        return "\n".join(
            f"--- {name}\n"
            + (self.temp / f"{name}.log").read_text(errors="replace")[-3000:]
            for name in self.processes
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

    def api(self, path: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            self.url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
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

    # Verifies: SAF-005, SAF-006
    def test_forward_task_slows_and_stops_at_obstacle(self) -> None:
        self.wait_for("robot telemetry", lambda: self.robot_sees_range(1.0), 30)
        self.assertEqual(self.pico.motor_pwm(), (0, 0))

        tasks_path = f"/api/robots/{ROBOT_ID}/tasks"
        self.api(
            tasks_path,
            {
                "task_type": "forward_until_obstacle",
                "parameters": {"speed_m_s": SPEED_M_S, "max_duration_s": 60},
            },
        )

        def pwm_is(expected: float) -> bool:
            return all(abs(level - expected) <= 2 for level in self.pico.motor_pwm())

        full_pwm = SPEED_M_S / WHEEL_RADIUS_M / FULL_SCALE_RAD_S * PWM_WRAP
        self.wait_for("requested motor speed", lambda: pwm_is(full_pwm))
        directions = [
            self.pico.output(pin) for pin in (LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4)
        ]
        self.assertEqual(directions, [1, 0, 1, 0])

        self.pico.set_range_mm(90)
        self.wait_for("reduced motor speed", lambda: pwm_is(full_pwm * 0.8))

        self.pico.set_range_mm(40)
        self.wait_for("stopped motors", lambda: self.pico.motor_pwm() == (0, 0))
        self.wait_for(
            "completed task",
            lambda: self.api(tasks_path)[0]["status"] == "completed",
        )
        self.assertEqual(
            self.api(tasks_path)[0]["message"], "obstacle detected; stopped"
        )

        self.pico.set_range_mm(1000)
        self.wait_for("cleared obstacle", lambda: self.robot_sees_range(1.0))
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            self.assertEqual(self.pico.motor_pwm(), (0, 0))
            time.sleep(0.005)


if __name__ == "__main__":
    unittest.main()
