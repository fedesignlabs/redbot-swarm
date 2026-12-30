# System Design: RedBot Swarm

This document defines the target system architecture and phased implementation
plan that realizes the [Project Vision](./VISION.md).

- For high-level goals, principles, and non-goals, see [VISION.md](./VISION.md).
- For the currently implemented prototype, see
  [ARCHITECTURE.md](./ARCHITECTURE.md).
- For electrical assumptions and candidate sensors/actuators, see
  [WIRING.md](./WIRING.md) and [HARDWARE_PLAN.md](./HARDWARE_PLAN.md).
- For historical decision records, see [docs/adr/](./adr/README.md).

---

## 1. System topology and responsibility split

RedBot Swarm separates real-time hardware control, onboard robot intelligence,
and fleet-wide supervision across three physical tiers connected by two
well-defined communication links:

1. **Pico 2 / Pico 2 W (RP2350):** Deterministic real-time motor control,
   hardware-timed sensor acquisition, and hard safety reflexes.
2. **Raspberry Pi Zero 2 W:** Onboard host running hardware/safety arbitration,
   local task persistence, native C/C++ localization/perception nodes, and an
   isolated Python sandbox for kids' scripts.
3. **Fleet Server (Dev PC → Always-On Raspberry Pi 4 / 5):** Central Zenoh
   router, operator web UI (live map, teleoperation, task/script console, OTA &
   pre-flight health controls), rolling **MCAP "black box" flight recorder &
   replay**, supervised **Fleet Python Sandbox** with browser-rendered custom
   user GUIs, pluggable autonomous **Coordinator** agents, durable fleet
   storage, and optional LAN compute offload workers.

```mermaid
flowchart TB
    subgraph EDGE["Operator & Kids Edge"]
        browser["Operator & Kids Browser<br/>Fleet Status, 2D Map, Teleop,<br/>Script Console, Replay & Custom Web GUIs"]
        ros2["Optional ROS 2 / Foxglove Workstation<br/>(RViz2 / Foxglove MCAP / Nav2)"]
        pc_worker["Optional LAN Compute Worker<br/>(Heavy ML / SLAM Offload)"]
    end

    subgraph SERVER["Fleet Server (Dev PC -> Always-On Raspberry Pi 4 / 5)"]
        zenohd_srv["zenohd Router<br/>Unicast TCP/TLS + Token Auth"]
        web_srv["redbot-server (FastAPI + WebSocket)<br/>Fleet State, OTA & Pre-Flight API,<br/>User Web GUI Host / Proxy"]
        srv_db[("SQLite + Rolling MCAP Store<br/>Tasks, Maps, Scripts, Flight Logs")]
        mcap_rec["MCAP Flight Recorder & Replayer<br/>Ring-Buffer Capture + Deterministic Replay"]
        fleet_sandbox["Supervised Subprocess: Fleet Sandbox<br/>Multi-Robot Kids' Python + Web GUI"]
        coordinator["Supervised Subprocess: Coordinator Agent<br/>Goal-Driven Fleet Orchestrator"]
        srv_offload["Optional RPi Offload Services<br/>Global Map Merger / Speech & Vision"]
        ros_bridge["Optional redbot-ros2-bridge<br/>Protobuf <-> ROS 2 Topics"]

        zenohd_srv <--> web_srv
        web_srv <--> srv_db
        mcap_rec <--> srv_db
        zenohd_srv <--> mcap_rec
        web_srv <-->|"Web GUI Widgets / Lifecycle"| fleet_sandbox
        web_srv <-->|"Goal & Status"| coordinator
        zenohd_srv <--> fleet_sandbox
        zenohd_srv <--> coordinator
        zenohd_srv <--> srv_offload
        zenohd_srv <-.-> ros_bridge
    end

    subgraph ROBOT["Robot 1..8 (Heterogeneous 2WD Indoor Platform)"]
        subgraph ZERO["Onboard Host: Raspberry Pi Zero 2 W"]
            zenoh_local["Local Zenoh Bus (127.0.0.1)<br/>Bridged Unicast to Fleet zenohd"]
            cfg[("/etc/redbot-swarm/robot.toml<br/>+ Local SQLite Task Store")]
            daemon["redbot-daemon<br/>UART Owner, Motion Arbitrator, Soft Safety,<br/>Soft Battery Reserve, OTA & Self-Test"]
            cpp_loc["C++ Node: redbot-localization<br/>Wheel+IMU EKF / 2D LiDAR SLAM"]
            cpp_percept["C++ Nodes: redbot-vision / redbot-voice<br/>Camera & Onboard Mic (Capability-Gated)"]
            sandbox["Python Subprocess: redbot-sandbox<br/>Synchronous Kids SDK + User Script"]
            audio_out["Audio Out: BCM GPIO17 Buzzer<br/>+ Optional I2S Amp/Speaker (GPIO18/19/21)"]

            cfg --> daemon
            daemon <--> zenoh_local
            cpp_loc <--> zenoh_local
            cpp_percept <--> zenoh_local
            sandbox <--> zenoh_local
            daemon --> audio_out
        end

        subgraph PICO["Real-Time Controller: Pico 2 / Pico 2 W (RP2350)"]
            rtos["FreeRTOS + Pico SDK + PIO"]
            core["redbot_firmware_core (OS-Agnostic C11)<br/>PID, Scaling, Watchdog, Hard Safety, COBS+CRC16"]
            io["Hardware Peripherals<br/>Motor Driver, PIO Encoders, I2C1 (IMU, INA260, PCA9685),<br/>Bumpers, Range, Pause Button, 4x LEDs"]
            estop["Independent Hardware E-Stop<br/>(Motor Supply / Driver Enable Cutoff)"]

            rtos --> core --> io
            estop -->|"Hardwired cutoff"| io
        end

        daemon <-->|"3.3 V UART1 @ 460800 8N1<br/>COBS + CRC16 Binary"| rtos
        daemon -.->|"Idle-Only SWD + RUN (GPIO24/25/23)<br/>OTA Firmware Flash"| rtos
    end

    browser <-->|"HTTP(S) + WebSocket"| web_srv
    ros2 <-.-> ros_bridge
    pc_worker <-.->|"Zenoh Client"| zenohd_srv
    zenoh_local <-->|"Wi-Fi Zenoh Uplink (Unicast)"| zenohd_srv
```

### Tier summary

| Tier | Target hardware | Languages / runtime | Primary responsibilities |
| --- | --- | --- | --- |
| Real-time I/O | Pico 2 (preferred) or Pico 2 W | C11 (`redbot_firmware_core`) + FreeRTOS + Pico SDK/PIO | Quadrature encoder counting, 100 Hz closed-loop wheel PID, hard collision/watchdog/electrical safety, deterministic sensor polling, LED/servo PWM |
| Onboard host | Raspberry Pi Zero 2 W (512 MB RAM) | Python (`redbot-daemon`, `redbot_sdk`) + C/C++ capability nodes | Sole UART ownership, priority velocity arbitration, predictive range limiting, **soft battery reserve**, local SQLite task persistence, optional I2S speaker audio, **Zero-to-Pico SWD OTA flashing & pre-flight self-test**, onboard localization/vision/voice, isolated kids' script execution |
| Fleet Server | Dev PC initially; always-on Raspberry Pi 4 or 5 target | `zenohd` + Python (FastAPI, SQLite, `mcap`, `redbot_sdk`) + optional C++/Python workers | Fleet Zenoh routing, browser UI & live 2D map, teleoperation dispatch, **rolling MCAP flight recording & replay**, **fleet OTA & pre-flight orchestration**, **Fleet Python sandbox with custom web GUIs**, goal-driven **Coordinator** agents, optional map/ML offload |

