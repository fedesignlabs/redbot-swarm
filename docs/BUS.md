# Optional Zenoh / Protobuf transport

The HTTP agent remains the default. Opting into the bus moves robot state,
capability announcements, LED targets and task claim/acknowledgement/status to
versioned Protobuf messages over Zenoh. A bus-mode agent makes **no HTTP calls**
and needs neither `REDBOT_SERVER_URL` nor `REDBOT_AGENT_TOKEN`; the task
database stays on the server and the accepted task stays in the agent's local
database. The browser still creates tasks and receives robot snapshots through
the server's bearer-protected HTTP API and authenticated WebSocket, with HTTP
polling as a fallback.

This is the Stage 1B messaging foundation, not completion of Stage 1B hardware
acceptance. The normal persisted state follows the agent's reporting interval;
the dashboard checks for changes once a second. The separate opt-in 50 Hz
bench stream below requires updated Pico firmware. It does not add sensor
drivers or motor commands. The base bus requires no Pico changes or flashing;
keep the existing binary UART configuration and baud rate.

## Prerequisites

- Python 3.11 or later on both server and Zero.
- The optional `eclipse-zenoh` native package must support the Zero's architecture.
  Version 1.10.2 publishes a `linux_armv6l` wheel for the original Zero W, but
  verify installation on your OS before changing the service. The Zero 2 W
  remains the preferred host.
- A compatible Zenoh 1.x router, `zenohd`, on the server. Integration was tested
  with the Python Zenoh 1.10.2 router.
- For different machines, authenticated SSH access from the Zero to the server.
  A Windows server needs OpenSSH Server configured and reachable.

