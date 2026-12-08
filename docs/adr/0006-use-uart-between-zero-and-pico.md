# ADR-0006: Use UART between the Zero and Pico

- Status: Accepted
- Date: 2026-12-08

## Context

The Zero performs remote-command handling and wheel kinematics, while the Pico
owns time-sensitive motor I/O and the stale-command watchdog. The host-to-Pico
transport had not been selected. The boards need a simple local link that does
not make the motor stop behavior depend on wireless communication.

## Decision

Use a 3.3 V UART link between the Zero and Pico at 115200 baud, 8N1, with no
hardware flow control. On the Zero, use GPIO14/TXD and GPIO15/RXD through
`/dev/serial0`. On the Pico, reserve UART1 on GP8/TX and GP9/RX. Keep UART0 on
GP16/GP17 available for Debug Probe output.

The Zero sends left/right wheel targets; the Pico remains responsible for
motor control and command freshness. The wire-message format and runtime
sender/receiver are follow-up work.

## Alternatives considered

- USB serial: a viable alternative, but it requires using the Zero's USB OTG
  port and adds a different connector and host/device setup.
- Direct Wi-Fi: rejected for the initial local control link so motor I/O can
  remain independent of wireless connectivity.

## Consequences

- Connect TX to RX, RX to TX, and share signal ground; use only 3.3 V UART
  levels and do not connect the boards' power rails through the signal link.
- Configure Raspberry Pi OS to enable the serial hardware and disable the
  serial login console.
- Keep the Pico watchdog below the transport so a disconnected or stalled
  Zero cannot leave stale motor output active.
- The selected UART pins are configured in the Pico LED-test target, but the
  current image does not parse host commands. A framed command protocol and
  production receiver remain to be implemented and tested.
