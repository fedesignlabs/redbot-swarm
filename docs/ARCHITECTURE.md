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
        api["FastAPI dashboard<br/>+ REST API"]
        serverdb[("SQLite<br/>tasks + latest state")]
        api --> serverdb
    end

    subgraph robot["Robot: robot-01"]
        direction LR

        subgraph zero["Raspberry Pi Zero W / Zero 2 W"]
            direction TB
            supervisor["systemd<br/>redbot-agent.service"]
            zero_agent["redbot-agent<br/>HTTP + UART telemetry"]
            agentdb[("Local SQLite<br/>accepted task")]
            buzzer["Active buzzer<br/>BCM GPIO17"]
            supervisor -->|"starts / restarts"| zero_agent
            zero_agent -->|"persist task"| agentdb
            zero_agent -->|"Pico button state"| buzzer
        end

        subgraph pico["Pico 2 W"]
            direction TB
            pico_fw["RedBot firmware<br/>UART1 + motor watchdog"]
            l298n["L298N<br/>two motor channels"]
            motors["Differential-drive<br/>motors"]
            leds["Four LEDs<br/>independent subsystem"]
            range_sensor["HC-SR04<br/>front range"]
            button["GP14 button"]
            bumpers["Front/rear bumpers<br/>GP1 / GP15"]
            pico_fw --> l298n --> motors
            pico_fw --> leds
            range_sensor -->|"GP20 TRIG / GP21 ECHO<br/>(level shifted)"| pico_fw
            button --> pico_fw
            bumpers --> pico_fw
        end

        zero_agent <-->|"UART1: W/L down;<br/>B/C/R telemetry up"| pico_fw
    end

    operator -->|"HTML / REST"| api
    simulator -->|"HTTP / JSON"| api
    zero_agent <-->|"HTTP: state + tasks + LED targets"| api
