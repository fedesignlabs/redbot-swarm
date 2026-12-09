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

```mermaid
flowchart LR
    zero["Raspberry Pi Zero W"]
    pico["Pico 2 W"]
    probe["Raspberry Pi Debug Probe"]
    pc["Development PC"]
    breadboard["Pico breadboard<br/>4 LEDs, resistors, pushbutton"]
    zero_supply["Zero 5 V supply"]
    pico_supply["Pico supply<br/>(verify source/topology)"]

    zero_supply -->|"Micro-USB to PWR IN"| zero
    zero -->|"Pin 8 GPIO14 TXD -> Pico pin 12 GP9 UART1 RX<br/>115200 8N1"| pico
    pico -->|"Pin 11 GP8 UART1 TX -> Zero pin 10 GPIO15 RXD<br/>115200 8N1"| zero
    zero ---|"Zero pin 6 GND -> Pico pin 13 GND"| pico
    pico_supply -.->|"Pico USB power input; verify"| pico

    pico -->|"Pin 1 GP0 -> R1 -> Left A LED<br/>Pin 4 GP2 -> R2 -> Left B LED"| breadboard
    pico -->|"Pin 5 GP3 -> R3 -> Right A LED<br/>Pin 6 GP4 -> R4 -> Right B LED"| breadboard
    breadboard -->|"LED returns -> Pico pin 13 GND"| pico
    pico -->|"Pin 36 3V3_OUT -> pushbutton -> pin 19 GP14<br/>GP14 internal pull-down to GND"| breadboard

    pico -->|"UART0: pin 21 GP16 TX -> Probe UART RX"| probe
    probe -->|"UART0: Probe UART TX -> pin 22 GP17 RX<br/>Probe UART GND -> Pico pin 13 GND"| pico
    pico <-->|"SWD: SWCLK / SWDIO / GND, Pico pads to Probe SWD"| probe
    probe -->|"USB for CMSIS-DAP and serial monitor"| pc
```

The diagram labels the Zero's PWR IN port and the Pico USB power input; the
actual supply/regulator arrangement must still be verified. Do not connect
either board's 5 V or 3.3 V power pin as part of the UART link. Both UARTs use
3.3 V logic, and the shared ground is required as the signal reference. Keep
GP8 and GP9 reserved for the Zero-to-Pico link when assigning other pins.

On the Zero W, enable the serial hardware and disable the serial login
console; the host device is `/dev/serial0`. See the Raspberry Pi setup steps in
the [README](../README.md). The configured `redbot-agent` owns this device,
sending wheel-target test frames and receiving the Pico's debounced button
state. The Pico LED-test image applies wheel targets to its LEDs only; keep
motors disconnected.

The host sends `W,<left_rad_s>,<right_rad_s>\n` frames. The Pico returns
`B,1\n` while the debounced button is pressed and `B,0\n` while released,
including periodic state frames so a newly started agent can discover the
current state. Do not run the standalone `redbot-uart-test` while the agent
owns `/dev/serial0`.

## Temporary Pico 2 W LED-test connections

| Pico 2 W GPIO | Physical pin | Breadboard / Debug Probe connection |
| --- | --- | --- |
| GP0 | Header pin 1 | R1 -> Left A LED -> Pico GND, pin 13 |
| GP2 | Header pin 4 | R2 -> Left B LED -> Pico GND, pin 13 |
| GP3 | Header pin 5 | R3 -> Right A LED -> Pico GND, pin 13 |
| GP4 | Header pin 6 | R4 -> Right B LED -> Pico GND, pin 13 |
| GP14 | Header pin 19 | Pushbutton to Pico 3V3_OUT, pin 36 |
| GP16 / UART0 TX | Header pin 21 | Debug Probe UART RX |
| GP17 / UART0 RX | Header pin 22 | Debug Probe UART TX |
| Pico GND | Header pin 13 | LED returns and Debug Probe UART GND |
| SWCLK / SWDIO / GND | SWD pads/connector | Debug Probe SWD connector |

Use one current-limiting resistor per LED, in series between its GPIO and LED;
connect each LED return to Pico GND. The button connects GP14 to 3V3_OUT. The
firmware enables GP14's internal pull-down, so a press reads high. Do not
connect 5 V to GP14. These assignments are for the LED test only and must not
be assumed to match a future motor driver. The button is debounced for 30 ms,
continues to pause or resume the LED test, and its state is sent to the Zero
over UART1.

The Debug Probe's USB connection goes to the development PC for SWD flashing
and serial monitoring. Its UART connection crosses TX/RX (Pico GP16 TX to
Probe UART RX; Probe UART TX to Pico GP17 RX) and shares Pico GND. Its separate
SWD connection uses SWCLK, SWDIO, and GND at the Pico SWD pads/connector. UART0
logs at 115200 baud, 8 data bits, no parity, and 1 stop bit (8N1).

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
- The UART LED test maps 5 rad/s to full LED brightness as a visualization
  scale, not a calibrated motor-speed limit. It does not control motors.
- The agent owns `/dev/serial0` for both target transmission and button
  reception; do not run two serial clients at once.
- Confirm the H-bridge motor-supply and logic-supply pins from its datasheet.
- Never power a motor from a Pico GPIO or the Pico 3.3 V rail.
- Tie grounds together only as required by the verified power and signal design.
- Verify regulator voltage and polarity before connecting either computer.
- Provide a hardware path to disable the motor driver independently of software.
- Start with a low duty limit and confirm that a stale/lost command stops both
  wheels.

Once the exact motor and encoder parts are known, add their verified pin table
and board-specific configuration rather than copying an assumed pin map.
