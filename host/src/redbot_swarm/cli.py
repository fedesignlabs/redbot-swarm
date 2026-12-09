import argparse
from collections.abc import Sequence

from redbot_swarm.models import TwistCommand
from redbot_swarm.motion.kinematics import differential_drive_targets
from redbot_swarm.remote.keys import velocity_command_key


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Dry-run a body-velocity command through wheel kinematics."
    )
    parser.add_argument("--robot-id", required=True)
    parser.add_argument("--wheel-radius-m", type=float, required=True)
    parser.add_argument("--track-width-m", type=float, required=True)
    parser.add_argument("--linear-m-s", type=float, required=True)
    parser.add_argument("--angular-rad-s", type=float, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        command = TwistCommand(
            linear_m_s=args.linear_m_s,
            angular_rad_s=args.angular_rad_s,
        )
        command_key = velocity_command_key(args.robot_id)
        targets = differential_drive_targets(
            command,
            wheel_radius_m=args.wheel_radius_m,
            track_width_m=args.track_width_m,
        )
    except ValueError as exc:
        parser.error(str(exc))

    print("DRY RUN ONLY: no network, GPIO, or motor I/O is performed.")
    print(f"robot_id: {args.robot_id}")
    print(f"planned_velocity_command_key: {command_key}")
    print(
        f"command: linear_m_s={command.linear_m_s:.9g}, "
        f"angular_rad_s={command.angular_rad_s:.9g}"
    )
    print(
        f"wheel_targets: left_rad_s={targets.left_rad_s:.9g}, "
        f"right_rad_s={targets.right_rad_s:.9g}"
    )
    return 0
