# Raspberry Pi 3B+ host bring-up

Use this guide to replace the Zero host with a Raspberry Pi 3 Model B+ while
keeping the existing Pico, robot ID, server, and RedBot Swarm deployment. The
Pi runs the host agent; the PC continues to run the server. The Pi 3B+ is a
larger, higher-power board than either Zero, so verify chassis clearance and
its 5 V supply before mounting it on the robot.

Keep the Zero available until the new host passes the checks below. Only one
host may be connected to the Pico UART or run the agent for a robot at a time.

## 1. Prepare Raspberry Pi OS

Use Raspberry Pi Imager to install Raspberry Pi OS Lite (64-bit). Configure
network access, an administrator account, and SSH in Imager if needed. Connect
the Pi to the same trusted LAN as the PC server.

On the Pi, update the OS and install the Python tools:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y git python3 python3-venv python3-pip \
  python3-dev build-essential swig liblgpio-dev
python3 --version
```

The host package requires Python 3.11 or newer. Do not continue until
`python3 --version` meets that requirement. The build tools, SWIG, Python
headers, and `liblgpio-dev` support building the optional `lgpio` Python
package when a suitable wheel is unavailable. `liblgpio-dev` is supplied by
the Raspberry Pi OS package repository; if APT cannot locate it, check the OS
and configured package sources before proceeding.

## 2. Wire and enable the Pico UART

Power down the Pi and Pico before changing wires. Connect the Pi 3B+ header to
the Pico UART1 using 3.3 V UART signals:

| Pi 3B+ | Pico 2 W |
| --- | --- |
| GPIO14 / TXD, physical pin 8 | GP9 / UART1 RX, physical pin 12 |
| GPIO15 / RXD, physical pin 10 | GP8 / UART1 TX, physical pin 11 |
| GND, physical pin 6 | GND, physical pin 13 |

Do not connect the boards' 5 V or 3.3 V power pins together. Power each board
using the verified supply arrangement and join grounds as shown in
[WIRING.md](WIRING.md). If the buzzer is fitted, its existing GPIO17 signal is
Pi BCM GPIO17, physical pin 11; use the transistor driver described there, not
a direct GPIO-to-buzzer connection.

Enable the hardware serial port and disable the serial login console:

```bash
sudo raspi-config
```

Under **Interface Options > Serial Port**, answer **No** to the login shell
and **Yes** to the serial hardware. Reboot and confirm the device exists:

```bash
sudo reboot
# Reconnect over SSH after reboot.
ls -l /dev/serial0
```

The agent should use `/dev/serial0`; it owns that port while running. Confirm
that the selected Pico firmware and agent configuration agree on the UART
protocol and baud rate. The legacy ASCII controller uses 115200 baud; the
FreeRTOS binary bench controller uses 460800 baud. Do not change only one end.

## 3. Install the same RedBot Swarm revision

Use the same repository revision as the working Zero, especially if it is
running an unmerged feature branch. Do not assume that installing the latest
`main` provides the same transport or UART behavior.

On the existing Zero, record the deployed commit so the replacement runs the
same software:

```bash
cd ~/redbot-swarm
git rev-parse HEAD
```

Clone the repository onto the 3B+, check out that commit, then install the host
package and run its tests. Replace the repository URL and commit placeholder
with the values from your deployment:

```bash
REPOSITORY_URL='your-repository-url'
DEPLOYED_COMMIT='commit-hash-from-the-zero'
git clone "$REPOSITORY_URL" ~/redbot-swarm
cd ~/redbot-swarm
git checkout "$DEPLOYED_COMMIT"
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e "./host[uart,pi]"
.venv/bin/python -c "import lgpio; print('lgpio OK')"
.venv/bin/python -m unittest discover -s host/tests -v
```

The `uart` extra provides serial support; the `pi` extra enables the optional
GPIO17 buzzer. An error that `swig` cannot be found indicates that the SWIG
prerequisite is missing. If the linker still reports `cannot find -llgpio`
after installing `liblgpio-dev`, collect the following diagnostics rather than
assuming the library is correctly installed or visible to the linker:

```bash
cat /etc/os-release
dpkg --print-architecture
apt-cache policy liblgpio-dev
dpkg -L liblgpio-dev
gcc -print-search-dirs
```

Share these results and the full pip build error when troubleshooting. Do not
include tokens or other secrets in logs shared with others.

If the existing Zero uses the Zenoh bus, install the same
revision with the bus extra as well:

```bash
.venv/bin/python -m pip install -e "./host[uart,pi,bus]"
```

Verify that the optional Zenoh dependency installs on the selected OS and
architecture. If the Zero uses `robot.toml`, retain its settings and use the
same robot ID and fitted capabilities. Copy configuration files, but do not
copy the Zero's SSH private keys; for the optional tunnel, create a dedicated
key for the 3B+ and follow the [supervised-tunnel instructions](BUS.md#supervised-tunnel-on-the-zero).

## 4. Configure the agent

Use the same PC server URL, robot ID, and agent token as the Zero. Keep the
token out of source control and shell history. Create the protected
environment file:

```bash
PI_USER="$(id -un)"
sudo install -d -o root -g "$(id -gn)" -m 0750 /etc/redbot-swarm
sudo install -o root -g "$(id -gn)" -m 0640 /dev/null /etc/redbot-swarm/agent.env
sudoedit /etc/redbot-swarm/agent.env
```

Add the values used by the current deployment, for example:

```ini
REDBOT_SERVER_URL=http://<PC-LAN-IP>:8000
REDBOT_ROBOT_ID=robot-01
REDBOT_AGENT_TOKEN=<same-secret-as-the-current-agent>
REDBOT_SERIAL_DEVICE=/dev/serial0
REDBOT_BUZZER_GPIO=17
```

Do not use `localhost` for the PC server URL. Keep any additional settings
required by the existing setup, such as `REDBOT_UART_PROTOCOL` and
`REDBOT_ROBOT_CONFIG`; preserve any other active feature settings too. Use the
values from the Zero, not guessed defaults.
When using Zenoh, keep the robot configuration endpoint loopback-only and
configure the authenticated SSH tunnel as described in [BUS.md](BUS.md).

Ensure the service user can access the UART and GPIO devices. On Raspberry Pi
OS, add it to the relevant groups if it is not already a member, then reboot:

```bash
id -nG
sudo usermod -aG dialout,gpio "$PI_USER"
```

## 5. Install the boot service

Install the agent as the same unprivileged user that owns the checkout and
virtual environment:

```bash
PI_USER="$(id -un)"
PI_HOME="$HOME"
ROBOT_ID="robot-01"
# Set ROBOT_ID to the same value as REDBOT_ROBOT_ID in agent.env.

