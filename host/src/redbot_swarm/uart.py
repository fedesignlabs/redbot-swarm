import math
import sys

from redbot_swarm.models import LedLevels, WheelTargets

MAX_UART_FRAME_LENGTH = 63


class UARTError(Exception):
    pass


def encode_wheel_targets(targets: WheelTargets) -> bytes:
    if not math.isfinite(targets.left_rad_s) or not math.isfinite(
        targets.right_rad_s
    ):
        raise ValueError("Wheel targets must be finite")

    return (
        f"W,{targets.left_rad_s:.9g},{targets.right_rad_s:.9g}\n"
    ).encode("ascii")


def encode_led_levels(levels: LedLevels) -> bytes:
    return (
        f"L,{levels.left_a},{levels.left_b},"
        f"{levels.right_a},{levels.right_b}\n"
    ).encode("ascii")


def parse_button_state_frame(frame: str) -> bool:
    if frame == "B,1":
        return True
    if frame == "B,0":
        return False
    raise ValueError("button frame must be B,1 or B,0")


def parse_range_frame(frame: str) -> tuple[str, int | None]:
    if not frame.startswith("R,"):
        raise ValueError("range frame must start with R,")

    reading = frame[2:]
    if reading in ("timeout", "out_of_range"):
        return reading, None
    if not reading.isascii() or not reading.isdecimal():
        raise ValueError(
            "range frame must contain millimetres or a range status"
        )

    distance_mm = int(reading)
    if not 20 <= distance_mm <= 4000:
        raise ValueError("range distance must be from 20 to 4000 mm")
    return "ok", distance_mm


def parse_bumper_frame(frame: str) -> tuple[bool, bool]:
    fields = frame.split(",")
    if (
        len(fields) != 3
        or fields[0] != "C"
        or fields[1] not in ("0", "1")
        or fields[2] not in ("0", "1")
    ):
        raise ValueError("bumper frame must be C,0|1,0|1")
    return fields[1] == "1", fields[2] == "1"


class UartFrameReader:
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._discarding = False

    def feed(self, data: bytes) -> tuple[list[str], int]:
        frames = []
        invalid_count = 0

        for value in data:
            if value == ord("\r"):
                continue
            if value == ord("\n"):
                if self._discarding:
                    invalid_count += 1
                else:
                    try:
                        frames.append(self._buffer.decode("ascii"))
                    except UnicodeDecodeError:
                        invalid_count += 1
                self._buffer.clear()
                self._discarding = False
                continue
            if self._discarding:
                continue
            if value < 0x20 or value > 0x7E or len(self._buffer) >= MAX_UART_FRAME_LENGTH:
                self._discarding = True
                continue
            self._buffer.append(value)

        return frames, invalid_count


class PicoUartLink:
    def __init__(self, device: str) -> None:
        try:
            import serial
        except ImportError as exc:
            raise UARTError(
                "Pico UART requires PySerial; install the host package with "
                "the [uart] extra."
            ) from exc

        self._serial_module = serial
        self._reader = UartFrameReader()
        try:
            self._port = serial.Serial(
                port=device,
                baudrate=115200,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0,
                write_timeout=1.0,
            )
        except serial.SerialException as exc:
            raise UARTError(f"could not open Pico UART {device}: {exc}") from exc

    def __enter__(self) -> "PicoUartLink":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        self.close()
        return False

    def send_wheel_targets(self, targets: WheelTargets) -> None:
        self._write_frame(encode_wheel_targets(targets), "target")

    def send_led_levels(self, levels: LedLevels) -> None:
        self._write_frame(encode_led_levels(levels), "LED")

    def _write_frame(self, frame: bytes, frame_name: str) -> None:
        try:
            written = self._port.write(frame)
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not write to Pico UART: {exc}") from exc
        if written != len(frame):
            raise UARTError(
                f"Pico UART accepted only part of a {frame_name} frame"
            )

    def read_frames(self) -> list[str]:
        try:
            data = self._port.read(256)
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not read from Pico UART: {exc}") from exc

        frames, invalid_count = self._reader.feed(data)
        for _ in range(invalid_count):
            print(
                "discarded invalid or overlong Pico UART frame",
                file=sys.stderr,
                flush=True,
            )

        return frames

    def close(self) -> None:
        try:
            self._port.close()
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not close Pico UART: {exc}") from exc
