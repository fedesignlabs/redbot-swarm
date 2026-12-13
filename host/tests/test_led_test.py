import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from redbot_swarm.led_test import main
from redbot_swarm.models import LedLevels


class LedTestCommandTests(unittest.TestCase):
    def test_sends_four_independent_led_levels(self) -> None:
        sent_levels = []

        class FakeUartLink:
            def __init__(self, device: str, *, protocol: str) -> None:
                self.device = device
                self.protocol = protocol

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def send_led_levels(self, levels: LedLevels) -> None:
                sent_levels.append((self.device, self.protocol, levels))

        output = io.StringIO()
        with patch("redbot_swarm.led_test.PicoUartLink", FakeUartLink):
            with redirect_stdout(output):
                result = main(
                    [
                        "--device",
                        "/dev/ttyTEST",
                        "--uart-protocol",
                        "binary",
                        "--left-a",
                        "255",
                        "--left-b",
                        "0",
                        "--right-a",
                        "32",
                        "--right-b",
                        "128",
                    ]
                )

        self.assertEqual(result, 0)
        self.assertEqual(
            sent_levels,
            [("/dev/ttyTEST", "binary", LedLevels(255, 0, 32, 128))],
        )
        self.assertIn("LED levels sent", output.getvalue())

    def test_rejects_led_levels_outside_byte_range(self) -> None:
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["--left-a", "256"])

        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
