import re


_ROBOT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")


def velocity_command_key(robot_id: str) -> str:
    """Return the robot-scoped key for a body-velocity command."""
    if not isinstance(robot_id, str) or not _ROBOT_ID_PATTERN.fullmatch(robot_id):
        raise ValueError(
            "robot_id must start with a letter or digit and contain only "
            "letters, digits, '_' or '-'"
        )

    return f"swarm/robot/{robot_id}/cmd/vel"
