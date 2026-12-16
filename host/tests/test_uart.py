import io
import math
import struct
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from redbot_swarm.models import LedLevels, WheelTargets
from redbot_swarm.protocol import UartPacket, decode_packet, encode_packet
from redbot_swarm.uart import (
    TEL_HEALTH,
    TEL_INFO_ACK,
    PicoUartLink,
    UARTError,
    UartFrameReader,
    decode_health,
    decode_info,
    decode_snapshot,
    decode_imu,
    encode_binary_wheel_targets,
    encode_led_levels,
    encode_wheel_targets,
    parse_button_state_frame,
    parse_bumper_frame,
    parse_range_frame,
)
from redbot_swarm import uart_test


class WheelTargetFrameTests(unittest.TestCase):
    def test_encodes_wheel_targets_as_ascii_line(self) -> None:
        self.assertEqual(
            encode_wheel_targets(WheelTargets(1.25, -0.75)),
            b"W,1.25,-0.75\n",
        )

    def test_encodes_binary_wheel_targets_in_open_loop_mode(self) -> None:
        packet = decode_packet(
            encode_binary_wheel_targets(WheelTargets(1.25, -0.75), 7)
        )
        self.assertEqual(
            packet,
            UartPacket(0x02, 7, struct.pack("<ffB", 1.25, -0.75, 1)),
        )

    def test_rejects_nonfinite_wheel_targets(self) -> None:
        for targets in (
            WheelTargets(math.nan, 0.0),
            WheelTargets(0.0, math.inf),
        ):
            with self.subTest(targets=targets):
                with self.assertRaises(ValueError):
                    encode_wheel_targets(targets)

    def test_rejects_binary_wheel_targets_outside_f32_range(self) -> None:
        with self.assertRaises(ValueError):
            encode_binary_wheel_targets(WheelTargets(1e39, 0.0), 0)

    def test_encodes_led_levels_as_ascii_line(self) -> None:
        self.assertEqual(
            encode_led_levels(LedLevels(0, 1, 255, 42)),
            b"L,0,1,255,42\n",
        )

    def test_rejects_led_levels_outside_byte_range(self) -> None:
        for levels in (
            (256, 0, 0, 0),
            (0, -1, 0, 0),
            (0, 0, True, 0),
        ):
            with self.subTest(levels=levels):
                with self.assertRaises(ValueError):
                    LedLevels(*levels)

    def test_parses_button_and_range_frames_across_partial_reads(self) -> None:
        reader = UartFrameReader()

        self.assertEqual(
            reader.feed(b"B,1\r\nC,1,0\nR,125\r"),
            (["B,1", "C,1,0"], 0),
        )
        self.assertEqual(
            reader.feed(b"\nB,0\nR,timeout\n"),
            (["R,125", "B,0", "R,timeout"], 0),
        )
        self.assertTrue(parse_button_state_frame("B,1"))
        self.assertFalse(parse_button_state_frame("B,0"))
        self.assertEqual(parse_bumper_frame("C,1,0"), (True, False))
        self.assertEqual(parse_range_frame("R,125"), ("ok", 125))
        self.assertEqual(parse_range_frame("R,timeout"), ("timeout", None))
        self.assertEqual(
            parse_range_frame("R,out_of_range"),
            ("out_of_range", None),
        )

    def test_rejects_malformed_or_out_of_range_range_frames(self) -> None:
        for frame in (
            "R",
            "R,",
            "R,-1",
            "R,19",
            "R,4001",
            "R,12.5",
            "R,unexpected",
        ):
            with self.subTest(frame=frame):
                with self.assertRaises(ValueError):
                    parse_range_frame(frame)

    def test_rejects_malformed_bumper_frames(self) -> None:
        for frame in ("C", "C,0", "C,0,1,0", "C,2,0", "X,1,0"):
            with self.subTest(frame=frame):
                with self.assertRaises(ValueError):
                    parse_bumper_frame(frame)

    def test_discards_invalid_and_overlong_button_frames(self) -> None:
        reader = UartFrameReader()

        frames, invalid_count = reader.feed(
            b"B,2\n" + b"x" * 64 + b"\nB,1\n"
        )

        self.assertEqual(frames, ["B,2", "B,1"])
        self.assertEqual(invalid_count, 1)
        with self.assertRaises(ValueError):
            parse_button_state_frame(frames[0])


