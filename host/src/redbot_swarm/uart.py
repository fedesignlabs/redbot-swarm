import math
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass

from redbot_swarm.models import LedLevels, WheelTargets
from redbot_swarm.protocol import UartPacket, UartPacketFrameReader, encode_packet

MAX_UART_FRAME_LENGTH = 63
CMD_WHEEL_VEL = 0x02
CMD_LEDS = 0x03
DRIVE_OPEN_LOOP_BENCH = 1
TEL_INFO_ACK = 0x81
TEL_IMU = 0x83
TEL_SAFETY_IO = 0x84
TEL_RANGE = 0x85
TEL_SNAPSHOT = 0x87
TEL_HEALTH = 0x88
UART_PROTOCOL_VERSION = 1
MAX_FIRMWARE_VERSION_LENGTH = 48
PICO_BOARDS = ("unknown", "pico2", "pico2_w")
PICO_TASKS = ("uart", "inputs", "range", "imu")


@dataclass(frozen=True)
class FirmwareInfo:
    protocol_version: int
    board: str
    version: str


def decode_info(packet: UartPacket) -> FirmwareInfo:
    payload = packet.payload
    if (
        packet.message_type != TEL_INFO_ACK
        or not 3 <= len(payload) <= 2 + MAX_FIRMWARE_VERSION_LENGTH
    ):
        raise ValueError("invalid info packet length or type")
    if payload[0] != UART_PROTOCOL_VERSION:
        raise ValueError(f"unsupported Pico UART protocol version {payload[0]}")
    if payload[1] >= len(PICO_BOARDS):
        raise ValueError("invalid info board")
    version = payload[2:]
    if any(not 0x21 <= value <= 0x7E for value in version):
        raise ValueError("invalid info firmware version")
    return FirmwareInfo(payload[0], PICO_BOARDS[payload[1]], version.decode("ascii"))


@dataclass(frozen=True)
class PicoHealth:
    uptime_ms: int
    free_heap_bytes: int
    min_free_heap_bytes: int
    rx_invalid_frames: int
    rx_overflows: int
    rx_unsupported: int
    # Indexed like PICO_TASKS.
    stack_free_words: tuple[int, int, int, int]
    task_age_ms: tuple[int, int, int, int]


def decode_health(packet: UartPacket) -> PicoHealth:
    if packet.message_type != TEL_HEALTH or len(packet.payload) != 40:
        raise ValueError("invalid health packet length or type")
    values = struct.unpack("<6I8H", packet.payload)
    if values[2] > values[1]:
        raise ValueError("invalid health heap watermark")
    return PicoHealth(*values[:6], values[6:10], values[10:])


@dataclass(frozen=True)
class ImuSample:
    accel_raw: tuple[int, int, int]
    gyro_raw: tuple[int, int, int]


def decode_imu(packet: UartPacket) -> ImuSample | None:
    if packet.message_type != TEL_IMU or len(packet.payload) != 13:
        raise ValueError("invalid IMU packet length or type")
    status, ax, ay, az, gx, gy, gz = struct.unpack("<B6h", packet.payload)
    values = (ax, ay, az, gx, gy, gz)
    if status == 1 and not any(values):
        return None
    if status != 0:
        raise ValueError("invalid IMU status")
    return ImuSample((ax, ay, az), (gx, gy, gz))


@dataclass(frozen=True)
class BenchSnapshot:
    boot_id: int
    snapshot_index: int
    uptime_ms: int
    front_bumper_pressed: bool
    rear_bumper_pressed: bool
    button_pressed: bool
    button_count: int
    range_age_ms: int | None
    range_status: str
    range_mm: int | None


def decode_snapshot(packet: UartPacket) -> BenchSnapshot:
    if packet.message_type != TEL_SNAPSHOT or len(packet.payload) != 26:
        raise ValueError("invalid snapshot packet length or type")
    uptime, inputs, status, distance, age, boot_id, index, button_count = struct.unpack(
        "<IBBHIQIH", packet.payload
    )
    if inputs & ~0x07 or packet.sequence != (index & 0xFF):
        raise ValueError("invalid snapshot input mask or sequence")
    if status not in (0, 1, 2) or (status == 0 and not 20 <= distance <= 4000):
        raise ValueError("invalid snapshot range status or distance")
    sampled = age != 0xFFFFFFFF
    return BenchSnapshot(
        boot_id=boot_id,
        snapshot_index=index,
        uptime_ms=uptime,
        front_bumper_pressed=bool(inputs & 1),
        rear_bumper_pressed=bool(inputs & 2),
        button_pressed=bool(inputs & 4),
        button_count=button_count,
        range_age_ms=age if sampled else None,
        range_status=("ok", "timeout", "out_of_range")[status] if sampled else "unknown",
        range_mm=distance if sampled and status == 0 else None,
    )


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


