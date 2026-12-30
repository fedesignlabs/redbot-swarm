# Wiring and hardware assumptions

This document records the selected Zero W-to-Pico 2 W UART pins, the
independent LED pins, a proposed Pico-to-L298N map, and the HC-SR04 wiring.
Verify the proposed motor wiring against the exact L298N module before
connecting it or applying motor power.

For authoritative Pico pinout and electrical limits, see the official
[Raspberry Pi Pico-series documentation](https://www.raspberrypi.com/documentation/microcontrollers/pico-series.html);
the assignments below are specific to this project.

## Selected Zero W–Pico 2 W UART link

Use UART1 on the Pico for the host link and keep UART0 on GP16/GP17 for the
Debug Probe. Connect the signals crossed and share ground. The Zero agent
requires the static FreeRTOS bench controller using binary UART at 460800 baud,
8 data bits, no parity, 1 stop bit (8N1), with no hardware flow control.

| From | To |
| --- | --- |
| Zero W GPIO14 / TXD, physical pin 8 | Pico 2 W GP9 / UART1 RX, physical pin 12 |
| Pico 2 W GP8 / UART1 TX, physical pin 11 | Zero W GPIO15 / RXD, physical pin 10 |
| Zero W GND, physical pin 6 | Pico 2 W GND, physical pin 13 |

The diagram labels the current agent link.

```mermaid
flowchart LR
    zero["Raspberry Pi Zero W"]
    pico["Pico 2 W"]
    probe["Raspberry Pi Debug Probe"]
    pc["Development PC"]
    breadboard["Pico breadboard<br/>4 LEDs, resistors, button, bumpers"]
    motor_driver["L298N module<br/>two H-bridge channels"]
    motors["Left and right motors"]
    buzzer["Active buzzer<br/>transistor driver"]
    mics["Two Adafruit 6049<br/>I2S microphones"]
    range_sensor["HC-SR04<br/>front range"]
    drop_off["MCP23017 + 3 cliff sensors<br/>front drop-off"]
    zero_supply["Zero 5 V supply"]
    pico_supply["Pico supply<br/>(verify source/topology)"]
    motor_supply["Motor supply<br/>(verify voltage/current)"]
    sensor_supply["Sensor 5 V supply<br/>(verify)"]

    zero_supply -->|"Micro-USB to PWR IN"| zero
    zero -->|"BCM GPIO17, physical pin 11"| buzzer
    zero_supply -->|"Rated buzzer supply"| buzzer
    zero -->|"3.3 V; GPIO18 BCLK; GPIO19 LRCL"| mics
    mics -->|"DOUT -> GPIO20"| zero
    zero -->|"Pin 8 GPIO14 TXD -> Pico pin 12 GP9 UART1 RX<br/>460800 8N1"| pico
    pico -->|"Pin 11 GP8 UART1 TX -> Zero pin 10 GPIO15 RXD<br/>460800 8N1"| zero
    zero ---|"Zero pin 6 GND -> Pico pin 13 GND"| pico
    pico_supply -.->|"Pico USB power input; verify"| pico
    pico -->|"GP10 ENA PWM; GP12/13 IN1/IN2"| motor_driver
    pico -->|"GP11 ENB PWM; GP18/19 IN3/IN4"| motor_driver
    motor_driver -->|"OUT1/OUT2 left; OUT3/OUT4 right"| motors
    motor_supply -->|"Driver motor-supply input"| motor_driver
    pico ---|"Pico ground -> driver logic ground"| motor_driver
    pico -->|"GP20 TRIG"| range_sensor
    range_sensor -->|"5 V ECHO -> divider -> GP21"| pico
    sensor_supply -->|"5 V VCC"| range_sensor
    pico -->|"I2C1 GP26/GP27"| drop_off
    range_sensor ---|"Common ground"| pico

    pico -->|"Pin 1 GP0 -> R1 -> Left A LED<br/>Pin 4 GP2 -> R2 -> Left B LED"| breadboard
    pico -->|"Pin 5 GP3 -> R3 -> Right A LED<br/>Pin 6 GP4 -> R4 -> Right B LED"| breadboard
    breadboard -->|"LED returns -> Pico pin 13 GND"| pico
    pico -->|"Pin 36 3V3_OUT -> pushbutton -> pin 19 GP14<br/>GP14 internal pull-down to GND"| breadboard
    pico -->|"GP1 front / GP15 rear bumpers<br/>active-high to Pico 3V3_OUT"| breadboard

    pico -->|"UART0: pin 21 GP16 TX -> Probe UART RX"| probe
    probe -->|"UART0: Probe UART TX -> pin 22 GP17 RX<br/>Probe UART GND -> Pico pin 13 GND"| pico
    pico <-->|"SWD: SWCLK / SWDIO / GND, Pico pads to Probe SWD"| probe
    probe -->|"USB for CMSIS-DAP and serial monitor"| pc
```

The diagram labels the Zero's PWR IN port and the Pico USB power input; the
actual supply/regulator arrangement must still be verified. Do not connect
either board's 5 V or 3.3 V power pin as part of the UART link. Both UARTs use
3.3 V logic, and the shared ground is required as the signal reference. Keep
GP8 and GP9 reserved for the Zero-to-Pico link.

On the Zero W, enable the serial hardware and disable the serial login
console; the host device is `/dev/serial0`. See the Raspberry Pi setup steps in
the [README](../README.md). The configured `redbot-agent` owns this device
when enabled, sending binary LED commands and receiving the Pico's debounced
button, bumper, range, drop-off, IMU, SHT41, INA260, and encoder telemetry. It mirrors the button state to the
Zero-side buzzer and sends wheel targets only for the opt-in forward task. The standalone
`redbot-uart-test` sends binary motor targets, while `redbot-led-test` sends
only LED levels. Only one process may own the UART at a time.

## Pico 2 W LED, button, and bumper connections

| Pico 2 W GPIO | Physical pin | Connection |
| --- | --- | --- |
| GP0 | Header pin 1 | R1 -> Left A LED -> Pico GND, pin 13 |
| GP2 | Header pin 4 | R2 -> Left B LED -> Pico GND, pin 13 |
| GP3 | Header pin 5 | R3 -> Right A LED -> Pico GND, pin 13 |
| GP4 | Header pin 6 | R4 -> Right B LED -> Pico GND, pin 13 |
| GP14 | Header pin 19 | Pushbutton to Pico 3V3_OUT, pin 36 |
| GP1 | Header pin 2 | Front bumper switch to Pico 3V3_OUT |
| GP15 | Header pin 20 | Rear bumper switch to Pico 3V3_OUT |
| GP16 / UART0 TX | Header pin 21 | Debug Probe UART RX |
| GP17 / UART0 RX | Header pin 22 | Debug Probe UART TX |
| Pico GND | Header pin 13 | LED returns and Debug Probe UART GND |
| SWCLK / SWDIO / GND | SWD pads/connector | Debug Probe SWD connector |

Use one current-limiting resistor per LED, in series between its GPIO and LED;
connect each LED return to Pico GND. The button connects GP14 to 3V3_OUT. The
firmware enables GP14's internal pull-down, so a press reads high. Do not
connect 5 V to GP14. The LEDs run an independent local demonstration until
the first valid LED command; then the four host-specified brightness levels
persist independently from motor commands and the motor watchdog. The button
is debounced for 30 ms and its state is sent to the Zero over UART1. Pressing
it does not stop the motors or change LED state.

Connect each normally-open bumper switch between its GPIO and Pico 3V3_OUT,
not 5 V or ground. GP1 and GP15 use internal pull-downs, so a closed switch
reads pressed/high. Rewire any switches previously connected to ground.
The Pico debounces both inputs for 30 ms; 1 means pressed in the binary
snapshot. The Zero stops its forward
task on a pressed front bumper; this is not an emergency-stop circuit. A
disconnected switch reads unpressed, so test both press and release with motor
power disconnected before driving.

## HC-SR04 front range sensor

Use the common GPIO pins below for the HC-SR04. Its VCC requires 5 V; connect
its ground to Pico ground. GP20's 3.3 V trigger pulse is normally sufficient,
but verify the threshold for the exact module.

| HC-SR04 pin | Pico 2 W connection | Notes |
| --- | --- | --- |
| VCC | Regulated 5 V supply | Do not connect to Pico 3V3 |
| GND | Pico GND, header pin 13 | Common signal ground |
| TRIG | GP20, header pin 26 | Pico output; 10 us trigger pulse |
| ECHO | GP21, header pin 27 through a divider | Never connect the 5 V echo directly |

For a 5 V ECHO output, use a resistor divider: connect a 1 kohm resistor from
ECHO to GP21, and a 2 kohm resistor from GP21 to GND. This reduces 5 V to about
3.3 V. Verify the divider and actual sensor output before powering the Pico;
Pico GPIO is not 5 V tolerant.

The Pico triggers a measurement every 100 ms, waits up to 30 ms for the echo,
and reports valid distances from 20 to 4000 mm. The Zero converts valid
millimetres to `sensors.front_range_m` in the server report. Timeout,
out-of-range, and stale measurements are reported using
`sensors.front_range_status`; they do not imply a zero-distance reading.

## GY-521 MPU-6050 IMU

With power disconnected, connect the GY-521 VCC to Pico 3V3_OUT (pin 36),
GND to Pico GND, SDA to GP26 (pin 31), and SCL to GP27 (pin 32).
Verify that the breakout's I2C pull-ups connect to a 3.3 V-compatible rail,
not 5 V, and that its supply and regulator provide a valid sensor voltage.
The firmware uses address `0x68`: verify that the board pulls AD0 low or
connect AD0 to ground. Leave INT, XDA, and XCL unconnected.

The FreeRTOS bench controller sends IMU readings or an error status to the
Zero and server every five seconds. The configured ranges are +/-2 g
(16384 counts/g) and +/-250 degrees/s (131 counts/(degree/s)). A stationary
accelerometer should read approximately 1 g along the gravity direction.
Initialization or read errors are reported on UART0 and retried. The dashboard
displays sensor-axis acceleration, angular rate and an approximate
gravity-based tilt; it does not estimate heading or position. Tilt is
uncalibrated and unreliable during acceleration, and board axes may not match
the chassis. The standalone hardware check prints IMU readings once a second.
Flash the updated FreeRTOS controller and update both the Zero agent and server
to the matching revision. With motors unpowered, check the dashboard while gently
tilting the sensor; values should change and return to approximately 1 g in
total when stationary.

## Adafruit 5776 SHT41 temperature and humidity sensor

The SHT41 shares I2C1 with the GY-521 at fixed address `0x44`. With power
disconnected, connect it using the header pins or a STEMMA QT cable:

| SHT41 pin | STEMMA QT wire | Pico 2 W connection |
| --- | --- | --- |
| VIN | Red | 3V3_OUT, header pin 36 |
| GND | Black | Pico GND |
| SDA | Blue | GP26, header pin 31 |
| SCL | Yellow | GP27, header pin 32 |

Power VIN from 3.3 V only: the breakout accepts 5 V, but its I2C pull-ups
follow VIN and would then exceed the Pico's GPIO limit. Mount it away from the
motor driver, regulators, and processors, which would warm it.

The bench controller reports a reading or an error every five seconds, and the
dashboard shows temperature and relative humidity. The sensor is optional;
without it the dashboard shows "Sensor unavailable" and robot health is
unaffected. The standalone hardware check prints readings once a second.
Update the Zero agent before or together with the Pico firmware: an older
agent counts the new packets as UART errors and reports degraded health.

## Adafruit 4226 INA260 voltage and current monitor

The INA260 shares I2C1 with the GY-521 and SHT41. It has a built-in 2 mohm
shunt, so no external shunt is needed. With all power disconnected, connect:

| Board pin | Connection |
| --- | --- |
| VCC | Pico 3V3_OUT, header pin 36 |
| GND | Pico GND, shared with the motor-supply ground |
| SDA | GP26, header pin 31 |
| SCL | GP27, header pin 32 |
| Vin+ | Motor supply positive, after the fuse and power cutoff |
| Vin- | L298N motor-supply input |
| VBus | Not connected; the board ties it to Vin+ |
| Alert | Not connected |

Leave the A0 and A1 solder jumpers open for address `0x40`, and leave the VB
jumper intact. Power VCC from 3.3 V only: the board accepts 5 V, but its I2C
pull-ups follow VCC and would then exceed the Pico's GPIO limit. Never connect
the motor supply to VCC or an I2C pin.

The board is rated for up to 36 V and 15 A continuous, DC only. Current is
positive when it flows from Vin+ to Vin-. Voltage is measured at Vin+, before the
shunt. Only current that passes through the sensor is measured,
so the Pico and Zero are excluded unless they are powered from the Vin- side.

The bench controller reports a reading or an error five times a second, and the
dashboard shows the latest voltage and current. Each reading is an average over
about 141 ms, so short current peaks are not visible. The sensor is optional;
without it the dashboard shows "Sensor unavailable" and robot health is
unaffected. It does not protect the battery or motors: keep the fuse and the
independent power cutoff. The standalone hardware check prints readings once a
second; compare them with a multimeter before relying on them. Update the Zero
agent before or together with the Pico firmware, as for the SHT41.

## Wheel encoders

The firmware counts one two-channel quadrature encoder per wheel. The encoder
part is not yet selected, so check its supply voltage and output type first.

| Encoder signal | Pico 2 W connection |
| --- | --- |
| Left A | GP5, header pin 7 |
| Left B | GP6, header pin 9 |
| Right A | GP7, header pin 10 |
| Right B | GP22, header pin 29 |
| Ground | Pico GND |

The A and B signals must not exceed 3.3 V. The firmware enables the Pico's
pull-ups, so open-collector outputs work without a 5 V pull-up; use a level
shifter for encoders that drive their outputs to 5 V.

To check an encoder, run the hardware check with motor power disconnected and
turn the wheel by hand. The count should rise when the wheel turns forward and
fall when it turns backward. If it is reversed, swap that encoder's A and B
wires. If it only moves back and forth by one, one channel is not connected. The
change over ten full turns, divided by ten, is the counts per wheel revolution.

The bench controller sends the counts at 50 Hz and the dashboard shows the latest
values. They restart at zero with the Pico, and a disconnected encoder shows an
unchanging count, not an error. Counts do not control the motors. Update the Zero
agent before or together with the Pico firmware, as for the SHT41.

## Front drop-off sensors

Three downward-looking digital reflective cliff sensors (for example a
TCRT5000 or QRE1113 module) sit at the front left, center and right, below the
bumper line, aimed at the floor. They connect to an MCP23017 I2C expander at
address `0x20` (A0, A1 and A2 strapped low), which shares I2C1 with the
IMU, SHT41 and INA260.

| MCP23017 pin | Pico / sensor connection | Notes |
| --- | --- | --- |
| VDD | Pico 3V3_OUT, header pin 36 | 3.3 V only |
| GND | Pico GND | Common ground |
| SDA | GP26, header pin 31 | Shared I2C1 |
| SCL | GP27, header pin 32 | Shared I2C1 |
| GPA0 | Left cliff sensor output | Internal pull-up |
| GPA1 | Center cliff sensor output | Internal pull-up |
| GPA2 | Right cliff sensor output | Internal pull-up |
| A0, A1, A2 | GND | Address `0x20` |
| RESET | Pico 3V3_OUT through a pull-up | Keep out of reset |

The firmware enables internal pull-ups on GPA0-GPA2. A high input means no
floor is seen, so a disconnected or unpowered sensor reads as a drop and blocks
forward motion. A low input means the floor is detected. Verify each sensor's
output level on a real floor and over a step edge with the motors unpowered
before enabling `front_drop_off`; mounting height and surface reflectivity
change the reading.

The `imu` task samples the expander every 200 ms and the Pico sends a
`TEL_DROP_OFF` packet with status and a 3-bit mask at 10 Hz. A missing expander
reports `error` and blocks forward motion. The Pico blocks forward wheel
targets on any drop, a sample older than 500 ms or an error, lets reverse
through, and resumes forward after 250 ms of clear samples. Update the Zero
agent before or together with the Pico firmware, as for the SHT41.

### Drop-off guard check (SAF-013)

With motor power disconnected, put the robot on a flat bench and then over a
step edge one sensor at a time. Power the Pico and send a low forward command
with the agent or `redbot-uart-test`. Each sensor's drop must stop forward
motion and block further forward commands, and the log must report the
drop-off mask. Reverse must still work. Disconnect the MCP23017: forward must
stay blocked. Reconnect it and return to the floor: forward must stay blocked
while the old forward request is still held, and resume after the request is
released and the floor stays clear for about 250 ms. Record the result and the
sensor voltages in the bench records.

## Camera Module v2.1 on the Zero (CSI)

The Camera Module v2.1 (OV5647, fixed focus) connects to the Zero's CSI
connector. Zero boards use the small 15-way connector, so use a 15-to-15-pin
CSI cable (the board's original large-connector cable will not seat). With
power off, lift the connector latch, insert the cable blue-side toward the
Ethernet/USB side (away from the board edge with the HDMI connector on
Zero W/Zero 2 W — verify against the board silkscreen), and lock the latch
without forcing it. The camera draws power from the CSI rail; it has no
separate supply and no GPIO wiring, and it never connects to the Pico.

Software: on Raspberry Pi OS the camera is captured with Picamera2
(`python3-picamera2` + `python3-pil` for JPEG encoding) by the agent when the
robot reports the `camera` capability. Preview is off by default and starts
only from the dashboard; see [BUS.md](BUS.md#camera-preview). First checks
with motors unpowered: `rpicam-hello --list-cameras` (Bookworm and later) or
`vcgencmd get_camera`, then a still capture, confirming the sensor is
detected and the image is upright and in focus at bench distance before
aiming it on the chassis. Do not hot-plug the CSI cable with power applied.

## Dual Adafruit 6049 microphones on the Zero (I2S)

The two ICS-43434 boards share one stereo I2S bus on the Zero. All signals are
wired in parallel except SEL, which sets each board's channel. With power off,
connect:

| Microphone pin | Zero connection | Notes |
| --- | --- | --- |
| 3V | 3.3 V, physical pin 1 or 17 | Both boards; never 5 V |
| GND | GND, for example physical pin 39 | Both boards |
| BCLK | BCM GPIO18, physical pin 12 | Both boards |
| LRCL | BCM GPIO19, physical pin 35 | Both boards |
| DOUT | BCM GPIO20, physical pin 38 | Both boards |
| SEL, left microphone | GND | Left channel |
| SEL, right microphone | 3.3 V | Right channel |

Keep the wires short. The microphones are bottom-ported, so leave the hole in
each board uncovered and facing outward. An optional I2S speaker amplifier
shares BCLK and LRCL and uses GPIO21 for its data.

Install the recorder and give the agent's service user access to audio:

```sh
sudo apt install alsa-utils
sudo usermod -aG audio <service-user>
```

Add this line to `/boot/firmware/config.txt` (`/boot/config.txt` before
Bookworm), then reboot:

```ini
dtoverlay=googlevoicehat-soundcard
```

This overlay handles both capture and playback. Do not load a second I2S
overlay for a speaker. It also drives BCM GPIO16 (physical pin 36), so leave
that pin free.

Before enabling the capability, stop the agent and check the card and both
channels. The right-hand meter should respond to the right microphone:

```sh
arecord -l
arecord -D plughw:CARD=sndrpigooglevoi -c 2 -r 48000 -f S32_LE -t wav -V stereo -d 10 test.wav
```

Then enable `mic` as described in [BUS.md](BUS.md#microphone-levels). Capture
has not yet been verified on hardware.

## Zero 2 W button buzzer

Use an active buzzer driven from Zero 2 W BCM GPIO17 (physical header pin 11)
through a transistor or MOSFET and a suitable base/gate resistor. Connect the
transistor emitter/source to ground and its collector/drain to the buzzer's
negative terminal; connect the buzzer positive terminal to a supply rated for
the buzzer. Join the supply ground to Zero ground. Do not drive the buzzer
directly from the GPIO.

The Zero agent turns the buzzer on while Pico snapshots report the button
pressed, and off when it is released or button telemetry becomes stale. It uses
`gpiozero` with the `lgpio` backend. Install the host package with its `pi`
extra on the Zero; `REDBOT_BUZZER_GPIO` defaults to BCM GPIO17. Use
`--disable-buzzer` to run the agent without the Zero GPIO output.

## Proposed Pico 2 W–L298N motor connections

The table assumes one dual-channel L298N module, with channel A driving the
left motor and channel B driving the right motor. Connect OUT1/OUT2 to the
left motor and OUT3/OUT4 to the right motor. If using separate L298N modules,
use one channel per motor and adjust the pin mapping in the firmware and this
table together.

| Pico 2 W GPIO | Physical pin | L298N signal | Function |
| --- | --- | --- | --- |
| GP10 | Header pin 14 | ENA | Left motor PWM enable |
| GP12 | Header pin 16 | IN1 | Left motor direction A |
| GP13 | Header pin 17 | IN2 | Left motor direction B |
| GP11 | Header pin 15 | ENB | Right motor PWM enable |
| GP18 | Header pin 24 | IN3 | Right motor direction A |
| GP19 | Header pin 25 | IN4 | Right motor direction B |

Remove the L298N module's ENA and ENB jumpers before connecting GP10 and GP11;
otherwise a jumper may hold an enable high or connect it to the module's logic
rail. Verify the exact module's jumper and 5V-regulator behavior before
applying power. Confirm that its inputs recognize Pico 3.3 V logic. If not,
use a suitable level shifter; never connect a 5 V logic output to a Pico GPIO.
The firmware uses PWM on ENA/ENB at 20 kHz and direction inputs IN1-IN4.
Ensure ENA and ENB are pulled low while the Pico is resetting; add external
pull-down resistors if the module does not provide them.

The static FreeRTOS controller accepts binary `CMD_WHEEL_VEL` packets with two
little-endian f32 wheel targets and an open-loop bench mode. It maps 5 rad/s to
full PWM, saturates larger targets, and stops both channels when no valid
wheel-target command arrives for 800 ms. Outputs start low; the
`redbot-uart-test` diagnostic sends active targets and a final zero target.
For positive wheel targets, a range supervisor tapers the requested speed
linearly from 100 mm to zero at 50 mm. After stopping, it resumes only when a
fresh reading reaches 75 mm; invalid or older-than-300-ms readings block
forward motion. Reverse targets remain available. The supervisor does not
start motion at boot, and the host must keep refreshing its target. Keep motor
power disconnected during initial controller checks. No motor is connected
for this bring-up, so only firmware/build behavior can be verified.

Join Pico ground and L298N logic/input ground as the signal reference. Power
the motors from a separately sized motor supply connected to the L298N motor
supply input; never power motors from Pico GPIO or the Pico 3.3 V rail. Check
motor voltage/current, driver thermal limits, fuse, polarity, and the
module's logic-supply requirements before energizing it. Reverse a motor's
output leads if its forward direction is opposite to the expected direction.
Provide a hardware motor-disable path independent of the Pico.

The Debug Probe's USB connection goes to the development PC for SWD flashing
and serial monitoring. Its UART connection crosses TX/RX (Pico GP16 TX to
Probe UART RX; Probe UART TX to Pico GP17 RX) and shares Pico GND. Its separate
SWD connection uses SWCLK, SWDIO, and GND at the Pico SWD pads/connector. UART0
logs at 115200 baud, 8 data bits, no parity, and 1 stop bit (8N1).
The FreeRTOS controller logs changed wheel and LED commands, applied wheel
targets and signed PWM duty, obstacle-guard decisions, button and bumper
transitions, range status changes, and errors. Duty changes are reported at
most once a second unless a command or guard state changes. Repeated
wheel-target refreshes, encoder counts, and raw IMU, SHT41, and INA260 samples are not printed. Debug output is
buffered without waiting for the serial monitor; if the buffer fills, a later
message reports the number of dropped messages. An applied PWM command is not
proof of motor motion.

Do not apply motor power until the L298N wiring, power arrangement, and
independent disable path have been verified.

## Required hardware details

| Item | Confirm before wiring |
| --- | --- |
| Host computer | Zero W for interim development or Zero 2 W as the intended target; for a Zero W, confirm an ARMv6-compatible 32-bit OS and Python 3.11 or newer |
| Controller | Pico 2 W board and available GPIOs |
| Motor driver | Exact L298N module, enable jumpers, logic threshold/supply, motor-supply range, and channel labels |
| Range sensor | HC-SR04 supply voltage and ECHO output level; verify the divider |
| Bumpers | Switch type and normally-open/normally-closed contact behavior |
| Buzzer | Active buzzer supply/current and transistor or MOSFET driver |
| Motors | Rated voltage and safe stall/current limits |
| Encoders | Supply voltage, output type, channel count, and counts per wheel revolution |
| Power | Battery chemistry/voltage, fuse, switch, regulator output/current, and common-ground plan |
| Host link | 3.3 V binary UART, 460800 8N1; Zero W `/dev/serial0` to Pico UART1 on GP8/GP9 |

## Safety checks

- Keep the wheels raised during first motor tests.
- Pico GPIO is 3.3 V; never apply 5 V to a GPIO pin.
- HC-SR04 ECHO is a 5 V signal on common modules; use a divider or level
  shifter before GP21.
- Cross UART TX/RX and connect the Zero and Pico grounds; do not connect their
  power rails through the UART wiring.
- The current agent-compatible bench firmware starts with motor outputs low,
  but a valid open-loop wheel-target command activates ENA/ENB. Keep motor
  power disconnected and motors unattached during this bring-up.
- The standalone hardware check ramps the motors up to 100% duty after a button
  press. Raise the wheels first and keep the hardware motor disable in reach.
- The agent owns `/dev/serial0`; do not run two serial clients at once.
- Confirm the L298N motor-supply and logic-supply pins from its datasheet.
- Never power a motor from a Pico GPIO or the Pico 3.3 V rail.
- Tie grounds together only as required by the verified power and signal design.
- Verify regulator voltage and polarity before connecting either computer.
- Provide a hardware path to disable the motor driver independently of software.
- Start with a low wheel target and confirm that a stale/lost command stops
  both wheels before attaching motors.

Once the exact motor and encoder parts are known, verify this proposed pin map
and measure the encoder counts per wheel revolution rather than assuming a
calibrated speed response.
