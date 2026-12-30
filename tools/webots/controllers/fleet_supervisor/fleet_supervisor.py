"""Webots Supervisor that overlays ground-truth pose for every RedBot.

It reads each RedBot node's world position and heading, draws a small arrow at
that pose and updates a text label with the robot id, position and yaw. This is
a development and operator view only: nothing here drives the robots, and the
pose is Webots' ground truth, not the robot's own reported state.

The world must contain one ``Robot`` (or ``RedBot``) node per virtual robot and
a ``Robot`` node with ``supervisor TRUE`` running this controller.
"""

from __future__ import annotations

import sys
from pathlib import Path

from controller import Supervisor  # type: ignore[import-not-found]

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pose import format_pose, heading_rad  # noqa: E402

TIME_STEP_MS = 100
LABEL_START_Y = 0.02
LABEL_STEP_Y = 0.05
LABEL_SIZE = 0.05
LABEL_COLOR = 0x00FF00
ARROW_COLOR = "0 0.8 0.2"
ARROW_Z = 0.02


def _arrow_node(def_name: str) -> str:
    """Return the Webots node string for a pose arrow with the given DEF."""
    return (
        f"DEF {def_name} Pose {{ "
        f"translation 0 0 {ARROW_Z} "
        "children [ "
        "Pose { translation 0.06 0 0 children [ "
        "Shape { "
        f"appearance PBRAppearance {{ baseColor {ARROW_COLOR} roughness 1 metalness 0 }} "
        "geometry Box { size 0.12 0.02 0.006 } "
        "} "
        "] "
        "} "
        "] "
        "}"
    )


class FleetSupervisor(Supervisor):
    def __init__(self) -> None:
        super().__init__()
        self._robots = self._find_robots()
        self._children = self.getRoot().getField("children")
        self._arrows = [self._add_arrow(index) for index in range(len(self._robots))]

    def _find_robots(self):
        """Return (name, node) for every RedBot or Robot node in the world."""
        robots = []
        self_id = self.getSelf().getId()
        children = self.getRoot().getField("children")
        for index in range(children.getCount()):
            node = children.getMFNode(index)
            if node is None or node.getId() == self_id:
                continue
            if node.getTypeName() != "RedBot" and node.getBaseTypeName() != "Robot":
                continue
            name_field = node.getField("name")
            if name_field is None:
                continue
            name = name_field.getSFString()
            if name:
                robots.append((name, node))
        return robots

    def _add_arrow(self, index: int):
        def_name = f"FLEET_ARROW_{index}"
        self._children.importMFNodeFromString(-1, _arrow_node(def_name))
        return self.getFromDef(def_name)

    def _update(self) -> None:
        for index, ((name, robot), arrow) in enumerate(
            zip(self._robots, self._arrows, strict=True)
        ):
            position = robot.getPosition()
            heading = heading_rad(robot.getOrientation())
            if arrow is not None:
                arrow.getField("translation").setSFVec3f(
                    [position[0], position[1], ARROW_Z]
                )
                arrow.getField("rotation").setSFRotation([0, 0, 1, heading])
            self.setLabel(
                index,
                format_pose(name, position[0], position[1], heading),
                0.02,
                LABEL_START_Y + LABEL_STEP_Y * index,
                LABEL_SIZE,
                LABEL_COLOR,
            )

    def run(self) -> int:
        while self.step(TIME_STEP_MS) != -1:
            self._update()
        return 0


def main() -> int:
    return FleetSupervisor().run()


if __name__ == "__main__":
    raise SystemExit(main())
