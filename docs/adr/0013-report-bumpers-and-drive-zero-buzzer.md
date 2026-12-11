# ADR-0013: Report bumpers and drive a Zero-side button buzzer

- Status: Accepted
- Date: 2026-12-10

## Context

The Pico already debounces a GP14 button and reports its state to the Zero.
Add front and rear bumper telemetry to the same link, and use the existing
button state to control an active buzzer connected to the Zero. Bumper events
must remain distinguishable in server state, and a lost Pico link must not
leave the buzzer sounding indefinitely.

## Decision

- Connect active-low front and rear bumper switches to Pico GP1 and GP15,
  respectively, with internal pull-ups and 30 ms debounce.
- Send bumper state as `C,<front>,<rear>\n` every 250 ms and on a debounced
  state change; 1 means pressed. Bumper telemetry does not itself stop motors.
- Continue using `B,1\n` and `B,0\n` for the GP14 button. The Zero drives an
  active buzzer on BCM GPIO17 while the button is pressed and turns it off on
  release or after button telemetry becomes stale.
- Use GPIO Zero with the lgpio backend through the optional host `pi` extra.
  Keep the buzzer disabled with `--disable-buzzer` when no hardware is wired.
- Include bumper states in the existing generic robot sensor report; no
  range-specific server schema is introduced.

## Alternatives considered

- Stop the motors automatically when a bumper is pressed: deferred because
  this request adds telemetry only. A separate hardware emergency stop remains
  necessary and must not rely on bumper software.
- Use the Pico to drive the buzzer: rejected for this iteration because the
  requested buzzer is on the Zero.
- Leave the Zero buzzer on after button telemetry is lost: rejected because a
  disconnected Pico could leave a stale output active.

## Consequences

- Connect bumper switches between GP1/GP15 and ground; verify the switch
  topology and pull-up behavior before use.
- Connect the buzzer to Zero BCM GPIO17 through a transistor or MOSFET driver;
  do not exceed the Pi GPIO current limit.
- Install the host package with both `uart` and `pi` extras when deploying the
  button buzzer. The ordinary host package remains free of GPIO dependencies.
- The server stores and displays the latest bumper state in its generic
  `sensors` object; it does not retain an event history.
