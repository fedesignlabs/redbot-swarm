# Architecture Decision Records

Architecture Decision Records (ADRs) capture decisions that affect the
structure, interfaces, or long-term direction of RedBot Swarm.

## Creating an ADR

1. Copy the template below into the next numbered file, using a short,
   descriptive name: `NNNN-short-title.md`.
2. Set the status to `Proposed` while the decision is under discussion.
3. Record the context, decision, alternatives, and consequences in enough
   detail for a future contributor to understand the rationale.
4. Include the ADR in the pull request that implements or adopts the decision.
5. Once accepted, preserve the record. If the decision changes, add a new ADR
   and mark the previous one `Superseded by ADR-NNNN`.

Use `docs/ARCHITECTURE.md` for the current system overview. ADRs are the
historical record of why that design was chosen.

## Index

- [ADR-0001: Record architecture decisions](0001-record-architecture-decisions.md)
- [ADR-0002: Compute wheel kinematics on the Zero](0002-compute-wheel-kinematics-on-zero.md)
- [ADR-0003: Stop motors when commands become stale](0003-stop-motors-on-stale-commands.md)
- [ADR-0004: Use robot-scoped command keys](0004-use-robot-scoped-command-keys.md)
- [ADR-0005: Use the Zero W as an interim host](0005-use-zero-w-as-interim-host.md)
- [ADR-0006: Use UART between the Zero and Pico](0006-use-uart-between-zero-and-pico.md)
- [ADR-0007: Use the PC as the fleet control plane](0007-use-pc-as-fleet-control-plane.md)
- [ADR-0008: Continue autonomous tasks during PC disconnection](0008-continue-autonomous-tasks-during-pc-disconnection.md)
- [ADR-0009: Use HTTP polling for the PC server MVP](0009-use-http-polling-for-server-mvp.md)
- [ADR-0010: Authenticate LAN access and retain tasks on the Zero](0010-authenticated-lan-and-zero-agent.md)
- [ADR-0011: Add L298N motor outputs and independent LED commands](0011-l298n-motors-and-independent-leds.md)
- [ADR-0012: Add HC-SR04 front-range telemetry](0012-add-hcsr04-range-telemetry.md)
- [ADR-0013: Report bumpers and drive a Zero-side button buzzer](0013-report-bumpers-and-drive-zero-buzzer.md)
- [ADR-0014: Carry Zero task traffic over Zenoh and drop its HTTP token](0014-carry-zero-tasks-over-zenoh.md)
- [ADR-0015: Add an operator-requested camera preview on the Zero](0015-add-on-demand-camera-preview.md)
- [ADR-0016: Use binary packets as the only Zero-to-Pico UART protocol](0016-use-binary-packets-as-only-uart-protocol.md)
- [ADR-0017: Track requirements in the repository with test tags](0017-track-requirements-with-test-tags.md)
- [ADR-0018: Test the full system with software in the loop](0018-test-with-software-in-the-loop.md)
- [ADR-0019: Report stereo microphone levels from the Zero](0019-report-stereo-microphone-levels.md)
- [ADR-0020: Add push-to-talk live audio](0020-add-push-to-talk-live-audio.md)
- [ADR-0021: Use Webots to visualize virtual robots](0021-use-webots-for-virtual-robot-visualization.md)
- [ADR-0022: Add front drop-off sensors on an MCP23017 expander](0022-add-front-drop-off-sensors.md)
- [ADR-0023: Add dashboard body-velocity teleoperation](0023-add-dashboard-velocity-teleoperation.md)

## Template

```markdown
# ADR-NNNN: Short decision title

- Status: Proposed
- Date: YYYY-MM-DD

## Context
What problem, constraints, or requirements led to this decision?

## Decision
What did we choose?

## Alternatives considered
What other options were considered, and why were they not selected?

## Consequences
What becomes easier or harder? What follow-up work is required?
```