---

## 2. Real-time controller design (`firmware/` on Pico 2 / 2 W)

### 2.1 Board target policy

- **Pico 2 (`rp2350`, non-wireless)** is the default target for new robots to
  reduce unit cost and idle current draw, since the Zero 2 W owns all Wi-Fi
  networking.
- **Pico 2 W** remains a supported CMake board target (`PICO_BOARD=pico2_w`) so
  existing prototype hardware runs the exact same control firmware without
  wireless initialization.

### 2.2 OS-agnostic core vs. RTOS runtime

To preserve fast host-side unit testing in CI and keep a clean path to
experiment with **Zephyr** in the future, firmware is split into two layers:

1. **`redbot_firmware_core` (pure C11, zero SDK/RTOS dependencies):**
   - Bounded PID controller with anti-windup and derivative filtering
   - Signed wheel effort to H-bridge/MOSFET driver mapping
   - Encoder tick delta to angular velocity (`rad/s`) estimator
   - Wrap-safe command watchdog and hard safety state machine
   - Sensor conversion helpers (HC-SR04 pulse conversion, battery thresholds)
   - COBS + CRC16-CCITT packet encoder/decoder
2. **`pico2_freertos` application (`FreeRTOS-Kernel` RP2350 port + Pico SDK):**
   - Owns hardware initialization, RP2350 **PIO state machines**, DMA/IRQ
     handlers, I2C1 bus locking, and FreeRTOS task scheduling.
   - Keeps **UART0 (`GP16/GP17`, 115200 8N1)** dedicated to Raspberry Pi Debug
     Probe logs and **SWD** dedicated to `Cortex-Debug` flashing/breakpoints.

### 2.3 RP2350 PIO and FreeRTOS task layout

This is the target layout. For the tasks that run today, see the
[controller README](../firmware/pico2_controller/README.md).

- **PIO Quadrature Encoders:** Left and right A/B quadrature channels are
  sampled inside RP2350 PIO state machines rather than GPIO interrupts. This
  guarantees zero missed ticks and deterministic CPU load at full motor RPM.
- **FreeRTOS Tasks:**

| Task | Rate / trigger | Priority | Responsibility |
| --- | --- | --- | --- |
| `MotorSafetyTask` | 100 Hz (`vTaskDelayUntil`) | Highest (4) | Latches PIO encoder counts, computes wheel velocities, evaluates hard safety state machine (watchdog, bumpers, pause button, power fault), runs left/right PID (or bench open-loop mode), writes 20 kHz motor PWM |
| `UartLinkTask` | DMA / IRQ notification | High (3) | Drains UART1 RX ring buffer, decodes COBS+CRC16 packets, updates command/config state, queues outbound telemetry frames on UART1 TX |
| `SensorBusTask` | 10–100 Hz | Medium (2) | Polls shared I2C1 (`GP26/GP27`: IMU @ 50–100 Hz, INA260 voltage/current @ 5 Hz, optional ToF), triggers HC-SR04 (`GP20/GP21` @ 10 Hz), debounces bumpers (`GP1/GP15`) and button (`GP14`) |
| `AuxOutputTask` | 20 Hz / event | Low (1) | Updates independent 4-channel status LEDs (`GP0, GP2, GP3, GP4`, plus local boot demo before first host command) and optional I2C PCA9685 servo channels |

---

## 3. Zero 2 W ↔ Pico 2 binary UART protocol

### 3.1 Physical and framing layer

- **Physical link:** 3.3 V UART1 (`Zero /dev/serial0` ↔ `Pico GP8 TX / GP9 RX`)
  at **460800 baud, 8N1**, common ground, no power rails crossed.
- **Framing:** `0x00`-delimited **Consistent Overhead Byte Stuffing (COBS)**
  frames. Because `0x00` never appears inside an encoded frame, either side
  resynchronizes immediately on the next `0x00` byte after a reset or cable
  glitch. The 64-byte frame limit includes the trailing delimiter; payloads are
  limited to 56 bytes.
- **Decoded packet layout (little-endian, max 64 bytes encoded):**

```text
+--------------+---------+-------------+-------------------+------------------+
| msg_type: u8 | seq: u8 | pay_len: u8 | payload: 0..56 B  | crc16_ccitt: u16 |
+--------------+---------+-------------+-------------------+------------------+
```

- **Integrity and diagnostics:** Invalid COBS blocks, length mismatches, or bad
  CRC16 values are discarded without side effects; per-direction `crc_errors`
  and `seq_drops` counters are exposed in health telemetry. CRC uses
  CRC-16/CCITT-FALSE (polynomial `0x1021`, initial value `0xFFFF`, no reflection,
  xorout `0x0000`) over the message type, sequence, payload length, and payload;
  its 16-bit value is appended little-endian.

### 3.2 Message catalogue

| ID | Name | Direction | Rate | Payload summary |
| --- | --- | --- | --- | --- |
| `0x01` | `CMD_HEARTBEAT` | Zero → Pico | 2 Hz | Host uptime, requested telemetry mask |
| `0x02` | `CMD_WHEEL_VEL` | Zero → Pico | 20–50 Hz | `left_rad_s (f32)`, `right_rad_s (f32)`, `control_mode (u8: disabled, open_loop_bench, closed_loop_pid)` — refreshes motor watchdog |
| `0x03` | `CMD_LEDS` | Zero → Pico | On change | `left_a, left_b, right_a, right_b (4x u8)` — independent of motor watchdog |
| `0x04` | `CMD_SERVO` | Zero → Pico | On change | `channel (u8)`, `pulse_us (u16)` |
| `0x05` | `CFG_DRIVE` | Zero → Pico | On connect | PID gains (`kp, ki, kd`), `ticks_per_rev`, `undervoltage_mv`, `overcurrent_ma`, `watchdog_ms` |
| `0x06` | `CMD_CLEAR_FAULT` | Zero → Pico | On demand | `fault_mask_to_clear (u16)` |
| `0x81` | `TEL_INFO_ACK` | Pico → Zero | 1 Hz (current bench firmware) | `protocol_version (u8)`, `board (u8)`, `firmware_version (1–48 B ASCII)` |
| `0x82` | `TEL_ODOM_RAW` | Pico → Zero | 50 Hz | `sampled_at_us (u32)`, `left_count (i32)`, `right_count (i32)` |
| `0x83` | `TEL_IMU` | Pico → Zero | 0.2 Hz | `status (u8)`, `accel_xyz_raw (3x i16)`, `gyro_xyz_raw (3x i16)` |
| `0x84` | `TEL_SAFETY_IO` | Pico → Zero | 10 Hz + edge | `bumper_mask (u8)`, `button_pressed (u8)`, `button_count (u16)`, `motor_paused (u8)`, `fault_mask (u16)` |
| `0x85` | `TEL_RANGE` | Pico → Zero | 10 Hz | `front_status (u8)`, `front_mm (u16)`, `aux_tof_mm (u16)` |
| `0x86` | `TEL_POWER` | Pico → Zero | 5 Hz | `status (u8)`, `voltage_raw (u16)`, `current_raw (i16)` |
| `0x87` | `TEL_SNAPSHOT` | Pico → Zero | 50 Hz (required by the current bench firmware) | `uptime_ms (u32)`, `input_mask (u8)`, `front_status (u8)`, `front_mm (u16)`, `range_age_ms (u32)`, `boot_id (u64)`, `snapshot_index (u32)`, `button_count (u16)` |
| `0x88` | `TEL_HEALTH` | Pico → Zero | 1 Hz | `uptime_ms`, `free_heap_bytes`, `min_free_heap_bytes`, `rx_invalid_frames`, `rx_overflows`, `rx_unsupported` (6x u32), `stack_free_words (4x u16)`, `task_age_ms (4x u16)` |
| `0x89` | `TEL_ENVIRONMENT` | Pico → Zero | 0.2 Hz | `status (u8)`, `temperature_raw (u16)`, `humidity_raw (u16)` |
| `0x8a` | `TEL_DROP_OFF` | Pico → Zero | 10 Hz | `status (u8)`, `drop_mask (u8)` — bits 0/1/2 left/center/right |

