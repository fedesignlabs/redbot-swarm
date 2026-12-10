# Architecture

## First milestone

Build a differential-drive robot system with a clear boundary between PC-side
fleet supervision, onboard task and motion control, and hardware I/O. Use
robot-scoped commands and state from the beginning so fleet support does not
require redesigning the interfaces.

```mermaid
flowchart LR
    operator["Operator browser"]
    simulator["Simulator<br/>fake robot state"]

    subgraph pc["PC / server"]
        api["FastAPI dashboard + REST API<br/>LAN mode: bearer token required"]
        serverdb[("SQLite<br/>task queue + latest reported state")]
        api --> serverdb
    end

    subgraph robot["Robot: robot-01"]
        supervisor["systemd<br/>redbot-agent.service<br/>enabled at boot"]
        zero["RPi Zero W / Zero 2 W<br/>redbot-agent; optional UART test"]
        agentdb[("Local SQLite<br/>accepted task")]
        pico["Pico 2 W<br/>LED-test image<br/>UART targets drive LEDs; button state returns"]
        motors["Motor driver + motors<br/>not integrated"]
        supervisor -->|"starts / restarts on failure"| zero
    end

    operator -->|"HTML / REST"| api
    simulator -->|"HTTP/JSON demo client"| api
    zero -->|"POST state; GET next task;<br/>POST accepted status"| api
    api -->|"HTTP responses / queued task"| zero
    zero -->|"persist before acknowledgment"| agentdb
    zero <-->|"3.3 V UART1, 115200 8N1<br/>targets down; button state up"| pico
    pico -.->|"board adapter not implemented"| motors
```

Solid links show working MVP paths. Dashed links are selected or planned
interfaces that are not integrated yet.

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
SQLite file. When `REDBOT_SERIAL_DEVICE` is configured, it also reports Pico
button state and press count. Motion and health remain `unknown`; task
execution and completion are not implemented.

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
Button telemetry is supported when the agent's UART is configured; motion,
health, other hardware telemetry, and task execution remain unimplemented.
Supported task types and fields depend on the robot's eventual sensors and
localization support.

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
        report["State builder<br/>button telemetry; other fields unknown"]
        localdb[("SQLite<br/>accepted task")]
        executor["Onboard task executor<br/>not implemented"]
        uart_test["Optional bounded<br/>wheel-target test"]
        kinematics["Wheel kinematics<br/>shared with dry-run CLI"]
        uart["PySerial UART client<br/>TX targets / RX button state"]

        loop --> http
        loop --> report --> http
        loop --> localdb
        loop -.-> executor
        loop --> uart --> report
        uart_test --> kinematics --> uart
    end

    subgraph PICO["Pico 2 W firmware"]
        uart_rx["UART1 RX<br/>bounded wheel-target frames"]
        led_test["LED stand-in<br/>host targets after first frame"]
        button["Debounced GP14<br/>pause/resume"]
        uart_tx["UART1 TX<br/>button state frames"]
        core["Portable C core<br/>PID / H-bridge map / watchdog"]
        board["GPIO/PWM + encoder adapter<br/>not implemented"]

        uart_rx --> led_test
        button --> uart_tx
        core -.-> board
    end

    http -->|"HTTP/JSON + bearer token"| routes
    routes -->|"HTTP task response"| http
    uart -->|"UART1, 115200 8N1"| uart_rx
    uart_tx --> uart
