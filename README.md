# RedBot Swarm

Starter workspace for a network-controlled differential-drive robot, designed
to grow into a multi-robot system.

## First milestone

The initial software boundary is:

- **PC server:** monitor each robot's connectivity, motion, health,
  and sensor state, issue robot-scoped task-level commands, and set
  per-robot Pico LED levels.
- **Remote commands (Zero W interim / Zero 2 W target):** receive a
  body-velocity command for one robot, using a robot-specific command key.
- **Motion control (Zero W interim / Zero 2 W target):** convert linear
  velocity and yaw rate into left and right wheel angular-velocity targets.
- **I/O control (Pico 2 W):** drive the two motor channels with a watchdog,
  control the four LEDs independently, and report button, bumper, and range
  sensor state. The Zero 2 W uses the Pico button state to control a buzzer.

The PC server MVP is implemented in `server/` with a FastAPI API, dashboard,
SQLite storage, and a simulated robot. The Zero agent can report state and
accept tasks, but does not execute them. Motion and health remain unknown;
when configured for the Pico UART, the agent reports the debounced button
state, press count, bumper state, and HC-SR04 front range under sensors.
It also polls the server for desired LED levels and sends them to the Pico
over UART. Accepted work is retained locally through a PC disconnect.

The Zero 2 W remains the intended host target. An original Zero W can be used
for interim development with an ARMv6-compatible 32-bit OS and Python 3.11 or
newer. The host agent has no mandatory runtime dependencies; the optional
`uart` extra adds PySerial, and the `pi` extra adds GPIO Zero and lgpio for the
Zero-side buzzer. Validate transport dependencies and command rates on the
Zero W before relying on it for the complete robot. See
[ADR-0005](docs/adr/0005-use-zero-w-as-interim-host.md).

For using a Raspberry Pi 3 Model B+ as the onboard host, see the
[Pi 3B+ bring-up guide](docs/PI_3B_PLUS_BRINGUP.md).

See [docs/VISION.md](docs/VISION.md) for the long-term project vision and
[docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md) for the target architecture and
phased roadmap. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the
current implemented architecture and [docs/WIRING.md](docs/WIRING.md) for the
hardware details that must be confirmed before connecting motors. The tentative
final-product hardware plan is in [docs/HARDWARE_PLAN.md](docs/HARDWARE_PLAN.md).
See [docs/adr/](docs/adr/README.md) for architecture decisions and their
rationale.

## Optional Zenoh / Protobuf bus

