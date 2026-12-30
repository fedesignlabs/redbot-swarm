"""Webots controller that connects one RedBot node to a virtual robot.

The real Zero agent and simulated Pico run as Linux processes, started through
tools/virtual_robot.py's VirtualRobot. This controller only translates between
Webots devices and the simulated Pico's shared state:

- wheel motor velocity (rad/s) <- PicoState.wheel_speeds()
- wheel position sensors (rad) -> PicoState.set_encoder_counts()
- front range sensor (mm) -> PicoState.set_range_mm()
- front/rear bumper TouchSensor -> PicoState.set_input()
- left/center/right cliff DistanceSensor -> PicoState.connect_drop_off()
- Accelerometer and Gyro -> PicoState.connect_imu() in MPU-6050 raw units
- LED devices <- PicoState.output()

Start Webots from a shell where the Python environment has the host package
installed, and with the Zenoh router and server running.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from controller import Robot  # type: ignore[import-not-found]

ROOT = Path(__file__).resolve().parents[4]

# The simulated Pico and agent are child processes of this controller, so they
# inherit this environment. Put the repository packages on PYTHONPATH for both
# the controller itself and the agent subprocess.
for entry in (ROOT / "host" / "src", ROOT / "tools", ROOT / "server" / "src"):
    value = str(entry)
    if value not in sys.path:
        sys.path.insert(0, value)
    existing = os.environ.get("PYTHONPATH", "")
    if value not in existing.split(os.pathsep):
        os.environ["PYTHONPATH"] = (
            value if not existing else value + os.pathsep + existing
        )

from sensors import (  # noqa: E402
    cliff_to_drop_off_mask,
    distance_to_range_mm,
    imu_to_raw,
    wheel_angle_to_counts,
)
from virtual_robot import (  # noqa: E402
    FRONT_BUMPER,
    REAR_BUMPER,
    PicoState,
    VirtualRobot,
)

# Same order as the Pico LED pins in firmware/include/redbot/board_pins.h.
LED_NAMES = ("left_a", "left_b", "right_a", "right_b")
LED_PINS = (0, 2, 3, 4)
TIME_STEP_MS = 20


class RedBotBridge(Robot):
    def __init__(self) -> None:
        super().__init__()
        arguments = sys.argv[1:]
        robot_id = arguments[0] if arguments else self.getName()
        endpoint = (
            arguments[1]
            if len(arguments) > 1
            else os.environ.get("REDBOT_ZENOH_ENDPOINT", "tcp/127.0.0.1:7447")
        )
        pico_sim = (
            Path(arguments[2])
            if len(arguments) > 2
            else Path(
                os.environ.get(
                    "REDBOT_PICO_SIM", str(ROOT / "build" / "sim" / "redbot_pico_sim")
                )
            )
        )

        self._directory = tempfile.TemporaryDirectory(prefix=f"redbot-{robot_id}-")
        self._robot = VirtualRobot(
            robot_id, endpoint, pico_sim, Path(self._directory.name)
        )
        self._pico: PicoState = self._robot.pico

        self._left_motor = self.getDevice("left wheel motor")
        self._right_motor = self.getDevice("right wheel motor")
        self._left_motor.setPosition(float("inf"))
        self._right_motor.setPosition(float("inf"))
        self._left_motor.setVelocity(0.0)
        self._right_motor.setVelocity(0.0)

        self._left_encoder = self.getDevice("left wheel sensor")
        self._right_encoder = self.getDevice("right wheel sensor")
        self._left_encoder.enable(TIME_STEP_MS)
        self._right_encoder.enable(TIME_STEP_MS)

        self._front_range = self.getDevice("front range")
        self._front_bumper = self.getDevice("front bumper")
        self._rear_bumper = self.getDevice("rear bumper")
        self._left_cliff = self.getDevice("left cliff")
        self._center_cliff = self.getDevice("center cliff")
        self._right_cliff = self.getDevice("right cliff")
        self._accelerometer = self.getDevice("accelerometer")
        self._gyro = self.getDevice("gyro")
        for device in (
            self._front_range,
            self._front_bumper,
            self._rear_bumper,
            self._left_cliff,
            self._center_cliff,
            self._right_cliff,
            self._accelerometer,
            self._gyro,
        ):
            device.enable(TIME_STEP_MS)

        self._leds = [self.getDevice(name) for name in LED_NAMES]

    def exchange(self) -> int:
        """Step the simulation, then apply the Pico state to Webots devices."""
        step = self.step(TIME_STEP_MS)
        if step == -1:
            return step

        self._pico.set_range_mm(distance_to_range_mm(self._front_range.getValue()))
        self._pico.set_encoder_counts(
            wheel_angle_to_counts(self._left_encoder.getValue()),
            wheel_angle_to_counts(self._right_encoder.getValue()),
        )
        self._pico.set_input(FRONT_BUMPER, self._front_bumper.getValue() > 0.0)
        self._pico.set_input(REAR_BUMPER, self._rear_bumper.getValue() > 0.0)
        raw = imu_to_raw(
            list(self._accelerometer.getValues()), list(self._gyro.getValues())
        )
        self._pico.connect_imu(accel=raw[:3], gyro=raw[3:])
        self._pico.connect_drop_off(
            cliff_to_drop_off_mask(
                self._left_cliff.getValue(),
                self._center_cliff.getValue(),
                self._right_cliff.getValue(),
            )
        )

        left, right = self._pico.wheel_speeds()
        self._left_motor.setVelocity(left)
        self._right_motor.setVelocity(right)
        for led, pin in zip(self._leds, LED_PINS, strict=True):
            led.set(self._pico.output(pin))
        return step

    def run(self) -> int:
        try:
            while self.exchange() != -1:
                failure = self._robot.failure()
                if failure is not None:
                    print(failure, file=sys.stderr, flush=True)
                    return 1
            return 0
        finally:
            self._robot.close()
            self._directory.cleanup()


def main() -> int:
    return RedBotBridge().run()


if __name__ == "__main__":
    raise SystemExit(main())
