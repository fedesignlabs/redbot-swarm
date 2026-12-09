# ADR-0008: Continue autonomous tasks during PC disconnection

- Status: Accepted
- Date: 2026-12-08

## Context

The PC provides high-level direction and fleet monitoring, while each robot is
expected to operate autonomously. A temporary loss of the server connection
must not make an already accepted task depend on a live PC.

## Decision

After the Zero accepts an autonomous task, it owns that task's execution and
continues it locally if the PC connection is lost, subject to local safety
conditions. It retains task state and reports the current state and outcome
when the connection is restored. The server marks reports stale while the
robot is disconnected; it does not infer a stopped or failed robot solely
from missing telemetry.

This decision does not apply to a future direct-teleoperation mode that
requires a live command stream. The Pico's watchdog remains responsible for
stopping motor outputs if the separate Zero-to-Pico command link goes stale.

## Alternatives considered

- Stop the robot whenever the PC connection drops: rejected because it makes
  autonomous task execution depend on continuous server availability.
- Treat missing telemetry as proof the robot stopped or failed: rejected
  because the server cannot observe the robot while disconnected.

## Consequences

- The Zero needs a local task executor and enough persisted task state to
  continue safely and reconcile status after reconnecting.
- Task-specific safe behavior, local safety conditions, and reconnect
  synchronization details must be defined as the task and telemetry protocols
  are designed.
- The server must clearly distinguish online, stale, and last-reported robot
  state.