`TEL_SNAPSHOT` is emitted by every static bench firmware build. Its input mask
uses bits 0, 1, and 2 for the front bumper, rear bumper, and button.
`range_age_ms` is elapsed time since the range result was recorded;
`0xffffffff` means no range result is available yet. Range status uses the
`TEL_RANGE` values. The wrapping `uptime_ms` and `range_age_ms` let a consumer
identify repeated results; the HC-SR04 still samples at 10 Hz. `boot_id` is a
random per-boot identifier. The snapshot index advances for every scheduled
20 ms slot, including missed slots, and wraps at 32 bits. Its low byte is the
packet sequence; this sequence is independent of the existing safety/range
packet sequence. The button count wraps at 16 bits.

The static bench controller implements `CMD_WHEEL_VEL`, `CMD_LEDS`,
`TEL_INFO_ACK`, `TEL_ODOM_RAW`, `TEL_IMU`, `TEL_SAFETY_IO`, `TEL_RANGE`, `TEL_SNAPSHOT`,
`TEL_HEALTH`, `TEL_ENVIRONMENT`, `TEL_POWER`, and `TEL_DROP_OFF`. A `CMD_WHEEL_VEL` payload is two little-endian IEEE-754 f32 wheel
targets followed by `control_mode`: 0 disables drive, 1 enables open-loop
bench drive, and 2 requests unsupported closed-loop control. Open-loop mode
normalizes each target against 5 rad/s, saturating larger magnitudes at full
duty. GP10/GP11 drive ENA/ENB with 20 kHz PWM; GP12/GP13 and GP18/GP19 set
direction. Outputs start low and the 800 ms motor watchdog stops both channels
when wheel commands stop arriving. A separate obstacle guard caps positive
wheel targets from fresh HC-SR04 range data: it tapers speed between the
configured slow and stop distances, latches forward motion off at the stop
distance, and resumes only after the clear distance. It reevaluates at 100 Hz,
independently of incoming command frames. Invalid or older-than-300-ms range
data blocks forward motion; reverse targets remain available for backing
away. This is an open-loop speed limit, not closed-loop wheel control or a
safety-rated obstacle detector. Boot alone never starts the wheels. For
`TEL_SAFETY_IO`, bits 0 and 1 of `bumper_mask` indicate front and rear,
`button_pressed` is 0 or 1,
`button_count` is little-endian, `motor_paused` reports whether an active
nonzero open-loop target is being applied, and `fault_mask` is currently 0
because fault reporting is not implemented; it must not be interpreted as a
health check. For `TEL_RANGE`, status 0 means valid
millimetres, 1 means timeout, and 2 means out of range; the unavailable
auxiliary ToF field is `0xFFFF`. Safety and range packets are emitted at 10 Hz
and on debounced button or bumper changes. The Zero agent uses this binary
protocol to send LED commands and derives reported sensor state from
snapshots, odometry, IMU, environment, and power packets, and health and versions from info and health
packets; it validates the redundant safety and range packets without
applying them. It sends wheel targets only for the opt-in forward task and live teleoperation.
Other catalogue entries describe future work.

`TEL_ODOM_RAW` is a 12-byte little-endian payload sent after each snapshot: the
Pico's microsecond clock, then the signed left and right encoder counts since the
Pico started. All three wrap at 32 bits. Every edge of both channels counts, so
one encoder cycle is four counts, and the count rises when channel A leads B. The
timestamp lets a receiver compute speed across lost packets. The Pico does not
send wheel speed because the counts per wheel revolution are not yet known. The
Zero reports the latest counts under `sensors.encoders`; missing packets for more
than one second produce `unknown`. A disconnected encoder cannot be detected: its
count stays constant.

`TEL_IMU` is a 13-byte payload: status 0 followed by six signed little-endian
16-bit raw readings, accelerometer XYZ then gyroscope XYZ, or status 1 followed
by twelve zero bytes for a sensor error. The MPU-6050 is configured for +/-2 g
(16384 counts/g) and +/-250 degrees/s (131 counts/(degree/s)). Readings are
uncalibrated and sampled every five seconds. The Zero reports the scaled
values under `sensors.imu` in its normal robot state; missing IMU packets for
more than 12 seconds produce `unknown`, and an error packet produces `error`.
The dashboard's gravity-based sensor tilt is not a chassis pose or heading.

`TEL_ENVIRONMENT` is a 5-byte payload: status 0 followed by the SHT41's
little-endian unsigned 16-bit raw temperature and humidity, or status 1
followed by four zero bytes for a missing sensor, I2C error, or sensor checksum
mismatch. It is sampled every five seconds. The Zero reports
`temperature_c` = -45 + 175 × raw / 65535 and `relative_humidity_percent` =
-6 + 125 × raw / 65535, limited to 0–100, under `sensors.environment`. Missing
and error packets are handled as for `TEL_IMU`.
DROP_OFF` is a 2-byte payload: status 0 followed by the MCP23017 drop
mask (bit 0 left, bit 1 center, bit 2 right; a set bit means no floor), or
status 1 with mask 0 for a missing expander or I2C error. The Zero reports
`left_drop`, `center_drop`, and `right_drop` under `sensors.drop_off`; missing
packets for more than one second produce `unknown`. The Pico blocks forward
motion on any drop, a stale sample (500 ms) or an error, and resumes after
250 ms of clear samples; see [ADR-0022](adr/0022-add-front-drop-off-sensors.md).

`TEL_
`TEL_POWER` is a 5-byte payload: status 0 followed by the INA260's
little-endian unsigned 16-bit bus voltage and signed 16-bit current, in units of
1.25 mV and 1.25 mA, or status 1 followed by four zero bytes for a missing
sensor, I2C error, or sensor reset. The sensor averages 64 samples, about
141 ms, so short current peaks are not visible. The Zero reports the latest
`voltage_v` and `current_a` under `sensors.power`; missing packets for more than
one second produce `unknown`, and an error packet produces `error`. No
undervoltage, overcurrent, or battery reserve behavior uses these readings yet.