The Stage 1B messaging foundation is opt-in: state, capabilities, LED targets and
task claim/acknowledgement use Zenoh with versioned Protobuf contracts, while
the server keeps the durable task database and the agent keeps its local task
state. A bus-mode agent makes no HTTP calls and needs no `REDBOT_AGENT_TOKEN`;
the server's bearer token still protects the dashboard and API. The dashboard
supports authenticated WebSocket snapshots with HTTP
polling fallback. Existing HTTP deployments remain supported.
See [deployment, acceptance and rollback](docs/BUS.md) before enabling the bus.
The base bus needs no Pico reflash or UART baud-rate change. An additional
[opt-in 50 Hz bench stream](docs/BUS.md#opt-in-50-hz-bench-snapshots) requires
updated Pico firmware and agent configuration; range sampling remains 10 Hz.

For reboot-safe operation, the bus guide also includes an opt-in
[supervised SSH tunnel](docs/BUS.md#supervised-tunnel-on-the-zero) with a dedicated
forwarding key, systemd retries and agent startup ordering.

## Develop

The [CI workflow](.github/workflows/ci.yml) runs the host, server, and firmware
test suites on every push and pull request, and can be started manually from
GitHub Actions. Its firmware build uses Debug mode to keep assertions active
and treats compiler warnings as errors. Outdated runs are cancelled, and job
and test timeouts bound stalled runs. CTest fails if no tests are discovered.

Run the host-side unit tests from the repository root:

```powershell
$env:PYTHONPATH = "host\src"
python -m unittest discover -s host\tests -v
```

### PC server MVP

The server is a separate package so its FastAPI dependencies are not installed
on the robot's Zero. From the repository root in PowerShell, install it in a
dedicated environment:

```powershell
python -m venv .venv-server
.\.venv-server\Scripts\Activate.ps1
python -m pip install -e .\host
python -m pip install -e ".\server[test]"
python -m redbot_swarm_server --database server\data\redbot_server.sqlite3
```

Open `http://127.0.0.1:8000` for the dashboard. In another terminal, activate
the same environment and start a simulated robot:

```powershell
.\.venv-server\Scripts\Activate.ps1
python -m redbot_swarm_server.simulator --robot-id sim-01
```

Start additional simulator processes with different robot IDs to see multiple
robots. Select a robot to see its reported range and bumper readings on the
schematic; offline or unavailable readings are marked stale. Wheel speed
feedback is not implemented. The dashboard can set desired server-side LED
brightness for the selected robot; the Zero agent forwards it to the Pico on
its next poll when UART is configured. The simulator does not have a Pico and
cannot apply LED levels. Queue a task in the dashboard and watch its
accepted/running/completed state update. The simulator continues a task
locally while the server is unavailable, then reports its state after
reconnecting. Run the server tests with
`python -m unittest discover -s server\tests -v`. The API schema is available
at `http://127.0.0.1:8000/docs`.

The server binds to localhost by default. To bind to a LAN interface, set
`REDBOT_SERVER_TOKEN` to a random secret of at least 32 characters; the server
refuses non-loopback binds without it. The browser dashboard asks for the
token, while the Zero agent reads it from `REDBOT_AGENT_TOKEN`.

### Connect a Zero on a trusted LAN

Generate a secret once and transfer it to the PC and Pi through a trusted
channel; do not commit it to the repository. On the PC, find its private IPv4
address with `ipconfig`, set the token, and bind the server:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:REDBOT_SERVER_TOKEN = "<generated-secret>"
python -m redbot_swarm_server --host 0.0.0.0 --port 8000
```

Stop any existing local server on port 8000 before starting LAN mode. Configure
the same token as `REDBOT_AGENT_TOKEN` on the Pi; do not put it in source
control.

Allow TCP port 8000 through Windows Firewall for the private network only. On
the Pi, create an environment and install only the lightweight host package.
Then configure the PC URL, robot ID, same token, and Pico serial device:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e "./host[uart,pi]"
export REDBOT_SERVER_URL="http://<PC-LAN-IP>:8000"
export REDBOT_ROBOT_ID="robot-01"
export REDBOT_AGENT_TOKEN="<same-generated-secret>"
export REDBOT_SERIAL_DEVICE="/dev/serial0"
export REDBOT_BUZZER_GPIO="17"
curl -H "Authorization: Bearer $REDBOT_AGENT_TOKEN" "$REDBOT_SERVER_URL/healthz"
python -m redbot_swarm.agent
```

Do not use `localhost` or `127.0.0.1` for the PC URL; those refer to the Pi
itself. The agent reports unknown motion and health, reports Pico button
state, press count, bumper state, and front range when UART is enabled, polls
for tasks and server LED targets, and stores an accepted task in
`~/.redbot-swarm/<robot-id>.sqlite3`. It re-acknowledges that task after
reconnecting, but does not execute or complete it. Therefore, later tasks stay
queued while one is accepted. The agent owns `/dev/serial0` while Pico UART is
enabled; do not run the standalone `redbot-uart-test` at the same time.

#### Start the Zero agent automatically at boot

The Zero agent can run under `systemd`. On the Pi, use the same checkout and
virtual environment from the setup above. The environment file holds the
shared token and is readable only by root and the service user's primary
group. The service runs as that unprivileged user, starts after networking is
online, and restarts if the agent exits.

```sh
# Record the account and home directory used by the service.
PI_USER="$(id -un)"
PI_HOME="$HOME"

# Create a protected directory and an environment file readable by the service group.
sudo install -d -o root -g "$(id -gn)" -m 0750 /etc/redbot-swarm
sudo install -o root -g "$(id -gn)" -m 0640 /dev/null /etc/redbot-swarm/agent.env

# Enter the token without echoing it; save it with the server URL and robot ID.
read -r -s -p 'Bearer token: ' REDBOT_AGENT_TOKEN
printf '\n'
{
  printf '%s\n' 'REDBOT_SERVER_URL=http://<PC-LAN-IP>:8000'
  printf '%s\n' 'REDBOT_ROBOT_ID=robot-01'
  printf '%s\n' 'REDBOT_SERIAL_DEVICE=/dev/serial0'
  printf '%s\n' 'REDBOT_BUZZER_GPIO=17'
  printf 'REDBOT_AGENT_TOKEN=%s\n' "$REDBOT_AGENT_TOKEN"
} | sudo tee /etc/redbot-swarm/agent.env >/dev/null
unset REDBOT_AGENT_TOKEN

# Install a boot-starting systemd unit; the shell expands the user and home paths.
sudo tee /etc/systemd/system/redbot-agent.service >/dev/null <<EOF
[Unit]
Description=RedBot Swarm Zero agent
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$PI_USER
WorkingDirectory=$PI_HOME/redbot-swarm
EnvironmentFile=/etc/redbot-swarm/agent.env
ExecStart=$PI_HOME/redbot-swarm/.venv/bin/python -m redbot_swarm.agent --interval 1 --state-file $PI_HOME/.redbot-swarm/robot-01.sqlite3
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF

# Register the unit for boot and start it now.
sudo systemctl daemon-reload
sudo systemctl enable --now redbot-agent.service

# Check whether it is enabled, running, and successfully contacting the server.
systemctl is-enabled redbot-agent.service
systemctl is-active redbot-agent.service
journalctl -u redbot-agent.service -n 10 --no-pager
```

Replace `<PC-LAN-IP>` with the PC's current LAN address. If the checkout is
not at `$HOME/redbot-swarm`, adjust `WorkingDirectory` and `ExecStart` in the
unit before enabling it. Check the systemd status and logs after reboot.

This configures automatic startup only for the Pi agent. The PC server is
still started manually and must be running and reachable for the agent to
report online; it is not currently installed as a Windows service or scheduled
task.

The bearer token is sent over plain HTTP, so use this only on a trusted,
private LAN. Do not port-forward the service or use it on an untrusted network;
TLS or a VPN is needed for that. This MVP uses one shared token for the
dashboard and all robots; it does not provide per-robot permissions.

### Raspberry Pi Zero W dry-run bring-up

Use a headless 32-bit OS compatible with ARMv6 and Python 3.11 or newer. From
the repository root on the Pi, create an environment, install the host package,
and run its tests:

```sh
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ./host
python -m unittest discover -s host/tests -v
```

The initial host command is a dry run only. Supply the robot ID, measured
geometry, and a sample body-velocity command:

```sh
python -m redbot_swarm \
  --robot-id robot-01 \
  --wheel-radius-m 0.05 \
  --track-width-m 0.30 \
  --linear-m-s 0.10 \
  --angular-rad-s 0
```

The geometry values above are illustrative; replace them with measurements
for the assembled robot. This command prints the planned command key and
calculated wheel targets. It does not open a network or serial connection,
use GPIO, or control motors. The server agent is separate from this dry-run:
it retains accepted tasks and does not execute them. Without a configured
Pico UART it reports sensors as unknown; with UART enabled it reports button
state/count, bumpers, and front range, while motion and health remain unknown.

Configure the Zero W serial port before connecting it to the Pico:

1. Run `sudo raspi-config`.
2. Under **Interface Options > Serial Port**, disable the serial login shell
   and enable the serial hardware.
3. Reboot, then confirm `/dev/serial0` exists. The link settings are 115200
   baud, 8N1, with no hardware flow control.

Set `REDBOT_SERIAL_DEVICE=/dev/serial0` for button, bumper, and range telemetry
and the integrated motor/LED interface. The agent defaults the Zero buzzer to
BCM GPIO17; install the `pi` extra and wire it as described in
[WIRING.md](docs/WIRING.md). Only one process can own the UART; stop
`redbot-agent` before running the standalone `redbot-uart-test` or
`redbot-led-test`.

#### Integrated Zero-to-Pico motor, LED, and button interface

Flash the Pico controller image described below and connect the boards
according to [WIRING.md](docs/WIRING.md). Before connecting the motors, verify
the exact L298N module, remove its ENA/ENB jumpers when using Pico PWM, confirm
that its inputs accept 3.3 V logic, and provide an independent motor-disable
path. Raise the wheels for all initial tests. The firmware maps wheel targets
to open-loop PWM; it has no encoder feedback or calibrated speed control.
Install the optional PySerial and Pi GPIO extras if they are not already
installed:

```sh
python3 -m pip install -e "./host[uart,pi]"
```

Stop the systemd agent so the foreground agent below is the sole UART owner.
Load its server settings, then run a short, low-speed motor test using
measured geometry (the values below are illustrative):

```sh
sudo systemctl stop redbot-agent.service
set -a
. /etc/redbot-swarm/agent.env
set +a
redbot-agent \
  --serial-device /dev/serial0 \
  --wheel-radius-m 0.05 \
  --track-width-m 0.30 \
  --linear-m-s 0.02 \
  --angular-rad-s 0 \
  --duration-seconds 1
```

The agent sends wheel targets at 10 Hz. The Pico maps 5 rad/s to full PWM duty
as an initial open-loop scale, not a calibrated wheel speed; larger targets
are saturated. After one second the agent sends a zero target; Ctrl+C also
sends zero before closing the port. Debounced `B,1`/`B,0` button-state and
`C,<front>,<rear>` bumper frames are returned to the Zero and reported to the
dashboard. The active buzzer on Zero GPIO17 is on while the Pico button is
pressed and turns off on release or stale button telemetry. The button pauses
and resumes motor outputs only; bumpers are currently telemetry-only, and
neither input changes LED state. With the HC-SR04
wired as described in [WIRING.md](docs/WIRING.md), the Pico samples range at
10 Hz and the agent reports valid values as `sensors.front_range_m`, along
with `sensors.front_range_status`. The dashboard's Sensors column displays
the latest reported range.

The LED subsystem can be set independently from the Zero. This command lights
only the left A LED at full brightness; omitted levels default to zero. The
last LED levels remain set until another `L` command or a Pico reset, and the
motor watchdog does not affect them:

```sh
redbot-led-test \
  --device /dev/serial0 \
  --left-a 255 \
  --left-b 0 \
  --right-a 0 \
  --right-b 0
```

`redbot-uart-test` sends only motor targets, and `redbot-led-test` sends only
LED levels. Stop `redbot-agent` before using either standalone command; never
run multiple processes against `/dev/serial0` at once. Check the motor
direction, UART0 Debug Probe output, LEDs, and the dashboard's Sensors column.

Build and run the portable firmware-core tests:

```powershell
cmake -S firmware -B firmware\build -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Debug
cmake --build firmware\build --config Debug --parallel
ctest --test-dir firmware\build -C Debug --output-on-failure --no-tests=error --timeout 60
```

These tests do not require the Pico SDK or connected hardware. The portable
firmware core defines PID, H-bridge mapping, wheel-target scaling, LED command
parsing, HC-SR04 pulse conversion, and the motor watchdog. The integrated
[Pico 2 W controller project](firmware/pico2w_led_test/) drives L298N channels
open-loop, provides a separate four-channel LED subsystem, and samples the
HC-SR04 on GP20/GP21. Level-shift the sensor's 5 V ECHO output before it
reaches GP21. A local LED demonstration runs until the first valid Zero LED
command; wheel-target frames never change LED output. The 800 ms watchdog
stops only motor outputs when wheel-target frames go stale. Active-high GP14
pauses/resumes the motors only; button, bumper, and range telemetry are sent
over UART1. The Zero-side buzzer follows the GP14 button and is silenced if
button telemetry goes stale. Bumpers are telemetry-only and do not replace
the hardware motor-disable path. The image does not sample encoders or provide
closed-loop speed control. Progress and received messages use UART0 on
GP16/GP17 at 115200 baud, 8N1.

Build the standalone Pico target from the repository root with
`PICO_SDK_PATH` set to the Pico SDK and `PICO_TOOLCHAIN_PATH` set to the
directory containing `arm-none-eabi-gcc`:

```powershell
cmake -S firmware\pico2w_led_test -B firmware\build\pico2w-led-test -G Ninja -DPICO_BOARD=pico2_w -DPICO_NO_PICOTOOL=ON -DPICO_SDK_PATH="$env:PICO_SDK_PATH" -DPICO_TOOLCHAIN_PATH="$env:PICO_TOOLCHAIN_PATH"
cmake --build firmware\build\pico2w-led-test
```

With `picotool` installed, convert the ELF to a UF2:

```powershell
picotool uf2 convert firmware\build\pico2w-led-test\redbot_pico2w_controller.elf firmware\build\pico2w-led-test\redbot_pico2w_controller.uf2 --family rp2350-arm-s
```

Load the UF2 in BOOTSEL mode, or program the ELF over SWD with the Debug Probe.
The Zero is the live command and telemetry source; the PC is only needed to
build and flash the firmware. See [docs/WIRING.md](docs/WIRING.md) for the
Zero-to-Pico UART wiring, L298N and HC-SR04 pin maps, and electrical
requirements.

### Static FreeRTOS binary UART bench controller

The separate [Pico 2/2 W bench controller](firmware/pico2_controller/) uses
FreeRTOS and COBS/CRC16 UART at 460800 baud. **Keep motors physically
disconnected or unpowered**: this image holds the motor-control pins low and
does not support motor commands. It provides the four LEDs, debounced button
and bumpers, and HC-SR04 readings. The IMU, current monitor, and encoder
drivers are not yet implemented. The original ASCII controller remains available.
CRC/sequence counters and task-health telemetry are also not yet reported.

Install the Pico SDK/toolchain as above, and obtain FreeRTOS-Kernel V11.2.0
with its Community-Supported-Ports submodule. Set `FREERTOS_KERNEL_PATH` to
that checkout. For example, from the repository root in PowerShell:

```powershell
$env:FREERTOS_KERNEL_PATH = "C:\path\to\FreeRTOS-Kernel"
cmake -S firmware\pico2_controller -B firmware\build\pico2w-bench -G Ninja -DPICO_BOARD=pico2_w
cmake --build firmware\build\pico2w-bench --parallel
```

Use `-DPICO_BOARD=pico2` for a Pico 2. Open `firmware\pico2_controller` as its
own VS Code folder to use its **Compile Project** and **Flash** tasks, which
build in `firmware\pico2_controller\build`. VS Code only reads environment
variables at startup, so set `FREERTOS_KERNEL_PATH` as a persistent user
environment variable and restart VS Code; after one successful configure, the
build folder keeps the path. As with the controller project below, do not
accept an offer to import the folder as a Raspberry Pi Pico project. Its Flash
task programs the bench controller ELF, not the legacy controller. UART0 debug
output remains at 115200 baud. Hardware operation and long-duration stability
still require bench verification.

On the Zero, install this branch's host package in the agent's existing
virtual environment. Set `REDBOT_UART_PROTOCOL=binary` in the agent's
protected environment file and restart `redbot-agent.service`; alternatively
start the agent with `--uart-protocol binary`. Both ends must use the matching
firmware and mode. For the standalone LED tool, stop the agent first and pass
`--uart-protocol binary`. Binary mode rejects motor tests; the legacy mode
remains the default. To return to the legacy setup, stop the agent, restore the
legacy Pico image, remove the binary-mode setting, and restart the agent.

### VS Code Run and Debug

Open `firmware\pico2w_led_test` as its own VS Code folder with the Raspberry Pi
Pico extension installed, then select **Pico 2 W motor and LED controller
(SWD)** from Run and Debug and press F5. The `Compile Project` task runs
`Configure Project` and builds the ELF in `firmware\pico2w_led_test\build`;
Cortex-Debug uses the Debug Probe over CMSIS-DAP and stops at `main`, where you
can set breakpoints and inspect variables. Continue execution to resume the LED
sequence. The `Flash` task (also used by **Raspberry Pi Pico: Flash Pico
Project (SWD)**) builds, flashes, verifies, and resets the board. Run it from
**Terminal > Run Task > Flash**. UART output remains on the Debug Probe's serial
port at 115200 baud, 8N1, with DTR enabled. This debug UART is separate from the
host link on UART1 GP8/GP9.

The project is already set up for the extension: the header at the top of
`CMakeLists.txt` selects the extension-managed SDK and toolchain under
`~\.pico-sdk` unless `PICO_SDK_PATH` and `PICO_TOOLCHAIN_PATH` are passed to
CMake. Do not accept an offer to import the folder as a Raspberry Pi Pico
project; the import regenerates `CMakeLists.txt`, `pico_sdk_import.cmake`, and
the `.vscode` files. After switching the SDK or toolchain version, delete
`firmware\pico2w_led_test\build` before building again.

The host-side firmware CTest target requires a native C compiler in addition
to CMake; keep it in a separate native build directory from the Pico
cross-build.
