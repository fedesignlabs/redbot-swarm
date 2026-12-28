from typing import Literal


class BuzzerError(Exception):
    pass


class GpioBuzzer:
    def __init__(self, pin: int) -> None:
        if type(pin) is not int or not 0 <= pin <= 27:
            raise ValueError("buzzer GPIO must be a BCM pin from 0 to 27")

        try:
            from gpiozero import Buzzer
            from gpiozero.exc import GPIOZeroError
        except ImportError as exc:
            raise BuzzerError(
                "Zero buzzer output requires gpiozero and an lgpio backend; "
                "install the host package with the [pi] extra."
            ) from exc

        self._pin = pin
        self._gpio_error = GPIOZeroError
        self._active = False
        self._closed = False
        try:
            self._device = Buzzer(
                pin,
                active_high=True,
                initial_value=False,
            )
        except (GPIOZeroError, OSError) as exc:
            raise BuzzerError(
                f"could not initialize buzzer on BCM GPIO {pin}: {exc}"
            ) from exc

    def __enter__(self) -> "GpioBuzzer":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> Literal[False]:
        self.close()
        return False

    def set_active(self, active: bool) -> None:
        if type(active) is not bool:
            raise ValueError("buzzer state must be a boolean")
        if self._closed:
            raise BuzzerError("buzzer is closed")
        if active == self._active:
            return

        try:
            if active:
                self._device.on()
            else:
                self._device.off()
        except (self._gpio_error, OSError) as exc:
            raise BuzzerError(
                f"could not set buzzer on BCM GPIO {self._pin}: {exc}"
            ) from exc
        self._active = active

    def close(self) -> None:
        if self._closed:
            return
        try:
            self.set_active(False)
        finally:
            try:
                self._device.close()
            except (self._gpio_error, OSError) as exc:
                raise BuzzerError(
                    f"could not close buzzer on BCM GPIO {self._pin}: {exc}"
                ) from exc
            finally:
                self._closed = True