Install the matching `zenohd` binary for the server's OS/architecture from the
[official Zenoh releases](https://github.com/eclipse-zenoh/zenoh/releases).
Place it on PATH and check `zenohd --version`. The Python package supplies a
client/router library, **not** the `zenohd` command.

## Server

From the repository root, using the server virtual environment:

```powershell
python -m pip install -e ".\host[bus]" -e ".\server[bus]"
zenohd -c config\zenoh-router.json5
```

Keep the router running in a separate terminal. In the server terminal:

```powershell
$env:REDBOT_ZENOH_ENDPOINT = "tcp/127.0.0.1:7447"
# Keep the existing REDBOT_SERVER_TOKEN and server launch/bind settings.
redbot-server --host 0.0.0.0
```

On Linux, use the same editable extras with POSIX paths and
`export REDBOT_ZENOH_ENDPOINT=tcp/127.0.0.1:7447`.

**Do not expose port 7447 to the LAN.** The supplied router listens only on
loopback, disables multicast discovery and has no Zenoh authentication. The HTTP
bearer token does not authenticate Zenoh clients. This setup trusts local users
on both machines; production deployments with untrusted local users need a
separately authenticated/authorized Zenoh configuration.

Because a bus-mode agent holds no HTTP token, the dedicated SSH tunnel key is the
Zero's only credential to the server. Anything that can reach the router can
read or change any robot's state, LED targets and task status; the key-scoped
loopback forward limits that to the tunnel's holder, but the key is not
per-robot. Treat the key like the old shared token, and add Zenoh access control
with per-robot key expressions before running untrusted code on a robot or
exposing the router more widely.

## Zero

Update the checkout and install the extra with the same Python environment that
the systemd agent service uses:

```bash
cd ~/redbot-swarm
.venv/bin/python -m pip install -e "./host[bus]"
cp config/robot.example.toml ~/robot.toml
```

Adjust the checkout and virtual environment paths if yours differ. Edit
`~/robot.toml`: set the existing robot ID and list only actually fitted
capabilities. Capability names are unique lowercase identifiers such as
`leds`, `button` and `range_front`. The example is illustrative, not hardware
autodetection. If `REDBOT_ROBOT_ID` is also set, it must match the TOML ID.

In another Zero terminal, create an authenticated tunnel to the server:

```bash
ssh -N -T -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -L 127.0.0.1:7447:127.0.0.1:7447 server-user@server-host
```

Use your SSH host/user, verify its host key normally, and leave this process
running. Do not disable SSH host-key verification. Keep the TOML endpoint at
`tcp/127.0.0.1:7447`; both agent and server reject non-loopback endpoints.
If the Zero's port is already in use, choose another local port in both the
tunnel and TOML.

Add the **absolute** TOML path to `/etc/redbot-swarm/agent.env`:

```ini
REDBOT_ROBOT_CONFIG=/home/your-user/robot.toml
```

Keep `REDBOT_UART_PROTOCOL=binary` and all existing UART/device settings. In bus
mode the agent ignores `REDBOT_SERVER_URL` and `REDBOT_AGENT_TOKEN`, so remove
`REDBOT_AGENT_TOKEN` from `/etc/redbot-swarm/agent.env` (and rotate the shared
server token if the Zero's copy should be considered exposed). The
server keeps `REDBOT_SERVER_TOKEN` for the dashboard and API. Start the router
and tunnel before restarting:

```bash
sudo systemctl restart redbot-agent.service
sudo journalctl -u redbot-agent.service -n 40 --no-pager
```

The agent reports that the Zenoh/Protobuf bus is enabled for state, LEDs and
tasks. Missing dependencies,
invalid TOML or an unavailable router at startup fail explicitly; there is no
silent fallback to HTTP state/LED/task control. After a successful connection, Zenoh
reconnects automatically. Repeated state/capability publication and desired-LED
queries restore state after router, server or agent restarts. A task poll or
acknowledgement that no server answers is reported as "server unavailable" and
retried each interval; an accepted task is retained locally and re-acknowledged
after reconnecting. The manual tunnel
does not restart itself. For unattended operation, use the opt-in service below.

## Supervised tunnel on the Zero

These steps target a Linux Zero and Linux server, such as the RPi 4. They do not
change HTTP defaults, robot TOML, UART mode or Pico firmware. Run the Zero-side
steps as the existing agent's Linux service user. Check it with
`systemctl show redbot-agent.service --property=User`; the commands below use
`ROBOT_USER=$(id -un)` and **that account must match**.

### Dedicated authentication

The service cannot answer a password or key-passphrase prompt. Use a new,
dedicated Zero-side key without a passphrase, protected by filesystem permissions
and server-side key restrictions. Do not remove passphrases from your existing
PC login keys, copy private keys between machines, or reuse a general-purpose
unencrypted login key.

On the Zero, choose another filename if this key already exists:

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/redbot_zenoh_tunnel -N '' -C redbot-zenoh-tunnel
chmod 600 ~/.ssh/redbot_zenoh_tunnel
```

First connect interactively to the server using your existing authentication.
Verify any new host-key fingerprint through a trusted channel before accepting
it. This populates the Zero user's `~/.ssh/known_hosts`.

Append the dedicated **public** key with restrictions to the server account.
Replace the server user/host below; it may differ from the Zero's service user:

```bash
{
  printf '%s ' 'restrict,port-forwarding,permitopen="127.0.0.1:7447",command="/bin/false"'
  cat ~/.ssh/redbot_zenoh_tunnel.pub
} | ssh server-user@server-host \
  'umask 077; mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys'
```

These key options disable shell commands, PTY, agent and X11 forwarding, and
restrict local-forward destinations to the router. `port-forwarding` also enables
remote forwarding; deployments requiring a local-forward-only policy should use
a dedicated server account with `AllowTcpForwarding local` in its SSH server
configuration. The router still listens only on server loopback.

### Install the opt-in configuration

From the Zero checkout, back up any existing files with these names before
installing; do not overwrite customized configuration:

```bash
ROBOT_USER=$(id -un)
sudo install -m 0644 config/zenoh-ssh.example.conf \
  "/etc/redbot-swarm/zenoh-ssh-${ROBOT_USER}.conf"
sudo nano "/etc/redbot-swarm/zenoh-ssh-${ROBOT_USER}.conf"
```

Set `HostName` to the server address and `User` to its login account. Keep
`IdentityFile` pointing to the dedicated key. The SSH process runs as
`ROBOT_USER`, so `~` refers to that user's home. The config's local port must match
the robot TOML endpoint. Preserve `BatchMode`, `IdentityAgent none`,
`StrictHostKeyChecking yes` and the loopback bind.

Close the old manual tunnel with Ctrl+C before testing the new one:

```bash
ssh -N -T -F "/etc/redbot-swarm/zenoh-ssh-${ROBOT_USER}.conf" redbot-zenoh-router
```

It must stay connected without asking for credentials. In a second Zero terminal,
run the agent environment's `open_bus("tcp/127.0.0.1:7447")` connectivity check.
Fix authentication/host-key/port errors before enabling the service. Then close
this test tunnel with Ctrl+C.

Install the template and agent drop-in:

```bash
ROBOT_USER=$(id -un)
sudo install -m 0644 deploy/systemd/redbot-zenoh-tunnel@.service \
  /etc/systemd/system/redbot-zenoh-tunnel@.service
sudo install -d -m 0755 /etc/systemd/system/redbot-agent.service.d
sed "s/@pfarkas.service/@${ROBOT_USER}.service/g" \
  deploy/systemd/redbot-agent-zenoh.conf.example |
  sudo tee /etc/systemd/system/redbot-agent.service.d/50-zenoh-tunnel.conf >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now "redbot-zenoh-tunnel@${ROBOT_USER}.service"
sudo systemctl restart redbot-agent.service
systemctl is-active "redbot-zenoh-tunnel@${ROBOT_USER}.service" redbot-agent.service
```

This is a system service, not a user service: no login session, SSH agent or
`loginctl enable-linger` is required. It retries after every SSH exit with a
five-second delay, including initial server unavailability. Server-alive probes
run every 15 seconds with three unanswered probes allowed; an unresponsive
connection is then closed and restarted. The connection timeout is ten seconds.
Authentication, host-key and port-bind errors appear in the journal rather than
falling back to another identity or transport:

```bash
sudo journalctl -u "redbot-zenoh-tunnel@${ROBOT_USER}.service" \
  -u redbot-agent.service -n 60 --no-pager
```

The agent drop-in uses `Wants` rather than `Requires`, so a tunnel restart does
not stop UART servicing or retained task handling. Ordering starts the tunnel
process first, but is not a readiness guarantee. If initial bus connection
fails, the agent retries through its systemd restart policy until the tunnel
is ready. Existing agents running through a later outage use Zenoh reconnection.

### Supervised-tunnel acceptance and rollback

Reboot the Zero without opening an SSH tunnel manually. Both services should
be active and telemetry/LED targets should recover. Restart the tunnel service,
temporarily disconnect the network, and restart the server/router independently.
Check recovery, saved LED targets and task acknowledgement each time. A wrong
host key or unavailable private key must prevent connection and produce a clear
journal error.

To return to a manual tunnel, move only this feature's agent drop-in out of the
`.conf` suffix, preserving it and other drop-ins:

```bash
ROBOT_USER=$(id -un)
sudo mv -i /etc/systemd/system/redbot-agent.service.d/50-zenoh-tunnel.conf \
  /etc/systemd/system/redbot-agent.service.d/50-zenoh-tunnel.conf.disabled
sudo systemctl daemon-reload
sudo systemctl disable --now "redbot-zenoh-tunnel@${ROBOT_USER}.service"
```

Start the original manual tunnel in another terminal, then restart the agent.
Keep the robot TOML and bus setting unless also rolling back the bus itself.
The disabled unit/config/key may remain; remove only the dedicated public-key
entry on the server if retiring this access, never the entire `authorized_keys`.

## Opt-in 50 Hz bench snapshots

The Pico sends a separate snapshot every 20 ms while continuing the existing
10 Hz/edge safety and range telemetry. The Zero forwards snapshots on
`swarm/robot/{robot_id}/telemetry/bench` as `BenchSnapshot` Protobuf messages.
The server does not subscribe or persist this stream; the existing dashboard,
state rate, LEDs and HTTP tasks are unchanged. During an HTTP outage a separate
bounded network worker handles tasks while the main agent loop services UART.
The stream is best effort; Zenoh drops on congestion rather than blocking UART.
Hardware rate, loss and CPU use must still be measured. **Keep motors
disconnected or unpowered.** This does not enable motor commands.

The HC-SR04 remains at 10 Hz. Snapshots repeat its last status and distance:
`range_age_ms` is absent and status is `unknown` before the first result.
Afterward the age is measured from completion of the last result, including
timeout or out-of-range results; `range_mm` is present only for a valid result.
The per-boot ID, wrapping source uptime and 32-bit scheduled snapshot index
support gap and restart detection. The 16-bit Pico button count can wrap and
is separate from the Zero's persisted button count.

### Enable

1. Use the same feature revision in the Zero checkout and install the host
   package into the agent's existing virtual environment. Preserve the existing
   robot TOML, tunnel, service and secret settings. The agent requires both
   `REDBOT_ROBOT_CONFIG` and binary UART; the default is unchanged.
2. On the Windows build PC, with the Pico SDK/toolchain and
   `FREERTOS_KERNEL_PATH` configured as in the
   [bench build instructions](../README.md#static-freertos-binary-uart-bench-controller),
   enable the flag in the VS Code Flash task's existing build directory:

   ```powershell
   cmake -S firmware\pico2_controller -B firmware\pico2_controller\build -G Ninja -DREDBOT_HIGH_RATE_TELEMETRY=ON
   cmake --build firmware\pico2_controller\build --parallel
   ```

   Use the bench project's existing **Flash** task after the Zero has the
   updated agent. The task reconfigures the same directory and retains the
   CMake cache flag. Do not use the legacy controller's Flash task.
3. Add `REDBOT_HIGH_RATE_TELEMETRY=1` to the existing protected
   `/etc/redbot-swarm/agent.env`, without replacing other entries, and restart
   `redbot-agent.service`. Alternatively run the agent with
   `--high-rate-telemetry`. Invalid prerequisites fail at startup. If matching
   firmware does not send snapshots, the journal warns after two seconds and
   logs recovery once they resume.

### Measure and accept

On the Zero, using its agent environment and robot ID (the existing tunnel
must be active):

```bash
cd ~/redbot-swarm
.venv/bin/python -m redbot_swarm.telemetry_monitor --robot-id robot-01 --interval 60
```

The monitor can also run against the router on the RPi 4 using that machine's
host package and loopback endpoint. It reports received snapshots and rate,
observed range-result changes and rate, sequence gaps, duplicates, out-of-order
packets, restarts, age since the last accepted snapshot, and the range status
and age at receipt. The `range_results` count is a lower bound: results missed
between received snapshots cannot be reconstructed. A gap represents missing
scheduled slots after the first observed snapshot, including source scheduling,
UART and Zenoh loss; it cannot identify the cause. Late packets can make gaps
overstate permanent loss. The first interval, periods before subscription, and
intervals across disconnects are not complete loss measurements.

With the system otherwise idle, record at least ten successive 60-second
intervals. Target 49-51 snapshots/s, 9-11 distinct range results/s and zero
gaps, duplicates or out-of-order packets in each steady interval. Investigate
misses rather than claiming acceptance. The range may legitimately report
timeouts; the rate counts completed results, not only valid distances.
`last_accepted_age_s` should remain near zero and
`range_age_at_receive_ms` should normally cycle upward then reset.

On the Zero, compare agent CPU before and after enabling with the same monitor
and workload. For interval CPU, use the second and later samples from:

```bash
pid="$(systemctl show redbot-agent.service --property=MainPID --value)"
top -b -d 10 -p "$pid"
```

Record CPU alongside the rate and gap results; do not assume the Zero W meets
the target without measurement. Verify button/buzzer and all four LEDs, task
retention during an HTTP interruption, and recovery after restoring HTTP,
restarting the router/tunnel and rebooting the Pico. Snapshot gaps during a
deliberate interruption are expected. Check agent and tunnel journals for
errors and verify the normal dashboard still updates.

### Disable

Remove `REDBOT_HIGH_RATE_TELEMETRY` from the agent environment and restart the
agent. To stop the additional UART traffic too, reconfigure the bench build
directory with `-DREDBOT_HIGH_RATE_TELEMETRY=OFF`, rebuild and flash the
default bench image using the same Flash task. The newer agent safely ignores
valid snapshots when the option is off. Keep the existing binary UART and bus
settings if those features remain in use.

## Acceptance before PR

1. Establish the baseline with bus settings absent: HTTP state, tasks and LEDs
   still work.
2. Enable the router, tunnel and both bus settings. Verify state appears in the
   existing dashboard, and `/api/robots/robot-01/info` returns the configured
   capabilities with the normal HTTP bearer authorization.
3. Use the dashboard's existing Connect action/token entry. Browser developer
   tools should show `/api/robots/live` connected with status 101 and JSON robot
   snapshots. Tokens are sent in the first WebSocket message, not in the URL.
4. Change all four LED targets; verify the physical LEDs and unchanged UART
   behavior. Restart the agent and verify the persisted desired target returns.
5. Restart the server and router independently. State should recover and the
   desired LED target should remain. Restart the SSH tunnel after testing a
   tunnel loss. Temporary stale/offline dashboard status during an outage is
   expected; no unavailable telemetry is fabricated.
6. Queue a task from the dashboard and verify the agent accepts it with no
   `REDBOT_AGENT_TOKEN` or `REDBOT_SERVER_URL` in its environment. Interrupt the
   router/tunnel while a task is accepted: it remains in the agent's local
   database and is re-acknowledged after recovery.
7. Leave the system running for hardware soak/reconnect testing. Keep motor
   testing under the existing safety procedures.

The LED API saves the desired target before publication. If publishing raises
an error it returns 503 explicitly; the saved target remains available to the
agent's recovery query. A successful publish is not an actuator acknowledgement.
When the router is offline, delivery waits for recovery.

## Rollback

Remove `REDBOT_ROBOT_CONFIG` from the agent environment and
`REDBOT_ZENOH_ENDPOINT` from the server environment, then restart both services.
Restore `REDBOT_SERVER_URL` and `REDBOT_AGENT_TOKEN` in the agent environment
first, because the HTTP agent requires them. The existing HTTP state, LED and
task paths resume; tasks and saved LED targets remain
in the same databases. Stop the optional tunnel/router when no bus clients use
them. Do not change Pico firmware, UART mode or baud rate.

## Contracts and development

The canonical schema is [robot.proto](../proto/redbot/v1/robot.proto).
Keys are `swarm/robot/{robot_id}/state`, `/info`, `/cmd/leds`, `/task/next` and
`/task/status`. The server serves `/task/next` and `/task/status` as queryables:
the agent asks for the oldest queued task (the server always replies, with an
absent task when none is queued, so silence means the server is unreachable) and
sends a `TaskStatusUpdate` payload that the server validates against the same
task state machine as the HTTP API, replying with the stored task or an error.
Task parameters travel as JSON text (`parameters_json`) so integers survive
unchanged.
Receivers check schema version, key/payload identity and a 64 KiB payload bound.
Capabilities and desired LED state persist on the server. Info announcements
alone do not mark a robot online; state reports determine freshness.

Generated Python is checked in so runtime installations need no compiler.
To regenerate with the pinned code generator (use Python 3.11):

```powershell
python -m pip install -e ".\host[bus,codegen]" -e ".\server[bus,test]"
python tools\generate_proto.py
python tools\generate_proto.py --cpp-out <generated-cpp-directory>
python -m unittest discover -s host\tests -v
python -m unittest discover -s server\tests -v
```

The optional C++ command requires native `protoc` on PATH with its standard
includes. Compile generated C++ against the same Protobuf version used by that
native compiler. C++ files are build outputs, not checked-in firmware changes.
CI checks Python regeneration, generates/compiles C++, and exercises a real
in-process Zenoh router, telemetry, capabilities, LED restoration, router restart
and authenticated WebSockets. The router tests skip without the optional bus
dependencies; the dedicated CI bus job installs them.

The separate Linux tunnel CI job uses an isolated SSH daemon and a runtime-only
systemd unit derived from the production template. It checks boot-time connection
retries, rejection of an unknown host key, real TCP forwarding after verified
trust, and restart after connection loss. To run on a Linux test machine with
OpenSSH server installed and systemd running:

```bash
sudo python3 tools/test_zenoh_tunnel.py
```

The test uses temporary keys and files under `/run`, a loopback SSH port and a
unique unit name. It does not alter production units or authorized keys, and
cleans up its runtime unit and test processes.
