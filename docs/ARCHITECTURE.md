# Architecture

This document describes the **currently implemented** system. For the long-term
project goals and target architecture, see [VISION.md](./VISION.md) and
[SYSTEM_DESIGN.md](./SYSTEM_DESIGN.md).

## First milestone

Build a differential-drive robot system with a clear boundary between PC-side
fleet supervision, onboard task and motion control, and hardware I/O. Use
robot-scoped commands and state from the beginning so fleet support does not
require redesigning the interfaces.

```mermaid
flowchart TB
    operator["Operator browser"]
    simulator["Simulator"]

    subgraph pc["PC / server"]
        direction LR
        api["FastAPI dashboard<br/>+ admin REST API"]
        bridge["ServerBus<br/>Zenoh bridge"]
        serverdb[("SQLite<br/>tasks + latest state")]
        router["zenohd<br/>loopback only"]
        api --> serverdb
        bridge <--> router
    end

    subgraph robot["Robot: robot-01"]
        direction LR

        subgraph zero["Raspberry Pi Zero W / Zero 2 W"]
            direction TB
            supervisor["systemd<br/>redbot-agent.service"]
            tunnel["systemd SSH tunnel<br/>dedicated key"]
            zero_agent["redbot-agent<br/>Zenoh + 50 Hz UART"]
            agentdb[("Local SQLite<br/>accepted task")]
            buzzer["Active buzzer<br/>BCM GPIO17"]
            camera["Camera Module v2.1<br/>CSI, opt-in preview"]
            mics["Two I2S microphones<br/>levels + live audio"]
            speaker["I2S speaker<br/>announcements + talk"]
            zero_agent --> speaker
            supervisor -->|"starts / restarts"| zero_agent
            mics -->|"capture thread (capability-gated)"| zero_agent
            zero_agent -->|"persist task"| agentdb
            zero_agent -->|"Pico button state"| buzzer
            zero_agent -->|"capture thread (capability-gated)"| camera
            zero_agent <--> tunnel
        end

        subgraph pico["Pico 2 / 2 W bench controller"]
            direction TB
            pico_fw["FreeRTOS bench firmware<br/>binary UART + snapshots"]
            leds["Four LEDs"]
            range_sensor["HC-SR04<br/>front range"]
            drop_off["Front drop-off<br/>MCP23017 GP26/GP27"]
            button["GP14 button"]
            bumpers["Front/rear bumpers<br/>GP1 / GP15"]
            pico_fw --> leds
            range_sensor -->|"GP20 TRIG / GP21 ECHO<br/>(level shifted)"| pico_fw
            drop_off --> pico_fw
            button --> pico_fw
            bumpers --> pico_fw
        end

        zero_agent <-->|"UART1: LED and wheel commands;<br/>50 Hz sensor snapshots"| pico_fw
    end

    operator -->|"HTML / REST"| api
    simulator <--> router
    tunnel <--> router
```

The Zero owns robot-to-server communication, local task persistence, UART
coordination, and the button-driven buzzer. The Pico bench controller owns LED
and guarded open-loop motor output, plus button, bumper, range, and drop-off sampling.
The server stores each robot's latest reported state and task queue.

Zenoh with Protobuf is the only robot-to-server transport. The server bridge
and simulator use a loopback-only router; remote Zero traffic reaches it
through a supervised SSH tunnel. HTTP and authenticated WebSockets are
reserved for dashboard and administrative operations. The Zero carries no
server URL or bearer token. See [BUS.md](BUS.md) for deployment and acceptance.

The Zero 2 W remains the intended host target. The original Zero W is an
interim development option if it can run an ARMv6-compatible 32-bit OS and
Python 3.11 or newer. Its ARMv6 runtime and performance may limit future
transport dependencies or command rates, so validate those on the Zero W
before relying on it for the complete robot. See
[ADR-0005](adr/0005-use-zero-w-as-interim-host.md).

### PC server and fleet supervision

The PC server in `server/` provides the FastAPI dashboard and administrative
API, persists task and robot state in SQLite, and includes a simulated robot.
Its `ServerBus` bridge is mandatory and communicates with the loopback-only
Zenoh router. The simulator also uses Zenoh. `REDBOT_ZENOH_ENDPOINT` selects
the router endpoint and defaults to `tcp/127.0.0.1:7447`.

