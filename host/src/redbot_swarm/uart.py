import math
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from redbot_swarm.models import LedLevels, WheelTargets
from redbot_swarm.protocol import UartPacket, UartPacketFrameReader, encode_packet

UART_BAUD = 460800
CMD_WHEEL_VEL = 0x02
CMD_LEDS = 0x03
DRIVE_OPEN_LOOP_BENCH = 1
TEL_INFO_ACK = 0x81
TEL_ODOM_RAW = 0x82
TEL_IMU = 0x83
TEL_SAFETY_IO = 0x84
TEL_RANGE = 0x85
TEL_POWER = 0x86
TEL_SNAPSHOT = 0x87
TEL_HEALTH = 0x88
TEL_ENVIRONMENT = 0x89
TEL_DROP_OFF = 0x8A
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
    return PicoHealth(
        values[0],
        values[1],
        values[2],
        values[3],
        values[4],
        values[5],
        (values[6], values[7], values[8], values[9]),
        (values[10], values[11], values[12], values[13]),
    )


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
class EnvironmentSample:
    temperature_raw: int
    humidity_raw: int


def decode_environment(packet: UartPacket) -> EnvironmentSample | None:
    if packet.message_type != TEL_ENVIRONMENT or len(packet.payload) != 5:
        raise ValueError("invalid environment packet length or type")
    status, temperature, humidity = struct.unpack("<BHH", packet.payload)
    if status == 1 and not temperature and not humidity:
        return None
    if status != 0:
        raise ValueError("invalid environment status")
    return EnvironmentSample(temperature, humidity)


@dataclass(frozen=True)
class PowerSample:
    voltage_raw: int
    current_raw: int


def decode_power(packet: UartPacket) -> PowerSample | None:
    if packet.message_type != TEL_POWER or len(packet.payload) != 5:
        raise ValueError("invalid power packet length or type")
    status, voltage, current = struct.unpack("<BHh", packet.payload)
    if status == 1 and not voltage and not current:
        return None
    if status != 0:
        raise ValueError("invalid power status")
    return PowerSample(voltage, current)


@dataclass(frozen=True)
class EncoderSample:
    # Pico time; wraps at 32 bits.
    sampled_at_us: int
    left_count: int
    right_count: int


def decode_odometry(packet: UartPacket) -> EncoderSample:
    if packet.message_type != TEL_ODOM_RAW or len(packet.payload) != 12:
        raise ValueError("invalid odometry packet length or type")
    return EncoderSample(*struct.unpack("<Iii", packet.payload))


@dataclass(frozen=True)
class DropOffSample:
    # Bit 0 left, bit 1 center, bit 2 right; a set bit means no floor.
    drop_mask: int


def decode_drop_off(packet: UartPacket) -> DropOffSample | None:
    if packet.message_type != TEL_DROP_OFF or len(packet.payload) != 2:
        raise ValueError("invalid drop-off packet length or type")
    status, mask = packet.payload
    if status == 1 and not mask:
        return None
    if status != 0 or mask & ~0x07:
        raise ValueError("invalid drop-off status or mask")
    return DropOffSample(mask)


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
        range_status=("ok", "timeout", "out_of_range")[status]
        if sampled
        else "unknown",
        range_mm=distance if sampled and status == 0 else None,
    )


class UARTError(Exception):
    pass


def encode_wheel_targets(targets: WheelTargets, sequence: int) -> bytes:
    if not math.isfinite(targets.left_rad_s) or not math.isfinite(targets.right_rad_s):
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


