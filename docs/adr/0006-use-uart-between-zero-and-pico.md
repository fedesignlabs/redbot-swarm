# ADR-0006: Use UART between the Zero and Pico

- Status: Accepted
- Date: 2026-12-08

> The 115200 baud host link and ASCII messages below are superseded by
> [ADR-0016](0016-use-binary-packets-as-only-uart-protocol.md).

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
motor control and command freshness. The UART LED-test image accepts
newline-delimited `W,<left_rad_s>,<right_rad_s>\n` test frames and returns
debounced button state as `B,1\n` or `B,0\n`. These frames drive only the LED
stand-in, not motor outputs.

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
- When configured, `redbot-agent` owns the UART, sends bounded wheel-target
  test frames, receives button state, and reports button state/count to the
  server. The standalone serial test must not run at the same time.
- In the LED-test image, target sign selects the direction LED and 5 rad/s
  maps to full brightness; this visualization scale is not motor calibration.
  Production motor control and encoder feedback remain follow-up work.

The LED-only behavior above describes the initial UART implementation. The
current motor and independent LED command interfaces are recorded in
[ADR-0011](0011-l298n-motors-and-independent-leds.md), and the HC-SR04
telemetry extension is recorded in
[ADR-0012](0012-add-hcsr04-range-telemetry.md). Bumper telemetry and the
Zero-side button buzzer are recorded in
[ADR-0013](0013-report-bumpers-and-drive-zero-buzzer.md).
