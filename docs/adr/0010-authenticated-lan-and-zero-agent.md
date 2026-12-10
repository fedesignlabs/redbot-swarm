# ADR-0010: Authenticate LAN access and retain tasks on the Zero

- Status: Accepted
- Date: 2026-12-08

## Context

The PC server MVP was limited to localhost and its simulator. The project now
needs a real Zero W/Zero 2 W to report state and receive high-level tasks over
the LAN, while preserving accepted tasks through temporary PC outages.

## Decision

Require a shared bearer token for every server API request when the server is
bound beyond loopback. The server refuses a non-loopback bind unless
`REDBOT_SERVER_TOKEN` contains at least 32 characters. The dashboard accepts
the token for the current browser tab.

The Zero agent uses the Python standard library for HTTP and SQLite. Its
optional `uart` extra adds PySerial for the Pico link. It reports
heartbeat/state, polls for its next task, stores that task locally before
acknowledging it, and re-acknowledges it after reconnecting. When the UART is
configured, it reports debounced button state and a persistent press count;
the state is marked unknown if UART updates stop. Motion and health remain
unknown. The agent does not execute or complete tasks.

On the deployed Raspberry Pi, supervise the agent with a `systemd` unit enabled
at boot and ordered after `network-online.target`. Load its bearer token from a
protected environment file, run under the normal robot user, and restart on
failure. The PC server remains manually started for this development setup.

## Alternatives considered

- Keep the server localhost-only: rejected because a robot on the LAN cannot
  reach the PC's loopback interface.
- Bind to all interfaces without authentication: rejected because any device
  on the reachable network could read robot state or enqueue tasks.
- Add a message broker before connecting the Zero: deferred; outbound HTTP
  polling is sufficient for the low-rate MVP interface.

## Consequences

- Configure the same random token in the PC server environment and the Zero
  agent environment; never commit it to the repository.
- This MVP uses one shared token with access to all API operations; it does
  not implement per-robot authorization.
- The Zero's local SQLite record preserves one accepted task across agent
  restarts and PC outages. Since task execution is not implemented, that task
  remains accepted and later tasks stay queued.
- The Zero agent starts automatically at boot under `systemd`; the PC server
  must still be started manually and be reachable for current robot status.
- The API uses plain HTTP in this MVP. Restrict it to a trusted private LAN;
  use TLS or a VPN before operating over an untrusted network.
- When configured, the agent owns the Zero-to-Pico UART for test targets and
  button telemetry. The LED-test firmware does not control motors.