The opt-in range-to-LED director runs in the server process, consumes one
robot's Zenoh bench snapshots, and publishes persisted LED targets through the
server bridge. The authenticated dashboard can start or stop it and select
supported robot tasks; the director owns the selected robot's LEDs until
stopped. See [BUS.md](BUS.md#range-to-led-director-experiment) for the
mapping, freshness handling, and measurement limits.

The Zero agent in `host/src/redbot_swarm/agent.py` uses Zenoh for state,
capability announcements, LED commands, task polling/status, and — when the
robot reports the `camera` capability — preview commands and JPEG frames. It
persists the accepted task in local SQLite. The agent requires `REDBOT_ROBOT_CONFIG`
and a binary UART device; there is no HTTP transport, bearer token, UART-mode
selector, or telemetry opt-in. The 460800-baud link publishes Pico snapshots
at 50 Hz while range measurements remain 10 Hz. The agent reports the
button, bumper, front-range, and front drop-off state, and drives the Zero
GPIO17 buzzer from the Pico button. It derives robot health from the Pico's
once-per-second FreeRTOS task-health report and both ends' UART error
counters, and announces the Zero host, Pico firmware, and Pico board versions
in `RobotInfo`. Motor execution is opt-in via `drive_open_loop`, `front_range`,
`front_drop_off`, and a measured wheel radius. The only supported task is
`forward_until_obstacle`; live dashboard teleoperation also uses the opt-in
drive path. Both are open-loop and provide no measured motion feedback, so
wheel-speed telemetry remains `unknown`.

The deployed Zero runs `redbot-agent.service` alongside the supervised
`redbot-zenoh-tunnel@<user>.service`. The tunnel uses a dedicated forwarding
key and loopback-only SSH port forward; no HTTP bearer token is installed on
the robot. The accepted-task database is stored under the service user's home
directory. The PC server and router are started in the server environment and
must remain available for robot traffic.

The Zero executes the bounded forward task locally and the PC server is not
part of its time-critical motor-control loop. Losing the PC connection alone
does not cancel the task: the Zero continues within its local safety and
duration limits, retains task state, and reconciles status after reconnecting.
A cancellation submitted while disconnected takes effect when the Zero
reconnects. This applies to autonomous tasks, not the live teleoperation mode
whose commands expire when the stream stops.

The dashboard/admin API binds to localhost by default. LAN binding requires a
server bearer token; it protects HTTP and WebSocket administration, not Zenoh.
Robot traffic is secured by the dedicated SSH tunnel and the router must not be
exposed directly to the LAN. Do not port-forward the server. Button, bumper,
HC-SR04, and front drop-off telemetry, raw encoder counts, and button-driven
buzzer output are supported; encoder-based speed control and broader
navigation tasks remain unimplemented.
Supported task types and fields depend on the robot's eventual sensors and
localization support.

The binary bench controller keeps motor outputs low at startup and after its
800 ms watchdog expires; it supports explicitly requested open-loop bench
wheel targets. The Zero agent sends them for the opt-in
`forward_until_obstacle` task and live dashboard teleoperation. A Pico-side
range supervisor slows and stops
forward targets using fresh sensor data, without starting motion at boot. It
sends snapshots at 50 Hz and repeats
the latest 10 Hz range result with its age. See
[BUS.md](BUS.md) for deployment and acceptance.

### Software layers and processes

```mermaid
flowchart TB
    subgraph PC["PC"]
        browser["Browser dashboard"]
        routes["FastAPI admin API"]
        bridge["ServerBus"]
        db[("SQLite tasks + state")]
        router["zenohd<br/>127.0.0.1:7447"]
        browser --> routes --> db
        bridge <--> db
        bridge <--> router
    end

    subgraph ZERO["Zero host"]
        tunnel["systemd SSH tunnel"]
        loop["redbot-agent<br/>Zenoh + Protobuf"]
        localdb[("SQLite accepted task")]
        uart["PySerial<br/>binary UART 460800"]
        buzzer["GPIO17 buzzer"]
        loop <--> localdb
        loop <--> uart
        loop <--> tunnel
        uart --> buzzer
    end

    subgraph PICO["Pico 2 / 2 W bench firmware"]
        uart_rx["UART1 RX<br/>binary LED and wheel commands"]
        snapshot["50 Hz snapshots"]
        leds["Four LEDs"]
        range_sensor["HC-SR04<br/>GP20 TRIG / GP21 ECHO"]
        drop_off["MCP23017 cliff sensors<br/>I2C1 GP26/GP27"]
        button["Debounced GP14"]
        bumpers["Debounced GP1/GP15<br/>front/rear switches"]
        uart_rx --> leds
        range_sensor --> snapshot
        drop_off --> snapshot
        button --> snapshot
        bumpers --> snapshot
    end

    loop <--> router
    uart <--> uart_rx
    snapshot --> uart
```

The host package requires Zenoh, Protobuf, and PySerial; the optional `pi`
extra adds GPIO Zero and lgpio for the buzzer. `redbot-agent` is the sole owner
of `/dev/serial0`, forwards sensor state over Zenoh, and sends LED levels to
the Pico. `redbot-uart-test` is an isolated binary motor diagnostic;
`redbot-led-test` sets only the LED levels. Stop the agent before running either tool. The
agent and supervised SSH tunnel run under Raspberry Pi `systemd`; the PC server
and router are started in the server environment.

### Remote commands

The host command interface is a robot-specific body-velocity command:

- `linear_m_s`: forward speed in metres per second, from −0.25 to 0.25.
- `angular_rad_s`: yaw rate in radians per second; positive turns left, from
  −2 to 2.

The command key is `swarm/robot/{robot_id}/cmd/vel` and its payload is the
versioned Protobuf `VelocityCommand`. Robot IDs are validated by the helper
in `host/src/redbot_swarm/remote/keys.py`.

The dashboard's **Remote control** section sends these commands with W (forward),
S (backward), A (left), and D (right); Space sends a stop. The browser
repeats the held command while the key is down, and the server publishes each
one with drop congestion control. The Zero accepts commands only when the robot
has `drive_open_loop`, `front_range`, `front_drop_off`, and a configured wheel
radius; it converts the twist to wheel targets using the configured track width
(default 0.13 m). A command expires after 0.5 s without a newer one, and teleop
is refused while a task is active, when range, bumper, or front drop-off data
is stale, when the relevant bumper is pressed, or when a forward drop-off is
detected. The Zero reports `mode: teleoperating` and the latest twist in
`motion` while active. See [MOTION_TASKS.md](MOTION_TASKS.md#live-remote-control).
The server simulator honours the same velocity commands so simulated robots can
be driven from the dashboard too.

This velocity command is a motion-level interface, distinct from the server's
generic task envelope. The MVP persists task type and parameters and tracks
queued, accepted, running, completed, failed, and cancelled states. The
supported forward task and its parameter bounds are in [MOTION_TASKS.md](MOTION_TASKS.md).

The dashboard stores each robot's desired LED levels through
`PUT /api/robots/{robot_id}/leds`; the server publishes the target on
`swarm/robot/{robot_id}/cmd/leds`, and the Zero sends it over UART. Tasks are
created through the HTTP admin API, then claimed and acknowledged over Zenoh.
Robot state and capabilities travel only on the bus.

Robots reporting the `camera` capability can stream an operator-requested
preview: the dashboard puts the desired state on
`PUT /api/robots/{robot_id}/camera`, the server persists and publishes a
`CameraCommand` on `swarm/robot/{robot_id}/cmd/camera`, and the agent applies
it on its 1 Hz network step — never on the UART service loop — capturing JPEG
frames on a dedicated thread to `swarm/robot/{robot_id}/sensor/camera/jpeg`.
The server keeps only the latest frame in memory and serves it at
`GET /api/robots/{robot_id}/camera.jpg`; the dashboard polls it only while
preview is enabled. Streaming is off by default, resumes from the saved
command after an agent restart, and camera failures degrade `sensors.camera`
in state reports without affecting UART servicing. The camera is not a safety
input and never feeds motion control. See
[ADR-0015](adr/0015-add-on-demand-camera-preview.md).

Robots with the `mic` capability measure stereo sound levels on a dedicated
thread and report them as `sensors.microphones`. Audio leaves the robot only
while a dashboard operator holds a live session, which can also play the
operator's voice on robots with `speaker_i2s`. See
[BUS.md](BUS.md#live-audio) and
[ADR-0020](adr/0020-add-push-to-talk-live-audio.md).

The current inter-board link is 3.3 V binary UART: the Zero uses
`/dev/serial0`, and the Pico uses UART1 on GP8 (TX) and GP9 (RX), at 460800
baud, 8N1. The Zero sends binary LED and wheel commands and receives COBS/CRC16-framed
telemetry, including a 50 Hz sensor snapshot. Snapshots carry a boot ID,
wrapping sequence index, uptime, button, bumper and front drop-off inputs, and
the most recent 10 Hz range result with its age. Button, bumper, drop-off, and
range data older than one second are reported as unknown. The bench firmware
applies an obstacle guard, drop-off guard, and watchdog to wheel targets.

### Interface catalogue

| Caller | Interface | Purpose | Current status |
| --- | --- | --- | --- |
| Browser | `GET /`, `GET /api/robots`, `GET /api/robots/live` | Dashboard snapshots | Implemented; HTTP/WebSocket auth uses the server bearer token when configured |
| Browser | `POST /api/robots/{id}/tasks` | Queue a task | Implemented with a generic task type and parameters |
| Browser | `POST /api/robots/{id}/velocity`, `GET /api/teleop-config` | Live WASD teleoperation and limits | Implemented; requires an online robot with `drive_open_loop`, `front_range`, and `front_drop_off`, and no active task |
| Browser | `PUT /api/robots/{id}/leds` | Set desired brightness for four Pico LEDs | Implemented; saves and publishes the target over Zenoh |
| Zero agent | `swarm/robot/{id}/state`, `swarm/robot/{id}/info` | Heartbeat, health, capabilities, and software versions | Protobuf over Zenoh; state includes button, bumpers, range, and health from Pico task telemetry; `motion` reports the commanded teleop twist and otherwise `unknown` |
| Zero agent | `swarm/robot/{id}/task/next`, `swarm/robot/{id}/task/status` | Claim and acknowledge tasks | Zenoh queryables; executes the opt-in forward task, retains local state, and optionally announces task start over I2S audio |
| Zero agent | `swarm/robot/{id}/cmd/leds` | Receive desired LED levels | Zenoh query/subscription; binary LED frame sent to Pico |
| Zero agent | `swarm/robot/{id}/cmd/vel` | Receive latest body-velocity command | Protobuf `VelocityCommand` over Zenoh; expires after 0.5 s; open-loop wheel targets |
| Browser | `PUT /api/robots/{id}/camera`, `GET /api/robots/{id}/camera`, `GET /api/robots/{id}/camera.jpg` | Operator preview control and latest frame | Implemented; requires reported `camera` capability and an online robot; bearer-authenticated |
| Zero agent | `swarm/robot/{id}/cmd/camera` | Receive desired preview state | Protobuf `CameraCommand` over Zenoh; subscription plus recovery query |
| Zero agent | `swarm/robot/{id}/sensor/camera/jpeg` | Publish preview frames | Raw JPEG (`image/jpeg`), ≤256 KiB, drop congestion; server caches latest frame in memory only |
| Browser | WebSocket `/api/robots/{id}/audio` | Listen and push-to-talk | Implemented; requires an online robot with `mic`, and `speaker_i2s` to talk; one operator per robot |
| Pico → Zero | Binary `TEL_SNAPSHOT` on UART1 | Sensor snapshot stream | COBS/CRC16, 460800 8N1; 50 Hz snapshots, 10 Hz range sampling |
| Pico → Zero | Binary `TEL_INFO_ACK` and `TEL_HEALTH` on UART1 | Firmware version and task health | 1 Hz each; see [SYSTEM_DESIGN.md](./SYSTEM_DESIGN.md#32-message-catalogue) |
| Admin | `GET /healthz` | Liveness check and server version | Bearer-protected when a token is configured |

LAN HTTP requests use `Authorization: Bearer <token>` for dashboard/admin
access. The Zero does not receive or use this credential. Device-facing HTTP
state, task-poll, and task-status routes are removed. The API does not yet
enforce per-robot roles.

The Pi's `redbot-agent.service` uses `REDBOT_ROBOT_CONFIG` and
`REDBOT_SERIAL_DEVICE` from `/etc/redbot-swarm/agent.env`; it stores local
task state in `$HOME/.redbot-swarm/<robot-id>.sqlite3`. Protect the environment
file and robot TOML from other users.

### Task acceptance and reconnect sequence

```mermaid
sequenceDiagram
    actor Operator
    participant UI as Browser dashboard
    participant API as PC FastAPI server
    database ServerDB as Server SQLite
    participant Zero as Zero agent
    database AgentDB as Zero local SQLite

    Operator->>UI: Enter task type and parameters
    UI->>API: POST /api/robots/{id}/tasks
    API->>ServerDB: Persist task as queued
    loop Default reporting interval: 1 second
        Zero->>API: Publish state and capabilities over Zenoh
        Zero->>API: Query task/next over Zenoh
        API-->>Zero: Queued task or null
    end
    Zero->>AgentDB: Persist task before acknowledgment
    Zero->>API: Query task/status with accepted update
    API->>ServerDB: Store accepted status
    Zero->>API: Publish state with active_task_id
    Zero->>API: Query task/status with running update
    loop Local forward task, 10 Hz wheel-target refresh
        Zero->>Pico: Send equal forward wheel targets
        Pico-->>Zero: Fresh range and bumper snapshots
    end
    opt Operator cancels task
        Operator->>API: POST /api/robots/{id}/tasks/{task-id}/cancel
        API->>ServerDB: Persist cancelled status
        Zero->>API: Query task/status on next reporting interval
        Zero->>Pico: Send zero wheel targets
    end
    opt PC connection is lost
        Note over Zero,AgentDB: Bounded task continues locally with Pico safety guard.
        Note over API,ServerDB: Server state becomes stale after 5 seconds.
    end
    opt Connection is restored
        Zero->>API: Reconcile active task status over Zenoh
        Zero->>API: Publish current state over Zenoh
    end
```

### Forward task and live motion control

The first onboard executor is `forward_until_obstacle`. It converts a bounded
linear speed to equal open-loop wheel angular targets using the configured
wheel radius. The Pico-side guard tapers positive targets as a fresh front
range approaches 100 mm, stops at 50 mm, and blocks forward motion when range
data is stale. The task also stops on a pressed front bumper, invalid range,
or its hard duration limit. See [MOTION_TASKS.md](MOTION_TASKS.md) for the
server task and cancellation API.

Live teleoperation converts a body-velocity command into left/right wheel
angular velocities. For track width `b`, wheel radius `r`, forward speed `v`,
and yaw rate `w`:

```text
left_rad_s  = (v - w * b / 2) / r
right_rad_s = (v + w * b / 2) / r
```

Geometry is configuration, not assumed hardware truth. The implementation is
in `host/src/redbot_swarm/motion/kinematics.py`; the Zero agent uses it for
teleoperation (scaling down if a wheel would exceed 5 rad/s), and the dry-run
command and standalone UART motor diagnostic use it directly. The Pico maps
wheel targets linearly to PWM, with 5 rad/s as the full-duty scale and
saturation beyond it. That is a bench-test mapping, not calibrated speed
control; replace it with encoder-based control once the encoders are
calibrated.

### Portable firmware core and hardware check

The portable core provides:

- A bounded PID controller for wheel-speed feedback.
- A signed command-to-H-bridge direction/PWM mapping.
- Wheel-target-to-effort scaling with saturation.
- A wrap-safe command freshness watchdog that disables motor outputs when
  valid wheel-target frames stop arriving.

Generic sensor drivers live in `firmware/drivers` and have no project
dependencies. `firmware/rp2350` holds the PIO encoder counter, which needs the
Pico SDK. `firmware/include/redbot/board_pins.h` holds the pin map shared
by the bench controller and `firmware/hardware_check`, a standalone image that
exercises each sensor and actuator on a new robot without the Zero.

The bench controller runs four FreeRTOS tasks: `uart`, `inputs`, `range` and
`imu`. Its software stack, tasks and data flow are described in the
[controller README](../firmware/pico2_controller/README.md).

The bench controller's HC-SR04 task on GP20/GP21 triggers once every 100 ms and reports
distances from 20 to 4000 mm. The Echo input must be level-shifted from 5 V.
The Zero converts valid readings to `sensors.front_range_m`; timeout,
out-of-range, and stale values carry an explicit status instead of being
reported as zero distance.

The front and rear bumper inputs on GP1/GP15 are active-high, debounced, and
reported as `sensors.bumpers`. A pressed front bumper stops the Zero's forward
task; the inputs are not a hardware emergency stop and a disconnected switch
reads unpressed. The Zero drives an active buzzer on BCM GPIO17 while the
Pico's GP14 button is pressed. If button telemetry becomes stale, the Zero
silences the buzzer.

The `imu` task also reads the optional SHT41 every five seconds. The Zero
reports temperature and relative humidity as `sensors.environment`, with an
explicit status for errors and stale data.

The same task reads the optional INA260 five times a second. The Zero reports
its latest voltage and current as `sensors.power`, with the same status values.
These readings are for display only: nothing stops the motors or changes robot
health on low voltage or high current.

Two PIO state machines count the wheel encoders without CPU involvement. The
Pico sends the counts at 50 Hz, and the Zero reports the latest pair as
`sensors.encoders`. They are raw counts since the Pico started: nothing converts
them to speed or distance or uses them for motor control.

### Software-in-the-loop test

`tests/sil` runs the server, `redbot-agent` and the Pico controller's `main.c`
as Linux processes. `firmware/sim` builds `main.c` with the FreeRTOS POSIX port
and a small replacement for the Pico SDK. The agent reaches it through a
pseudo-terminal instead of `/dev/serial0`, and the test sets sensor inputs and
reads motor outputs through a shared memory file.

When the simulated hardware watchdog expires, the Pico process restarts itself
and reports a watchdog reset to `main.c`. Starting a new process is equivalent
to a manual reset.

The simulated MPU-6050 and SHT41 answer the I2C transactions that the drivers
use. They are disconnected unless a test connects them. The PIO encoder driver is
replaced, and its counts come from the shared state instead of turning wheels.

`tools/virtual_robot.py` starts the same agent and Pico processes against a
running server; the tests use its code to start their robots. It adds one
obstacle straight ahead, whose distance follows the ideal wheel speed. The
`World` interface in that file is where another environment would connect.

An optional Webots view uses that seam: `tools/webots/worlds/redbot_arena.wbt`
holds one `RedBot` node per robot, and each node's controller in
`tools/webots/controllers/redbot_bridge` starts a `VirtualRobot` and maps the
Webots wheel motors, wheel position sensors, range sensor, bumpers, IMU, cliff
sensors and LEDs to the simulated Pico's shared state. The arena floor has a
pit, so the cliff sensors see no floor over it and the drop-off guard reacts as
it would at a step edge. A `fleet_supervisor` controller
overlays each robot's Webots ground-truth position and heading as an arrow and
a label; it only visualizes and never commands the robots. It is a development
and operator tool, not part of the automated tests or bench evidence. See
[ADR-0021](adr/0021-use-webots-for-virtual-robot-visualization.md).

The simulation has no other physics or I2C bus timing, and the Zero buzzer is
disabled. It does not reproduce Arm code generation, interrupt timing, UART baud
rate or electrical behavior, so it does not replace the bench procedures. See
[ADR-0018](adr/0018-test-with-software-in-the-loop.md) for the rationale and
[CI.md](CI.md#software-in-the-loop-tests--sil-tests) for the commands.

## Scale-out conventions

- Every robot has a distinct `robot_id`.
- Commands and reported state are scoped under
  `swarm/robot/{robot_id}/...`.
- The server should track per-robot heartbeat/last-seen time and distinguish
  stale state from a current report; a missing server heartbeat alone must not
  stop an autonomous task already accepted by the robot.
- Task commands should have an observable lifecycle (accepted, running,
  completed, or failed); the MVP server tracks these states, while the Zero
  agent currently reports only acceptance and retains the task.
- A future server can publish commands to a specific robot or fan out to
  multiple robot keys.

## Bring-up order

1. Run `firmware/hardware_check` to validate the Pico's sensors and actuators.
   Then disconnect motor power, verify the Zero/Pico UART wiring, and flash the
   static FreeRTOS binary bench controller.
2. Configure the robot TOML, supervised SSH tunnel, and required host service
   as described in `docs/BUS.md`.
3. Confirm state, capabilities, tasks, and LED targets flow over Zenoh, then
   measure snapshot/range rates and loss with the documented telemetry monitor.
4. Verify button-to-buzzer behavior, bumper telemetry, range freshness,
   task retention across a tunnel outage, and recovery after router/server
   restarts.
5. Validate the opt-in forward task with motors disconnected/unpowered, then
   at low speed with a physical power disconnect available. Add encoder-based
   speed control before treating targets as measured speed or expanding to turns.
