# Wiring and hardware assumptions

This document does not prescribe final motor-driver GPIO assignments. The
tables below record the selected Zero W-to-Pico 2 W UART pins and the
temporary Pico 2 W LED-test pin map; they do not identify the eventual
H-bridge or encoder connections.

## Selected Zero W–Pico 2 W UART link

Use UART1 on the Pico for the host link and keep UART0 on GP16/GP17 for the
Debug Probe. Connect the signals crossed, share ground, and use 115200 baud,
8 data bits, no parity, 1 stop bit (8N1), with no hardware flow control.

| From | To |
| --- | --- |
| Zero W GPIO14 / TXD, physical pin 8 | Pico 2 W GP9 / UART1 RX, physical pin 12 |
| Pico 2 W GP8 / UART1 TX, physical pin 11 | Zero W GPIO15 / RXD, physical pin 10 |
| Zero W GND, physical pin 6 | Pico 2 W GND, physical pin 13 |

Both UARTs use 3.3 V logic. Do not connect either board's 5 V or 3.3 V power
pin as part of this signal link; power the boards and motors from their
verified supplies. The shared ground is required as the UART signal reference.
Keep GP8 and GP9 reserved for this link when assigning motor-driver or encoder
pins.

On the Zero W, enable the serial hardware and disable the serial login
console; the host device is `/dev/serial0`. See the Raspberry Pi setup steps in
the [README](../README.md). The current Pico LED-test image initializes this
UART but does not yet parse host commands.

## Temporary Pico 2 W LED-test connections

| Pico 2 W GPIO | Test signal |
| --- | --- |
| GP0 | Left channel A |
| GP2 | Left channel B |
| GP3 | Right channel A |
| GP4 | Right channel B |
| GP14 | Active-high push button input |
| GP16 | UART0 TX to Debug Probe UART RX |
| GP17 | UART0 RX from Debug Probe UART TX |

Use one current-limiting resistor per LED and connect each LED return to Pico
GND. Connect the button between GP14 and Pico 3V3; the test firmware enables
the internal pull-down, so a press reads high. Do not connect 5 V to GP14.
These assignments are for the LED test only and must not be assumed to match a
future motor driver.

Connect Pico GND to Debug Probe UART GND and cross TX/RX (GP16 TX to Probe RX,
GP17 RX to Probe TX). The test logs at 115200 baud, 8 data bits, no parity,
and 1 stop bit (8N1).

Do not connect motors, an H-bridge, or motor power for this test.

## Required hardware details

| Item | Confirm before wiring |
| --- | --- |
| Host computer | Zero W for interim development or Zero 2 W as the intended target; for a Zero W, confirm an ARMv6-compatible 32-bit OS and Python 3.11 or newer |
| Controller | Pico 2 W board and available GPIOs |
| Motor driver | Exact H-bridge part/board, logic voltage, input mode, and whether both channels share standby/enable |
| Motors | Rated voltage and safe stall/current limits |
| Encoders | Supply voltage, output type, channel count, and counts per wheel revolution |
| Power | Battery chemistry/voltage, fuse, switch, regulator output/current, and common-ground plan |
| Host link | 3.3 V UART, 115200 8N1; Zero W `/dev/serial0` to Pico UART1 on GP8/GP9 |

## Safety checks

- Keep the wheels raised during first motor tests.
- Pico GPIO is 3.3 V; never apply 5 V to a GPIO pin.
- Cross UART TX/RX and connect the Zero and Pico grounds; do not connect their
  power rails through the UART wiring.
- Confirm the H-bridge motor-supply and logic-supply pins from its datasheet.
- Never power a motor from a Pico GPIO or the Pico 3.3 V rail.
- Tie grounds together only as required by the verified power and signal design.
- Verify regulator voltage and polarity before connecting either computer.
- Provide a hardware path to disable the motor driver independently of software.
- Start with a low duty limit and confirm that a stale/lost command stops both
  wheels.

Once the exact motor and encoder parts are known, add their verified pin table
and board-specific configuration rather than copying an assumed pin map.
