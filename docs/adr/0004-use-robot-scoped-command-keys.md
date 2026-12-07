# ADR-0004: Use robot-scoped command keys

- Status: Accepted
- Date: 2026-12-07

## Context

The initial system has one robot, but the project is intended to support a
fleet. Command addresses should distinguish robots from the beginning so that
adding another robot does not require changing the command naming scheme.

## Decision

Address body-velocity commands using the hierarchical key
`swarm/robot/{robot_id}/cmd/vel`. Each robot has a distinct ID, and the ID is
validated before constructing the key. The host helper is
`host/src/redbot_swarm/remote/keys.py`.

## Alternatives considered

- Use one shared command key for every robot: this cannot target one robot
  independently and makes fleet control ambiguous.
- Embed the robot ID into an opaque or non-hierarchical key: this is less
  readable and less convenient to filter or extend with additional per-robot
  topics.

## Consequences

- Remote command producers must know the target robot ID.
- Future status, heartbeat, and telemetry keys should follow the same
  robot-scoped hierarchy.
- Fleet-wide commands can be introduced separately with explicit semantics,
  rather than overloading the per-robot velocity key.
- The exact remote middleware and payload encoding remain separate decisions.