```

The Zero owns server communication, task persistence, UART coordination, and
the button-driven buzzer. The Pico owns time-sensitive motor I/O, independent
LED output, and button, bumper, and range sampling. The server stores each
robot's latest reported state.

An optional [Zenoh / Protobuf bridge](BUS.md) carries state, capability
announcements and desired LED targets through a loopback-only router and an
authenticated SSH tunnel. The HTTP path above remains the default; in bus mode
the Zero also claims and acknowledges tasks over Zenoh and makes no HTTP calls,
so it needs no bearer token. The dashboard supports authenticated WebSocket
snapshots with HTTP polling fallback. This does not change Pico firmware or
UART framing.

The Zero 2 W remains the intended host target. The original Zero W is an
interim development option if it can run an ARMv6-compatible 32-bit OS and
Python 3.11 or newer. Its ARMv6 runtime and performance may limit future
transport dependencies or command rates, so validate those on the Zero W
before relying on it for the complete robot. See
[ADR-0005](adr/0005-use-zero-w-as-interim-host.md).

### PC server and fleet supervision

The initial PC server MVP is in `server/`. It provides a FastAPI API and
browser dashboard, persists task and robot state in SQLite, and includes a
simulated robot client. The simulator reports connectivity, motion, health,
and sensor samples, and polls the server for robot-scoped task commands. The
dashboard distinguishes stale state and displays task progress.

The lightweight Zero agent in `host/src/redbot_swarm/agent.py` reports
connectivity, polls for tasks, and persists the accepted task in a local
SQLite file. When `REDBOT_SERIAL_DEVICE` is configured, it reports Pico
button state, press count, bumper state, and HC-SR04 front range, polls the
server for desired LED levels, and sends them over UART. It can also run a
bounded motor test. It also drives the Zero GPIO17 buzzer from the Pico
button state. Motor output is open-loop, so measured motion and health remain
`unknown`; task execution and completion are not implemented.

The deployed Zero runs the agent as `redbot-agent.service`, enabled at boot and
ordered after `network-online.target`. The unit restarts the agent on failure;
its bearer token is loaded from a protected environment file, and the accepted
task database is stored under the service user's home directory. The PC server
is started manually in its Python environment; it is not currently configured
as a Windows service or scheduled task, so it must be running for the Zero to
connect.

The target design has the Zero execute accepted tasks and translate onboard
motion into wheel targets; the PC server is not part of the time-critical
motor-control loop. Once onboard execution exists, losing the PC connection
alone must not cancel an autonomous task. The Zero should continue locally
within its safety constraints, retain task state, and synchronize state after
reconnecting. This applies to autonomous tasks, not a future direct-
teleoperation mode that depends on a live command stream.

The MVP uses HTTP polling and binds to localhost by default. LAN binding
requires a shared bearer token of at least 32 characters; the API is protected
and the dashboard accepts the token for the current browser tab. Bearer tokens
are sent over HTTP, so LAN mode is only for a trusted private network. Do not
port-forward the server. The current LAN deployment binds to all interfaces
and uses a Windows Firewall rule restricted to the robot's local subnet.
Button, bumper, and HC-SR04 telemetry, button-driven buzzer output, and
open-loop motor actuation are supported when the agent's UART is configured;
motion feedback, health, other hardware telemetry, and task execution remain
unimplemented.
Supported task types and fields depend on the robot's eventual sensors and
localization support.

The optional binary bench controller keeps motors disabled. Its separately
enabled 50 Hz Zenoh snapshot stream leaves normal dashboard persistence
unchanged and repeats the latest 10 Hz range result with its age. See
[BUS.md](BUS.md#opt-in-50-hz-bench-snapshots) for deployment and acceptance.

### Software layers and processes

```mermaid
flowchart TB
    subgraph PC["PC process: redbot-server"]
        browser["Browser dashboard"]
        routes["FastAPI routes"]
        auth["Bearer-token check<br/>required for LAN bind"]
        service["Robot state + task queue"]
        db[("SQLite persistence")]

        browser --> routes --> auth --> service
        service <--> db
    end

    subgraph ZERO["Zero process: redbot-agent"]
        loop["Polling loop<br/>default 1 s"]
        http["Standard-library HTTP client"]
        report["State builder<br/>button + bumper + range telemetry"]
        localdb[("SQLite<br/>accepted task")]
        executor["Onboard task executor<br/>not implemented"]
        uart_test["Optional bounded<br/>wheel-target test"]
        kinematics["Wheel kinematics<br/>shared with dry-run CLI"]
        uart["PySerial UART client<br/>TX W motor / L server LED target; RX B/C/R telemetry"]
        buzzer["Zero GPIO17 buzzer<br/>follows B button state"]

        loop --> http
        loop --> report --> http
        loop --> localdb
        loop -.-> executor
        loop --> uart --> report
        uart --> buzzer
        uart_test --> kinematics --> uart
    end

    subgraph PICO["Pico 2 W firmware"]
        uart_rx["UART1 RX<br/>W wheel targets / L LED levels"]
        motor_adapter["L298N adapter<br/>open-loop PWM + watchdog"]
        leds["Independent LED subsystem<br/>local demo or host levels"]
        range_sensor["HC-SR04<br/>GP20 TRIG / GP21 ECHO"]
        button["Debounced GP14<br/>pause/resume"]
        bumpers["Debounced GP1/GP15<br/>front/rear switches"]
        uart_tx["UART1 TX<br/>B button / C bumper / R range"]
        core["Portable C core<br/>wheel scaling / H-bridge map / watchdog"]

        uart_rx --> motor_adapter
        uart_rx --> leds
        range_sensor --> uart_tx
        button --> uart_tx
        bumpers --> uart_tx
        core --> motor_adapter
    end

    http -->|"HTTP/JSON + bearer token"| routes
    routes -->|"HTTP task response"| http
    uart -->|"UART1, 115200 8N1"| uart_rx
    uart_tx --> uart