sudo tee /etc/systemd/system/redbot-agent.service >/dev/null <<EOF
[Unit]
Description=RedBot Swarm host agent
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$PI_USER
WorkingDirectory=$PI_HOME/redbot-swarm
EnvironmentFile=/etc/redbot-swarm/agent.env
ExecStart=$PI_HOME/redbot-swarm/.venv/bin/python -m redbot_swarm.agent --interval 1 --state-file $PI_HOME/.redbot-swarm/$ROBOT_ID.sqlite3
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
```

If the Zero's local SQLite task database contains an accepted task that must
survive the move, stop the old agent and copy that database to the matching
`~/.redbot-swarm/<robot-id>.sqlite3` path on the 3B+ before starting the new
agent. For example, with `robot-01` and the same login account on both boards:

```bash
# On the Zero, after stopping the agent:
PI_USER="your-3b-plus-login"
PI_HOST="your-3b-plus-hostname-or-ip"
scp ~/.redbot-swarm/robot-01.sqlite3 "$PI_USER@$PI_HOST:/tmp/robot-01.sqlite3"

# On the 3B+:
mkdir -p ~/.redbot-swarm
install -m 0600 /tmp/robot-01.sqlite3 ~/.redbot-swarm/robot-01.sqlite3
rm /tmp/robot-01.sqlite3
```

Keep the robot ID unchanged. Otherwise the new host starts with a new local
task database.

## 6. Cut over and verify

1. Stop and disable the agent on the Zero. Keep the Zero disconnected from the
   Pico UART before wiring the 3B+:

   ```bash
   sudo systemctl disable --now redbot-agent.service
   ```
2. With the new Pi connected, start the service:

   ```bash
   sudo systemctl enable --now redbot-agent.service
   systemctl is-enabled redbot-agent.service
   systemctl is-active redbot-agent.service
   journalctl -u redbot-agent.service -n 40 --no-pager
   ```

3. Confirm that the PC server is reachable from the Pi and the robot appears
   online under the existing robot ID.
4. Verify button, bumper, and range telemetry in the dashboard. If fitted,
   verify buzzer operation and each LED target.
5. If using Zenoh, confirm the tunnel and agent are active and that state and
   LED targets recover after restarting the agent or tunnel.
6. Keep the wheels raised and follow the existing motor safety procedure for
   any drive test. Do not run `redbot-agent`, `redbot-uart-test`, or
   `redbot-led-test` concurrently against `/dev/serial0`.

The HTTP MVP sends its bearer token over plain HTTP. Use it only on a trusted
private LAN; do not port-forward the server. The optional bus and tunnel do not
change the Pico wiring, but must use the matching configuration and firmware
from the current deployment.
