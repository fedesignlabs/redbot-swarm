# RedBot Swarm

Starter workspace for a network-controlled differential-drive robot, designed
to grow into a multi-robot system.

## First milestone

The initial software boundary is:

- **PC server:** monitor each robot's connectivity, motion, health,
  and sensor state, and issue robot-scoped task-level commands.
- **Remote commands (Zero W interim / Zero 2 W target):** receive a
  body-velocity command for one robot, using a robot-specific command key.
- **Motion control (Zero W interim / Zero 2 W target):** convert linear
  velocity and yaw rate into left and right wheel angular-velocity targets.
- **I/O control (Pico 2 W):** drive the two H-bridge channels and stop the
  motors when commands go stale.

The PC server MVP is implemented in `server/` with a FastAPI API, dashboard,
SQLite storage, and a simulated robot. The Zero agent can report state and
accept tasks, but does not execute them. Motion and health remain unknown;
when configured for the Pico UART, the agent reports the debounced button
state and press count under sensors. Accepted work is retained locally through
a PC disconnect.

The Zero 2 W remains the intended host target. An original Zero W can be used
for interim development with an ARMv6-compatible 32-bit OS and Python 3.11 or
newer. The host agent has no mandatory runtime dependencies; the optional
`uart` extra adds PySerial for Pico telemetry and UART testing. Validate
transport dependencies and command rates on the Zero W before relying on it
for the complete robot. See
[ADR-0005](docs/adr/0005-use-zero-w-as-interim-host.md).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the architecture and
[docs/WIRING.md](docs/WIRING.md) for the hardware details that must be confirmed
before connecting motors. See [docs/adr/](docs/adr/README.md) for architecture
decisions and their rationale.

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
robots. Queue a task in the dashboard and watch its accepted/running/completed
state update. The simulator continues a task locally while the server is
unavailable, then reports its state after reconnecting. Run the server tests
with `python -m unittest discover -s server\tests -v`. The API schema is
available at `http://127.0.0.1:8000/docs`.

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
python3 -m pip install -e "./host[uart]"
export REDBOT_SERVER_URL="http://<PC-LAN-IP>:8000"
export REDBOT_ROBOT_ID="robot-01"
export REDBOT_AGENT_TOKEN="<same-generated-secret>"
export REDBOT_SERIAL_DEVICE="/dev/serial0"
curl -H "Authorization: Bearer $REDBOT_AGENT_TOKEN" "$REDBOT_SERVER_URL/healthz"
python -m redbot_swarm.agent
```

Do not use `localhost` or `127.0.0.1` for the PC URL; those refer to the Pi
itself. The agent reports unknown motion and health, reports the Pico button
state and press count when UART is enabled, polls for tasks, and stores an accepted task in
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
state/count, while motion and health remain unknown.

Configure the Zero W serial port before connecting it to the Pico:

1. Run `sudo raspi-config`.
2. Under **Interface Options > Serial Port**, disable the serial login shell
   and enable the serial hardware.
3. Reboot, then confirm `/dev/serial0` exists. The link settings are 115200
   baud, 8N1, with no hardware flow control.

Set `REDBOT_SERIAL_DEVICE=/dev/serial0` for button telemetry and the integrated
LED test. Ensure the agent account has permission to access that device. Only
one process can own the UART; stop `redbot-agent` before running the standalone
`redbot-uart-test`.

#### Integrated Zero-to-Pico LED and button test

Flash the Pico LED-test image described below and connect the boards according
to [WIRING.md](docs/WIRING.md). Keep motors disconnected; this image is for the
LED stand-in only. Install the optional PySerial extra if it is not already
installed:

```sh
python3 -m pip install -e "./host[uart]"
```

Stop the systemd agent so the foreground agent below is the sole UART owner.
Load its server settings, then run a five-second target test using measured
geometry (the values below are illustrative):

```sh
sudo systemctl stop redbot-agent.service
set -a
. /etc/redbot-swarm/agent.env
set +a
redbot-agent \
  --serial-device /dev/serial0 \
  --wheel-radius-m 0.05 \
  --track-width-m 0.30 \
  --linear-m-s 0.10 \
  --angular-rad-s 0 \
  --duration-seconds 5
