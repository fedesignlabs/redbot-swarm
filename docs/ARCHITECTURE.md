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
        zero["RPi Zero W / Zero 2 W<br/>redbot-agent"]
        agentdb[("Local SQLite<br/>accepted task")]
        pico["Pico 2 W<br/>LED-test image<br/>UART1 configured; no receiver"]
        motors["Motor driver + motors<br/>not integrated"]
        supervisor -->|"starts / restarts on failure"| zero
    end

    operator -->|"HTML / REST"| api
    simulator -->|"HTTP/JSON demo client"| api
    zero -->|"POST state; GET next task;<br/>POST accepted status"| api
    api -->|"HTTP responses / queued task"| zero
    zero -->|"persist before acknowledgment"| agentdb
    zero -.->|"3.3 V UART1, 115200 8N1<br/>GP8 TX / GP9 RX; not used by agent"| pico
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
SQLite file. Until hardware integration is added, it reports motion, health,
and sensors as `unknown` and does not execute or complete tasks.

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
Hardware telemetry and task execution are not implemented. Supported task
types and fields depend on the robot's eventual sensors and localization
support.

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
        report["State builder<br/>motion / health / sensors = unknown"]
        localdb[("SQLite<br/>accepted task")]
        executor["Onboard task executor<br/>not implemented"]
        kinematics["Wheel kinematics<br/>library; dry-run only"]
        uart["UART message framing<br/>not implemented"]

        loop --> http
        loop --> report --> http
        loop --> localdb
        loop -.-> executor
        executor -.-> kinematics -.-> uart
    end

    subgraph PICO["Pico 2 W firmware"]
        uart_rx["UART receiver<br/>not implemented"]
        core["Portable C core<br/>PID / H-bridge map / watchdog"]
        board["GPIO/PWM + encoder adapter<br/>not implemented"]

        uart_rx -.-> core -.-> board
    end

    http -->|"HTTP/JSON + bearer token"| routes
    routes -->|"HTTP task response"| http
    uart -.-> uart_rx
```

The PC web dependencies are isolated in `server/`; the Zero agent in `host/`
uses the Python standard library plus SQLite. The existing kinematics library
and portable Pico firmware core are not yet wired into the agent-to-Pico path.
`redbot-agent` runs under the Raspberry Pi `systemd` supervisor. The PC's
`redbot-server` is manually started and has no Windows service or scheduled
task configured.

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
the Pico uses UART1 on GP8 (TX) and GP9 (RX). The host-side sender, wheel-target
message framing, and Pico receiver are not implemented yet. Keep that
transport boundary separate from the motion math.

### Interface catalogue

| Caller | Interface | Purpose | Current status |
| --- | --- | --- | --- |
| Browser | `GET /`, `GET /api/robots` | Dashboard and robot state | Implemented; API requires bearer auth when configured |
| Browser | `POST /api/robots/{id}/tasks` | Queue a task | Implemented with a generic task type and parameters |
| Zero agent | `POST /api/robots/{id}/state` | Heartbeat/state report | Implemented; motion, health, and sensors default to `unknown` |
| Zero agent | `GET /api/robots/{id}/tasks/next` | Poll for work | Implemented over outbound HTTP |
| Zero agent | `POST /api/robots/{id}/tasks/{task_id}/status` | Acknowledge task | Implemented; the agent reports `accepted` only |
| Admin/agent | `GET /healthz` | Liveness check | Bearer-protected when a token is configured |
| Zero to Pico | Zero GPIO14/TXD pin 8 -> Pico GP9/RX pin 12; Pico GP8/TX pin 11 -> Zero GPIO15/RXD pin 10 | Future wheel-target link | 3.3 V UART1, 115200 8N1, common ground; receiver/protocol not implemented |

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
in `host/src/redbot_swarm/motion/kinematics.py`.

### I/O control

The Pico-side portable firmware core currently provides:

- A bounded PID controller for wheel-speed feedback.
- A signed command-to-H-bridge direction/PWM mapping.
- A wrap-safe command freshness watchdog; motors must be commanded to zero
  whenever it expires.

The Pico LED-test target initializes UART1 for the host link while retaining
UART0 on GP16/GP17 for Debug Probe output. It does not yet receive wheel
targets. The production board-specific GPIO/PWM adapter, encoder sampling,
closed-loop control loop, and inter-board receiver remain to be added after
confirming the board and driver interfaces. Keep the watchdog and motor-disable
behavior below the remote transport so a network or host failure cannot leave
stale motor output active.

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
4. Implement Zero-to-Pico UART message framing and reception, then validate
   command freshness and watchdog stopping with the host link disconnected.
5. Add onboard task execution and hardware telemetry to the Zero agent; define
   supported task types and state fields.
6. Add TLS or a VPN before using the bearer-authenticated HTTP API on an
   untrusted network.
7. Test that accepted autonomous work continues safely through PC disconnects
   and that server state is reconciled after reconnect.
8. Calibrate wheel radius, track width, and encoder scale; test straight and
   in-place turns at low speed before enabling higher commands.

Do not treat the current portable firmware core or LED-test target as a
complete motor-control firmware image; the core does not configure hardware
pins, and the LED test does not parse Zero commands.
