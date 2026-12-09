# ADR-0009: Use HTTP polling for the PC server MVP

- Status: Accepted
- Date: 2026-12-08

## Context

The project needs a quick PC-side vertical slice for robot state monitoring
and task commands. The real Zero task agent and telemetry are not yet
available, so the server must be testable with a simulated robot and minimal
infrastructure.

## Decision

Use one FastAPI service with SQLite persistence for the MVP. Robots make
outbound HTTP requests to report state and poll for queued tasks. The server
provides a browser dashboard and tracks task acceptance, progress, completion,
and failure. A simulated robot exercises this API.

The server binds to localhost by default. This is a local development
protocol, not the final secured network transport for physical robots.

## Alternatives considered

- Add a message broker immediately: deferred because it adds deployment and
  client dependencies before the robot-side protocol exists.
- Run a Zero-side subscriber directly against the server with a streaming
  transport: deferred until the task and state contracts are proven by the
  simulator.

## Consequences

- The initial server is easy to run on a developer PC and keeps task history
  across server restarts.
- Polling is adequate for high-level tasks and low-rate MVP telemetry, but is
  not intended for time-critical control or high-bandwidth sensor streams.
- Bearer authentication for trusted-LAN access and the lightweight Zero
  polling agent are now implemented. The agent reports unknown hardware state,
  retains accepted tasks, and does not execute them.
- TLS or a VPN for untrusted networks, hardware telemetry, and onboard task
  execution remain follow-up work. Do not expose this MVP to untrusted
  networks or connect it to real motor control.
