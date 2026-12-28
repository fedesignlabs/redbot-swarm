# ADR-0018: Test the full system with software in the loop

- Status: Proposed
- Date: 2026-12-28

## Context

The server, Zero agent and firmware core have separate tests, but nothing
automated runs them together. The Pico's `main.c`, which connects the UART, the
obstacle guard and the motor outputs, is only compiled in CI. Checking the whole
chain needs a robot on the bench.

## Decision

- Run the real server, Zero agent and Pico `main.c` as Linux processes, connected
  by Zenoh and a pseudo-terminal.
- Build `main.c` unchanged with the FreeRTOS POSIX port and a small replacement
  for the Pico SDK functions it uses.
- Script the sensor values. Do not model physics, in line with
  [VISION.md](../VISION.md).
- Run the test in CI on Linux. Developers on Windows use WSL.

## Alternatives considered

- Emulate the RP2350 and run the Arm image: not pursued because we do not know
  of a mature emulator for it. It would also cover the Arm build and
  peripherals, so reconsider it if one becomes available.
- Emulate the Zero's operating system with QEMU: deferred because the agent is
  Python and the main risk is in how the components interact.
- Extend the server's simulated robot: rejected because it replaces the agent and
  firmware instead of testing them.

## Consequences

- Faults between the components can be found without hardware.
- The SDK replacement must be extended when `main.c` uses new SDK functions.
- Timing depends on the Linux scheduler, so tests must wait for conditions and
  not assert tight deadlines.
- Bench procedures are still required for timing, electrical and motor behavior.
