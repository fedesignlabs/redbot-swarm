# ADR-0021: Use Webots to visualize virtual robots

- Status: Proposed
- Date: 2026-12-29

## Context

[ADR-0018](0018-test-with-software-in-the-loop.md) rejected modelling physics in
the software-in-the-loop test and left a `World` interface in
`tools/virtual_robot.py` where another environment could connect. Operator and
developer interest in watching the robots move—including several at once—is
not covered by the straight-line `StraightLineWorld`.

The real Zero agent and Pico controller already run as Linux processes in
`tests/sil`, and `tools/virtual_robot.py` exposes the simulated Pico state
through a shared memory file. A 3D view can sit on top of that seam without
changing any robot code.

## Decision

- Use Webots (R2027a in WSL/Linux) as an optional visualization, not as part of
  the automated tests.
- Each Webots `RedBot` node has its own controller,
  `tools/webots/controllers/redbot_bridge/redbot_bridge.py`, which starts the
  real agent and simulated Pico through `tools/virtual_robot.py` and translates
  Webots devices to the Pico's shared state. There is no second robot model.
- One Webots world, `tools/webots/worlds/redbot_arena.wbt`, holds one `RedBot`
  per robot. A robot is added by adding a node with a unique `robot_id` in its
  `controllerArgs`.
- A `fleet_supervisor` node overlays each robot's Webots ground-truth position
  and heading as an arrow and a label. It only visualizes and never commands the
  robots.
- Each `RedBot` controller maps its wheel position sensors to the simulated
  Pico's encoder counts, using a placeholder counts-per-revolution value until
  the encoder is measured.
- Each `RedBot` has three downward-looking cliff DistanceSensors. Their
  readings drive the simulated Pico's drop-off mask, and the arena floor has a
  pit so the drop-off guard can be watched stopping forward motion. The
  sensors model a floor edge only: they are not calibrated to a sensor part.
- Geometry in `tools/webots/protos/RedBot.proto` is a placeholder until the
  chassis is measured.
- Run Webots in realtime mode: the Pico watchdog and range-staleness limits are
  wall-clock based.

## Alternatives considered

- Build a custom 2D/3D simulator: rejected in [VISION.md](../VISION.md).
- Run Webots itself in `tests/sil` or CI: rejected because it is a large
  optional dependency; the deterministic SIL tests remain the automated check.
  Only the pure device conversions are unit-tested in CI.
- Extend the server's simulated robot: rejected for the same reason as in
  ADR-0018—it replaces the real agent and firmware.

## Consequences

- Operators and developers can watch several virtual robots move with no
  changes to the Zero agent, Pico firmware or Zenoh contract.
- Webots is a development-only dependency; CI does not require it.
- Simulation is not bench evidence and cannot close the physical
  stopping-distance gap in SAF-005.
- Camera, audio, lighting and electrical behavior remain out of scope.
