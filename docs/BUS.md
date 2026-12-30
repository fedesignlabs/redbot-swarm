# Robot transport and deployment

Zenoh with versioned Protobuf is the only robot-to-server transport. The Zero
agent uses it for state, capabilities, LED targets, and task traffic; the
simulator uses it for the same robot contract. HTTP and authenticated
WebSockets remain for the dashboard and administrative API. The Zero agent
does not use a server URL or bearer token.

The agent also requires the binary Pico UART at 460800 baud. The bench
controller sends sensor snapshots at 50 Hz and samples the HC-SR04 at 10 Hz.
This is the only agent UART mode and the only telemetry rate configuration.
The FreeRTOS image also sends GY-521 IMU samples or sensor errors every five
seconds; the agent includes scaled readings in robot state and the dashboard
shows sensor-axis values and approximate tilt. See [wiring](WIRING.md#gy-521-mpu-6050-imu).
On the same interval it sends temperature and humidity from the optional
[SHT41](WIRING.md#adafruit-5776-sht41-temperature-and-humidity-sensor), which
the agent reports as `sensors.environment`.
Five times a second it sends supply voltage and current from the optional
[INA260](WIRING.md#adafruit-4226-ina260-voltage-and-current-monitor), which the
agent reports as `sensors.power`.
It sends raw [wheel encoder](WIRING.md#wheel-encoders) counts at 50 Hz; the agent
reports the latest pair as `sensors.encoders`.
Once per second it sends its firmware version and FreeRTOS task health; the
agent publishes the versions in `RobotInfo` and derives the robot's `health`
from that report and the UART error counters.
The image accepts guarded open-loop wheel commands. Motion tasks and live
body-velocity teleoperation are opt-in on the Zero; see
[MOTION_TASKS.md](MOTION_TASKS.md) for limitations and hardware precautions.
The server publishes dashboard teleoperation as `VelocityCommand` Protobuf
messages on `swarm/robot/{robot_id}/cmd/vel`; the command expires on the robot
after 0.5 s if no newer one arrives.

The remote path is a systemd-supervised SSH local forward to a loopback-only
Zenoh router. There is no direct-LAN Zenoh or HTTP robot transport mode.
Configuration values such as router endpoint and robot ID identify the
deployment; they do not enable alternate transports.

## Prerequisites

- Python 3.11 or later on the server and Zero.
- Install the host and server packages; Zenoh, Protobuf, and PySerial are
  required host dependencies. The optional `pi` extra is only for the GPIO
  buzzer:

  ```powershell
  python -m pip install -e ".\host[pi]" -e ".\server[test]"
  ```

- A compatible Zenoh 1.x router binary (`zenohd`) on the server. The Python
  package provides the server bridge/client but not the `zenohd` command.
- SSH access from the Zero to the server. The Zero-side instructions below
  target Linux with systemd. The server may be Windows or Linux.
- The Pico 2/2 W static FreeRTOS bench controller firmware. Keep motor outputs
  disconnected or unpowered.

## Server

Install `zenohd` from the official Zenoh releases and keep the supplied router
configuration loopback-only. In one terminal from the repository root:

```powershell
zenohd -c config\zenoh-router.json5
```

In another terminal, with the server environment active, start the API:

```powershell
$env:REDBOT_SERVER_TOKEN = "<dashboard-secret>"
python -m redbot_swarm_server --database server\data\redbot_server.sqlite3
```

The server bridge always connects to Zenoh during application startup. Its
endpoint defaults to `tcp/127.0.0.1:7447`; set `REDBOT_ZENOH_ENDPOINT` only
when the router listens on another local endpoint. If the router is
unavailable, server startup fails explicitly instead of starting in an
HTTP-only mode.

Keep TCP port 7447 on loopback. The router has no Zenoh authentication, and
the server bearer token does not authenticate Zenoh clients. The supervised
tunnel key is a credential with access to robot state, task status, and LED
commands for the Zenoh network. Use a dedicated key restricted to the
loopback forward, and do not expose the router to the LAN.

The dashboard/admin API continues to use `REDBOT_SERVER_TOKEN` when configured.
It is a separate credential, remains on the server, and must not be copied to
the Zero. Rotate it if an older deployment placed the shared HTTP agent token
on the robot.

## Zero agent configuration

Install the same host revision as the server and create a robot configuration
file. Keep the endpoint loopback-only; SSH provides the remote path:

```toml
robot_id = "robot-01"
capabilities = ["leds", "button", "bumpers", "front_range", "front_drop_off"]

[zenoh]
endpoint = "tcp/127.0.0.1:7447"
```

List only capabilities present on the robot. Install it at an absolute path
readable by the service account, for example `/home/pi/robot.toml`.
`front_drop_off` requires the MCP23017 and its three cliff sensors described in
[WIRING.md](WIRING.md#front-drop-off-sensors); it must be present before
`drive_open_loop` can be enabled.

For a camera-equipped robot, add `"camera"` to the capabilities and,
optionally, a `[camera]` table with `fps` (1–5), `width`/`height`
(160–1920), and `quality` (10–95); see
[Camera preview](#camera-preview).

For stereo I2S microphones, add `"mic"`; see
[Microphone levels](#microphone-levels).

The protected `/etc/redbot-swarm/agent.env` contains the robot TOML, UART
device, and optional buzzer configuration, but no server URL, agent token,
UART mode, or telemetry flag:

```ini
REDBOT_ROBOT_CONFIG=/home/pi/robot.toml
REDBOT_SERIAL_DEVICE=/dev/serial0
REDBOT_BUZZER_GPIO=17
```

The Zero agent requires `REDBOT_ROBOT_CONFIG` and
`REDBOT_SERIAL_DEVICE`. It always opens the Pico UART in binary mode at
460800 baud. Ensure the service user can access `/dev/serial0`; never run
another UART process while the agent is active.

## Supervised SSH tunnel on the Zero

Run the Zero-side steps as the Linux account that owns `redbot-agent.service`.
Check it with:

```bash
systemctl show redbot-agent.service --property=User
```

The template uses `ROBOT_USER=$(id -un)`; it must match the service account.

### Create a dedicated key and restrict it on the server

Create a new key solely for this tunnel. Do not copy private keys from another
host or reuse a general-purpose key:

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/redbot_zenoh_tunnel -N '' -C redbot-zenoh-tunnel
chmod 600 ~/.ssh/redbot_zenoh_tunnel
```

First connect interactively using the existing authentication, verify the
server host-key fingerprint through a trusted channel, and populate
`~/.ssh/known_hosts`.

Append the dedicated public key with restrictions to the server account.
Replace the account and host with the SSH destination:

```bash
{
  printf '%s ' 'restrict,port-forwarding,permitopen="127.0.0.1:7447",command="/bin/false"'
  cat ~/.ssh/redbot_zenoh_tunnel.pub
} | ssh server-user@server-host \
  'umask 077; mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys'
```

These options disable shell commands, PTY, agent and X11 forwarding, and
restrict local-forward destinations to the router. `port-forwarding` also
allows remote forwarding; deployments that require local-forward-only access
should use a dedicated server account with `AllowTcpForwarding local`.
Do not delete or replace the server's whole `authorized_keys` file.

### Install the SSH client configuration

Back up existing files with these names before installing; do not overwrite
customized configuration:

```bash
ROBOT_USER=$(id -un)
sudo install -d -m 0755 /etc/redbot-swarm
sudo install -m 0644 config/zenoh-ssh.example.conf \
  "/etc/redbot-swarm/zenoh-ssh-${ROBOT_USER}.conf"
sudo nano "/etc/redbot-swarm/zenoh-ssh-${ROBOT_USER}.conf"
```

Set `HostName` and `User` to the server SSH destination, and keep
`IdentityFile` pointing to the dedicated key. Preserve `BatchMode`,
`IdentityAgent none`, `StrictHostKeyChecking yes`, and the loopback bind.
Keep `LocalForward 127.0.0.1:7447 127.0.0.1:7447`, matching `robot.toml`.
Verify the host key before testing.

Test the exact configuration before enabling the unit. It should connect
without prompting:

```bash
ssh -N -T -F "/etc/redbot-swarm/zenoh-ssh-${ROBOT_USER}.conf" redbot-zenoh-router
```

In another terminal, verify the local router connection using the agent
environment:

```bash
.venv/bin/python -c 'from redbot_swarm.bus import open_bus; session = open_bus("tcp/127.0.0.1:7447"); session.close()'
```

Stop the test tunnel with Ctrl+C before proceeding.

### Install systemd services

Install the tunnel template and a boot-starting agent unit. Substitute the
service user's home, checkout path, robot ID, and Python environment:

```bash
ROBOT_USER=$(id -un)
PI_HOME="$HOME"
ROBOT_ID="robot-01"
sudo install -m 0644 deploy/systemd/redbot-zenoh-tunnel@.service \
  /etc/systemd/system/redbot-zenoh-tunnel@.service

sudo tee /etc/systemd/system/redbot-agent.service >/dev/null <<EOF
[Unit]
Description=RedBot Swarm Zero agent
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$ROBOT_USER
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

sudo install -d -m 0755 /etc/systemd/system/redbot-agent.service.d
sed "s/@pfarkas.service/@${ROBOT_USER}.service/g" \
  deploy/systemd/redbot-agent-zenoh.conf.example |
  sudo tee /etc/systemd/system/redbot-agent.service.d/50-zenoh-tunnel.conf >/dev/null

sudo systemctl daemon-reload
sudo systemctl enable --now "redbot-zenoh-tunnel@${ROBOT_USER}.service"
sudo systemctl enable --now redbot-agent.service
systemctl is-active "redbot-zenoh-tunnel@${ROBOT_USER}.service" redbot-agent.service
```

The tunnel is a system service, not a user service; no login session, SSH
agent, or `loginctl enable-linger` is required. It retries after SSH exits
with a five-second delay, including initial server unavailability. Server
alive probes run every 15 seconds with three unanswered probes allowed.
Authentication, host-key, and port-bind errors appear in the journal:

```bash
sudo journalctl -u "redbot-zenoh-tunnel@${ROBOT_USER}.service" \
  -u redbot-agent.service -n 60 --no-pager
```

The agent drop-in uses `Wants` rather than `Requires`, so a tunnel restart
does not stop UART servicing or retained-task handling. Ordering starts the
tunnel process first but is not a readiness guarantee. If the bus is
temporarily unavailable, the agent retries task/report operations and
continues servicing the UART; it never falls back to HTTP.

## Binary UART firmware

Build the static bench controller with the Pico SDK/toolchain and FreeRTOS
configured as described in the [README bench instructions](../README.md#static-freertos-binary-uart-bench-controller):

```powershell
cmake -S firmware\pico2_controller -B firmware\build\pico2w-bench -G Ninja -DPICO_BOARD=pico2_w
cmake --build firmware\build\pico2w-bench --parallel
```

There is no `REDBOT_HIGH_RATE_TELEMETRY` CMake option: snapshots are always
emitted at 50 Hz, while range sampling remains 10 Hz. Flash the matching
firmware before starting the agent; an older agent logs and discards the
firmware's version and health packets once per second. **Keep motors
disconnected or unpowered** during telemetry acceptance; the bench controller
can enable motor outputs when it receives wheel commands.

## Acceptance on hardware

1. Reboot the Zero without opening a manual SSH tunnel. Confirm both systemd
   services are active and the SSH tunnel listens only on `127.0.0.1:7447`.
2. Verify the robot appears online in the dashboard and its configured
   capabilities are present. Confirm Health is OK and the Software line shows
   the installed Zero host version, the flashed firmware's `git describe`
   version, and the Pico board. Confirm HTTP robot state/task endpoints are not
   used; the Zero has neither `REDBOT_SERVER_URL` nor `REDBOT_AGENT_TOKEN`.
3. Use the dashboard to set all four LED targets; verify the Pico LEDs and
   persisted target after restarting the agent.
4. Queue a task in the dashboard. Confirm it is accepted over Zenoh and stored
   in the Zero SQLite database. Interrupt the tunnel while it is accepted;
   verify local retention and re-acknowledgement after recovery.
5. Restart the server/router and tunnel independently. Verify state, task, and
   LED recovery. An SSH host-key or key failure must be visible in the journal.
6. With the robot otherwise idle and motors disconnected, run the snapshot
   monitor on the Zero for ten successive 60-second intervals:

   ```bash
   .venv/bin/python -m redbot_swarm.telemetry_monitor --robot-id robot-01 --interval 60
   ```

   Target 49-51 snapshots/s, 9-11 range results/s, and zero sequence gaps,
   duplicates, or out-of-order packets in every steady interval. Investigate
   misses instead of treating them as accepted; record Zero CPU use alongside
   the throughput. A range timeout counts as a result. The gap counter includes
   missed scheduled slots and cannot distinguish UART loss from Zenoh loss.
   Health must remain OK throughout; record any degraded reasons and the
   Pico's minimum free heap and stack values from the dashboard's advanced
   details.
7. Verify button/buzzer behavior, range freshness, agent/tunnel logs, and a
   reboot recovery. Do not energize motors using this bench image.

## Range-to-LED director experiment

The optional director runs inside the Fleet Server and subscribes directly to
one robot's `swarm/robot/{id}/telemetry/bench` stream. Start the server with
`--director-robot robot-01`, or set `REDBOT_DIRECTOR_ROBOT_ID` before starting
it. Alternatively, start or stop it in the dashboard without restarting the
server. Dashboard start requires an online robot reporting both `leds` and
`front_range`; only one director can run at a time. Dashboard changes last until
the server restarts: a configured command-line or environment auto-start takes
effect again on restart. Omit both auto-start settings to start with no
director. Use a robot with a working front range sensor and LEDs; keep motors
unpowered for this experiment.

Each new valid HC-SR04 result sets all four LEDs to the same brightness:
20 mm or closer maps to 255, 2000 mm or farther maps to 0, and intermediate
distances are linearly interpolated. The director ignores repeated and
out-of-order snapshots. Invalid or missing range data turns the LEDs off; a
valid reading expires one second after its reported age, checked every 100 ms.
This freshness estimate does not include network transit time. The director
also requests off at startup while waiting for data and on orderly shutdown.
After a crash or network interruption, delivery of an off command cannot be
guaranteed: LEDs retain their last received level. These LEDs are not safety
indicators.

LED targets are saved in the server's existing store and published over Zenoh,
so the agent's recovery query sees the same target. Failed saves or publications
are logged and retried; an expired target is replaced by off. While a director
is active, manual LED requests for its robot are rejected; stop the director
first. Stop requests an off target and reports a failure if it cannot be saved
or published. Delivery and physical LED output are not acknowledged.

The dashboard task selector lists the supported forward motion task, checks
reported robot capabilities and exposes its bounded parameters. The server
validates those parameters again. The advanced custom-task option preserves
the generic task interface; unsupported tasks are rejected by the Zero.
Select listed tasks by name rather than entering them as custom tasks, so the
dashboard applies their capability checks and motion confirmation.
Cancellation is not an emergency stop and can be delayed until a disconnected
robot reconnects. See [MOTION_TASKS.md](MOTION_TASKS.md).

For each new valid range result, the server prints the robot ID, snapshot
index, range, brightness, `range_age_at_snapshot_ms`, and
`receive_to_publish_ms`. The latter measures elapsed time on the server from
callback receipt until the Zenoh publish call returns, including persistence;
it is not a delivery or LED acknowledgement. Snapshot age is measured on the
Pico at snapshot creation, not on server receipt. Neither value measures
network transit, UART application, or sensor-to-light latency. Use synchronized
instrumentation or an external optical measurement for end-to-end latency.
Snapshots arrive at 50 Hz but repeat the latest approximately 10 Hz range
result; the director acts once per distinct result.

## Camera preview

Robots that report the `camera` capability can stream an operator-requested
JPEG preview. Streaming is off by default; nothing is captured until an
operator enables it in the dashboard. The flow mirrors LED targets:

1. `PUT /api/robots/{robot_id}/camera` with
   `{enabled, fps?, width?, height?, quality?}` (fps 1–5, dimensions
   160–1920, quality 10–95; omitted fields mean “robot default”). The server
   requires the robot to be online and reporting the `camera` capability,
   persists the command in SQLite, publishes a `CameraCommand` on
   `swarm/robot/{robot_id}/cmd/camera`, and answers the agent's recovery
   query from the same stored state.
2. The Zero agent applies the command on its 1 Hz network step — never on
   the UART service loop — and captures on a dedicated thread. Frames are
   published on `swarm/robot/{robot_id}/sensor/camera/jpeg` with `image/jpeg`
   encoding and drop congestion control; a slow consumer drops frames rather
   than blocking capture. Camera state (`disabled`, `streaming`, `error`, or
   `stale` after 5 s without a frame) is reported as `sensors.camera` in the
   normal 1 Hz state report. Failures degrade that sensor only; UART
   servicing, tasks, and LEDs are unaffected.
3. The server caches only the latest frame per robot in memory (bounded to
   256 KiB, framing-checked) and serves it at
   `GET /api/robots/{robot_id}/camera.jpg` with `Cache-Control: no-store`
   (404 when no frame has arrived or the latest is older than 5 s) and
   `GET /api/robots/{robot_id}/camera` for the desired state plus frame age.
   The dashboard polls the frame only while preview is enabled for the
   selected robot. Stopping the preview clears the cached frame.

Robot configuration: add `"camera"` to `capabilities` and optionally a
`[camera]` table (`fps`, `width`, `height`, `quality`); see
`config/robot.example.toml`. The Zero host image needs `python3-picamera2`
and `python3-pil` when the capability is enabled; they are imported lazily,
so robots without a camera do not need them. The camera is not a safety
input: it never feeds motion tasks or obstacle avoidance. See
[ADR-0015](adr/0015-add-on-demand-camera-preview.md).

The simulator can exercise the whole path without a Pi:
`redbot-sim --camera` reports the capability and publishes framing-valid
placeholder JPEGs while preview is enabled.

Acceptance on hardware: enable preview from the dashboard and confirm the
viewfinder updates at roughly the requested rate with `sensors.camera`
reporting `streaming`; run the snapshot monitor and confirm 49–51
snapshots/s still holds; stop the preview and confirm frames cease, the
cached frame clears, and the sensor reports `disabled`. Block the camera
(e.g. disconnect the CSI cable) and confirm the state reports `error` while
LED/task behaviour is unchanged.

## Microphone levels

Robots with the `mic` capability report left and right sound levels in
`sensors.microphones` in the 1 Hz state report. Wire and test the microphones
first, following [WIRING.md](WIRING.md#dual-adafruit-6049-microphones-on-the-zero-i2s),
then add `"mic"` to `capabilities` and restart the agent. Set `device` in an
optional `[mic]` table if the ALSA card name differs from the default
`plughw:CARD=sndrpigooglevoi`.

| Field | Meaning |
| --- | --- |
| `status` | `ok`, `unknown` before the first reading, `stale` after 5 s without one, or `error` |
| `left_dbfs`, `right_dbfs` | RMS level over about one second, where a full-scale sine is 0 dBFS; null when the channel has no signal |
| `error` | Failure detail when `status` is `error` |

`streaming` is also true while [live audio](#live-audio) is on. Capture runs
whenever the capability is configured, but audio is processed in memory, is
never stored, and leaves the robot only during a live audio session. After a failure the agent
retries every 30 seconds; `arecord` details appear in the agent's journal.
Microphone failures do not affect robot health, tasks, or UART servicing.

Acceptance on hardware: make a sound close to each microphone and confirm the
matching dashboard level rises, then run the snapshot monitor and confirm
49–51 snapshots/s still holds. See
[ADR-0019](adr/0019-report-stereo-microphone-levels.md).

## Live audio

On a robot with `mic`, **Listen** in the dashboard plays its microphones. If the
robot also has `speaker_i2s`, hold **Hold to talk** to speak through it. Only
one side is heard at a time: the robot mutes its microphones while its speaker
plays. Configure the speaker as described in
[MOTION_TASKS.md](MOTION_TASKS.md#enable-task-voice-announcements).

- Audio is off until an operator starts it and is never recorded. The server
  renews a three-second lease while the operator is connected, so the robot
  stops by itself if the browser, server, or tunnel goes away.
- One operator can use a robot's audio at a time. A robot with a speaker chimes
  when a session starts; one without gives no audible sign, so tell people
  nearby.
- Task announcements are skipped while live audio is using the speaker.
- Frames are 40 ms of 16 kHz mono 16-bit little-endian PCM, about 256 kbit/s in
  each direction. The dashboard uses the WebSocket
  `/api/robots/{robot_id}/audio`.

### Open the dashboard from another computer

Browsers allow microphone access only over HTTPS or on localhost. Listening
works either way. Choose one:

- **SSH tunnel:** leave the server on localhost and run
  `ssh -N -L 8000:127.0.0.1:8000 <user>@<server>` on the other computer, then
  open `http://localhost:8000`. SSH handles the login, so the server can run
  without `REDBOT_SERVER_TOKEN`.
- **HTTPS:** create a certificate for the server's name or address, for example
  with [mkcert](https://github.com/FiloSottile/mkcert), and trust its CA
  certificate on the other computer. Never copy the CA's private key. Start the
  server with the certificate and a token of at least 32 characters:

  ```powershell
  mkcert -cert-file server\data\cert.pem -key-file server\data\key.pem <server-name>
  $env:REDBOT_SERVER_TOKEN = "<dashboard-secret>"
  python -m redbot_swarm_server --host 0.0.0.0 --ssl-certfile server\data\cert.pem --ssl-keyfile server\data\key.pem
  ```

  HTTPS encrypts the connection but does not identify the operator, so the
  token is still required. Keep the key file private and out of Git.

Acceptance on hardware: confirm the chime, both directions, and that the robot
stops streaming within three seconds of closing the browser. Run the snapshot
monitor during a session and confirm 49–51 snapshots/s still holds. See
[ADR-0020](adr/0020-add-push-to-talk-live-audio.md).

## Rollback

There is no setting that switches the agent back to HTTP or disables
50 Hz snapshots. Roll back as a coordinated software, server, and firmware
revision: stop the agent, restore a mutually compatible server/host revision
and Pico image, then start the matching services. Preserve both SQLite
databases. Do not remove the SSH key or tunnel while the deployed robot still
uses Zenoh. If retiring the tunnel, remove only its dedicated public-key entry
from `authorized_keys`; never replace the whole file.

## Contracts and development

The canonical schema is [robot.proto](../proto/redbot/v1/robot.proto).
Robot keys are `swarm/robot/{robot_id}/state`, `/info`, `/cmd/leds`,
`/cmd/camera`, `/sensor/camera/jpeg`, `/cmd/audio/listen`, `/cmd/audio/pcm`,
`/sensor/audio/pcm`,
`/task/next`, `/task/status`, and `/telemetry/bench`. The server serves task
poll and status as Zenoh queryables; it always replies to a task poll, with an
absent task when the queue is empty, so silence means the server is
unreachable. Task parameters travel as JSON text (`parameters_json`) so
integers survive unchanged. Receivers check schema version, key/payload
identity, and a 64 KiB payload bound for structured messages. Capabilities,
reported software versions, and desired LED state persist on the server.
`RobotInfo` version fields are empty until reported, and the robot's
`software` object in `GET /api/robots` omits unreported versions.
`GET /healthz` returns the server package version. State reports determine
robot freshness.

Camera preview frames are the one deliberate exception to the structured
message bound: they travel as raw JFIF payloads with `image/jpeg` encoding,
bounded to 256 KiB with SOI/EOI framing checks at both ends, and are never
persisted — the server keeps only the latest frame per robot in memory.
See [Camera preview](#camera-preview) below.

Generated Python is checked in so runtime installations need no compiler.
`tools/generate_proto.py` writes both `robot_pb2.py` and its type stub
`robot_pb2.pyi`, so the mypy type check sees the message fields. To regenerate
with the pinned code generator (use Python 3.11):

```powershell
python -m pip install -e ".\host[codegen]" -e ".\server[test]"
python tools\generate_proto.py
python tools\generate_proto.py --cpp-out <generated-cpp-directory>
python -m unittest discover -s host\tests -v
python -m unittest discover -s server\tests -v
```

The optional C++ command requires native `protoc` on PATH with its standard
includes. CI checks Python and stub regeneration, generates/compiles C++, and
exercises a real in-process Zenoh router, telemetry, capabilities, LED
restoration, router restart, and authenticated WebSockets.

The separate Linux tunnel CI job uses an isolated SSH daemon and a runtime-only
systemd unit derived from the production template. It checks boot retries,
rejection of an unknown host key, verified forwarding, and recovery after
connection loss. Run it on a Linux test machine with OpenSSH server and
systemd:

```bash
sudo python3 tools/test_zenoh_tunnel.py
```

The test uses temporary keys and files under `/run`, a loopback SSH port, and
a unique unit name. It does not alter production units or authorized keys.
