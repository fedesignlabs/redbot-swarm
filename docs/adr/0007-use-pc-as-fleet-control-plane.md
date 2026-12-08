# ADR-0007: Use the PC as the fleet control plane

- Status: Accepted
- Date: 2026-12-08

## Context

The project is intended to grow from one robot into a fleet. Operators need a
central place to observe each robot and issue task-level commands without
moving time-sensitive motor control onto the PC or across the network.

## Decision

The PC server provides the operator-facing fleet control plane. It monitors
per-robot connectivity, motion, health, and sensor state, and sends
robot-scoped task-level commands, such as navigation, patrol, or mission
requests.

The onboard Zero accepts and executes supported tasks, reports command
acceptance and progress, and forwards robot state to the server. It continues
to own motion control and wheel-target generation. The Pico remains responsible
for motor I/O and its local stale-command stop watchdog. The PC server is not
part of the real-time motor-control path.

## Alternatives considered

- Have the PC generate wheel-level outputs: rejected because this couples
  motor behavior to network timing and moves control away from the robot.
- Limit the PC to raw body-velocity teleoperation: rejected as the only
  interface because the required operator experience includes task-level
  commands and fleet state monitoring.

## Consequences

- Commands and state must be scoped by `robot_id`; the server must distinguish
  current reports from stale or missing robot state.
- Task commands need acceptance, progress, completion, failure, and
  cancellation semantics. Exact command names and schemas remain to be
  designed.
- The task executor, state telemetry pipeline, and PC server are not
  implemented yet. Task capabilities depend on the sensors and localization
  available on the assembled robot.
- The network transport, server API/UI, authentication, and behavior after a
  PC-to-robot disconnection remain open design decisions.