```

The PC web dependencies are isolated in `server/`; `redbot-agent` in `host/`
uses the Python standard library plus SQLite. The optional `uart` extra adds
PySerial, and the optional `pi` extra adds GPIO Zero and lgpio for the buzzer.
When configured, `redbot-agent` is the sole owner of `/dev/serial0`: it can
send a bounded motor test and receive button, bumper, and range telemetry while
reporting to the server. It turns on the Zero buzzer while the Pico button is
pressed and turns it off on release or stale button telemetry. The standalone
`redbot-uart-test` sends only motor targets, and
`redbot-led-test` sends only LED levels; use either only while the agent is
stopped. `redbot-agent` runs under the Raspberry Pi
`systemd` supervisor. The PC's `redbot-server` is manually started and has no
Windows service or scheduled task configured.

### Remote commands

The host receives a robot-specific body-velocity command:

- `linear_m_s`: forward speed in metres per second.
- `angular_rad_s`: yaw rate in radians per second; positive turns left.

The planned command key is `swarm/robot/{robot_id}/cmd/vel`. Robot IDs are
validated by the helper in `host/src/redbot_swarm/remote/keys.py`.

This velocity command is a motion-level interface, distinct from the server's
generic task envelope. The MVP persists task type and parameters and tracks
queued, accepted, running, completed, and failed states. Hardware-supported
task types and their parameter schemas still need to be defined.

The server can also store a per-robot desired LED level through
`PUT /api/robots/{robot_id}/leds`. The Zero agent polls
`GET /api/robots/{robot_id}/leds` and sends a valid target as
`L,<left_a>,<left_b>,<right_a>,<right_b>\n` over UART when configured. Each
channel is 0-255; no UART frame is sent until the server has a target. LED
levels are independent of wheel targets and motor-watchdog expiry.

The selected inter-board link is 3.3 V UART: the Zero uses `/dev/serial0`, and
the Pico uses UART1 on GP8 (TX) and GP9 (RX). The Zero sends
`W,<left_rad_s>,<right_rad_s>\n` wheel targets for open-loop motor output and
`L,<left_a>,<left_b>,<right_a>,<right_b>\n` LED brightness levels (0-255).
The Pico sends bumper frames as `C,<front>,<rear>\n` every 250 ms and when
either debounced switch changes; 1 means pressed. These inputs are telemetry
only and do not stop the motors. It also sends range frames as
`R,<distance_mm>\n`, `R,timeout\n`, or `R,out_of_range\n` every 100 ms. The
agent reports valid range values as
`sensors.front_range_m` with a `sensors.front_range_status`, or reports
`null` distance with `timeout`, `out_of_range`, or `unknown` status when no
current measurement is available.
The motor watchdog is refreshed only by valid W frames and stops both motors
after 800 ms without one. LED levels persist independently of motor commands
and watchdog expiry. Before the first L frame, the Pico runs an independent
local LED demonstration. The Pico sends `B,1\n` or `B,0\n` on button
transitions and periodically reports the current debounced state. The agent
publishes `sensors.button.pressed`, `sensors.button.press_count`,
`sensors.bumpers.front_pressed`, `sensors.bumpers.rear_pressed`, and
front-range fields through its state POST. Button, bumper, and range values
are marked unknown when their respective UART telemetry is stale for more
than one second. The server stores the latest state, not an event history.

### Interface catalogue

| Caller | Interface | Purpose | Current status |
| --- | --- | --- | --- |
| Browser | `GET /`, `GET /api/robots` | Dashboard and robot state | Implemented; API requires bearer auth when configured |
| Browser | `POST /api/robots/{id}/tasks` | Queue a task | Implemented with a generic task type and parameters |
| Browser | `PUT /api/robots/{id}/leds` | Set desired brightness for four Pico LEDs | Implemented; agent applies it when polling with UART enabled |
| Zero agent | `POST /api/robots/{id}/state` | Heartbeat/state report | Implemented; button, bumper, and front-range telemetry included when UART is configured; motion and health remain `unknown` |
| Zero agent | `GET /api/robots/{id}/tasks/next` | Poll for work | Implemented over outbound HTTP; in bus mode uses Zenoh `swarm/robot/{id}/task/next` |
| Zero agent | `GET /api/robots/{id}/leds` | Poll desired LED levels | Implemented; sends `L` frames over UART when configured |
| Zero agent | `POST /api/robots/{id}/tasks/{task_id}/status` | Acknowledge task | Implemented; the agent reports `accepted` only; in bus mode uses Zenoh `swarm/robot/{id}/task/status` |
| Admin/agent | `GET /healthz` | Liveness check | Bearer-protected when a token is configured |
| Zero ↔ Pico | Zero GPIO14/TXD pin 8 ↔ Pico GP9/RX pin 12; Pico GP8/TX pin 11 ↔ Zero GPIO15/RXD pin 10 | Open-loop motor targets, independent LED levels, button, bumper, and range telemetry | 3.3 V UART1, 115200 8N1, common ground; motor outputs stop after 800 ms without a valid W frame |

LAN requests use `Authorization: Bearer <token>`. The Zero and PC share the
MVP token in HTTP mode; a bus-mode Zero does not use it. The API does not yet
enforce per-robot roles.

The Pi's `redbot-agent.service` uses the URL, robot ID, and token from
`/etc/redbot-swarm/agent.env` in HTTP mode; bus mode needs only the robot ID and
robot TOML. Protect this file from other users. The service
stores its local task state in `$HOME/.redbot-swarm/<robot-id>.sqlite3`.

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
    loop Default poll interval: 1 second
        Zero->>API: POST /state (unknown values)
        Zero->>API: GET /tasks/next
        API-->>Zero: Queued task or null
    end
    Zero->>AgentDB: Persist task before acknowledgment
    Zero->>API: POST task status = accepted
    API->>ServerDB: Store accepted status
    Zero->>API: POST /state with active_task_id
    Note over Zero,AgentDB: No task execution is enabled yet.
    opt PC connection is lost
        Note over Zero,AgentDB: Accepted task remains in local SQLite.
        Note over API,ServerDB: Server state becomes stale after 5 seconds.
    end
    opt Connection is restored
        Zero->>API: Re-acknowledge accepted task
        Zero->>API: Report current state
    end
```

