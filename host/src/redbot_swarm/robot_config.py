from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from redbot_swarm.remote.keys import velocity_command_key


def validate_bus_endpoint(endpoint: str) -> str:
    match = re.fullmatch(r"tcp/(127\.0\.0\.1|localhost):([0-9]{1,5})", endpoint)
    if match is None or not 1 <= int(match.group(2)) <= 65535:
        raise ValueError(
            "Zenoh endpoint must be tcp/127.0.0.1:<port> or tcp/localhost:<port>; "
            "use an authenticated SSH tunnel for remote routers"
        )
    return endpoint


def validate_capabilities(capabilities: object) -> tuple[str, ...]:
    if (
        not isinstance(capabilities, list)
        or len(capabilities) > 64
        or any(
            not isinstance(item, str)
            or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", item) is None
            for item in capabilities
        )
        or len(set(capabilities)) != len(capabilities)
    ):
        raise ValueError("capabilities must be up to 64 unique lowercase capability names")
    return tuple(capabilities)


@dataclass(frozen=True)
class RobotConfig:
    robot_id: str
    capabilities: tuple[str, ...]
    endpoint: str

    @classmethod
    def load(cls, path: Path) -> "RobotConfig":
        with path.open("rb") as source:
            data = tomllib.load(source)
        robot_id = data.get("robot_id")
        velocity_command_key(robot_id)
        capabilities = validate_capabilities(data.get("capabilities"))
        bus = data.get("zenoh")
        if not isinstance(bus, dict) or not isinstance(bus.get("endpoint"), str):
            raise ValueError("robot configuration requires zenoh.endpoint")
        return cls(robot_id, capabilities, validate_bus_endpoint(bus["endpoint"]))