`TEL_INFO_ACK` and `TEL_HEALTH` are sent once per second, in that order, on the
safety/range packet sequence. `TEL_INFO_ACK` carries UART protocol version 1,
the board (0 unknown, 1 Pico 2, 2 Pico 2 W), and the build's
`git describe --tags --always --dirty` output (`unknown` without Git) as 1–48
printable ASCII characters without spaces. The original design's detected I2C
device bitmask and command acknowledgement are not implemented. The Zero
rejects other protocol versions and publishes the firmware version and board
in `RobotInfo`, alongside its own installed package version; a Pico reboot
clears the firmware fields until the next info packet. `TEL_HEALTH` is a
40-byte payload: six little-endian u32 values (uptime, current and
minimum-ever free FreeRTOS heap bytes, and counts of invalid, overflowed, and
unsupported received frames), then four u16 stack high-water marks in words
and four u16 check-in ages in milliseconds. Each array covers the UART, input,
range, and IMU tasks in that order; each task checks in once per loop, and
ages saturate at 65535 ms. The invalid count includes frames cut short by an
overflow. Received sequence drops are not counted.

The Zero reports `health` as `unknown` until a health packet arrives and when
none has arrived for 3 seconds. Otherwise it is `degraded`, with one reason per
problem, if a task has fewer than 32 free stack words, a task has not checked in
within its limit (UART and inputs 250 ms, range 1000 ms, IMU 12000 ms), the
minimum-ever free heap is below 2048 bytes, or any Pico or Zero UART error
counter increased within the last 10 seconds; otherwise it is `ok`. The Zero
counts invalid frames and undecodable packets. The first health packet after an
agent start or Pico reboot sets the counter baseline. Health does not cover
snapshot sequence gaps, motor faults, or power.

---

## 4. Two-layer safety and motion arbitration

Because both experimental R&D algorithms and kids' Python scripts run on real
robots indoors, safety never depends on user code behaving correctly.

```mermaid
flowchart LR
    teleop["cmd/vel/teleop<br/>(300 ms TTL)"]
    nav["cmd/vel/nav<br/>(500 ms TTL)"]
    kids["cmd/vel/sandbox<br/>(500 ms TTL + speed cap)"]
    freeze["Stop / Freeze Override"]

    subgraph ZERO_SAFE["Zero 2 W: redbot-daemon (20-50 Hz)"]
        mux["Priority Multiplexer<br/>Freeze > Teleop > Nav > Sandbox"]
        soft["Predictive Range Limiter<br/>(HC-SR04 / ToF / LiDAR slowdown & stop)"]
        kin["Differential Kinematics<br/>(v, w) -> (left_rad_s, right_rad_s)"]
        mux --> soft --> kin
    end

    subgraph PICO_SAFE["Pico 2: MotorSafetyTask (100 Hz)"]
        wd["800 ms Watchdog"]
        bump["Directional Bumper Clamp<br/>(Front blocks +v; Rear blocks -v)"]
        fault["Pause Button & V/I Fault Cutoff"]
        pid["Closed-Loop Wheel PID"]
        wd --> bump --> fault --> pid
    end

    estop["Hardware E-Stop"] --> motors["Drive Motors"]
    freeze --> mux
    teleop --> mux
    nav --> mux
    kids --> mux
    kin -->|"UART1 CMD_WHEEL_VEL"| wd
    pid --> motors
```

### Safety layers

1. **Layer 0 — Independent Hardware Emergency Stop:** Physical switch or
   hardware driver-enable circuit cutting motor power independently of both
   processors.
2. **Layer 1 — Pico Hard Real-Time Reflexes (100 Hz):**
   - **Stale-command watchdog:** Stops motors if no valid `CMD_WHEEL_VEL`
     arrives within `watchdog_ms` (default 800 ms; configurable down to
     250 ms).
   - **Directional bumper clamp:** Active front bumper immediately clamps net
     forward wheel motion to zero while allowing reverse escape commands; rear
     bumper clamps reverse motion while allowing forward escape.
   - **Pause & electrical protection:** GP14 pushbutton toggles local motor
     pause; battery undervoltage or motor overcurrent latches a fault and
     disables PWM until explicitly cleared.
3. **Layer 2 — Zero Motion Arbitrator & Soft Safety (`redbot-daemon`):**
   - **Strict priority mux:** `Stop/Freeze` > `Teleop` > `Autonomous Nav/Task`
     > `Kids' Sandbox`. Every input stream carries a short time-to-live (TTL)
     so a crashed publisher automatically yields within 300–500 ms.
   - **Sandbox speed envelope:** Commands arriving on `cmd/vel/sandbox` (whether
     from an onboard `redbot-sandbox` script or a server-hosted Fleet Sandbox
     app) are clamped to conservative configurable limits (for example
     `0.20 m/s` linear and `1.5 rad/s` angular); `redbot-daemon` allows only one
     active sandbox owner per robot at a time. Server-side **Coordinator**
     agents issue tasks (`task/rpc`, executed via `Nav` or onboard behaviors) or
     sandbox-scoped commands, so neither Fleet Sandbox apps nor Coordinators can
     preempt operator `Freeze` or `Teleop` or bypass onboard safety.
   - **Predictive range limiter:** Scales down positive forward speed `v` as
     front range falls between `slowdown_range_m` and `stop_range_m`, stopping
     smoothly before physical bumper contact.
   - **Soft battery reserve threshold (`reserve_mv`):** Using filtered
     `TEL_POWER` voltage/current readings, `redbot-daemon` enters a
     `LOW_BATTERY_RESERVE` state well above the Pico's hard `undervoltage_mv`
     cutoff (for example ~20% remaining charge). On entry it publishes the
     reserve flag in `swarm/robot/{id}/state` (so the dashboard warns the
     operator and **Coordinator** agents rotate the robot out of active duty),
     declines new non-essential sandbox tasks, triggers a distinct LED +
     speaker/buzzer warning, and executes a configurable reserve action (`park`
     in place or return to a home waypoint if localized) while keeping manual
     `Teleop` available for recovery.

---

## 5. Onboard host design (`host/` on Raspberry Pi Zero 2 W)

### 5.1 Per-robot configuration and capability profile

Each robot owns an authoritative local configuration file at
`/etc/redbot-swarm/robot.toml` containing:

- **Identity & network:** `robot_id`, Fleet Server Zenoh endpoint, credentials
  path.
- **Calibrated geometry, drive & battery thresholds:** `wheel_radius_m`,
  `track_width_m`, `encoder_cpr`, PID gains, motor polarity flags, sandbox speed
  caps, soft `reserve_mv` threshold, and Pico hard `undervoltage_mv` floor.