```

The PC web dependencies are isolated in `server/`; `redbot-agent` in `host/`
uses the Python standard library plus SQLite. The optional `uart` extra adds
PySerial. When configured, `redbot-agent` is the sole owner of `/dev/serial0`:
it can send a bounded wheel-target test and receive button states while
reporting to the server. The standalone `redbot-uart-test` is only for use
while the agent is stopped. `redbot-agent` runs under the Raspberry Pi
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

The selected inter-board link is 3.3 V UART: the Zero uses `/dev/serial0`, and
the Pico uses UART1 on GP8 (TX) and GP9 (RX). The agent sends bounded
`W,<left_rad_s>,<right_rad_s>\n` frames for the optional 10 Hz LED test. The
Pico sends `B,1\n` or `B,0\n` on button transitions and periodically reports
the current debounced state. The agent publishes
`sensors.button.pressed` and `sensors.button.press_count` through its existing
state POST, and marks the button state unknown if no UART state arrives for
more than one second. The server stores the latest state, not an event history.

### Interface catalogue

| Caller | Interface | Purpose | Current status |
| --- | --- | --- | --- |
| Browser | `GET /`, `GET /api/robots` | Dashboard and robot state | Implemented; API requires bearer auth when configured |
| Browser | `POST /api/robots/{id}/tasks` | Queue a task | Implemented with a generic task type and parameters |
| Zero agent | `POST /api/robots/{id}/state` | Heartbeat/state report | Implemented; button state/count included when UART is configured; motion and health remain `unknown` |
| Zero agent | `GET /api/robots/{id}/tasks/next` | Poll for work | Implemented over outbound HTTP |
| Zero agent | `POST /api/robots/{id}/tasks/{task_id}/status` | Acknowledge task | Implemented; the agent reports `accepted` only |
| Admin/agent | `GET /healthz` | Liveness check | Bearer-protected when a token is configured |
| Zero ↔ Pico | Zero GPIO14/TXD pin 8 ↔ Pico GP9/RX pin 12; Pico GP8/TX pin 11 ↔ Zero GPIO15/RXD pin 10 | Wheel-target test and button telemetry | 3.3 V UART1, 115200 8N1, common ground; targets drive LEDs only in the LED-test image |

LAN requests use `Authorization: Bearer <token>`. The Zero and PC share the
MVP token. The API does not yet enforce per-robot roles.

The Pi's `redbot-agent.service` uses the URL, robot ID, and token from
`/etc/redbot-swarm/agent.env`. Protect this file from other users. The service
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
the agent's optional UART LED test use it. The LED test maps 5 rad/s to full
brightness as a visualization scale, not a calibrated motor-speed limit.

### I/O control

The Pico-side portable firmware core currently provides:

- A bounded PID controller for wheel-speed feedback.
- A signed command-to-H-bridge direction/PWM mapping.
- A wrap-safe command freshness watchdog; motors must be commanded to zero
  whenever it expires.

The Pico LED-test target runs its scripted LED sequence until the first valid
wheel-target frame. It then maps wheel direction and a test-only speed scale
to the four LED outputs and turns them off when the command watchdog expires.
The debounced GP14 state is sent to the Zero over UART1; the button still
pauses/resumes the local test and pauses host-driven LED output. The production
board-specific GPIO/PWM adapter, encoder sampling, and closed-loop control
remain unimplemented. This LED mapping must not be used as motor control.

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

1. Confirm the exact Pico, H-bridge board(s), motors, encoder channels, and
   power arrangement; record the verified pin map.
2. Bench-test one H-bridge output with the wheels raised and an accessible
   hardware motor-disable path.
3. Add the Pico GPIO/PWM and encoder adapter, then validate the motor stop
   watchdog without a network connection.
4. Run the agent-owned UART test with the motors disconnected; verify LED
   response, button state/count in the server, and watchdog stopping. Only
   after confirming the driver and pin map should targets be connected to
   motor control.
5. Add onboard task execution and hardware telemetry beyond the button state
   to the Zero agent; define supported task types and state fields.
6. Add TLS or a VPN before using the bearer-authenticated HTTP API on an
   untrusted network.
7. Test that accepted autonomous work continues safely through PC disconnects
   and that server state is reconciled after reconnect.
8. Calibrate wheel radius, track width, and encoder scale; test straight and
   in-place turns at low speed before enabling higher commands.

Do not treat the current portable firmware core or LED-test target as a
complete motor-control firmware image; the core does not configure hardware
pins, and the LED test does not parse Zero commands.
