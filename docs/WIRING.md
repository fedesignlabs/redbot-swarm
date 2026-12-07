# Wiring and hardware assumptions

This document deliberately does not prescribe GPIO assignments. The project
brief's example pin map is unverified, and the exact H-bridge and encoder
interfaces have not been identified. Record only measurements and connections
verified against the specific boards in use.

## Required hardware details

| Item | Confirm before wiring |
| --- | --- |
| Controller | Pico 2 W board and available GPIOs |
| Motor driver | Exact H-bridge part/board, logic voltage, input mode, and whether both channels share standby/enable |
| Motors | Rated voltage and safe stall/current limits |
| Encoders | Supply voltage, output type, channel count, and counts per wheel revolution |
| Power | Battery chemistry/voltage, fuse, switch, regulator output/current, and common-ground plan |
| Host link | USB, UART, or direct Wi-Fi; verify voltage levels and connector/pinout |

## Safety checks

- Keep the wheels raised during first motor tests.
- Confirm the H-bridge motor-supply and logic-supply pins from its datasheet.
- Never power a motor from a Pico GPIO or the Pico 3.3 V rail.
- Tie grounds together only as required by the verified power and signal design.
- Verify regulator voltage and polarity before connecting either computer.
- Provide a hardware path to disable the motor driver independently of software.
- Start with a low duty limit and confirm that a stale/lost command stops both
  wheels.

Once the exact parts are known, add a verified pin table and board-specific
configuration rather than copying an assumed pin map.