def encode_binary_wheel_targets(targets: WheelTargets, sequence: int) -> bytes:
    if not math.isfinite(targets.left_rad_s) or not math.isfinite(
        targets.right_rad_s
    ):
        raise ValueError("Wheel targets must be finite")
    try:
        payload = struct.pack(
            "<ffB",
            targets.left_rad_s,
            targets.right_rad_s,
            DRIVE_OPEN_LOOP_BENCH,
        )
    except OverflowError as exc:
        raise ValueError("Wheel targets exceed binary float range") from exc
    return encode_packet(UartPacket(CMD_WHEEL_VEL, sequence, payload))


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
    def __init__(self, device: str, *, protocol: str = "ascii") -> None:
        if protocol not in ("ascii", "binary"):
            raise UARTError(f"unsupported Pico UART protocol: {protocol}")
        try:
            import serial
        except ImportError as exc:
            raise UARTError(
                "Pico UART requires PySerial; install the host package "
                "dependencies."
            ) from exc

        self._serial_module = serial
        self._protocol = protocol
        self._reader = UartFrameReader()
        self._packet_reader = UartPacketFrameReader()
        self._sequence = 0
        self._snapshot_handler: Callable[[BenchSnapshot], None] | None = None
        self._imu_handler: Callable[[ImuSample | None], None] | None = None
        self._info_handler: Callable[[FirmwareInfo], None] | None = None
        self._health_handler: Callable[[PicoHealth], None] | None = None
        self.invalid_frames = 0
        self.decode_errors = 0
        try:
            self._port = serial.Serial(
                port=device,
                baudrate=460800 if protocol == "binary" else 115200,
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
        if self._protocol == "binary":
            self._write_frame(
                encode_binary_wheel_targets(targets, self._sequence),
                "target",
            )
            self._sequence = (self._sequence + 1) & 0xFF
            return
        self._write_frame(encode_wheel_targets(targets), "target")

    def send_led_levels(self, levels: LedLevels) -> None:
        if self._protocol == "binary":
            packet = UartPacket(
                CMD_LEDS,
                self._sequence,
                bytes((levels.left_a, levels.left_b, levels.right_a, levels.right_b)),
            )
            self._write_frame(encode_packet(packet), "LED")
            self._sequence = (self._sequence + 1) & 0xFF
            return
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

    def set_snapshot_handler(
        self, handler: Callable[[BenchSnapshot], None]
    ) -> None:
        if self._protocol != "binary":
            raise UARTError("snapshots require binary Pico UART")
        self._snapshot_handler = handler

    def set_imu_handler(self, handler: Callable[[ImuSample | None], None]) -> None:
        if self._protocol != "binary":
            raise UARTError("IMU telemetry requires binary Pico UART")
        self._imu_handler = handler

    def set_info_handler(self, handler: Callable[[FirmwareInfo], None]) -> None:
        if self._protocol != "binary":
            raise UARTError("firmware info requires binary Pico UART")
        self._info_handler = handler

    def set_health_handler(self, handler: Callable[[PicoHealth], None]) -> None:
        if self._protocol != "binary":
            raise UARTError("health telemetry requires binary Pico UART")
        self._health_handler = handler

    def read_frames(self) -> list[str]:
        try:
            data = self._port.read(256)
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not read from Pico UART: {exc}") from exc

        if self._protocol == "binary":
            packets, invalid_count = self._packet_reader.feed(data)
            frames = []
            for packet in packets:
                try:
                    if packet.message_type == TEL_SNAPSHOT:
                        snapshot = decode_snapshot(packet)
                    elif packet.message_type == TEL_IMU:
                        sample = decode_imu(packet)
                        if self._imu_handler is not None:
                            self._imu_handler(sample)
                        continue
                    elif packet.message_type == TEL_INFO_ACK:
                        info = decode_info(packet)
                        if self._info_handler is not None:
                            self._info_handler(info)
                        continue
                    elif packet.message_type == TEL_HEALTH:
                        health = decode_health(packet)
                        if self._health_handler is not None:
                            self._health_handler(health)
                        continue
                    else:
                        frames.extend(_binary_telemetry_frames(packet))
                        continue
                except ValueError as exc:
                    self.decode_errors += 1
                    print(
                        f"discarded invalid Pico telemetry packet: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                    continue
                if self._snapshot_handler is not None:
                    self._snapshot_handler(snapshot)
        else:
            frames, invalid_count = self._reader.feed(data)
        self.invalid_frames += invalid_count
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

    def flush(self) -> None:
        try:
            self._port.flush()
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not flush Pico UART: {exc}") from exc


def _binary_telemetry_frames(packet: UartPacket) -> list[str]:
    if packet.message_type == TEL_SAFETY_IO:
        if (
            len(packet.payload) != 7
            or packet.payload[0] & ~0x03
            or packet.payload[1] not in (0, 1)
            or packet.payload[4] not in (0, 1)
        ):
            raise ValueError("invalid safety I/O payload")
        bumpers = packet.payload[0]
        return [
            f"B,{packet.payload[1]}",
            f"C,{bumpers & 1},{(bumpers >> 1) & 1}",
        ]
    if packet.message_type == TEL_RANGE:
        if len(packet.payload) != 5:
            raise ValueError("invalid range payload length")
        status = packet.payload[0]
        distance = int.from_bytes(packet.payload[1:3], "little")
        if status == 0 and 20 <= distance <= 4000:
            return [f"R,{distance}"]
        if status == 1:
            return ["R,timeout"]
        if status == 2:
            return ["R,out_of_range"]
        raise ValueError("invalid range status or distance")
    raise ValueError(f"unknown packet type 0x{packet.message_type:02x}")