```

The agent sends wheel targets at 10 Hz; the Pico switches from its scripted
LED sequence to displaying wheel direction and relative speed (5 rad/s maps
to full LED brightness). It sends debounced `B,1`/`B,0` button-state frames
back to the Zero, which reports `sensors.button.pressed` and the persistent
`sensors.button.press_count` to the server. After five seconds the agent sends
a zero target; Ctrl+C also sends zero before closing the port. Check the LEDs,
the UART0 Debug Probe output, and the dashboard's Sensors column. This does
not test motor control or encoder feedback.

When testing only the serial receiver without the server, use
`redbot-uart-test` while `redbot-agent` is stopped. Never run both commands
against `/dev/serial0` at once.

Build and run the portable firmware-core tests:

```powershell
cmake -S firmware -B firmware\build -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Debug
cmake --build firmware\build --config Debug --parallel
ctest --test-dir firmware\build -C Debug --output-on-failure --no-tests=error --timeout 60
```

These tests do not require the Pico SDK or connected hardware. The portable
firmware core defines PID, H-bridge signal mapping, and a command watchdog.
For an initial board check, the separate
[Pico 2 W LED test](firmware/pico2w_led_test/) runs a local command sequence,
drives the four test LEDs, and uses active-high GP14 to pause or resume with
outputs off. Its scripted sequence runs until the first valid Zero target;
then wheel direction and a test-only speed scale control LED direction and
brightness. The command watchdog turns outputs off when targets go stale.
Button state is sent over UART1 after debounce and periodically refreshed.
This tests neither encoder feedback, closed-loop PID, nor real motor-driver
behavior, and it is not a motor-driver firmware image. Progress and received
target messages use UART0 on GP16/GP17 at 115200 baud, 8N1.

Build the standalone Pico target from the repository root with
`PICO_SDK_PATH` set to the Pico SDK and `PICO_TOOLCHAIN_PATH` set to the
directory containing `arm-none-eabi-gcc`:

```powershell
cmake -S firmware\pico2w_led_test -B firmware\build\pico2w-led-test -G Ninja -DPICO_BOARD=pico2_w -DPICO_NO_PICOTOOL=ON -DPICO_SDK_PATH="$env:PICO_SDK_PATH" -DPICO_TOOLCHAIN_PATH="$env:PICO_TOOLCHAIN_PATH"
cmake --build firmware\build\pico2w-led-test
```

With `picotool` installed, convert the ELF to a UF2:

```powershell
picotool uf2 convert firmware\build\pico2w-led-test\redbot_pico2w_led_test.elf firmware\build\pico2w-led-test\redbot_pico2w_led_test.uf2 --family rp2350-arm-s
```

Load the UF2 in BOOTSEL mode, or program the ELF over SWD with the Debug Probe.
The PC is only needed to build and flash the firmware, not as a command source
while the test runs. See
[docs/WIRING.md](docs/WIRING.md) for the Zero-to-Pico UART wiring, temporary
LED/button pin map, and electrical requirements.

### VS Code Run and Debug

Open `firmware\pico2w_led_test` as its own VS Code folder, then select
**Pico 2 W LED test (SWD)** from Run and Debug and press F5. The
`Compile Project` task builds the ELF; Cortex-Debug uses the Debug Probe over
CMSIS-DAP and stops at `main`, where you can set breakpoints and inspect
variables. Continue execution to resume the LED sequence. The `Flash` task
(also used by **Raspberry Pi Pico: Flash Pico Project (SWD)**) builds, flashes,
verifies, and resets the board. UART output remains on the Debug Probe's serial
port at 115200 baud, 8N1, with DTR enabled. This debug UART is separate from
the host link on UART1 GP8/GP9.

The host-side firmware CTest target requires a native C compiler in addition
to CMake; keep it in a separate native build directory from the Pico
cross-build.
