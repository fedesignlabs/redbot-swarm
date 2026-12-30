_ROBOT_ID_START_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)
_ROBOT_ID_CHARACTERS = _ROBOT_ID_START_CHARACTERS | frozenset("_-")


def validate_robot_id(robot_id: str) -> str:
    if (
        not isinstance(robot_id, str)
        or not robot_id
        or robot_id[0] not in _ROBOT_ID_START_CHARACTERS
        or any(character not in _ROBOT_ID_CHARACTERS for character in robot_id[1:])
    ):
        raise ValueError(
            "robot_id must start with a letter or digit and contain only "
            "letters, digits, '_' or '-'"
        )
    return robot_id


def velocity_command_key(robot_id: str) -> str:
    """Return the robot-scoped key for a body-velocity command."""
    return f"swarm/robot/{validate_robot_id(robot_id)}/cmd/vel"
