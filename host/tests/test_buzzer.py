import sys
import types
import unittest
from unittest.mock import patch

from redbot_swarm.buzzer import GpioBuzzer


class GpioBuzzerTests(unittest.TestCase):
    def test_tracks_active_state_and_closes_silently(self) -> None:
        devices = []

        class FakeBuzzerDevice:
            def __init__(self, pin: int, **kwargs) -> None:
                self.pin = pin
                self.kwargs = kwargs
                self.calls = []
                self.closed = False
                devices.append(self)

            def on(self) -> None:
                self.calls.append("on")

            def off(self) -> None:
                self.calls.append("off")

            def close(self) -> None:
                self.closed = True

        class FakeGPIOZeroError(Exception):
            pass

        gpiozero_module = types.ModuleType("gpiozero")
        gpiozero_module.Buzzer = FakeBuzzerDevice
        gpiozero_exc_module = types.ModuleType("gpiozero.exc")
        gpiozero_exc_module.GPIOZeroError = FakeGPIOZeroError
        gpiozero_module.exc = gpiozero_exc_module

        with patch.dict(
            sys.modules,
            {
                "gpiozero": gpiozero_module,
                "gpiozero.exc": gpiozero_exc_module,
            },
        ):
            with GpioBuzzer(17) as buzzer:
                buzzer.set_active(True)
                buzzer.set_active(True)
                buzzer.set_active(False)

        self.assertEqual(devices[0].pin, 17)
        self.assertEqual(devices[0].kwargs["initial_value"], False)
        self.assertEqual(devices[0].calls, ["on", "off"])
        self.assertTrue(devices[0].closed)

    def test_rejects_non_bcm_gpio_number(self) -> None:
        with self.assertRaises(ValueError):
            GpioBuzzer(40)


if __name__ == "__main__":
    unittest.main()
