# ADR-0016: Use binary packets as the only Zero-to-Pico UART protocol

- Status: Accepted
- Date: 2026-12-23

## Context

The Zero-to-Pico link began with newline-delimited ASCII messages at 115200
baud (`W`, `L`, `B`, `C` and `R` frames). The FreeRTOS bench controller later
introduced binary packets at 460800 baud, and the Zero agent came to require
them. ASCII remained only in the `pico2w_led_test` firmware and as an option in
the host UART library and `redbot-led-test`.

Keeping both meant two baud rates, two sets of encoders and parsers, and a
setting that could silently mismatch the flashed firmware. The ASCII messages
also had no checksum or sequence number, and did not carry snapshots, IMU
samples, firmware versions or task health.

## Decision

- Use COBS-framed, CRC16-checked binary packets at 460800 baud, 8N1, as the
  only protocol on the Zero-to-Pico UART. [SYSTEM_DESIGN.md](../SYSTEM_DESIGN.md)
  defines the framing and message catalogue.
- Remove the ASCII encoders, parsers and protocol selection from the host and
  firmware, including the `--uart-protocol` option of `redbot-led-test`.
- Replace `pico2w_led_test` with `firmware/hardware_check`, which tests a new
  robot's Pico hardware without using the host UART.

This supersedes the 115200 baud host link and ASCII message formats in
[ADR-0006](0006-use-uart-between-zero-and-pico.md),
[ADR-0011](0011-l298n-motors-and-independent-leds.md),
[ADR-0012](0012-add-hcsr04-range-telemetry.md) and
[ADR-0013](0013-report-bumpers-and-drive-zero-buzzer.md). Their other
decisions, including pin assignments and wiring, still apply.

## Alternatives considered

- Keep ASCII as a debugging option: rejected because no remaining firmware
  understands it, and the Pico already prints readable diagnostics on UART0.
- Use ASCII only and drop the binary packets: rejected because it would lose
  the integrity checks and require new text formats for the richer telemetry.
- Detect the protocol automatically: rejected because it adds complexity to
  support a format with no remaining users.

## Consequences

- There is one protocol to implement, test and document, and no protocol
  setting to mismatch.
- Host-link traffic is no longer readable in a plain serial terminal. Use the
  UART0 debug output, which remains text at 115200 baud, or decode the packets
  with `redbot_swarm.protocol`.
- Scripts that pass `--uart-protocol` must drop it. A Pico still running the
  ASCII firmware must be reflashed before it can work with the current host.
- Host and firmware must still be updated together when packet definitions
  change. Shared test vectors in `protocol/uart_v1_test_vectors.tsv` check that
  both sides agree.
