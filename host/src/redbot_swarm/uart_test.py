import argparse
import math
import sys
import time
from collections.abc import Sequence

from redbot_swarm.models import TwistCommand, WheelTargets
from redbot_swarm.motion.kinematics import differential_drive_targets
from redbot_swarm.uart import encode_wheel_targets

DEFAULT_SERIAL_DEVICE = "/dev/serial0"
TRANSMIT_INTERVAL_SECONDS = 0.1


def _positive_finite_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("value must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise argparse.ArgumentTypeError(
            "value must be finite and greater than zero"
        )
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Send diagnostic wheel targets over UART; the Pico maps them to "
            "open-loop motor output."
        )
    )
    parser.add_argument("--device", default=DEFAULT_SERIAL_DEVICE)
    parser.add_argument("--wheel-radius-m", type=float, required=True)
    parser.add_argument("--track-width-m", type=float, required=True)
    parser.add_argument("--linear-m-s", type=float, required=True)
    parser.add_argument("--angular-rad-s", type=float, required=True)
    parser.add_argument(
        "--duration-seconds",
        type=_positive_finite_float,
        default=5.0,
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        command = TwistCommand(
            linear_m_s=args.linear_m_s,
            angular_rad_s=args.angular_rad_s,
        )
        targets = differential_drive_targets(
            command,
            wheel_radius_m=args.wheel_radius_m,
            track_width_m=args.track_width_m,
        )
    except ValueError as exc:
        parser.error(str(exc))

    try:
        import serial
    except ImportError:
        print(
            "UART testing requires PySerial; install the host package with "
            "the [uart] extra.",
            file=sys.stderr,
        )
        return 1

    target_frame = encode_wheel_targets(targets)
    stop_frame = encode_wheel_targets(WheelTargets(0.0, 0.0))

    try:
        with serial.Serial(
            port=args.device,
            baudrate=115200,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0,
            write_timeout=1.0,
        ) as uart:
            print(
                f"Sending left={targets.left_rad_s:.6g} rad/s, "
                f"right={targets.right_rad_s:.6g} rad/s on {args.device} "
                f"for {args.duration_seconds:g}s; motor output is enabled, "
                "so keep the wheels raised. Ctrl+C stops early.",
                flush=True,
            )
            deadline = time.monotonic() + args.duration_seconds
            try:
                while time.monotonic() < deadline:
                    uart.write(target_frame)
                    remaining = deadline - time.monotonic()
                    if remaining > 0.0:
                        time.sleep(
                            min(TRANSMIT_INTERVAL_SECONDS, remaining)
                        )
            except KeyboardInterrupt:
                print(
                    "Interrupted; sending a zero target.",
                    file=sys.stderr,
                    flush=True,
                )
            finally:
                uart.write(stop_frame)
                uart.flush()
    except serial.SerialException as exc:
        print(f"UART test failed on {args.device}: {exc}", file=sys.stderr)
        return 1

    print("UART smoke test complete; zero target sent.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
