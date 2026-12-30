# Pico 2 bench controller

This firmware runs on the robot's Pico 2 or Pico 2 W. It drives the motors and
LEDs, samples the sensors, and exchanges binary packets with the Zero.

This page describes the software as implemented. Related information lives in:

- [Build and flash instructions](../../README.md#static-freertos-binary-uart-bench-controller)
- [Wiring and electrical limits](../../docs/WIRING.md)
- [UART packet formats](../../docs/SYSTEM_DESIGN.md#3-zero-2-w--pico-2-binary-uart-protocol)
- [How the controller fits into the whole system](../../docs/ARCHITECTURE.md)

## Software stack

```mermaid
flowchart TB
    app["Application: main.c<br/>tasks, interrupts, pin and peripheral setup"]
    core["Portable core: firmware/src<br/>packets, H-bridge mapping, watchdog, obstacle guard"]
    drivers["Sensor drivers: firmware/drivers<br/>HC-SR04, MPU-6050, SHT41, INA260, MCP23017"]
    encoder["Encoder counter: firmware/rp2350<br/>PIO program"]
    rtos["FreeRTOS<br/>scheduler, queues"]
    sdk["Pico SDK<br/>GPIO, PWM, UART, I2C, timers"]
    hw["RP2350 hardware"]

    app --> core
    app --> drivers
    app --> encoder --> sdk
    app --> rtos
    app --> sdk
    rtos --> hw
    sdk --> hw
```

The portable core and drivers use neither FreeRTOS nor the Pico SDK, so they
are unit tested on a PC. Hardware access stays in `main.c`; the MPU-6050,
SHT41, and INA260 drivers reach I2C through callbacks supplied by the application.

FreeRTOS runs preemptively on one core with a 1 ms tick and a 32 KiB heap. See
[FreeRTOSConfig.h](FreeRTOSConfig.h).

## Tasks

A higher number means a higher priority. Stack sizes are in 4-byte words.

| Task | Priority | Stack | Timing | Purpose |
| --- | --- | --- | --- | --- |
| `uart` | 3 | 768 | 1 ms delay between passes | Decodes commands, controls motors and LEDs, sends all telemetry, and writes the debug log |
| `inputs` | 2 | 256 | 10 ms delay between passes | Debounces the button and both bumpers for 30 ms |
| `range` | 1 | 256 | Every 100 ms | Triggers the HC-SR04, waits up to 30 ms for the echo, and stores the result |
| `imu` | 1 | 512 | Every 200 ms | Owns I2C1: reads the INA260 and MCP23017 every pass, and the MPU-6050 and SHT41 every 5 s, retrying after errors |

Within the `uart` task:

| Work | Timing |
| --- | --- |
| Motor update, including the obstacle guard | Every 10 ms and on a new target |
| Sensor snapshot and encoder counts | Every 20 ms |
| Safety, range, and drop-off packets | Every 100 ms and on an input change |
| Firmware version and task health | Every second |
| LED demonstration | Until the first LED command |

These are target rates. UART1 writes block the task until the bytes have been
handed to the UART, which can delay the other work in the same pass.

## Data flow

```mermaid
flowchart LR
    rx["UART1 RX interrupt"] -->|"uart_rx_queue<br/>256 bytes"| uart["uart task"]
    echo["Echo GPIO interrupt"] -->|"edge timestamps"| range["range task"]
    encoders["PIO encoder counters"] -->|"latest counts"| uart
    inputs["inputs task"] --> shared["shared sensor state"]
    range --> shared
    shared --> uart
    imu["imu task"] -->|"imu_report_queue<br/>1 report"| uart
    imu -->|"environment_report_queue<br/>1 report"| uart
    imu -->|"power_report_queue<br/>1 report"| uart
    uart --> tx["UART1 telemetry"]
    uart --> outputs["Motor and LED PWM"]
    uart -->|"debug_queue<br/>16 messages"| debug["UART0 debug log"]
```

- **Shared state:** `sensors`, the range timestamp, and the drop-off timestamp
  and sample are accessed inside short critical sections. There are no mutexes.
- **Output ownership:** after startup, only the `uart` task writes to the motors,
  LEDs and UART1. Keep it that way, or add synchronization.
- **Encoders:** one PIO state machine per wheel counts every edge and samples
  about 1.1 million times a second. Counting continues while tasks are busy. The
  right encoder's pins are not adjacent, so each encoder has its own PIO block
  with a program adjusted to its pins. PIO0 and PIO1 have no room for another
  program of more than five instructions; PIO2 is free.
- **Receive overflow:** the queued bytes are dropped, input is ignored up to the
  next packet delimiter, and the event is counted in the health report.
- **Debug overflow:** `uart` queues and drains debug messages itself without
  waiting. Dropped messages are counted and reported later.

## Motor behavior

Motor outputs start low and move only after an open-loop wheel command.

- **Command watchdog:** outputs stop when no valid wheel command arrives for
  800 ms.
- **Obstacle guard:** forward speed tapers from 100 mm to zero at 50 mm and
  resumes at 75 mm. An invalid range, or one older than 300 ms, blocks forward
  motion. Reverse is not limited.
- **Drop-off guard:** any front drop-off sensor reporting no floor, a sample
  older than 500 ms, or a missing MCP23017 blocks forward motion; reverse is
  not limited. After a detected drop, forward stays latched until the forward
  request is released and the floor stays clear for 250 ms.
- **Closed-loop commands:** rejected as unsupported. They do not refresh the
  watchdog.
- **Fatal errors:** `fail()` disables interrupts, forces the motor pins low,
  prints the error and halts until the Pico is reset.
- **Hangs and CPU faults:** the hardware watchdog resets the Pico if the `uart`
  task does not complete a pass for 500 ms. The Pico then stays halted with the
  motors off until it is reset again, so a host that is still sending wheel
  targets cannot restart them.

Current limitations:

- The button and bumpers are only reported. They do not stop the motors on the
  Pico; the Zero stops its forward task and live teleoperation on a pressed
  bumper.
- Motor control shares a task with communication and logging. The
  [target design](../../docs/SYSTEM_DESIGN.md#23-rp2350-pio-and-freertos-task-layout)
  gives it a separate, higher-priority task.
- The hardware watchdog monitors only the `uart` task. A stuck `inputs`, `range`
  or `imu` task shows up as a growing age in the health report.
- Halting in a debugger pauses the hardware watchdog but not motor PWM.
  Disconnect motor power before using breakpoints.

Always provide a motor power cutoff that does not depend on the Pico.

## Motor stop bench test

This procedure checks the motor outputs behind SAF-001, SAF-002, SAF-006,
SAF-011 and SAF-012. Add the results, including failures, to the
[bench records](../../docs/REQUIREMENTS.md#bench-records).

### Setup

1. Disconnect motor power. Check the wiring against
   [WIRING.md](../../docs/WIRING.md).
2. Connect a logic analyzer to GP9 (commands from the Zero), GP10 and GP11
   (motor enables), and GP12, GP13, GP18 and GP19 (directions). Share ground.
3. Open the UART0 debug log and note the firmware version it prints at boot.
4. Stop the agent on the Zero with `sudo systemctl stop redbot-agent`.
5. Place a flat target 300 mm or more in front of the range sensor.

Unless a step says otherwise, "send the forward command" means running this on
the Zero. It requests 2 rad/s, which is 40% duty on GP10 and GP11:

```sh
redbot-uart-test --device /dev/serial0 --wheel-radius-m 0.03 \
  --track-width-m 0.15 --linear-m-s 0.06 --angular-rad-s 0 \
  --duration-seconds 60
```

### Signal checks with motor power disconnected

1. **Boot (SAF-011):** start a capture, then power-cycle the Pico and wait 10 s
   without sending commands. GP10 and GP11 must stay low throughout. Repeat with
   a reset instead of a power cycle.
2. **Command watchdog (SAF-001):** send the forward command and confirm 40% duty.
   From a second shell, run `pkill -KILL -f redbot-uart-test`, which prevents the
   tool from sending its final zero target. Measure from the end of the last
   frame on GP9 until GP10 and GP11 stay low: expect 800 to 850 ms. Repeat five
   times and record the longest.
3. **Obstacle guard (SAF-006):** send the forward command and move the target
   slowly closer. Duty must fall below 100 mm and reach zero at 50 mm. Move the
   target away: duty must stay zero until 75 mm, then return at about 20%.
4. **Invalid range (SAF-006):** while the forward command runs, disconnect the
   ECHO signal on the Pico side of the level shifter. GP10 and GP11 must go low,
   and the log must report the range as invalid. Reconnect it afterwards.
5. **Front bumper (SAF-002):** start the agent with the
   [forward task enabled](../../docs/MOTION_TASKS.md), queue the task, and press
   the front bumper while GP10 and GP11 are active. Both must go low, and the
   dashboard must show the task as failed. Record the delay, then stop the agent.
6. **Stalled firmware (SAF-012):** build with `-DREDBOT_STALL_TEST=ON` in a
   separate build directory and flash it. The log must show `STALL TEST BUILD`.
   Send the forward command and press the GP14 button. GP10 and GP11 must go low
   within about 500 ms and stay low while commands keep arriving, and the log must
   show `FATAL: hardware watchdog reset`. **Flash the normal build again** and
   confirm that the `STALL TEST BUILD` line is gone.

### Powered checks with wheels raised

Continue only if every signal check passed and the independent motor power
cutoff works. Raise both wheels, keep the cutoff within reach, connect motor
power, and repeat steps 1, 2, 3 and 5. The wheels must stop each time; coasting
after the outputs go low is expected. This does not measure stopping distance on
the floor.

## Diagnosing problems

UART0 prints startup, command, sensor and error messages at 115200 baud, 8N1.
Fatal errors begin with `FATAL:`.

The health report includes heap use, receive errors, and each task's unused
stack and time since its last check-in. An `imu` age of up to about 400 ms is
normal because that task checks in once per pass.
