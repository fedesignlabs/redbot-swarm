import argparse
import sys
from collections.abc import Sequence

from redbot_swarm.models import LedLevels
from redbot_swarm.uart import PicoUartLink, UARTError

DEFAULT_SERIAL_DEVICE = "/dev/serial0"


def _led_level(value: str) -> int:
    try:
        level = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "LED level must be an integer from 0 to 255"
        ) from exc
    if not 0 <= level <= 255:
        raise argparse.ArgumentTypeError(
            "LED level must be an integer from 0 to 255"
        )
    return level


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Set the four Pico LEDs independently over UART. Levels persist "
            "until another LED command or a Pico reset."
        )
    )
    parser.add_argument("--device", default=DEFAULT_SERIAL_DEVICE)
    parser.add_argument("--uart-protocol", choices=("ascii", "binary"), default="ascii")
    parser.add_argument("--left-a", type=_led_level, default=0)
    parser.add_argument("--left-b", type=_led_level, default=0)
    parser.add_argument("--right-a", type=_led_level, default=0)
    parser.add_argument("--right-b", type=_led_level, default=0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    levels = LedLevels(
        left_a=args.left_a,
        left_b=args.left_b,
        right_a=args.right_a,
        right_b=args.right_b,
    )

    try:
        with PicoUartLink(args.device, protocol=args.uart_protocol) as uart_link:
            uart_link.send_led_levels(levels)
    except UARTError as exc:
        print(f"LED command failed: {exc}", file=sys.stderr)
        return 1

    print(
        "LED levels sent: "
        f"left_a={levels.left_a}, left_b={levels.left_b}, "
        f"right_a={levels.right_a}, right_b={levels.right_b}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
