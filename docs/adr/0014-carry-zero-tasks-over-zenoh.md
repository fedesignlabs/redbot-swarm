# ADR-0014: Carry Zero task traffic over Zenoh and drop its HTTP token

- Status: Accepted
- Date: 2026-12-14

> This ADR records the initial opt-in migration. The Zero's Zenoh transport and
> binary UART are now mandatory; the former HTTP-agent mode described below has
> been removed. See [BUS.md](../BUS.md) for the current deployment.

## Context

The optional Zenoh bus already carries robot state, capabilities and LED
targets through a loopback-only router reached over an authenticated SSH tunnel.
Task poll and acknowledgement still used the server's HTTP API, so a bus-mode
Zero needed `REDBOT_SERVER_URL` and the shared `REDBOT_AGENT_TOKEN` as well as
the tunnel key. That split meant two transports and two credentials for one
robot-to-server relationship, and the HTTP path had to stay reachable from the
Zero's network.

## Decision

When the agent is started with a robot TOML (bus mode), it makes no HTTP calls
and requires neither a server URL nor a bearer token.

- Add `Task`, `NextTaskReply` and `TaskStatusUpdate` Protobuf messages.
- The server declares queryables for `swarm/robot/*/task/next` and
  `swarm/robot/*/task/status`. A poll always receives a reply, with an absent
  task when nothing is queued, so a missing reply means the server is
  unreachable. A status request is validated with the existing task state
  machine and answered with the stored task, or an error reply.
- The server remains the durable task store; the agent keeps persisting the
  accepted task locally and re-acknowledges it after reconnecting.
- Task parameters are carried as JSON text so integers are not turned into
  doubles by `google.protobuf.Struct`.
- The server keeps its bearer token for the dashboard and HTTP API. The plain
  HTTP agent, without a robot TOML, is unchanged.

## Alternatives considered

- Keep HTTP for tasks in bus mode: rejected; it keeps the token and a second
  network path.
- Fall back to HTTP when the bus is unavailable: rejected, consistent with the
  existing rule that bus mode fails explicitly instead of silently changing
  transport.
- Route the HTTP API through the SSH tunnel and drop only the token: viable, but
  it leaves two protocols for the same robot and does not align with moving
  richer data to a single data plane.
- Per-robot Zenoh access control now: deferred; see Consequences.

## Consequences

- Remove `REDBOT_AGENT_TOKEN` and `REDBOT_SERVER_URL` from a bus-mode Zero's
  agent environment and consider rotating the shared server token.
- The SSH tunnel key becomes the Zero's only credential to the server. It is
  not per-robot: any holder can read or change any robot's state, LED targets
  and task status. Add Zenoh access control with per-robot key expressions
  before running untrusted code on a robot or exposing the router further.
- Tasks are still created through the HTTP API by the dashboard.
- Task execution is still not implemented; the agent accepts a task and holds it.