class PicoUartLinkTests(unittest.TestCase):
    def test_imu_packets_validate_and_dispatch(self) -> None:
        valid = UartPacket(0x83, 7, struct.pack("<B6h", 0, 16384, -32768, -1, 32767, 131, -131))
        error = UartPacket(0x83, 8, bytes([1]) + bytes(12))
        sample = decode_imu(valid)
        self.assertEqual(sample.accel_raw, (16384, -32768, -1))
        self.assertEqual(sample.gyro_raw, (32767, 131, -131))
        self.assertIsNone(decode_imu(error))
        for invalid in (
            UartPacket(0x83, 0, b"short"),
            UartPacket(0x83, 0, bytes([2]) + bytes(12)),
            UartPacket(0x83, 0, bytes([1, 1]) + bytes(11)),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_imu(invalid)

        class FakeSerialPort:
            def __init__(self, **kwargs):
                self.incoming = encode_packet(valid) + encode_packet(error)

            def read(self, size):
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort, SerialException=OSError,
            EIGHTBITS=8, PARITY_NONE="N", STOPBITS_ONE=1,
        )
        received = []
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST", protocol="binary")
            link.set_imu_handler(received.append)
            self.assertEqual(link.read_frames(), [])
        self.assertEqual(received, [sample, None])

    def test_info_and_health_packets_validate_and_dispatch(self) -> None:
        info = UartPacket(TEL_INFO_ACK, 0, b"\x01\x01v0.2.0")
        health_payload = struct.pack(
            "<6I8H", 5000, 2048, 1024, 0, 0, 0, 300, 150, 180, 260, 1, 10, 95, 4999
        )
        health = UartPacket(TEL_HEALTH, 1, health_payload)
        self.assertEqual(decode_info(info).board, "pico2")
        self.assertEqual(decode_health(health).task_age_ms, (1, 10, 95, 4999))
        for invalid in (
            UartPacket(TEL_INFO_ACK, 0, b"\x02\x01v1"),
            UartPacket(TEL_INFO_ACK, 0, b"\x01\x03v1"),
            UartPacket(TEL_INFO_ACK, 0, b"\x01\x01"),
            UartPacket(TEL_INFO_ACK, 0, b"\x01\x01v 1"),
            UartPacket(TEL_INFO_ACK, 0, b"\x01\x01" + b"v" * 49),
            UartPacket(TEL_HEALTH, 0, b"\x01\x01v1"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_info(invalid)
        for invalid in (
            UartPacket(TEL_HEALTH, 0, health_payload[:-1]),
            UartPacket(TEL_HEALTH, 0, struct.pack("<II", 0, 1000) + health_payload[8:]),
            UartPacket(TEL_INFO_ACK, 0, health_payload),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_health(invalid)

        class FakeSerialPort:
            def __init__(self, **kwargs):
                self.incoming = (
                    encode_packet(info)
                    + encode_packet(UartPacket(TEL_HEALTH, 2, b"short"))
                    + encode_packet(health)
                )

            def read(self, size):
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort, SerialException=OSError,
            EIGHTBITS=8, PARITY_NONE="N", STOPBITS_ONE=1,
        )
        received = []
        with patch.dict(sys.modules, {"serial": serial_module}):
            with self.assertRaises(UARTError):
                PicoUartLink("/dev/ttyTEST").set_health_handler(received.append)
            link = PicoUartLink("/dev/ttyTEST", protocol="binary")
            link.set_info_handler(received.append)
            link.set_health_handler(received.append)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(link.read_frames(), [])
        self.assertEqual(received, [decode_info(info), decode_health(health)])
        self.assertEqual((link.invalid_frames, link.decode_errors), (0, 1))

    def test_decodes_snapshot_freshness_and_rejects_bad_fields(self) -> None:
        def packet(age: int, status: int = 0, inputs: int = 5, seq: int = 3):
            payload = struct.pack("<IBBHIQIH", 1200, inputs, status, 234, age, 42, 259, 8)
            return UartPacket(0x87, seq, payload)

        snapshot = decode_snapshot(packet(47))
        self.assertEqual(snapshot.snapshot_index, 259)
        self.assertEqual(snapshot.boot_id, 42)
        self.assertTrue(snapshot.front_bumper_pressed)
        self.assertFalse(snapshot.rear_bumper_pressed)
        self.assertTrue(snapshot.button_pressed)
        self.assertEqual(snapshot.button_count, 8)
        self.assertEqual((snapshot.range_status, snapshot.range_mm, snapshot.range_age_ms),
                         ("ok", 234, 47))
        initial = decode_snapshot(packet(0xFFFFFFFF, status=1))
        self.assertEqual((initial.range_status, initial.range_mm, initial.range_age_ms),
                         ("unknown", None, None))
        for invalid in (packet(1, inputs=8), packet(1, seq=4), packet(1, status=3),
                        UartPacket(0x87, 0, b"short")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_snapshot(invalid)

    def test_dispatches_snapshots_without_changing_legacy_frames(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.incoming = (
                    encode_packet(UartPacket(0x84, 0, b"\x02\x01\x03\x00\x01\x00\x00"))
                    + encode_packet(UartPacket(
                        0x87, 3, struct.pack("<IBBHIQIH", 1200, 5, 0, 234, 47, 42, 259, 8)
                    ))
                )

            def read(self, size: int) -> bytes:
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort, SerialException=OSError,
            EIGHTBITS=8, PARITY_NONE="N", STOPBITS_ONE=1,
        )
        snapshots = []
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST", protocol="binary")
            link.set_snapshot_handler(snapshots.append)
            self.assertEqual(link.read_frames(), ["B,1", "C,0,1"])
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].range_age_ms, 47)

    def test_sends_commands_and_receives_sensor_telemetry(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.incoming = bytearray(
                    b"B,1\nC,1,0\nR,234\nB,0\nC,0,1\nR,timeout\n"
                )
                self.writes = []
                self.closed = False

            def write(self, data: bytes) -> int:
                self.writes.append(data)
                return len(data)

            def read(self, size: int) -> bytes:
                data = bytes(self.incoming[:size])
                del self.incoming[:size]
                return data

            def close(self) -> None:
                self.closed = True

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST")
            link.send_wheel_targets(WheelTargets(1.0, -1.0))
            link.send_led_levels(LedLevels(255, 0, 127, 64))
            frames = link.read_frames()
            link.close()

        self.assertEqual(
            frames,
            ["B,1", "C,1,0", "R,234", "B,0", "C,0,1", "R,timeout"],
        )
        self.assertEqual(
            link._port.writes,
            [b"W,1,-1\n", b"L,255,0,127,64\n"],
        )
        self.assertEqual(link._port.kwargs["baudrate"], 115200)
        self.assertTrue(link._port.closed)

    def test_binary_bench_mode_sends_leds_and_decodes_telemetry(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.writes = []
                self.incoming = (
                    encode_packet(UartPacket(0x84, 0, b"\x02\x01\x03\x00\x01\x00\x00"))
                    + encode_packet(UartPacket(0x85, 1, b"\x00\xea\x00\xff\xff"))
                )

            def write(self, data: bytes) -> int:
                self.writes.append(data)
                return len(data)

            def read(self, size: int) -> bytes:
                size = min(size, 7)
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

            def close(self) -> None:
                pass

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        with patch.dict(sys.modules, {"serial": serial_module}):
            link = PicoUartLink("/dev/ttyTEST", protocol="binary")
            link.send_led_levels(LedLevels(255, 0, 127, 64))
            link.send_wheel_targets(WheelTargets(1.25, -0.75))
            frames = []
            while link._port.incoming:
                frames.extend(link.read_frames())
            self.assertEqual(frames, ["B,1", "C,0,1", "R,234"])

        self.assertEqual(link._port.kwargs["baudrate"], 460800)
        self.assertEqual(
            decode_packet(link._port.writes[0]),
            UartPacket(0x03, 0, b"\xff\x00\x7f\x40"),
        )
        self.assertEqual(
            decode_packet(link._port.writes[1]),
            UartPacket(0x02, 1, struct.pack("<ffB", 1.25, -0.75, 1)),
        )

    def test_binary_bench_mode_discards_invalid_telemetry(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                corrupt = bytearray(
                    encode_packet(UartPacket(0x85, 0, b"\x01\x00\x00\xff\xff"))
                )
                corrupt[-2] ^= 1
                self.incoming = (
                    bytes(corrupt)
                    + encode_packet(UartPacket(0x84, 0, b"\x04\x01\x00\x00\x01\x00\x00"))
                    + encode_packet(UartPacket(0x85, 1, b"\x01\x00\x00\xff\xff"))
                )

            def read(self, size: int) -> bytes:
                result, self.incoming = self.incoming[:size], self.incoming[size:]
                return result

        serial_module = types.SimpleNamespace(
            Serial=FakeSerialPort,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        stderr = io.StringIO()
        with patch.dict(sys.modules, {"serial": serial_module}):
            with redirect_stderr(stderr):
                link = PicoUartLink("/dev/ttyTEST", protocol="binary")
                self.assertEqual(link.read_frames(), ["R,timeout"])
        self.assertIn("invalid safety I/O payload", stderr.getvalue())
        self.assertIn("discarded invalid or overlong Pico UART frame", stderr.getvalue())
        self.assertEqual((link.invalid_frames, link.decode_errors), (1, 1))


class UartTestCommandTests(unittest.TestCase):
    def _run_test_command(self, *, interrupt: bool = False):
        port_holder = {}
        clock = [0.0]

        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.writes = []
                self.flushed = False
                self.closed = False

            def write(self, data: bytes) -> int:
                self.writes.append(data)
                return len(data)

            def read(self, size: int) -> bytes:
                return b""

            def flush(self) -> None:
                self.flushed = True

            def close(self) -> None:
                self.closed = True

        def open_serial(**kwargs):
            port_holder["port"] = FakeSerialPort(**kwargs)
            return port_holder["port"]

        def monotonic() -> float:
            return clock[0]

        def sleep(seconds: float) -> None:
            if interrupt:
                raise KeyboardInterrupt
            clock[0] += seconds

        serial_module = types.SimpleNamespace(
            Serial=open_serial,
            SerialException=OSError,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.dict(sys.modules, {"serial": serial_module}):
            with patch(
                "redbot_swarm.uart_test.time.monotonic",
                side_effect=monotonic,
            ):
                with patch(
                    "redbot_swarm.uart_test.time.sleep",
                    side_effect=sleep,
                ):
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        result = uart_test.main(
                            [
                                "--device",
                                "/dev/ttyTEST",
                                "--wheel-radius-m",
                                "0.05",
                                "--track-width-m",
                                "0.3",
                                "--linear-m-s",
                                "0.1",
                                "--angular-rad-s",
                                "0",
                                "--duration-seconds",
                                "0.2",
                            ]
                        )

        return result, port_holder["port"], stderr.getvalue()

    def test_sends_wheel_targets_at_interval_then_zero(self) -> None:
        result, port, _ = self._run_test_command()

        self.assertEqual(result, 0)
        self.assertEqual(
            [decode_packet(frame) for frame in port.writes],
            [
                UartPacket(0x02, 0, struct.pack("<ffB", 2.0, 2.0, 1)),
                UartPacket(0x02, 1, struct.pack("<ffB", 2.0, 2.0, 1)),
                UartPacket(0x02, 2, struct.pack("<ffB", 0.0, 0.0, 1)),
            ],
        )
        self.assertEqual(port.kwargs["baudrate"], 460800)
        self.assertEqual(port.kwargs["bytesize"], 8)
        self.assertEqual(port.kwargs["parity"], "N")
        self.assertEqual(port.kwargs["stopbits"], 1)
        self.assertTrue(port.flushed)
        self.assertTrue(port.closed)

    def test_sends_zero_after_keyboard_interrupt(self) -> None:
        result, port, stderr = self._run_test_command(interrupt=True)

        self.assertEqual(result, 0)
        self.assertEqual(
            [decode_packet(frame) for frame in port.writes],
            [
                UartPacket(0x02, 0, struct.pack("<ffB", 2.0, 2.0, 1)),
                UartPacket(0x02, 1, struct.pack("<ffB", 0.0, 0.0, 1)),
            ],
        )
        self.assertIn("Interrupted", stderr)


if __name__ == "__main__":
    unittest.main()
