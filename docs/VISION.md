# Project Vision: RedBot Swarm

This document defines the long-term vision, guiding principles, and scope
boundaries for RedBot Swarm. For the current implemented system, see
[ARCHITECTURE.md](./ARCHITECTURE.md).

## Vision statement

**RedBot Swarm** is a low-power, extensible indoor multi-robot platform (1 to 8
physical robots) built for two complementary goals:

1. **Hands-on robotics and systems R&D:** A modular testbed for experimenting
   with localization, navigation, computer vision, speech recognition, and
   autonomous multi-agent behaviors—while serving as a practical vehicle to
   learn embedded and robotics technologies (**Zenoh, ROS 2, FreeRTOS/Zephyr,
   and embedded C/C++**).
2. **Kid-friendly Python sandbox:** A safe, approachable environment where kids
   can write high-level Python behaviors that run directly onboard real robots,
   protected by unbypassable onboard safety reflexes.

## Target operating profile

- **Environment:** Single-level indoor home or office floors.
- **Fleet scale:** Up to **8 physical robots** operating individually or
  cooperatively.
- **Robot hardware envelope:** Compact, low-cost 2WD differential-drive chassis
  (SparkFun RedBot class) sharing a low-power dual-processor stack:
  - **Onboard host:** **Raspberry Pi Zero 2 W** (with original Zero W supported
    only for interim bring-up per [ADR-0005](./adr/0005-use-zero-w-as-interim-host.md)).
  - **Real-time I/O controller:** **Raspberry Pi Pico 2 (RP2350)**—preferring
    the cheaper, lower-power non-wireless **Pico 2** where Pico-side Wi-Fi/BLE
    is unused, while maintaining full firmware compatibility with existing
    **Pico 2 W** boards.
  - **Heterogeneous expansion:** Extended selectively per robot over time with
    modular sensors and actuators (wheel encoders, IMU, ultrasonic/ToF range,
    camera, 2D LiDAR, microphone, buzzer, servo/gripper). See
    [HARDWARE_PLAN.md](./HARDWARE_PLAN.md).
- **Fleet Server hardware:** Runs on a developer PC initially and is designed
  to migrate cleanly to an **always-on dedicated Raspberry Pi 4 or Pi 5** on
  the local LAN.

## Core guiding principles

### 1. Low-power onboard compute with optional Fleet Server offload

- Robots remain low-power and battery-friendly: do not upgrade robot hosts to
  high-draw SBCs (such as Raspberry Pi 4/5).
- High-level orchestration and user scripts run in Python on the Zero 2 W;
  compute-sensitive onboard algorithms (filtering, odometry/localization,
  wake-word/audio front-ends, lightweight perception) are implemented in
  **C/C++** to stay efficient within 512 MB RAM.
- Heavier workloads—such as larger vision/speech models or multi-robot global
  map fusion—can optionally offload over the LAN to the **Fleet Server** (sized
  for an RPi 4/5 or LAN host) while closed-loop control and safety remain
  strictly onboard.

### 2. Two-tier developer experience with unbypassable safety

- **Top tier (Kids and rapid prototyping):** Clean onboard Python behavior API
  (`move`, `turn`, `read_sensors`, `set_leds`, `send_message`) that hides UART
  framing, wheel kinematics, and middleware details.
- **Bottom tier (Safety reflexes):** Firmware- and host-enforced guardrails—
  stale-command motor watchdogs
  ([ADR-0003](./adr/0003-stop-motors-on-stale-commands.md)), active bumper
  stop/back-off reflexes, minimum-range speed limiting, speed caps for
  sandboxed scripts, battery undervoltage protection, and an independent
  hardware emergency stop—cannot be bypassed by user scripts.

### 3. Layered, industry-aligned technology stack

- **Real-time I/O tier (`firmware/` on Pico 2 / Pico 2 W):** Keep core control,
  safety, and sensor conversion logic in portable, OS-agnostic C while evolving
  the target runtime from bare-metal Pico SDK toward **FreeRTOS or Zephyr** for
  deterministic multi-rate loops (encoders/PID, IMU, range/bumpers, UART).
