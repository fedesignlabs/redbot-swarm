# Project Vision: RedBot Swarm

This document defines the long-term vision, guiding principles, and scope
boundaries for RedBot Swarm. For the current implemented system, see
[ARCHITECTURE.md](./ARCHITECTURE.md).

## Vision statement

**RedBot Swarm** is a low-power, extensible indoor multi-robot platform (1 to 8
physical robots) built for two complementary goals:

1. **Hands-on robotics and systems R&D:** A modular testbed for experimenting
   with localization, navigation, computer vision, speech recognition, and
   autonomous multi-agent behaviors—including server-side **Coordinator** agents
   that orchestrate the fleet toward high-level goals—while serving as a
   practical vehicle to learn embedded and robotics technologies (**Zenoh,
   MCAP, ROS 2, FreeRTOS/Zephyr, and embedded C/C++**).
2. **Kid-friendly Python sandbox (onboard and fleet-wide):** A safe,
   approachable environment where kids can write high-level Python scripts—both
   reactive behaviors that run directly onboard individual robots and
   fleet-level apps on the Fleet Server that interact with live robot data,
   render custom web-based GUIs, and command multiple robots—protected at all
   times by unbypassable onboard safety reflexes.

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
    camera, 2D LiDAR, microphone, I2S mini speaker, buzzer, servo/gripper). See
    [HARDWARE_PLAN.md](./HARDWARE_PLAN.md).
- **Fleet Server hardware:** Runs on a developer PC initially and is designed
  to migrate cleanly to an **always-on dedicated Raspberry Pi 4 or Pi 5** on
  the local LAN.

## Core guiding principles

### 1. Low-power onboard compute with optional Fleet Server offload

- Robots remain low-power and battery-friendly: do not upgrade robot hosts to
  high-draw SBCs (such as Raspberry Pi 4/5).
- Per-robot reactive behaviors and local task execution run in Python on the
  Zero 2 W; compute-sensitive onboard algorithms (filtering,
  odometry/localization, wake-word/audio front-ends, lightweight perception) are
  implemented in **C/C++** to stay efficient within 512 MB RAM.
- Fleet-wide and heavier workloads—such as autonomous **Coordinator** agents,
  fleet sandbox scripts with web-based GUIs, larger vision/speech models, or
  multi-robot global map fusion—run over the LAN on the **Fleet Server** (sized
  for an RPi 4/5 or LAN host) while closed-loop control and safety remain
  strictly onboard.

### 2. Two-tier developer experience with unbypassable safety

- **Top tier (Kids, custom web apps, and rapid prototyping):** Clean, symmetric
  Python SDK (`move`, `turn`, `read_sensors`, `set_leds`, `send_message`,
  `assign_task`) that hides UART framing, wheel kinematics, and middleware
  details across two complementary execution modes:
  - **Onboard behavior sandbox (Zero 2 W):** Fast single-robot sensor-to-action
    loops that continue operating even if server Wi-Fi drops.
  - **Fleet sandbox with web-based GUI (Fleet Server):** Server-hosted Python
    scripts that subscribe to live telemetry across any or all robots, output
    custom browser-based GUIs (buttons, gauges, plots, game scoreboards) that
    work from any LAN browser even when the Fleet Server runs headless on an
    RPi 4/5, and send tasks or bounded commands to the robots.
- **Bottom tier (Safety reflexes & battery protection):** Firmware- and
  host-enforced guardrails—stale-command motor watchdogs
  ([ADR-0003](./adr/0003-stop-motors-on-stale-commands.md)), active bumper
  stop/back-off reflexes, minimum-range speed limiting, speed caps for
  sandboxed commands, strict operator stop/teleop preemption, two-stage battery
  protection (a **soft battery reserve threshold** that sheds non-essential work
  and parks/returns the robot before hitting the Pico's hard undervoltage
  cutoff), and an independent hardware emergency stop—cannot be bypassed by
  onboard scripts, fleet sandbox apps, or Coordinator agents.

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

### 4. Pragmatic fleet coordination, Coordinator agents, and low-friction ops

