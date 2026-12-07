# ADR-0003: Stop motors when commands become stale

- Status: Accepted
- Date: 2026-12-07

## Context

Remote commands and the Zero-to-Pico link can be interrupted. If the Pico
continues applying the last motor output after communication is lost, the
robot may continue moving without an active command.

## Decision

The Pico tracks when it last received a valid wheel-target command. When the
configured command timeout expires, it must command both wheel outputs to
zero. The watchdog belongs in the low-level control layer so its behavior does
not depend on the remote-command or transport implementation.

The portable watchdog implementation is
`firmware/src/watchdog.c`. Its timeout is supplied by the caller; the final
timeout value and hardware motor-disable behavior must be confirmed during
board bring-up.

## Alternatives considered

- Hold the last command until another arrives: rejected because a lost link
  could leave the robot moving indefinitely.
- Rely only on the Zero to send a stop command after detecting a failure:
  rejected because the same failure may prevent that stop command from
  reaching the Pico.

## Consequences

- Every valid command must refresh the Pico watchdog.
- The Pico control loop must check expiry and force both outputs to zero.
- The timeout must be selected and validated against the command rate and
  expected link jitter.
- A software watchdog cannot stop the robot if the MCU or control loop itself
  is stalled; retain an independently accessible hardware motor-disable path.
