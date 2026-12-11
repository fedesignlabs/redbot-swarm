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
   router, operator web UI (live map, teleoperation, task/script console),
   durable fleet storage, and optional LAN compute offload workers.

```mermaid
flowchart TB
    subgraph EDGE["Operator & Tooling Edge"]
        browser["Operator Browser<br/>Fleet Status, 2D Map, Teleop, Script Console"]
        ros2["Optional ROS 2 Workstation<br/>(RViz2 / Foxglove / Nav2)"]
        pc_worker["Optional LAN Compute Worker<br/>(Heavy ML / SLAM Offload)"]
    end

    subgraph SERVER["Fleet Server (Dev PC -> Always-On Raspberry Pi 4 / 5)"]
        zenohd_srv["zenohd Router<br/>Unicast TCP/TLS + Token Auth"]
        web_srv["redbot-server (FastAPI + WebSocket)<br/>Fleet State Cache, Task & Script API"]
        srv_db[("SQLite<br/>Tasks, Saved Maps, Scripts, Logs")]
        srv_offload["Optional RPi Offload Services<br/>Global Map Merger / Speech & Vision"]
        ros_bridge["Optional redbot-ros2-bridge<br/>Protobuf <-> ROS 2 Topics"]

        zenohd_srv <--> web_srv
        web_srv <--> srv_db
        zenohd_srv <--> srv_offload
        zenohd_srv <-.-> ros_bridge
    end

    subgraph ROBOT["Robot 1..8 (Heterogeneous 2WD Indoor Platform)"]
        subgraph ZERO["Onboard Host: Raspberry Pi Zero 2 W"]
            zenoh_local["Local Zenoh Bus (127.0.0.1)<br/>Bridged Unicast to Fleet zenohd"]
            cfg[("/etc/redbot-swarm/robot.toml<br/>+ Local SQLite Task Store")]
            daemon["redbot-daemon<br/>UART Owner, Motion Arbitrator,<br/>Soft Safety, Process Supervisor"]
            cpp_loc["C++ Node: redbot-localization<br/>Wheel+IMU EKF / 2D LiDAR SLAM"]
            cpp_percept["C++ Nodes: redbot-vision / redbot-voice<br/>Camera & Onboard Mic (Capability-Gated)"]
            sandbox["Python Subprocess: redbot-sandbox<br/>Synchronous Kids SDK + User Script"]
            buzzer["BCM GPIO17 Buzzer"]

            cfg --> daemon
            daemon <--> zenoh_local
            cpp_loc <--> zenoh_local
            cpp_percept <--> zenoh_local
            sandbox <--> zenoh_local
            daemon --> buzzer
        end

        subgraph PICO["Real-Time Controller: Pico 2 / Pico 2 W (RP2350)"]
            rtos["FreeRTOS + Pico SDK + PIO"]
            core["redbot_firmware_core (OS-Agnostic C11)<br/>PID, Scaling, Watchdog, Hard Safety, COBS+CRC16"]
            io["Hardware Peripherals<br/>Motor Driver, PIO Encoders, I2C1 (IMU, INA226, PCA9685),<br/>Bumpers, Range, Pause Button, 4x LEDs"]
            estop["Independent Hardware E-Stop<br/>(Motor Supply / Driver Enable Cutoff)"]

            rtos --> core --> io
            estop -->|"Hardwired cutoff"| io
        end

        daemon <-->|"3.3 V UART1 @ 460800 8N1<br/>COBS + CRC16 Binary"| rtos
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
| Onboard host | Raspberry Pi Zero 2 W (512 MB RAM) | Python (`redbot-daemon`, `redbot_sdk`) + C/C++ capability nodes | Sole UART ownership, priority velocity arbitration, predictive range limiting, kinematics, local SQLite task persistence, onboard localization/vision/voice, isolated kids' script execution |
| Fleet Server | Dev PC initially; always-on Raspberry Pi 4 or 5 target | `zenohd` + Python (FastAPI, SQLite) + optional C++/Python workers | Fleet Zenoh routing, browser UI & live 2D map, teleoperation dispatch, multi-robot task coordination, robot-to-robot message routing, optional map/ML offload |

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

- **PIO Quadrature Encoders:** Left and right A/B quadrature channels are
  sampled inside RP2350 PIO state machines rather than GPIO interrupts. This
  guarantees zero missed ticks and deterministic CPU load at full motor RPM.
- **FreeRTOS Tasks:**

| Task | Rate / trigger | Priority | Responsibility |
| --- | --- | --- | --- |
| `MotorSafetyTask` | 100 Hz (`vTaskDelayUntil`) | Highest (4) | Latches PIO encoder counts, computes wheel velocities, evaluates hard safety state machine (watchdog, bumpers, pause button, power fault), runs left/right PID (or bench open-loop mode), writes 20 kHz motor PWM |
| `UartLinkTask` | DMA / IRQ notification | High (3) | Drains UART1 RX ring buffer, decodes COBS+CRC16 packets, updates command/config state, queues outbound telemetry frames on UART1 TX |
| `SensorBusTask` | 10–100 Hz | Medium (2) | Polls shared I2C1 (`GP26/GP27`: IMU @ 50–100 Hz, INA226 voltage/current @ 5 Hz, optional ToF), triggers HC-SR04 (`GP20/GP21` @ 10 Hz), debounces bumpers (`GP1/GP15`) and button (`GP14`) |
| `AuxOutputTask` | 20 Hz / event | Low (1) | Updates independent 4-channel status LEDs (`GP0, GP2, GP3, GP4`, plus local boot demo before first host command) and optional I2C PCA9685 servo channels |

---

## 3. Zero 2 W ↔ Pico 2 binary UART protocol

### 3.1 Physical and framing layer

- **Physical link:** 3.3 V UART1 (`Zero /dev/serial0` ↔ `Pico GP8 TX / GP9 RX`)
  at **460800 baud, 8N1**, common ground, no power rails crossed.
- **Framing:** `0x00`-delimited **Consistent Overhead Byte Stuffing (COBS)**
  frames. Because `0x00` never appears inside an encoded frame, either side
  resynchronizes immediately on the next `0x00` byte after a reset or cable
  glitch.
- **Decoded packet layout (little-endian, max 64 bytes encoded):**

```text
+--------------+---------+-------------+-------------------+------------------+
| msg_type: u8 | seq: u8 | pay_len: u8 | payload: 0..56 B  | crc16_ccitt: u16 |
+--------------+---------+-------------+-------------------+------------------+
```

- **Integrity and diagnostics:** Invalid COBS blocks, length mismatches, or bad
  CRC16 values are discarded without side effects; per-direction `crc_errors`
  and `seq_drops` counters are exposed in health telemetry.

### 3.2 Message catalogue

| ID | Name | Direction | Rate | Payload summary |
| --- | --- | --- | --- | --- |
| `0x01` | `CMD_HEARTBEAT` | Zero → Pico | 2 Hz | Host uptime, requested telemetry mask |
| `0x02` | `CMD_WHEEL_VEL` | Zero → Pico | 20–50 Hz | `left_rad_s (f32)`, `right_rad_s (f32)`, `control_mode (u8: disabled, open_loop_bench, closed_loop_pid)` — refreshes motor watchdog |
| `0x03` | `CMD_LEDS` | Zero → Pico | On change | `left_a, left_b, right_a, right_b (4x u8)` — independent of motor watchdog |
| `0x04` | `CMD_SERVO` | Zero → Pico | On change | `channel (u8)`, `pulse_us (u16)` |
| `0x05` | `CFG_DRIVE` | Zero → Pico | On connect | PID gains (`kp, ki, kd`), `ticks_per_rev`, `undervoltage_mv`, `overcurrent_ma`, `watchdog_ms` |
| `0x06` | `CMD_CLEAR_FAULT` | Zero → Pico | On demand | `fault_mask_to_clear (u16)` |
| `0x81` | `TEL_INFO_ACK` | Pico → Zero | Boot / ack | Protocol version, firmware git hash, detected I2C devices bitmask, acked `seq` |
| `0x82` | `TEL_ODOM_RAW` | Pico → Zero | 50 Hz | `dt_us (u32)`, `left_ticks (i32)`, `right_ticks (i32)`, `left_rad_s (f32)`, `right_rad_s (f32)` |
| `0x83` | `TEL_IMU` | Pico → Zero | 50–100 Hz | `timestamp_us (u32)`, `accel_xyz_mg (3x i16)`, `gyro_xyz_mdps (3x i16)` |
| `0x84` | `TEL_SAFETY_IO` | Pico → Zero | 10 Hz + edge | `bumper_mask (u8)`, `button_pressed (u8)`, `button_count (u16)`, `motor_paused (u8)`, `fault_mask (u16)` |
| `0x85` | `TEL_RANGE` | Pico → Zero | 10 Hz | `front_status (u8)`, `front_mm (u16)`, `aux_tof_mm (u16)` |
| `0x86` | `TEL_POWER_DIAG` | Pico → Zero | 5 Hz | `bus_mv (u16)`, `current_ma (i16)`, `rx_crc_errors (u16)`, `rx_seq_drops (u16)` |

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
   - **Sandbox speed envelope:** Commands arriving on `cmd/vel/sandbox` are
     clamped to conservative configurable limits (for example `0.20 m/s` linear
     and `1.5 rad/s` angular).
   - **Predictive range limiter:** Scales down positive forward speed `v` as
     front range falls between `slowdown_range_m` and `stop_range_m`, stopping
     smoothly before physical bumper contact.

---

## 5. Onboard host design (`host/` on Raspberry Pi Zero 2 W)

### 5.1 Per-robot configuration and capability profile

Each robot owns an authoritative local configuration file at
`/etc/redbot-swarm/robot.toml` containing:

- **Identity & network:** `robot_id`, Fleet Server Zenoh endpoint, credentials
  path.
- **Calibrated geometry & drive:** `wheel_radius_m`, `track_width_m`,
  `encoder_cpr`, PID gains, motor polarity flags, sandbox speed caps.
- **Installed capabilities:** Boolean/device sections for `encoders`, `imu`,
  `power_monitor`, `range_front`, `lidar_2d`, `camera`, `mic`, `buzzer`, and
  `servo_gripper`.

On startup (and whenever reconnecting), `redbot-daemon` publishes this
`RobotInfo` manifest as a retained/queried Zenoh resource so the Fleet Server
UI, task scheduler, and kids' SDK automatically adapt to what each of the 1–8
robots physically supports.

### 5.2 Multi-process isolation over local Zenoh

To stay well inside the Zero 2 W's 512 MB RAM and 4x Cortex-A53 cores while
isolating experimental C/C++ code and kids' scripts from hardware ownership:

1. **Local Zenoh IPC + Uplink Router:** A lightweight local Zenoh endpoint on
   `127.0.0.1` connects onboard processes with sub-millisecond overhead and
   maintains a single outbound authenticated unicast TCP/TLS uplink to the
   Fleet Server's `zenohd`. If Wi-Fi to the Fleet Server drops, **all onboard
   inter-process communication keeps running uninterrupted**.
2. **`redbot-daemon` (`systemd` core service):**
   - Sole owner of `/dev/serial0` (Pico UART) and Zero GPIO (`GPIO17` buzzer).
   - Runs the Motion Arbitrator, kinematics, telemetry publisher, local SQLite
     task store (`~/.redbot-swarm/<robot-id>.sqlite3`), and child-process
     supervisor for capability nodes and `redbot-sandbox`.
3. **Capability-gated native C/C++ nodes:**
   - `redbot-localization`: Fuses 50 Hz `TEL_ODOM_RAW` and `TEL_IMU` in a 2D
     pose EKF (`x, y, theta, v, w`); when `lidar_2d` is present, runs
     lightweight C++ scan matching / occupancy mapping.
   - `redbot-vision`: Captures camera frames via `libcamera`/V4L2, runs
     lightweight C++ detectors (e.g., AprilTags, color/object detection via
     quantized NCNN/TFLite), and optionally publishes throttled JPEG frames for
     operator view or server offload.
   - `redbot-voice`: Captures audio from an onboard USB/I2S microphone on the
     Zero 2 W, runs C++ voice-activity / wake-word detection, and either
     decodes short commands locally or streams short Opus/PCM utterances to the
     Fleet Server.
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
| `swarm/robot/{id}/sensor/camera/jpeg` | Pub | `image/jpeg` | 2–10 Hz (drop-oldest) | Compressed camera frames |
| `swarm/robot/{id}/sensor/audio/utterance` | Pub | `audio/opus` | Event-driven | Segmented voice command audio for offload |
| `swarm/robot/{id}/cmd/vel/{source}` | Pub | Protobuf | 10–20 Hz | Velocity command where `{source}` is `teleop`, `nav`, or `sandbox` |
| `swarm/robot/{id}/cmd/freeze` | Pub + Queryable | Protobuf | Event (reliable) | Soft E-stop latch / release |
| `swarm/robot/{id}/cmd/{leds\|buzzer\|servo}` | Pub | Protobuf | Event (reliable) | Non-drive actuator targets |
| `swarm/robot/{id}/task/rpc` | Queryable | Protobuf | RPC (reliable) | Assign, cancel, or query durable tasks on the robot |
| `swarm/robot/{id}/task/status` | Pub | Protobuf | Event (reliable) | `accepted`, `running`, `completed`, `failed` transitions |
| `swarm/robot/{id}/sandbox/rpc` | Queryable | Protobuf | RPC (reliable) | Deploy, start, or stop kids' Python script |
| `swarm/robot/{id}/sandbox/logs` | Pub | `text/plain` / JSON | Stream | Live `stdout`/`stderr` from `redbot-sandbox` |
| `swarm/comms/{channel}` | Pub | JSON | Event | Broadcast/group robot-to-robot messages |
| `swarm/robot/{id}/inbox` | Pub | JSON | Event | Direct unicast message to robot `{id}` |
| `swarm/map/global` | Pub + Queryable | Protobuf | 0.5–2 Hz | Occupancy grid / landmarks fused by Fleet Server |

### 6.4 Disconnection behavior ([ADR-0008](./adr/0008-continue-autonomous-tasks-during-pc-disconnection.md))

- **Autonomous single-robot tasks & kids' scripts:** Continue locally on the
  Zero 2 W using `127.0.0.1` Zenoh + local SQLite; task status reconciles when
  the uplink to `zenohd` reconnects.
- **Multi-robot coordinated tasks:** Pause cleanly and transition to safe hold
  if the Fleet Server disconnects, avoiding distributed split-brain logic.
- **Live teleoperation (`cmd/vel/teleop`):** Expires automatically after 300 ms
  without fresh frames, stopping the robot safely.

---

## 7. Fleet Server design (`server/` on PC → Raspberry Pi 4 / 5)

### 7.1 Components

1. **`zenohd`:** Official lightweight Rust Zenoh router daemon configured for
   unicast TCP/TLS and authentication.
2. **`redbot-server` (FastAPI + WebSocket + SQLite):**
   - Subscribes to `swarm/**` via the Python Zenoh client.
   - Maintains an in-memory live state projection (distinguishing `online` vs.
     `stale` robots) backed by SQLite for tasks, saved scripts, and maps.
   - Serves the browser UI over HTTP/HTTPS and pushes live state, 2D map poses,
     sensor widgets, and script logs over a multiplexed WebSocket.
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

### 7.2 Deployment target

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
│   ├── src/redbot_sdk/         # Kids' synchronous Python SDK + sandbox runner
│   ├── cpp/                    # Native C/C++ nodes (localization, SLAM, vision, voice)
│   └── tests/                  # Host & SDK unit/integration tests
├── server/
│   ├── src/redbot_swarm_server/# FastAPI + WebSocket + Zenoh bridge + SQLite + web UI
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
    sensors (IMU, INA226 voltage/current) on the breadboard.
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
  - Add I2C1 IMU and INA226 telemetry tasks on the Pico, plus PIO encoder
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
  and wheel encoders; verify motor supply fusing and INA226 current sensing.
- Validate open-loop motor direction, 800 ms watchdog stop, pause button,
  directional bumper clamps (front blocks forward, rear blocks reverse), and
  undervoltage/overcurrent fault latching.
- Measure encoder counts per wheel revolution via PIO and tune 100 Hz
  closed-loop wheel velocity PID across low-to-nominal `rad/s` targets.
- *Exit criterion:* Calibrated closed-loop wheel speed control and all Pico
  hard safety reflexes are verified on raised wheels.

### Phase 3 — First mobile robot, arbitration, and kids' Python sandbox

Move from the bench onto **Chassis #1** for indoor floor operation.

- Mount electronics securely on Robot #1; measure and record `wheel_radius_m`
  and `track_width_m` in `/etc/redbot-swarm/robot.toml`; validate straight-line
  and turn accuracy at low speed.
- Split `redbot-daemon` and `redbot-sandbox` over local `127.0.0.1` Zenoh;
  implement the priority Motion Arbitrator (`Freeze > Teleop > Nav > Sandbox`)
  and predictive front-range speed limiter.
- Implement the synchronous `redbot_sdk` for kids, dashboard teleop controls,
  script start/stop controls, live `stdout`/`stderr` log view, and offline
  task/script continuity ([ADR-0008](./adr/0008-continue-autonomous-tasks-during-pc-disconnection.md)).
- *Exit criterion:* Kids can write and run an onboard Python behavior on Robot
  #1 safely indoors, with instant stop/override and collision guardrails.

### Phase 4 — Multi-robot fleet, always-on RPi 4/5 server, and mapping

Scale out from one robot to a coordinated indoor fleet.

- Package `zenohd` and `redbot-server` for headless 24/7 operation on a
  **Raspberry Pi 4 or 5** (`systemd` deployment).
- Build Robots #2..N (using non-wireless **Pico 2** where appropriate and
  varying optional sensors per robot's `robot.toml`).
- Implement C++ `redbot-localization` (wheel + IMU EKF odometry) and 2D LiDAR /
  SLAM (onboard C++ + optional Fleet Server global map fusion), live 2D map UI,
  and JSON robot-to-robot messaging (`swarm/comms/...`, `inbox`).
- *Exit criterion:* Multiple heterogeneous robots localize, share messages, and
  execute server-dispatched missions monitored on a live 2D map.

### Phase 5 — Vision, onboard voice, and ROS 2 ecosystem experiments

Layer advanced perception and external ecosystem bridges onto the stable fleet.

- Implement `redbot-vision` (camera + C++ lightweight detection / JPEG offload)
  and `redbot-voice` (onboard Zero 2 W microphone + wake-word / voice command
  pipeline).
- Add optional Fleet Server / LAN worker inference offload and
  `redbot-ros2-bridge` for experimenting with RViz2, Foxglove, and Nav2 across
  up to 8 robots.