- **Fleet Server online:** The Fleet Server (`server/`, running on a PC or
  always-on RPi 4/5) acts as the fleet control plane
  ([ADR-0007](./adr/0007-use-pc-as-fleet-control-plane.md)) and central Zenoh
  router—providing operator supervision, a live map/dashboard, manual
  teleoperation fallback, multi-robot mission coordination, fleet sandbox web
  apps, rolling **"black box" MCAP flight recording and deterministic replay**,
  and robot-to-robot message routing.
- **Low-friction fleet lifecycle (1 to 8 robots):** Operating 8 robots must stay
  nearly as effortless as operating 1—supported by server-driven **fleet
  provisioning, over-the-air host and Zero-to-Pico firmware updates**, and
  one-click **pre-flight self-tests** (verifying battery reserve, sensor
  liveness, and drive health before a run).
- **Autonomous Coordinator agents:** Pluggable server-side **Coordinator**
  agents observe live fleet telemetry, shared maps, and per-robot capabilities,
  and autonomously send task requests or bounded commands to robots in pursuit
  of a higher-level user goal (from game rules and multi-room coverage to
  voice- or AI-directed missions). Coordinators operate strictly from the
  control-plane "sideline"—never driving raw wheel-control loops or overriding
  operator stop/teleop.
- **Fleet Server disconnected:** Robots avoid power-hungry, high-complexity
  distributed consensus and continuous Wi-Fi multicast scouting. If the server
  connection drops, server-hosted Coordinators and fleet sandbox apps pause
  multi-robot directives (and any live-streamed sandbox velocity commands expire
  cleanly via onboard TTLs), while each robot continues or safely completes its
  own accepted local task or onboard behavior per
  [ADR-0008](./adr/0008-continue-autonomous-tasks-during-pc-disconnection.md)
  and reconciles state upon reconnecting.

### 5. Capability-driven heterogeneity and tiered navigation

- Not all robots carry identical sensors or actuators. Each robot declares its
  installed hardware capabilities (`encoders`, `imu`, `range`, `camera`,
  `lidar`, `mic`, `speaker`, `buzzer`, `gripper`, etc.).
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
  itself) so engineering effort stays focused on physical robots—relying instead
  on **MCAP flight recording and deterministic telemetry replay** for offline
  debugging and algorithm iteration.
- **No PC-less distributed swarm consensus** or continuous multicast peer
  discovery that increases complexity and idle battery drain.
- **No outdoor or rough-terrain requirements,** and no mandatory custom chassis
  redesigns unless a specific experiment justifies the mechanical work.
- **No cloud dependency or direct internet exposure:** Operate on a trusted
  local indoor LAN (or private VPN if remote access is ever needed).

## Evolution horizons

1. **Horizon 1 — Safe, closed-loop base robot and onboard kids' sandbox:**
   Quadrature wheel encoders + PID speed control, active bumper/range safety
   reflexes, two-stage battery monitoring (soft reserve + hard cutoff), onboard
   task execution, optional Zero I2S mini speaker audio, and the initial onboard
   Python behavior API.
2. **Horizon 2 — RTOS firmware, Zenoh bus, flight recorder, and Fleet Server:**
   Migrate Pico 2 / 2 W firmware onto FreeRTOS or Zephyr behind the portable C
   core; introduce Zenoh (`swarm/robot/{id}/...`), rolling **MCAP flight
   recording/replay**, **Zero-to-Pico OTA flashing**, and pre-flight self-tests;
   package the Fleet Server for always-on deployment on a Raspberry Pi 4/5.
3. **Horizon 3 — Odometry, indoor mapping, capability discovery, and fleet web
   sandbox:** Wheel + IMU odometry, C/C++ localization/SLAM modules (with
   optional Fleet Server map fusion), live 2D map + teleop dashboard,
   heterogeneous capability reporting, and the server-hosted **Fleet Python
   sandbox** allowing kids to build custom browser-based GUIs that monitor and
   command multiple robots.
4. **Horizon 4 — Perception, onboard voice, and Coordinator-driven multi-agent
   autonomy:** Lightweight vision and onboard voice-command pipelines,
   autonomous server-side **Coordinator** agents translating high-level user
   goals into cooperative multi-robot behaviors across up to 8 robots, and
   optional ROS 2 bridging.
