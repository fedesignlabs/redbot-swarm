"""Run the real Zero agent and Pico controller code as a virtual robot on Linux."""

import argparse
import mmap
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Protocol

from redbot_swarm.remote.keys import velocity_command_key
from redbot_swarm.robot_config import validate_bus_endpoint

ROOT = Path(__file__).resolve().parents[1]
WHEEL_RADIUS_M = 0.03
STEP_SECONDS = 0.02

# From firmware/pico2_controller/main.c.
PWM_WRAP = 6249
FULL_SCALE_RAD_S = 5.0

# Pins from firmware/include/redbot/board_pins.h.
LED_LEFT_A = 0
FRONT_BUMPER = 1
LEFT_ENABLE, RIGHT_ENABLE = 10, 11
LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4 = 12, 13, 18, 19
BUTTON = 14
REAR_BUMPER = 15
MOTOR_PINS = (LEFT_ENABLE, RIGHT_ENABLE, LEFT_IN1, LEFT_IN2, RIGHT_IN3, RIGHT_IN4)

INPUT_PINS = {"front": FRONT_BUMPER, "rear": REAR_BUMPER, "button": BUTTON}
DROP_OFF_BITS = {"left_drop": 1, "center_drop": 2, "right_drop": 4}
USAGE = (
    "commands: range MM | front on|off | rear on|off | button on|off | "
    "left_drop on|off | center_drop on|off | right_drop on|off | status | quit"
)


class PicoState:
    """Mirror of sim_state_t in firmware/sim/pico_sim.c."""

    GPIO_COUNT = 30
    IMU = 1 + 2 * GPIO_COUNT
    SHT41 = IMU + 7
    DROP_OFF = SHT41 + 4
    ENCODERS = DROP_OFF + 2
    SIZE = 4 * (ENCODERS + 2)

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

    def connect_drop_off(self, drop_mask: int = 0) -> None:
        self._words[self.DROP_OFF + 1] = drop_mask
        self._words[self.DROP_OFF] = 1

    @property
    def drop_off_mask(self) -> int:
        return self._words[self.DROP_OFF + 1]

    def disconnect_drop_off(self) -> None:
        self._words[self.DROP_OFF] = 0

    def set_encoder_counts(self, left: int, right: int) -> None:
        self._words[self.ENCODERS] = left
        self._words[self.ENCODERS + 1] = right

    def output(self, pin: int) -> int:
        return self._words[1 + self.GPIO_COUNT + pin]

    def motor_pwm(self) -> tuple[int, int]:
        return self.output(LEFT_ENABLE), self.output(RIGHT_ENABLE)

    def motors_off(self) -> bool:
        return not any(self.output(pin) for pin in MOTOR_PINS)

    def wheel_speeds(self) -> tuple[float, float]:
        """Return ideal left/right wheel speeds in rad/s."""

        def speed(enable: int, forward: int, reverse: int) -> float:
            direction = self.output(forward) - self.output(reverse)
            return direction * self.output(enable) / PWM_WRAP * FULL_SCALE_RAD_S

        return (
            speed(LEFT_ENABLE, LEFT_IN1, LEFT_IN2),
            speed(RIGHT_ENABLE, RIGHT_IN3, RIGHT_IN4),
        )


class VirtualRobot:
    """The Pico simulator and Zero agent processes, joined by a pseudo-terminal."""

    def __init__(
        self, robot_id: str, endpoint: str, pico_sim: Path, directory: Path
    ) -> None:
        import tty

        self.directory = directory
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.pico = PicoState(directory / "pico.state")
        self.pico_uart, self.host_uart = os.openpty()
        tty.setraw(self.host_uart)
        try:
            self.start_pico(pico_sim)
            config = directory / "robot.toml"
            config.write_text(
                f'robot_id = "{robot_id}"\n'
                'capabilities = ["leds", "button", "bumpers", "front_range", '
                '"front_drop_off", "drive_open_loop"]\n'
                f"[drive]\nwheel_radius_m = {WHEEL_RADIUS_M}\ntrack_width_m = 0.13\n"
                f'[zenoh]\nendpoint = "{endpoint}"\n',
                encoding="utf-8",
            )
            self.start_process(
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
                    str(directory / "agent.sqlite3"),
                    "--disable-buzzer",
                ],
            )
        except BaseException:
            self.close()
            raise

    def start_process(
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
        with (self.directory / f"{name}.log").open("wb") as log:
            self.processes[name] = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=environment,
                pass_fds=pass_fds,
            )

    def start_pico(self, binary: Path) -> None:
        self.start_process(
            "pico",
            [str(binary), str(self.pico_uart), str(self.directory / "pico.state")],
            pass_fds=(self.pico_uart,),
        )

    def stop_process(self, name: str) -> None:
        process = self.processes.pop(name)
        process.kill()
        process.wait()

    def failure(self) -> str | None:
        for name, process in self.processes.items():
            if process.poll() is not None:
                return f"{name} exited: {process.returncode}\n{self.logs()}"
        return None

    def logs(self) -> str:
        return "\n".join(
            f"--- {path.stem}\n{path.read_text(errors='replace')[-3000:]}"
            for path in sorted(self.directory.glob("*.log"))
        )

    def close(self) -> None:
        for name in list(self.processes):
            self.stop_process(name)
        os.close(self.pico_uart)
        os.close(self.host_uart)
        self.pico.close()


