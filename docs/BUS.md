# Optional Zenoh / Protobuf transport

The HTTP agent remains the default. Opting into the bus moves robot state,
capability announcements and LED targets to versioned Protobuf messages over
Zenoh. Task claim, acknowledgement and status still use HTTP and the existing
local task database. The browser receives robot snapshots over an authenticated
WebSocket, with HTTP polling as a fallback.

This is the Stage 1B messaging foundation, not completion of Stage 1B hardware
acceptance. Telemetry still follows the agent's reporting interval; the dashboard
checks for changes once a second. This change does not enable high-rate telemetry,
new sensor drivers or motor commands. It requires no Pico changes or flashing.
Keep the existing binary UART configuration and baud rate.

## Prerequisites

- Python 3.11 or later on both server and Zero.
- The optional `eclipse-zenoh` native package must support the Zero's architecture.
  The original ARMv6 Zero W may not have a supported wheel. Prefer the Zero 2 W
  with a supported OS; verify installation before changing the service.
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

Keep `REDBOT_SERVER_URL`, `REDBOT_AGENT_TOKEN`, `REDBOT_UART_PROTOCOL=binary` and
all existing UART/device settings. HTTP is still needed for tasks, including when
task execution is disabled. Start the router and tunnel before restarting:

```bash
sudo systemctl restart redbot-agent.service
sudo journalctl -u redbot-agent.service -n 40 --no-pager
```

The agent reports that the Zenoh/Protobuf bus is enabled. Missing dependencies,
invalid TOML or an unavailable router at startup fail explicitly; there is no
silent fallback to HTTP state/LED control. After a successful connection, Zenoh
reconnects automatically. Repeated state/capability publication and desired-LED
queries restore state after router, server or agent restarts. A lost SSH tunnel
must itself be restarted; supervise it separately for unattended operation.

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
6. Test an existing task through completion, including an HTTP interruption:
   accepted work remains in the agent's local database.
7. Leave the system running for hardware soak/reconnect testing. Keep motor
   testing under the existing safety procedures.

The LED API saves the desired target before publication. If publishing raises
an error it returns 503 explicitly; the saved target remains available to the
agent's recovery query. A successful publish is not an actuator acknowledgement.
When the router is offline, delivery waits for recovery.

## Rollback

Remove `REDBOT_ROBOT_CONFIG` from the agent environment and
`REDBOT_ZENOH_ENDPOINT` from the server environment, then restart both services.
The existing HTTP state and LED paths resume; tasks and saved LED targets remain
in the same databases. Stop the optional tunnel/router when no bus clients use
them. Do not change Pico firmware, UART mode or baud rate.

## Contracts and development

The canonical schema is [robot.proto](../proto/redbot/v1/robot.proto).
Keys are `swarm/robot/{robot_id}/state`, `/info` and `/cmd/leds`.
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
