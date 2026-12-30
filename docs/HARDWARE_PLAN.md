# Proposed final hardware plan

Status: Working proposal. Most final-product additions are not yet selected or
implemented. Bumper input reporting, button-driven buzzer control, MPU-6050
IMU, SHT41, and INA260 reporting, and wheel encoder counting are implemented in
prototype software. Host task-start
voice announcements are implemented for an I2S speaker configured with
`speaker_i2s`; speaker wiring and playback still need hardware verification.
Current wiring is recorded in
[WIRING.md](WIRING.md).

## Controller split

- **Pico 2 / Pico 2 W:** time-sensitive I/O, wheel encoders, bumpers, local
  range sensors, motor-driver control, and hardware safety state.
- **Zero 2 W:** network and task handling, camera or lidar processing, optional
  I2S speaker / microphone audio, idle-only SWD OTA flashing of the Pico, and
  higher-level navigation. Continue reporting sensor summaries over the
  existing UART link.

## Proposed sensor connections

The pin numbers below are Pico 2 W GPIO numbers followed by physical header
pins. New GPIO assignments are proposals; verify them against the exact board
and preserve the existing assignments in [WIRING.md](WIRING.md).

| Sensor | Controller and proposed connection | Notes |
| --- | --- | --- |
| Left wheel encoder | Pico: A=GP5/pin 7, B=GP6/pin 9 | Counted by PIO in the current firmware; encoder part not yet selected. Use 3.3 V-compatible outputs or level shifting. |
| Right wheel encoder | Pico: A=GP7/pin 10, B=GP22/pin 29 | Same electrical requirements as the left encoder. |
| GY-521 IMU (MPU-6050) | Pico I2C1: SDA=GP26/pin 31, SCL=GP27/pin 32 | FreeRTOS firmware reports uncalibrated readings every 5 seconds; place near the chassis center. |
| Adafruit 5776 temperature/humidity sensor (SHT41) | Pico I2C1: GP26/GP27, address `0x44` | FreeRTOS firmware reports readings every 5 seconds; mount away from heat sources. |
| Additional ToF range sensor, e.g. VL53L1X | Pico I2C1: GP26/GP27 | A single sensor shares the bus. Multiple same-address sensors may need a TCA9548A I2C mux. |
| Adafruit 4226 motor-supply voltage/current monitor (INA260) | Pico I2C1: GP26/GP27, address `0x40` | FreeRTOS firmware reports readings 5 times a second. The shunt is built in; keep the supply within 36 V and the current within 15 A. |
| Battery-voltage-only divider (alternative) | Pico ADC2: GP28/pin 34 | Size the divider for the pack's maximum voltage so the ADC input stays below 3.3 V. |
| Front/rear bumper switches | Pico: GP1/pin 2 and GP15/pin 20 | Prototype firmware reports both as debounced, active-high inputs; wiring and switch topology remain to be verified. |
| Front drop-off sensors (3x digital IR cliff) | Pico I2C1: MCP23017 at `0x20`, GPA0-GPA2 = left/center/right | FreeRTOS firmware reports a 3-bit drop mask (`TEL_DROP_OFF`) and blocks forward motion; see [WIRING.md](WIRING.md#front-drop-off-sensors) and [ADR-0022](adr/0022-add-front-drop-off-sensors.md). |
| 2D lidar | Zero 2 W USB OTG | Choose a USB model; a powered OTG hub may be required. Avoid competing for the UART used by the Pico. |
| Camera | Zero CSI connector | Camera Module v2.1 selected and connected to the interim Zero W (15-pin CSI cable). Operator-requested JPEG preview implemented (ADR-0015); detection not yet implemented. |
| Two Adafruit 6049 (ICS-43434) I2S microphones | Zero I2S: `BCLK`=BCM GPIO18, `LRCL`=BCM GPIO19, `DOUT`=BCM GPIO20 | Stereo level reporting implemented (ADR-0019); capture still needs hardware verification. See [WIRING.md](WIRING.md#dual-adafruit-6049-microphones-on-the-zero-i2s). |

The HC-SR04 remains on Pico GP20/pin 26 (TRIG) and GP21/pin 27 (ECHO through
a divider) in the current prototype. Decide whether it is sufficient for the
final obstacle-detection requirements or should be supplemented or replaced
by ToF sensors.

## Proposed actuators and safety connections

| Actuator or safety device | Controller and proposed connection | Notes |
| --- | --- | --- |
| Drive motors | Pico to the two driver channels; current prototype uses GP10/GP11 for ENA/ENB PWM, GP12/GP13 for IN1/IN2, and GP18/GP19 for IN3/IN4 | Select the production driver from the motor voltage and stall current. A MOSFET-based driver with fault reporting and current sensing is preferable to the L298N for a battery-powered final build. |
| Status LEDs | Pico GP0, GP2, GP3, GP4 | Existing independent LED outputs. |
| Button buzzer (optional) | Zero 2 W BCM GPIO17, physical pin 11, through a transistor driver | Prototype agent turns an active buzzer on while GP14 is pressed; hardware wiring remains to be verified. |
| Mini speaker via I2S Class-D amp (optional, e.g. MAX98357A + 4–8 Ω 1–3 W speaker) | Zero 2 W hardware PCM/I2S: `BCLK`=BCM GPIO18/pin 12, `LRCLK`=BCM GPIO19/pin 35, `DOUT`=BCM GPIO21/pin 40; optional `SD_MODE` mute=BCM GPIO22/pin 15 | Host task-start voice announcements use `espeak-ng` when `speaker_i2s` is configured and the I2S device is the default ALSA output. Power amplifier `VIN` from a regulated 5 V rail with local bulk decoupling—never from the Zero 3.3 V rail. When fitted with the I2S microphones, use their single full-duplex overlay, which shares `GPIO18/19`; see [WIRING.md](WIRING.md#dual-adafruit-6049-microphones-on-the-zero-i2s). |
| Zero-to-Pico OTA programming & reset lines (optional for fleet builds) | Zero 2 W `BCM GPIO24/pin 18` → Pico `SWCLK`, `BCM GPIO25/pin 22` → Pico `SWDIO`, `BCM GPIO23/pin 16` → Pico `RUN` (pin 30) | 3.3 V logic with common ground; enables Zero-hosted `openocd` SWD flashing over Wi-Fi without opening the robot. Keep Zero SWD GPIOs configured as high-Z inputs during normal operation, and never drive them while an external Debug Probe is attached to SWD. |
| Servo or gripper (only if required) | PCA9685 on Pico I2C1, GP26/GP27; use a PWM channel such as channel 0 | Power servos from a separate supply with common ground. Its default address `0x40` conflicts with the INA260; change the PCA9685 address straps. |
| Emergency stop | Hardwired switch in the motor supply or a hardware driver-enable circuit | Must stop the motors independently of either processor; a GPIO-only stop is not sufficient. A status contact can be reported separately. |

## Pin and bus constraints

The current prototype uses Pico GP0-GP4, GP8-GP21 for LEDs, bumper/button
inputs, UART, motor control, debug UART, and the HC-SR04. The proposed
encoders and I2C/ADC connections use the remaining exposed GPIOs. This leaves
little room for extra discrete signals; use an I2C mux or GPIO expander, or
revise the proposed map, before adding more devices.

Keep all Pico inputs within 0-3.3 V. Verify breakout-board pull-up voltage,
sensor supply requirements, I2C addresses, motor current limits, and the
battery-voltage divider before wiring. Do not treat this proposal as a
verified wiring schematic.

## Decisions to make before procurement

- Record motor rated voltage, stall current, encoder output type, and counts
  per wheel revolution; use these to select the motor driver and encoder
  interface.
- Decide whether the final navigation requirements need only short-range
  obstacle detection, a 2D lidar, a camera, or a combination. (Interim
  answer: camera preview only, per ADR-0015; perception work remains open.)
- Choose the battery chemistry and maximum voltage before sizing the voltage
  divider, current monitor, fuse, and regulators.
- Confirm bumper placement, switch behavior, and the independent emergency-
  stop circuit.
- Confirm whether the Zero 2 W is the required host for camera or lidar
  processing; the original Zero W has substantially less compute headroom.