- **Installed capabilities:** Boolean/device sections for `encoders`, `imu`,
  `power_monitor`, `range_front`, `lidar_2d`, `camera`, `mic`, `speaker_i2s`,
  `buzzer`, `ota_pico_swd`, and `servo_gripper`.

On startup (and whenever reconnecting), `redbot-daemon` publishes this
`RobotInfo` manifest as a retained/queried Zenoh resource so the Fleet Server
UI, task scheduler, Coordinator agents, and kids' SDK automatically adapt to
what each of the 1–8 robots physically supports.

### 5.2 Multi-process isolation over local Zenoh

To stay well inside the Zero 2 W's 512 MB RAM and 4x Cortex-A53 cores while
isolating experimental C/C++ code and kids' scripts from hardware ownership:

1. **Local Zenoh IPC + Uplink Router:** A lightweight local Zenoh endpoint on
   `127.0.0.1` connects onboard processes with sub-millisecond overhead and
   maintains a single outbound authenticated unicast TCP/TLS uplink to the
   Fleet Server's `zenohd`. If Wi-Fi to the Fleet Server drops, **all onboard
   inter-process communication keeps running uninterrupted**.
2. **`redbot-daemon` (`systemd` core service):**
   - Sole owner of `/dev/serial0` (Pico UART), Zero discrete GPIO (`GPIO17`
     buzzer, optional `GPIO22` amp mute, and idle high-Z `GPIO23/24/25` Pico
     SWD/reset lines), and ALSA audio output when `speaker_i2s` is present.
   - Drives expressive audio on robots equipped with a tiny **I2S Class-D
     amplifier + mini speaker** (`BCM GPIO18` `BCLK`, `GPIO19` `LRCLK`,
     `GPIO21` `DOUT`, e.g. `MAX98357A`). The current Zero agent supports
     task-start announcements with `espeak-ng` when `speaker_i2s` is configured
     and the speaker is the default ALSA output. Richer tones, sound clips, a
     `bot.say(...)` API, and GPIO17 buzzer-pattern fallback remain planned.
   - Runs the Motion Arbitrator, kinematics, soft battery reserve monitor,
     telemetry publisher, local SQLite task store
     (`~/.redbot-swarm/<robot-id>.sqlite3`), and child-process supervisor for
     capability nodes and `redbot-sandbox`.
3. **Capability-gated native C/C++ nodes:**
   - `redbot-localization`: Fuses 50 Hz `TEL_ODOM_RAW` and `TEL_IMU` in a 2D
     pose EKF (`x, y, theta, v, w`); when `lidar_2d` is present, runs
     lightweight C++ scan matching / occupancy mapping.
   - `redbot-vision`: Captures camera frames via `libcamera`/V4L2, runs
     lightweight C++ detectors (e.g., AprilTags, color/object detection via
     quantized NCNN/TFLite), and optionally publishes throttled JPEG frames for
     operator view or server offload.
     *Implementation status:* the operator-view half is implemented in the
     Python agent (Picamera2 capture thread, opt-in JPEG preview per
     ADR-0015); detection and the separate C++ node remain future work.
   - `redbot-voice`: Captures audio from an onboard USB/I2S microphone on the
     Zero 2 W, runs C++ voice-activity / wake-word detection, and either
     decodes short commands locally or streams short Opus/PCM utterances to the
     Fleet Server.
     *Implementation status:* the Python agent reports stereo I2S microphone
     levels per ADR-0019 and carries push-to-talk live audio per ADR-0020;
     voice detection remains future work.
4. **`redbot-sandbox` (isolated kids' Python runner):**
   - Spawned as an unprivileged OS subprocess when a script is started; stopped
     cleanly (`SIGTERM` → timeout → `SIGKILL`) on user cancel, task switch, or
     unhandled exception, while capturing `stdout`/`stderr` lines for live
     display in the dashboard.

### 5.3 Kids' synchronous Python SDK (`redbot_sdk`)

Kids write ordinary top-to-bottom Python without `async/await`, threads, or
Protobuf boilerplate. Internally, `redbot_sdk` spins one daemon thread that
maintains local Zenoh subscriptions and refreshes `cmd/vel/sandbox` at 20 Hz:

```python
from redbot_sdk import Robot

bot = Robot()  # connects to local onboard Zenoh automatically

@bot.on_message
def handle_peer(sender_id: str, msg: dict) -> None:
    if msg.get("event") == "found_target":
        bot.set_leds(0, 255, 0, 255)

while bot.running():
    if bot.front_range_m is not None and bot.front_range_m < 0.35:
        bot.stop()
        bot.beep(0.1)
        bot.send_message("all", {"event": "obstacle", "range_m": bot.front_range_m})
        bot.turn_deg(90)
    else:
        bot.forward(0.15)
```

### 5.4 Fleet provisioning, Zero-to-Pico OTA flashing, and pre-flight self-test

To keep maintaining up to 8 robots fast without disassembling chassis or
plugging debug cables into every robot:

- **Zero-to-Pico SWD OTA flashing:** On fleet robots wired with `ota_pico_swd`
  (`Zero BCM GPIO24` → `Pico SWCLK`, `GPIO25` → `SWDIO`, `GPIO23` → `Pico RUN`),
  the Zero keeps those pins as high-Z inputs during normal operation. When an
  operator triggers a firmware rollout on `swarm/robot/{id}/maint/rpc` and the
  robot is stationary/disarmed, `redbot-daemon` stops `CMD_WHEEL_VEL`, verifies
  the image SHA-256 digest, runs `openocd` (`linuxgpiod` SWD adapter) to flash
  and verify the Pico 2 / 2 W, releases `RUN`, and confirms the expected
  `firmware_version` in `TEL_INFO_ACK` before returning `GPIO23/24/25` to
  high-Z.
- **Host OTA updates:** Server-dispatched package/version rollouts update the
  Zero `host/` environment and C++ binaries cleanly via a minimal maintenance
  helper unit and report installed versions in `RobotInfo`.
- **One-click Pre-Flight Self-Test:** Before starting a multi-robot session or
  Coordinator run, the server can invoke a non-destructive self-test across all
  online robots that checks: (1) battery voltage comfortably above
  `reserve_mv`, (2) zero latched Pico faults and zero recent UART `crc_errors`,
  (3) fresh telemetry from all declared `robot.toml` sensors, and (4) an
  optional brief low-speed pulse verifying left/right encoder response when
  approved by the operator.

---

## 6. Communication fabric and serialization contracts

### 6.1 Power-conscious Zenoh topology

- **No continuous Wi-Fi multicast scouting:** Multicast discovery prevents
  Wi-Fi power-save modes and creates background chatter across 8 Zero 2 W
  radios. Instead, robots configure the Fleet Server's unicast address (or
  mDNS hostname) and connect in **client/peer unicast mode** to `zenohd`.
- **Server-routed peer messaging:** Robot-to-robot messages (`swarm/comms/...`
  and `swarm/robot/{id}/inbox`) route through `zenohd` in a single Wi-Fi hop to
  the AP/server and out to recipient robots—giving clean peer semantics with
  predictable power draw.

### 6.2 Wire serialization strategy (`proto/` + JSON sandbox + binary media)