class PicoUartLink:
    def __init__(self, device: str) -> None:
        try:
            import serial
        except ImportError as exc:
            raise UARTError(
                "Pico UART requires PySerial; install the host package dependencies."
            ) from exc

        self._serial_module = serial
        self._packet_reader = UartPacketFrameReader()
        self._sequence = 0
        self._snapshot_handler: Callable[[BenchSnapshot], None] | None = None
        self._imu_handler: Callable[[ImuSample | None], None] | None = None
        self._environment_handler: Callable[[EnvironmentSample | None], None] | None = (
            None
        )
        self._power_handler: Callable[[PowerSample | None], None] | None = None
        self._drop_off_handler: Callable[[DropOffSample | None], None] | None = None
        self._encoder_handler: Callable[[EncoderSample], None] | None = None
        self._info_handler: Callable[[FirmwareInfo], None] | None = None
        self._health_handler: Callable[[PicoHealth], None] | None = None
        self.invalid_frames = 0
        self.decode_errors = 0
        try:
            self._port = serial.Serial(
                port=device,
                baudrate=UART_BAUD,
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

    def __exit__(self, exc_type, exc_value, traceback) -> Literal[False]:
        self.close()
        return False

    def send_wheel_targets(self, targets: WheelTargets) -> None:
        self._write_frame(encode_wheel_targets(targets, self._sequence), "target")
        self._sequence = (self._sequence + 1) & 0xFF

    def send_led_levels(self, levels: LedLevels) -> None:
        packet = UartPacket(
            CMD_LEDS,
            self._sequence,
            bytes((levels.left_a, levels.left_b, levels.right_a, levels.right_b)),
        )
        self._write_frame(encode_packet(packet), "LED")
        self._sequence = (self._sequence + 1) & 0xFF

    def _write_frame(self, frame: bytes, frame_name: str) -> None:
        try:
            written = self._port.write(frame)
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not write to Pico UART: {exc}") from exc
        if written != len(frame):
            raise UARTError(f"Pico UART accepted only part of a {frame_name} frame")

    def set_snapshot_handler(self, handler: Callable[[BenchSnapshot], None]) -> None:
        self._snapshot_handler = handler

    def set_imu_handler(self, handler: Callable[[ImuSample | None], None]) -> None:
        self._imu_handler = handler

    def set_environment_handler(
        self, handler: Callable[[EnvironmentSample | None], None]
    ) -> None:
        self._environment_handler = handler

    def set_power_handler(self, handler: Callable[[PowerSample | None], None]) -> None:
        self._power_handler = handler

    def set_drop_off_handler(
        self, handler: Callable[[DropOffSample | None], None]
    ) -> None:
        self._drop_off_handler = handler

    def set_encoder_handler(self, handler: Callable[[EncoderSample], None]) -> None:
        self._encoder_handler = handler

    def set_info_handler(self, handler: Callable[[FirmwareInfo], None]) -> None:
        self._info_handler = handler

    def set_health_handler(self, handler: Callable[[PicoHealth], None]) -> None:
        self._health_handler = handler

    def read_frames(self) -> None:
        try:
            data = self._port.read(256)
        except self._serial_module.SerialException as exc:
            raise UARTError(f"could not read from Pico UART: {exc}") from exc

        packets, invalid_count = self._packet_reader.feed(data)
        for packet in packets:
            try:
                if packet.message_type == TEL_SNAPSHOT:
                    snapshot = decode_snapshot(packet)
                elif packet.message_type == TEL_IMU:
                    sample = decode_imu(packet)
                    if self._imu_handler is not None:
                        self._imu_handler(sample)
                    continue
                elif packet.message_type == TEL_ENVIRONMENT:
                    environment = decode_environment(packet)
                    if self._environment_handler is not None:
                        self._environment_handler(environment)
                    continue
                elif packet.message_type == TEL_POWER:
                    power = decode_power(packet)
                    if self._power_handler is not None:
                        self._power_handler(power)
                    continue
                elif packet.message_type == TEL_DROP_OFF:
                    drop_off = decode_drop_off(packet)
                    if self._drop_off_handler is not None:
                        self._drop_off_handler(drop_off)
                    continue
                elif packet.message_type == TEL_ODOM_RAW:
                    encoders = decode_odometry(packet)
                    if self._encoder_handler is not None:
                        self._encoder_handler(encoders)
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
                    _validate_redundant_telemetry(packet)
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
        self.invalid_frames += invalid_count
        for _ in range(invalid_count):
            print(
                "discarded invalid or overlong Pico UART frame",
                file=sys.stderr,
                flush=True,
            )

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


# Snapshots carry the same state, so these packets are checked but not applied.
def _validate_redundant_telemetry(packet: UartPacket) -> None:
    if packet.message_type == TEL_SAFETY_IO:
        if (
            len(packet.payload) != 7
            or packet.payload[0] & ~0x03
            or packet.payload[1] not in (0, 1)
            or packet.payload[4] not in (0, 1)
        ):
            raise ValueError("invalid safety I/O payload")
        return
    if packet.message_type == TEL_RANGE:
        if len(packet.payload) != 5:
            raise ValueError("invalid range payload length")
        status = packet.payload[0]
        distance = int.from_bytes(packet.payload[1:3], "little")
        if status not in (0, 1, 2) or (status == 0 and not 20 <= distance <= 4000):
            raise ValueError("invalid range status or distance")
        return
    raise ValueError(f"unknown packet type 0x{packet.message_type:02x}")
