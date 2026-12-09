import io
import math
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from redbot_swarm.models import WheelTargets
from redbot_swarm.uart import (
    PicoUartLink,
    UartFrameReader,
    encode_wheel_targets,
    parse_button_state_frame,
)
from redbot_swarm import uart_test


class WheelTargetFrameTests(unittest.TestCase):
    def test_encodes_wheel_targets_as_ascii_line(self) -> None:
        self.assertEqual(
            encode_wheel_targets(WheelTargets(1.25, -0.75)),
            b"W,1.25,-0.75\n",
        )

    def test_rejects_nonfinite_wheel_targets(self) -> None:
        for targets in (
            WheelTargets(math.nan, 0.0),
            WheelTargets(0.0, math.inf),
        ):
            with self.subTest(targets=targets):
                with self.assertRaises(ValueError):
                    encode_wheel_targets(targets)

    def test_parses_button_frames_across_partial_reads(self) -> None:
        reader = UartFrameReader()

        self.assertEqual(reader.feed(b"B,1\r"), ([], 0))
        self.assertEqual(reader.feed(b"\nB,0\n"), (["B,1", "B,0"], 0))
        self.assertTrue(parse_button_state_frame("B,1"))
        self.assertFalse(parse_button_state_frame("B,0"))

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
    def test_sends_targets_and_receives_button_state(self) -> None:
        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.incoming = bytearray(b"B,1\nB,0\n")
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
            button_states = link.read_button_states()
            link.close()

        self.assertEqual(button_states, [True, False])
        self.assertEqual(link._port.writes, [b"W,1,-1\n"])
        self.assertEqual(link._port.kwargs["baudrate"], 115200)
        self.assertTrue(link._port.closed)


class UartTestCommandTests(unittest.TestCase):
    def _run_test_command(self, *, interrupt: bool = False):
        port_holder = {}
        clock = [0.0]

        class FakeSerialPort:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.writes = []
                self.flushed = False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def write(self, data: bytes) -> int:
                self.writes.append(data)
                return len(data)

            def flush(self) -> None:
                self.flushed = True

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
            port.writes,
            [b"W,2,2\n", b"W,2,2\n", b"W,0,0\n"],
        )
        self.assertEqual(port.kwargs["baudrate"], 115200)
        self.assertEqual(port.kwargs["bytesize"], 8)
        self.assertEqual(port.kwargs["parity"], "N")
        self.assertEqual(port.kwargs["stopbits"], 1)
        self.assertTrue(port.flushed)

    def test_sends_zero_after_keyboard_interrupt(self) -> None:
        result, port, stderr = self._run_test_command(interrupt=True)

        self.assertEqual(result, 0)
        self.assertEqual(port.writes, [b"W,2,2\n", b"W,0,0\n"])
        self.assertIn("Interrupted", stderr)


if __name__ == "__main__":
    unittest.main()
