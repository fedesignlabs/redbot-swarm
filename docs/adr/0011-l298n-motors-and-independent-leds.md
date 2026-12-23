# ADR-0011: Add L298N motor outputs and independent LED commands

- Status: Accepted
- Date: 2026-12-10

> The ASCII messages below are superseded by
> [ADR-0016](0016-use-binary-packets-as-only-uart-protocol.md).

## Context

The Pico accepted wheel-target frames from the Zero but used them to drive
four LEDs; motor outputs were not integrated. L298N modules are now available
for the differential-drive motors, and the LEDs should remain controllable
without being coupled to motor commands or the motor watchdog.

## Decision

- Keep the Zero-to-Pico UART1 link and left/right wheel targets. The current
  static controller carries them in binary `CMD_WHEEL_VEL` packets; the
  newline-delimited `W,<left_rad_s>,<right_rad_s>\n` form is legacy-only.
- Drive L298N channel A from Pico GP10 PWM (ENA), GP12 (IN1), and GP13 (IN2);
  drive channel B from GP11 PWM (ENB), GP18 (IN3), and GP19 (IN4).
- Until encoder feedback is implemented, map 5 rad/s to full PWM duty and
  saturate larger targets. This is an open-loop bench scale, not a calibrated
  motor-speed limit.
- Add `L,<left_a>,<left_b>,<right_a>,<right_b>\n`, with each LED brightness
  from 0 to 255. LED commands and output state are independent of wheel
  targets and motor-watchdog expiry.
- Keep the local LED demonstration until the first valid L frame; host LED
  levels then persist until another L frame or a Pico reset.
- Keep the debounced button telemetry. A button press toggles motor
  pause/resume and does not change LED outputs.

## Alternatives considered

- Keep using wheel targets to drive the LEDs: rejected because the LED state
  would remain coupled to motor commands rather than be a separate subsystem.
- Send normalized motor effort instead of wheel targets: rejected for now so
  the existing Zero-side kinematics and UART frame remain usable. A future
  encoder-based controller can consume the same wheel targets.
- Use closed-loop speed control immediately: deferred because no encoder
  hardware or wiring has been confirmed.

## Consequences

- The initial motor interface is open-loop and requires bench calibration.
  Raise the wheels, use low targets, and retain an independent hardware motor
  disable during bring-up.
- Remove ENA/ENB jumpers before wiring Pico PWM and verify the exact module's
  power and 3.3 V logic requirements. The proposed GPIO map must be checked
  against the physical board. Keep ENA/ENB pulled low during Pico reset.
- A stale wheel-target command stops both motor channels after 800 ms. LED
  commands do not refresh the motor watchdog, and watchdog expiry does not
  clear LED levels.
- The standalone Zero tools `redbot-uart-test` and `redbot-led-test` control
  motors and LEDs separately; only one process may own the UART at a time.