Zenoh's per-message `Encoding` metadata separates strict system contracts from
kid-friendly scripting and media streams:

1. **Core system contracts (`application/protobuf`):**
   - Canonical `.proto` files live under `proto/redbot/v1/` (`common.proto`,
     `telemetry.proto`, `control.proto`, `task.proto`, `capabilities.proto`).
   - Generated for Python (`host/`, `server/`) and C++ (`host/cpp/`). Field
     numbering enables backward-compatible additions as individual robots gain
     new sensors.
2. **Kids' robot-to-robot messaging (`application/json`):**
   - Messages on `swarm/comms/{channel}` and `swarm/robot/{id}/inbox` carry
     UTF-8 JSON envelopes (`sender_id`, `timestamp_ms`, `payload` object, max
     4 KB) so kids exchange plain Python `dict`s without touching `.proto`
     files.
3. **High-bandwidth media streams (`image/jpeg`, `audio/opus`, `audio/L16`):**
   - Camera previews and voice audio chunks travel as standard compressed
     binary payloads with lightweight Protobuf/header metadata (timestamp,
     frame sequence, dimensions/sample rate).

### 6.3 Zenoh key hierarchy

Extending `swarm/robot/{robot_id}/...` from
[ADR-0004](./adr/0004-use-robot-scoped-command-keys.md):

| Key expression | Pattern | Encoding | Rate / QoS | Purpose |
| --- | --- | --- | --- | --- |
| `swarm/robot/{id}/info` | Pub + Queryable | Protobuf | On boot/change (reliable) | `RobotInfo`: capabilities, geometry, versions |
| `swarm/robot/{id}/state` | Pub | Protobuf | 1–2 Hz | Mode, online lease, battery V/mA, active task, fault flags |
| `swarm/robot/{id}/sensor/odom` | Pub | Protobuf | 20–50 Hz | Pose `(x, y, theta)` and twist `(v, w)` |
| `swarm/robot/{id}/sensor/imu` | Pub | Protobuf | 20–50 Hz | Filtered IMU accel/gyro/heading |
| `swarm/robot/{id}/sensor/range` | Pub | Protobuf | 10 Hz | Front ultrasonic and optional ToF readings |
| `swarm/robot/{id}/sensor/safety_io` | Pub | Protobuf | 10 Hz + edge | Bumpers, pause button, active Pico safety reflexes |
| `swarm/robot/{id}/sensor/scan` | Pub | Protobuf | 5–10 Hz | 2D LiDAR scan ranges/angles |
| `swarm/robot/{id}/sensor/camera/jpeg` | Pub | `image/jpeg` | ≤5 Hz (drop-oldest) | Compressed camera frames; implemented per ADR-0015 with robot-configured defaults (2 fps, 640×480, q75), off unless operator-enabled |
| `swarm/robot/{id}/cmd/camera` | Pub + Queryable | Protobuf | Event (reliable) | Desired preview state (`CameraCommand`); implemented per ADR-0015 |
| `swarm/robot/{id}/sensor/audio/utterance` | Pub | `audio/opus` | Event-driven | Segmented voice command audio for offload |
| `swarm/robot/{id}/cmd/vel/{source}` | Pub | Protobuf | 10–20 Hz | Velocity command where `{source}` is `teleop`, `nav`, or `sandbox` |
| `swarm/robot/{id}/cmd/freeze` | Pub + Queryable | Protobuf | Event (reliable) | Soft E-stop latch / release |
| `swarm/robot/{id}/cmd/{leds\|buzzer\|audio\|servo}` | Pub | Protobuf | Event (reliable) | Non-drive actuator & speaker audio targets |
| `swarm/robot/{id}/maint/rpc` | Queryable | Protobuf | RPC (reliable) | Pre-flight self-test, host OTA update, and idle-only Zero-to-Pico SWD flash |
| `swarm/robot/{id}/task/rpc` | Queryable | Protobuf | RPC (reliable) | Assign, cancel, or query durable tasks on the robot |
| `swarm/robot/{id}/task/status` | Pub | Protobuf | Event (reliable) | `accepted`, `running`, `completed`, `failed` transitions |
| `swarm/robot/{id}/sandbox/rpc` | Queryable | Protobuf | RPC (reliable) | Deploy, start, or stop kids' Python script |
| `swarm/robot/{id}/sandbox/logs` | Pub | `text/plain` / JSON | Stream | Live `stdout`/`stderr` from `redbot-sandbox` |
| `swarm/comms/{channel}` | Pub | JSON | Event | Broadcast/group robot-to-robot and fleet sandbox messages |
| `swarm/robot/{id}/inbox` | Pub | JSON | Event | Direct unicast message to robot `{id}` |
| `swarm/coordinator/rpc` | Queryable | Protobuf / JSON | RPC (reliable) | Start, update goal, or stop active server **Coordinator** agent |
| `swarm/coordinator/status` | Pub | JSON | 1 Hz + event | Active Coordinator state, current high-level goal, and per-robot assignments |
| `swarm/map/global` | Pub + Queryable | Protobuf | 0.5–2 Hz | Occupancy grid / landmarks fused by Fleet Server |

### 6.4 Disconnection behavior ([ADR-0008](./adr/0008-continue-autonomous-tasks-during-pc-disconnection.md))

- **Autonomous single-robot tasks & onboard kids' scripts:** Continue locally on
  the Zero 2 W using `127.0.0.1` Zenoh + local SQLite; task status reconciles
  when the uplink to `zenohd` reconnects.
- **Server Coordinator agents & Fleet Sandbox apps:** Multi-robot Coordinator
  re-planning pauses cleanly on server disconnect while robots safely hold or
  complete their already-accepted local tasks; any live-streamed
  `cmd/vel/sandbox` commands from a Fleet Sandbox script expire automatically
  within 500 ms without fresh frames.
- **Live teleoperation (`cmd/vel/teleop`):** Expires automatically after 300 ms
  without fresh frames, stopping the robot safely.

---

## 7. Fleet Server design (`server/` on PC → Raspberry Pi 4 / 5)

### 7.1 Core components

1. **`zenohd`:** Official lightweight Rust Zenoh router daemon configured for
   unicast TCP/TLS and authentication.
2. **`redbot-server` (FastAPI + WebSocket + SQLite):**
   - Subscribes to `swarm/**` via the Python Zenoh client.
   - Maintains an in-memory live state projection (distinguishing `online` vs.
     `stale` robots) backed by SQLite for tasks, saved onboard/fleet scripts,
     Coordinator runs, and maps.
   - Serves the browser UI over HTTP/HTTPS, proxies/renders active Fleet Sandbox
     user web GUIs, and pushes live state, 2D map poses, sensor widgets,
     Coordinator status, and script logs over a multiplexed WebSocket.
3. **Pluggable Offload Workers:**
   - Sizing assumes an **always-on Raspberry Pi 4 or 5** (4–8 GB RAM, ARM64
     CPU, no discrete GPU required): e.g., multi-robot 2D occupancy-grid
     merger, `whisper.cpp` small/base voice transcription, or quantized vision
     models.
   - Because workers attach to `zenohd` over the LAN, a desktop PC can also
     join `zenohd` on demand as a temporary high-compute worker without
     changing robot configuration.
