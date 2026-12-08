# ADR-0005: Use the Zero W as an interim host

- Status: Accepted
- Date: 2026-12-07

## Context

[ADR-0002](0002-compute-wheel-kinematics-on-zero.md) sets the Zero 2 W as the
intended host target, but Zero 2 W boards are temporarily unavailable. The
original Zero W is available and can run the lightweight host-side motion
logic, allowing development to proceed.

The host package requires Python 3.11 or newer and currently has no runtime
dependencies. The original Zero W uses ARMv6, so its OS, future native
dependencies, and expected command rates need to be checked. The remote
transport and Zero-to-Pico link have not yet been selected or implemented.

## Decision

Use the original Zero W as an interim host for development and early
integration, while keeping the Zero 2 W as the intended host target. A Zero W
host must use an ARMv6-compatible 32-bit OS with Python 3.11 or newer. Validate
the selected transport's dependencies and performance on that board before
treating it as a complete robot host.

Keep time-sensitive motor I/O and the stale-command stop behavior on the Pico,
as decided in ADR-0002.

## Alternatives considered

- Wait for a Zero 2 W before host-side development: this would block work on
  the lightweight host logic despite having a usable Zero W.
- Adopt the original Zero W as the permanent target: its ARMv6 compatibility
  and performance have not been established for the future transport stack.

## Consequences

- Host-side motion work and early integration can proceed on available
  hardware.
- Verify the Zero W's OS, Python version, transport dependencies, and command
  rate before depending on it for end-to-end operation.
- Moving to a Zero 2 W should preserve the host/Pico software boundary, but
  requires revalidating the host environment and transport.
