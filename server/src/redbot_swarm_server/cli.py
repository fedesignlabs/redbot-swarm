import argparse
import ipaddress
import os
from collections.abc import Sequence
from pathlib import Path


def _is_loopback_host(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the RedBot Swarm PC server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("server/data/redbot_server.sqlite3"),
    )
    parser.add_argument(
        "--director-robot",
        help="enable the range-to-LED director for this robot ID",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    token = os.environ.get("REDBOT_SERVER_TOKEN", "").strip()
    if not _is_loopback_host(args.host) and len(token) < 32:
        parser.error(
            "LAN binding requires REDBOT_SERVER_TOKEN with at least 32 characters"
        )
    os.environ["REDBOT_SERVER_DB"] = str(args.database)
    if args.director_robot is not None:
        from redbot_swarm.remote.keys import velocity_command_key

        try:
            velocity_command_key(args.director_robot)
        except ValueError as exc:
            parser.error(str(exc))
        os.environ["REDBOT_DIRECTOR_ROBOT_ID"] = args.director_robot

    import uvicorn

    uvicorn.run(
        "redbot_swarm_server.app:app",
        host=args.host,
        port=args.port,
    )
    return 0