4. **Optional `redbot-ros2-bridge`:**
   - Standalone process run only during ROS 2 experiments, translating
     `swarm/robot/{id}/...` Protobuf topics to/from standard ROS 2 messages
     (`geometry_msgs/Twist`, `nav_msgs/Odometry`, `sensor_msgs/LaserScan`,
     `tf2_msgs/TFMessage`).

### 7.2 Fleet Python sandbox and custom web-based GUIs

To complement single-robot onboard scripts (`redbot_sdk.Robot`), the Fleet
Server hosts a multi-robot **Fleet Python Sandbox** (`redbot_sdk.Fleet` +
`redbot_sdk.ui`):

- **Symmetric multi-robot API:** Kids write straightforward Python on the server
  that observes live telemetry from all online robots and commands them using
  the same primitives as onboard scripts (`bot = fleet.robot("robot-01")`,
  `bot.front_range_m`, `bot.forward(0.15)`, `bot.set_leds(...)`,
  `bot.assign_task(...)`, `fleet.broadcast(...)`).
- **Browser-rendered custom GUIs (headless-server friendly):** Because the
  production Fleet Server runs headless on a Raspberry Pi 4/5 with no attached
  monitor, user scripts build custom interfaces through declarative web UI
  components (`ui.button`, `ui.slider`, `ui.gauge`, `ui.plot`, `ui.map_view`,
  `ui.table`—backed by lightweight WebSocket state sync or an embedded Python
  web UI toolkit such as NiceGUI) rendered directly inside a tab or pane of the
  Fleet Workshop browser UI. Kids can write scripts and interact with their
  custom robot dashboards or game scoreboards from any PC, tablet, or Chromebook
  on the LAN.
- **Process isolation & topic scoping:** Each running Fleet Sandbox app executes
  in an unprivileged, resource-capped child process (`SIGTERM` → timeout →
  `SIGKILL`, bounded CPU/RAM) with Zenoh permissions scoped to telemetry reads,
  `cmd/vel/sandbox`, non-drive actuators, `task/rpc`, and `swarm/comms/...`—
  never `cmd/vel/teleop` or safety `cmd/freeze` release.

```python
from redbot_sdk import Fleet, ui

fleet = Fleet()
score = {"hits": 0}

status_card = ui.metric("Bumper Tag Hits", 0)

@ui.button("Scatter All Robots!")
def on_scatter() -> None:
    for bot in fleet.online_robots():
        bot.set_leds(0, 180, 255, 180)
        bot.turn_deg(120)

while fleet.running():
    for bot in fleet.online_robots():
        if bot.bumpers.front_pressed:
            score["hits"] += 1
            status_card.set(score["hits"])
            bot.beep(0.15)
    fleet.sleep(0.1)
```

### 7.3 Autonomous Coordinator agents

Pluggable **Coordinator** agents (`server/coordinators/`) run as supervised
server-side processes that close the loop between a high-level user goal and
heterogeneous multi-robot execution:

- **Inputs:** A user-supplied goal (selected/configured in the browser UI, REST
  API, or decoded from a voice command) plus live `swarm/**` state—robot poses,
  battery levels, sensor/perception events, global map (`swarm/map/global`), and
  each robot's `RobotInfo` capability manifest.
- **Outputs:** Robot-scoped task requests (`swarm/robot/{id}/task/rpc`),
  peer coordination messages (`inbox` / `comms`), or bounded commands, plus
  structured progress updates on `swarm/coordinator/status` for live operator
  visibility.
- **Pluggable strategies:** Supports simple rule/state-machine Coordinators
  (e.g., multi-robot game referee, battery-aware patrol rotation), classical
  task-allocation/coverage planners (e.g., scouting with a camera-equipped robot
  before dispatching a gripper robot), and optional LLM/VLM-backed planners.
- **Sideline safety contract:** Like a coach on the sideline, a Coordinator
  calls plays and monitors progress—it never drives closed-loop wheel control,
  cannot bypass onboard safety reflexes, and yields immediately to operator
  `Teleop` or `Freeze`.

### 7.4 "Black box" MCAP flight recorder and telemetry replay

Because RedBot Swarm intentionally avoids building a heavy 3D physics simulator,
the Fleet Server includes a built-in **MCAP Flight Recorder & Replayer**
(`server/recorder/`):

- **Rolling ring-buffer capture:** Always-on background recorder subscribes to
  `swarm/**` on `zenohd` and writes standard `.mcap` segment files (preserving
  Protobuf schemas, JSON comms/Coordinator events, and timestamps) inside a
  configurable disk budget (sized safely for RPi 4/5 storage; raw camera/audio
  topics are throttled or opt-in). Operators can bookmark or "pin" any active or
  recent window so interesting incidents or game runs are never evicted.
- **Browser timeline & Foxglove Studio compatibility:** Recorded `.mcap` files
  drive an instant-replay scrubber on the Fleet Workshop 2D map and open
  directly in **Foxglove Studio** or ROS 2 bag tools with zero format
  conversion.
- **Deterministic offline replay:** Replays any saved `.mcap` recording into an
  isolated `replay/swarm/...` Zenoh prefix (or a local test `zenohd` instance)
  at `1x` or accelerated speed—allowing C++ localization/SLAM algorithms,
  **Coordinator** strategies, and kids' **Fleet Sandbox** web GUIs to be
  debugged and regression-tested offline without draining robot batteries.

### 7.5 Deployment target

- Runs cross-platform on Windows/Linux during development and installs via two
  `systemd` units (`zenohd.service` and `redbot-server.service`) on 64-bit
  Raspberry Pi OS for headless 24/7 LAN operation.

---

## 8. Target repository structure

```text
redbot-swarm/
├── proto/
│   └── redbot/v1/              # Canonical Protobuf schemas
├── firmware/
│   ├── include/redbot/         # OS-agnostic C11 core headers
│   ├── src/                    # OS-agnostic C11 core (PID, COBS+CRC16, safety, sensors)
│   ├── tests/                  # Native host CTest suite (runs in CI without hardware)
│   └── pico2_controller/       # FreeRTOS + Pico SDK + PIO target (Pico 2 & Pico 2 W)
├── host/
│   ├── src/redbot_swarm/       # redbot-daemon, UART client, arbitrator, task store
│   ├── src/redbot_sdk/         # Kids' synchronous Python SDK (onboard Robot + shared models)
│   ├── cpp/                    # Native C/C++ nodes (localization, SLAM, vision, voice)
│   └── tests/                  # Host & SDK unit/integration tests
├── server/
│   ├── src/redbot_swarm_server/# FastAPI + WebSocket + Zenoh bridge + SQLite + web UI
│   ├── recorder/               # Rolling MCAP "black box" flight recorder & deterministic replayer
│   ├── sandbox/                # Supervised Fleet Python sandbox runner + web GUI bridge
│   ├── coordinators/           # Pluggable goal-driven Coordinator agents
│   ├── workers/                # Optional map-fusion, speech/vision offload, ROS 2 bridge
│   ├── deploy/                 # systemd units & zenohd config for Raspberry Pi 4/5
│   └── tests/                  # Server & protocol integration tests
└── docs/
    ├── VISION.md
    ├── SYSTEM_DESIGN.md
    ├── ARCHITECTURE.md         # Updated as each phase lands
    ├── HARDWARE_PLAN.md
    ├── WIRING.md
    └── adr/
```