- **Onboard host tier (`host/` on Zero 2 W):** Lightweight Python runtime
  paired with native C/C++ extensions or processes where throughput or latency
  matters, including optional onboard microphone capture for direct-to-robot
  voice commands.
- **Communication fabric:** Evolve from MVP HTTP polling
  ([ADR-0009](./adr/0009-use-http-polling-for-server-mvp.md)) to **Zenoh**,
  building directly on the existing `swarm/robot/{robot_id}/...` key hierarchy
  ([ADR-0004](./adr/0004-use-robot-scoped-command-keys.md)). Zenoh enables
  low-overhead pub/sub telemetry, live teleoperation, and robot-to-robot
  messaging, and can bridge to **ROS 2** on the server or a workstation without
  running heavy ROS 2 stacks on the Zero 2 W.

### 4. Pragmatic fleet coordination and offline resilience

- **Fleet Server online:** The Fleet Server (`server/`, running on a PC or
  always-on RPi 4/5) acts as the fleet control plane
  ([ADR-0007](./adr/0007-use-pc-as-fleet-control-plane.md)) and central Zenoh
  router—providing operator supervision, a live map/dashboard, manual
  teleoperation fallback, multi-robot mission coordination, and robot-to-robot
  message routing.
- **Fleet Server disconnected:** Robots avoid power-hungry, high-complexity
  distributed consensus and continuous Wi-Fi multicast scouting. If the server
  connection drops, multi-robot coordination pauses cleanly while each robot
  continues or safely completes its own accepted local task per
  [ADR-0008](./adr/0008-continue-autonomous-tasks-during-pc-disconnection.md)
  and reconciles state upon reconnecting.

### 5. Capability-driven heterogeneity and tiered navigation

- Not all robots carry identical sensors or actuators. Each robot declares its
  installed hardware capabilities (`encoders`, `imu`, `range`, `camera`,
  `lidar`, `mic`, `gripper`, etc.).
- Spatial intelligence scales with a robot's capabilities:
  - **Tier 1 (Base robots):** Reactive obstacle avoidance combined with wheel
    and IMU odometry (no global map required).
  - **Tier 2 (Equipped robots / Server-assisted):** Multi-room indoor 2D
    mapping/SLAM and coordinate waypoint navigation.

## Explicit non-goals

- **No power-hungry onboard compute upgrades** (Pi 4/5, Jetson) on the robots
  themselves; higher-compute always-on workloads belong on the Fleet Server.
- **No heavy custom physics or 3D simulator:** Keep simulation minimal (strictly
  for software/protocol validation, or remove it if it no longer pays for
  itself) so engineering effort stays focused on physical robots.
- **No PC-less distributed swarm consensus** or continuous multicast peer
  discovery that increases complexity and idle battery drain.
- **No outdoor or rough-terrain requirements,** and no mandatory custom chassis
  redesigns unless a specific experiment justifies the mechanical work.
- **No cloud dependency or direct internet exposure:** Operate on a trusted
  local indoor LAN (or private VPN if remote access is ever needed).

## Evolution horizons

1. **Horizon 1 — Safe, closed-loop base robot and kids' sandbox:** Quadrature
   wheel encoders + PID speed control, active bumper/range safety reflexes,
   battery monitoring, onboard task execution, and the initial onboard Python
   behavior API.
2. **Horizon 2 — RTOS firmware, Zenoh bus, and always-on Fleet Server:**
   Migrate Pico 2 / 2 W firmware onto FreeRTOS or Zephyr behind the portable C
   core; introduce Zenoh (`swarm/robot/{id}/...`) for low-latency pub/sub,
   teleop, and robot-to-robot messaging; package the Fleet Server for always-on
   deployment on a Raspberry Pi 4/5.
3. **Horizon 3 — Odometry, indoor mapping, and capability discovery:** Wheel +
   IMU odometry, C/C++ localization/SLAM modules (with optional Fleet Server
   map fusion), live 2D map + teleop dashboard, and heterogeneous capability
   reporting.
4. **Horizon 4 — Perception, onboard voice, and multi-agent experiments:**
   Lightweight vision and onboard voice-command pipelines, cooperative
   multi-robot behaviors across up to 8 robots, and optional ROS 2 bridging.
