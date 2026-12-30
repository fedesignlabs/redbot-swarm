# ADR-0023: Add dashboard body-velocity teleoperation

- Status: Proposed
- Date: 2026-12-29

## Context

[ADR-0004](0004-use-robot-scoped-command-keys.md) fixed the robot-scoped
`cmd/vel` key and [ADR-0002](0002-compute-wheel-kinematics-on-zero.md) placed
differential-drive kinematics on the Zero, but operators had no live way to
drive a robot from the dashboard. The existing motion path is the bounded
`forward_until_obstacle` task, which is intentionally task-level and persisted.
Operators need simple manual control for bench bring-up and exploration, for
both physical robots with the opt-in drive capability and the simulator.

## Decision

- Add `VelocityCommand` to the versioned bus Protobuf with
  `linear_m_s` and `angular_rad_s`.
- Expose `POST /api/robots/{robot_id}/velocity` and `GET /api/teleop-config`
  on the authenticated dashboard API, limited to ±0.25 m/s and ±2 rad/s.
- Add a dashboard Remote control section using W, A, S, D, and Space, with
  repeating commands while a key or button is held and a zero target on
  release or blur.
- Publish each command on `swarm/robot/{robot_id}/cmd/vel` with drop congestion
  control. The Zero converts it with the configured wheel radius and track
  width (default 0.13 m), scales if needed to the Pico's 5 rad/s limit, and
  expires the command after 0.5 s.
- Accept teleoperation only when the robot reports `drive_open_loop`,
  `front_range`, and `front_drop_off`, has a configured wheel radius, has no
  active task, has fresh range, bumper, and drop-off data, the relevant bumper
  is clear, and no forward drop-off is detected.
- Have the server simulator honour the same velocity commands and report
  `mode: teleoperating` and the applied twist in `motion`. Physical and virtual
  robots use the same Zero agent path.
- Teleoperation is not persisted, not a task, and not an emergency stop. The
  Pico watchdog and independent motor power cutoff remain the safety layers.

## Alternatives considered

- **Represent teleoperation as a task:** rejected because live control needs
  low latency, no task persistence, and automatic expiry when the operator
  stops pressing keys.
- **Send wheel targets directly to the Pico from the dashboard:** rejected
  because kinematics belong on the Zero ([ADR-0002](0002-compute-wheel-kinematics-on-zero.md))
  and the dashboard must not own the UART or bypass local safety checks.
- **Hold the last velocity until a stop arrives:** rejected because a lost
  browser or network link would leave the robot moving. The command TTL plus
  the Pico's 800 ms watchdog bound stale-command motion.
- **Add a WebSocket command stream:** not needed for keyboard teleoperation at
  a 150 ms repeat interval; per-request HTTP commands are simple and
  authenticated with the existing bearer token.

## Consequences

- Operators can drive physical, simulated, and virtual robots from the same
  dashboard control.
- Robots must configure `drive.track_width_m` (default 0.13 m) for turning to
  match measured geometry, just as they already configure `wheel_radius_m`.
- Teleoperation writes a `teleoperating` mode and twist into normal robot
  state, which the dashboard and logs can display.
- Motion while teleoperating remains open-loop; bench verification of stopping
  distance is still required.