*Note on simulation:* In line with [VISION.md](./VISION.md), no custom 2D/3D
physics simulator will be built. A lightweight software mock speaking Zenoh +
Protobuf may be kept strictly for automated CI/server validation and retired if
redundant.

---

## 9. Phased implementation roadmap (breadboard-first)

To avoid debugging unproven wiring, new protocols/RTOS code, and physical
motion hazards at the same time, implementation is staged **one variable at a
time**, starting from a stationary wired breadboard with zero motion.

### Phase 1 — Static breadboard and pipeline bring-up (no motion)

At this stage all electronics live on a stationary bench/breadboard with
**motors physically disconnected** (or unpowered), Debug Probe (SWD + UART0)
connected, and easy access for multimeter/logic-analyzer checks.

- **Stage 1A — Physical wiring, electrical, and dev-pipeline proof (existing
  stack):**
  - Wire and electrically verify power rails, common grounds, level shifters /
    voltage dividers, 4x status LEDs, pause pushbutton, Zero transistor-driven
    buzzer, front/rear bumper switches, HC-SR04 range sensor, and I2C1 breakout
    sensors (IMU, INA260 voltage/current) on the breadboard.
  - Prove the end-to-end developer workflow using the known-good prototype
    software: build/flash Pico via SWD, inspect UART0 debug logs, run Zero
    `systemd` service over `/dev/serial0`, and observe live button, bumper,
    range, buzzer, and LED interactions in the server dashboard.
  - *Exit criterion:* Every non-motor breadboard circuit and the PC → Zero →
    Pico flash/deploy/debug pipeline are verified hardware-good.

- **Stage 1B — Static software backbone upgrade (still on breadboard, no
  motion):**
  - Introduce `proto/redbot/v1/` schemas and CI code generation for Python and
    C++.
  - Create the `pico2_controller` **FreeRTOS** target (supporting both
    `pico2` and `pico2_w`) and migrate UART1 (`GP8/GP9`) to **460800-baud COBS
    + CRC16** binary framing inside `redbot_firmware_core`.
  - Add I2C1 IMU and INA260 telemetry on the Pico, plus PIO encoder
    counting verified by turning an unmounted encoder shaft by hand.
  - Stand up `zenohd` + Zenoh/Protobuf transport between `redbot-daemon` (with
    `robot.toml` capability reporting) and `redbot-server` (with WebSocket UI
    updates).
  - *Exit criterion:* 50–100 Hz binary UART + Zenoh/Protobuf telemetry, LED
    control, CRC/reconnect fault recovery, and FreeRTOS task health run cleanly
    for hours on the static breadboard.

### Phase 2 — Benchtop actuation, PIO encoders, and hard safety (wheels raised)

With wiring and the FreeRTOS + COBS + Zenoh stack already proven on the bench,
energize the drive subsystem on blocks with **wheels off the ground**.

- Wire the production motor driver, independent hardware E-stop, drive motors,
  and wheel encoders; verify motor supply fusing and INA260 current sensing.
- Validate open-loop motor direction, 800 ms watchdog stop, pause button,
  directional bumper clamps (front blocks forward, rear blocks reverse), and
  undervoltage/overcurrent fault latching.
- Measure encoder counts per wheel revolution via PIO and tune 100 Hz
  closed-loop wheel velocity PID across low-to-nominal `rad/s` targets.
- *Exit criterion:* Calibrated closed-loop wheel speed control and all Pico
  hard safety reflexes are verified on raised wheels.

### Phase 3 — First mobile robot, arbitration, and onboard kids' sandbox

Move from the bench onto **Chassis #1** for indoor floor operation.

- Mount electronics securely on Robot #1 (including optional Zero I2S Class-D
  amp + mini speaker and Zero-to-Pico SWD OTA lines); measure and record
  `wheel_radius_m`, `track_width_m`, and battery `reserve_mv` in
  `/etc/redbot-swarm/robot.toml`; validate straight-line and turn accuracy at
  low speed.
- Split `redbot-daemon` and `redbot-sandbox` over local `127.0.0.1` Zenoh;
  implement the priority Motion Arbitrator (`Freeze > Teleop > Nav > Sandbox`),
  predictive front-range speed limiter, and **soft battery reserve** behavior.
- Implement the synchronous `redbot_sdk` for kids (including speaker/buzzer
  audio helpers), dashboard teleop controls, script start/stop controls, live
  `stdout`/`stderr` log view, and offline task/script continuity
  ([ADR-0008](./adr/0008-continue-autonomous-tasks-during-pc-disconnection.md)).
- *Exit criterion:* Kids can write and run an onboard Python behavior on Robot
  #1 safely indoors, with instant stop/override, collision guardrails, and
  graceful low-battery reserve handling.

### Phase 4 — Multi-robot fleet, RPi 4/5 server, MCAP, OTA, and fleet web sandbox

Scale out from one robot to a coordinated indoor fleet.

- Package `zenohd`, `redbot-server`, and the rolling **MCAP Flight Recorder &
  Replayer** for headless 24/7 operation on a **Raspberry Pi 4 or 5** (`systemd`
  deployment).
- Enable **Zero-to-Pico SWD OTA firmware flashing**, host OTA rollouts, and the
  one-click **Pre-Flight Self-Test** before scaling hardware from 1 robot to
  Robots #2..N (using non-wireless **Pico 2** where appropriate and varying
  optional sensors/audio per robot's `robot.toml`).
- Implement C++ `redbot-localization` (wheel + IMU EKF odometry) and 2D LiDAR /
  SLAM (onboard C++ + optional Fleet Server global map fusion), live 2D map UI,
  and JSON robot-to-robot messaging (`swarm/comms/...`, `inbox`).
- Add the server-hosted **Fleet Python Sandbox** (`redbot_sdk.Fleet` +
  browser-rendered custom web GUIs) and initial rule/state-machine
  **Coordinator** framework (`server/coordinators/`).
- *Exit criterion:* Multiple heterogeneous robots localize, share messages, and
  respond safely to both kids' browser-GUI Python apps and server-dispatched
  Coordinator missions monitored on a live 2D map.

### Phase 5 — Vision, onboard voice, Coordinator autonomy, and ROS 2 bridges

Layer advanced perception, goal-driven multi-agent orchestration, and external
ecosystem bridges onto the stable fleet.

- Implement `redbot-vision` (camera + C++ lightweight detection / JPEG offload)
  and `redbot-voice` (onboard Zero 2 W microphone + wake-word / voice command
  pipeline).
- Build capability-aware and voice/AI-driven **Coordinator** agents that fuse
  live fleet perceptions, map state, and user goals into cooperative behaviors
  across up to 8 robots.
- Add optional Fleet Server / LAN worker inference offload and
  `redbot-ros2-bridge` for experimenting with RViz2, Foxglove, and Nav2.