class World(Protocol):
    """Turns wheel motion into the distance the front range sensor sees."""

    range_mm: float

    def step(self, seconds: float, left_rad_s: float, right_rad_s: float) -> None: ...


class StraightLineWorld:
    """One obstacle straight ahead; turning is ignored."""

    def __init__(self, range_mm: float) -> None:
        self.range_mm = range_mm

    def step(self, seconds: float, left_rad_s: float, right_rad_s: float) -> None:
        speed_mm_s = (left_rad_s + right_rad_s) / 2 * WHEEL_RADIUS_M * 1000
        self.range_mm = max(0.0, self.range_mm - speed_mm_s * seconds)


def handle_command(line: str, robot: VirtualRobot, world: World) -> bool:
    """Apply one typed command and return False to quit."""
    match line.split():
        case []:
            pass
        case ["quit"]:
            return False
        case ["status"]:
            left, right = robot.pico.wheel_speeds()
            print(
                f"range {world.range_mm:.0f} mm; wheels {left:.2f} {right:.2f} rad/s",
                flush=True,
            )
        case ["range", value] if value.isdecimal() and int(value) <= 10000:
            world.range_mm = float(value)
        case [name, ("on" | "off") as level] if name in INPUT_PINS:
            robot.pico.set_input(INPUT_PINS[name], level == "on")
        case [name, ("on" | "off") as level] if name in DROP_OFF_BITS:
            mask = robot.pico.drop_off_mask
            if level == "on":
                mask |= DROP_OFF_BITS[name]
            else:
                mask &= ~DROP_OFF_BITS[name]
            robot.pico.connect_drop_off(mask)
        case _:
            print(USAGE, flush=True)
    return True


def run(robot: VirtualRobot, world: World) -> int:
    read_commands = True
    pending = b""
    previous = time.monotonic()
    while True:
        now = time.monotonic()
        world.step(now - previous, *robot.pico.wheel_speeds())
        previous = now
        robot.pico.set_range_mm(int(world.range_mm))
        failure = robot.failure()
        if failure is not None:
            print(failure, file=sys.stderr)
            return 1
        if not read_commands:
            time.sleep(STEP_SECONDS)
        elif select.select([sys.stdin], [], [], STEP_SECONDS)[0]:
            data = os.read(sys.stdin.fileno(), 4096)
            read_commands = bool(data)
            *lines, pending = (pending + data).split(b"\n")
            for line in lines:
                if not handle_command(line.decode(errors="replace"), robot, world):
                    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-id", default="virtual-01")
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("REDBOT_ZENOH_ENDPOINT", "tcp/127.0.0.1:7447"),
        help="Zenoh router (default: %(default)s)",
    )
    parser.add_argument(
        "--pico-sim",
        type=Path,
        default=os.environ.get(
            "REDBOT_PICO_SIM", str(ROOT / "build" / "sim" / "redbot_pico_sim")
        ),
        help="simulated Pico binary (default: %(default)s)",
    )
    parser.add_argument(
        "--range-mm",
        type=int,
        default=1000,
        help="initial distance to the obstacle (default: %(default)s)",
    )
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("virtual robots need Linux or WSL")
    try:
        velocity_command_key(args.robot_id)
        endpoint = validate_bus_endpoint(args.endpoint)
    except ValueError as exc:
        parser.error(str(exc))
    if not args.pico_sim.is_file():
        parser.error(f"{args.pico_sim} not found; build firmware/sim first")
    if not 0 <= args.range_mm <= 10000:
        parser.error("--range-mm must be from 0 to 10000")

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with tempfile.TemporaryDirectory(prefix=f"redbot-{args.robot_id}-") as directory:
        robot = VirtualRobot(args.robot_id, endpoint, args.pico_sim, Path(directory))
        try:
            robot.pico.connect_imu(accel=(0, 0, 16384), gyro=(0, 0, 0))
            robot.pico.connect_sht41(temperature=26214, humidity=29360)
            robot.pico.connect_drop_off(0)
            print(f"{args.robot_id} running; logs in {directory}\n{USAGE}", flush=True)
            return run(robot, StraightLineWorld(args.range_mm))
        except KeyboardInterrupt:
            return 0
        finally:
            robot.close()


if __name__ == "__main__":
    raise SystemExit(main())