### Motion control

The Zero converts the body-velocity command into left/right wheel angular
velocities. For track width `b`, wheel radius `r`, forward speed `v`, and yaw
rate `w`:

```text
left_rad_s  = (v - w * b / 2) / r
right_rad_s = (v + w * b / 2) / r
```

Geometry is configuration, not assumed hardware truth. The implementation is
in `host/src/redbot_swarm/motion/kinematics.py`; both the dry-run command and
the agent's optional UART motor test use it. The Pico currently has no encoder
feedback and maps wheel targets linearly to open-loop PWM, with 5 rad/s as the
full-duty scale and saturation beyond it. This is a bench-test mapping, not
calibrated speed control; replace it with encoder-based control when encoders
are available.

### I/O control

The Pico-side portable firmware core currently provides:

- A bounded PID controller for wheel-speed feedback.
- A signed command-to-H-bridge direction/PWM mapping.
- Wheel-target-to-effort scaling with saturation.
- A wrap-safe command freshness watchdog that disables motor outputs when
  valid wheel-target frames stop arriving.

The Pico controller maps the two H-bridge channels to L298N enable and
direction pins. It uses open-loop PWM because encoder sampling is not
implemented. Four LED PWM outputs form a separate subsystem: the local demo
runs until the first valid L frame, after which host-specified levels persist
until another L frame or reset. W frames and motor watchdog expiry never
change LED state. The debounced GP14 button state is sent to the Zero; a press
toggles motor pause/resume only.

The HC-SR04 adapter on GP20/GP21 triggers once every 100 ms and reports
distances from 20 to 4000 mm. The Echo input must be level-shifted from 5 V.
The Zero converts valid readings to `sensors.front_range_m`; timeout,
out-of-range, and stale values carry an explicit status instead of being
reported as zero distance.

The front and rear bumper inputs on GP1/GP15 are active-low, debounced, and
reported as `sensors.bumpers`; they do not currently stop the motors. The Zero
drives an active buzzer on BCM GPIO17 while the Pico's GP14 button is pressed.
If button telemetry becomes stale, the Zero silences the buzzer.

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

1. Confirm the exact Pico, L298N module(s), motors, encoder channels, and
   power arrangement; verify the proposed pin map in `docs/WIRING.md` against
   the module and record any changes.
2. With the wheels raised and an independent hardware motor-disable path,
   verify one L298N channel at low duty before connecting both motors.
3. Validate that the L298N inputs accept 3.3 V, remove ENA/ENB jumpers before
   connecting Pico PWM, and verify that stale W frames disable both channels.
4. Run the Zero UART tests with the wheels raised; verify independent L-frame
   LED control, button-to-buzzer behavior, bumper telemetry, front-range
   readings, motor direction, and watchdog stopping.
5. Add encoder feedback and onboard task execution; define any further
   hardware telemetry and supported task types.
6. Add TLS or a VPN before using the bearer-authenticated HTTP API on an
   untrusted network.
7. Test that accepted autonomous work continues safely through PC disconnects
   and that server state is reconciled after reconnect.
8. Calibrate wheel radius, track width, and encoder scale; test straight and
   in-place turns at low speed before enabling higher commands.

The Pico controller is a bench-level, open-loop motor interface, not a
complete speed-control system. It does not sample encoders, calibrate the
wheel-target-to-PWM mapping, or report measured motion.
