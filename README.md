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
  The dashboard drives the selected robot with W, A, S, and D (and Space to
  stop) over that command; see [MOTION_TASKS.md](docs/MOTION_TASKS.md#live-remote-control).
- **Motion control (Zero W interim / Zero 2 W target):** convert linear
  velocity and yaw rate into left and right wheel angular-velocity targets.
- **I/O control (Pico 2 W):** drive the two motor channels with a watchdog,
  control the four LEDs independently, and report button, bumper, range, and
  front drop-off sensor state. The Zero 2 W uses the Pico button state to control a buzzer.

The PC server MVP is implemented in `server/` with a FastAPI API, dashboard,
SQLite storage, and a simulated robot. The Zero agent reports state, retains
accepted tasks locally, and carries robot state, capabilities, LED targets,
and task traffic over Zenoh. It executes only the opt-in, bounded
`forward_until_obstacle` task when the robot config declares open-loop drive,
front-range, and front drop-off capabilities, and accepts live dashboard WASD
teleoperation when that drive is configured. With an I2S speaker configured, it can also
announce the task name when that task enters the running state. The dashboard
and administrative API remain HTTP/WebSocket services; other task types are
not executed.

The Zero 2 W remains the intended host target. An original Zero W can be used
for interim development with an ARMv6-compatible 32-bit OS and Python 3.11 or
newer. The host agent requires Zenoh, Protobuf, and PySerial; the optional
`pi` extra adds GPIO Zero and lgpio for the Zero-side buzzer. Task voice
announcements additionally require `espeak-ng` and an I2S speaker configured
as the default ALSA output. See the [motion task guide](docs/MOTION_TASKS.md)
for setup. Optional stereo microphones require `alsa-utils`; see
[WIRING.md](docs/WIRING.md#dual-adafruit-6049-microphones-on-the-zero-i2s).
Validate dependency support and telemetry performance on the Zero
W before relying on it for the complete robot. See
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

## Robot transport and telemetry

Zenoh with versioned Protobuf messages is the only supported robot-to-server
transport. Robot traffic crosses the network through a supervised SSH
loopback tunnel; the Zero agent has no server URL or bearer-token setting.
HTTP and authenticated WebSockets remain for the dashboard and administrative
API. The binary Pico UART at 460800 baud and 50 Hz snapshots are the agent's
only UART mode; the bench firmware supports guarded open-loop motor commands
and samples range at 10 Hz. See [BUS.md](docs/BUS.md) for deployment, security,
hardware acceptance, and rollback procedures.

To opt into a Zenoh-only range-to-LED director for one robot, start the server
with `--director-robot robot-01`, or start and stop it in the dashboard.
The dashboard also lists supported robot tasks. See the
[experiment guide](docs/BUS.md#range-to-led-director-experiment) for director
behavior and [motion task guide](docs/MOTION_TASKS.md) for drive safety.

## Develop

The [CI workflow](.github/workflows/ci.yml) runs the host, server, and firmware
test suites on every push and pull request, and can be started manually from
GitHub Actions. Its firmware build uses Debug mode to keep assertions active
and treats compiler warnings as errors. Outdated runs are cancelled, and job
and test timeouts bound stalled runs. CTest fails if no tests are discovered.
CI also checks that tests are linked to the [requirements](docs/REQUIREMENTS.md),
lints and formats the Python code with Ruff using the repository `ruff.toml`,
type-checks the host and server packages with mypy using `mypy.ini`, lints the
workflow with actionlint, audits the installed dependencies with `pip-audit` on
the weekly schedule, keeps them current through Dependabot in
`.github/dependabot.yml`, runs cppcheck and clang-tidy on the firmware core, and
cross-compiles the bench controller for the Pico 2 and Pico 2 W and the hardware
check for the Pico 2 W. The firmware core tests run with AddressSanitizer and
UndefinedBehaviorSanitizer enabled. A software-in-the-loop test runs the server,
Zero agent and Pico controller code together on Linux. CI does not run the
firmware on hardware.
See [docs/CI.md](docs/CI.md) for the pipeline diagram, what each job checks,
and how to run the same checks locally.

Run the host-side unit tests from the repository root:

```powershell
$env:PYTHONPATH = "host\src"
python -m unittest discover -s host\tests -v
```

### PC server and simulator

The server is a separate package from the host agent. In a dedicated
PowerShell environment, install both packages and start the loopback Zenoh
router:

```powershell
python -m venv .venv-server
.\.venv-server\Scripts\Activate.ps1
python -m pip install -e .\host -e ".\server[test]"
zenohd -c config\zenoh-router.json5
```

In another terminal using the same environment, start the server and simulator:

```powershell
$env:REDBOT_SERVER_TOKEN = "<dashboard-secret>"
python -m redbot_swarm_server --database server\data\redbot_server.sqlite3
```

```powershell
.\.venv-server\Scripts\Activate.ps1
python -m redbot_swarm_server.simulator --robot-id sim-01
```

The dashboard at `http://127.0.0.1:8000` queues tasks, sets LED targets, and
drives the selected robot with WASD remote control (Space stops). The simulator
and Zero use Zenoh for robot state, task, LED, and teleoperation velocity
traffic.
`REDBOT_ZENOH_ENDPOINT` defaults to `tcp/127.0.0.1:7447`; keep the router
loopback-only. Set `REDBOT_SERVER_TOKEN` when binding the HTTP server beyond
localhost; this token protects dashboard/admin access only and is never placed
on the robot. For HTTPS and live audio from another computer, see
[BUS.md](docs/BUS.md#live-audio).

### Virtual robots

The simulator above imitates a robot's messages. A virtual robot instead runs the
real Zero agent and Pico controller code, so it behaves more like a real one. It
needs Linux or WSL and a FreeRTOS-Kernel V11.3.3 checkout. From the repository
root, in a Python environment there:

```sh
export FREERTOS_KERNEL_PATH=/path/to/FreeRTOS-Kernel
python -m pip install -e ./host
cmake -S firmware/sim -B build/sim -DCMAKE_BUILD_TYPE=Debug
cmake --build build/sim --parallel
python tools/virtual_robot.py --robot-id virtual-01
```

Start the router and server first. Run the launcher again with another
`--robot-id` for each extra robot. The front range falls as the robot drives
forward; type `range 500`, `front on` or `button on` to change what the sensors
see, and `quit` to stop. The dashboard's WASD remote control drives virtual
robots the same way as physical ones. The camera and audio are not simulated.
See [ARCHITECTURE.md](docs/ARCHITECTURE.md#software-in-the-loop-test) for what
is real and what is simulated.

### Webots visualization

An optional Webots R2027a view shows virtual robots in a 3D arena. Each Webots
`RedBot` node runs its own controller, which starts the same agent and simulated
Pico as `tools/virtual_robot.py` and maps the Webots devices to the Pico's
shared state. It needs Linux or WSL with Webots installed, the simulated Pico
built as above, and both the Zenoh router and server running from the Python
environment where you launch Webots.

```sh
export REDBOT_PICO_SIM="$PWD/build/sim/redbot_pico_sim"
webots --mode=realtime tools/webots/worlds/redbot_arena.wbt
```

Use realtime mode: the Pico watchdog and range-staleness limits are wall-clock
based. The default arena has two robots, `robot-01` and `robot-02`; add another
`RedBot` node with a unique `robot_id` in its `controllerArgs` for each extra
robot. Each robot's Webots ground-truth position and heading are drawn as an
arrow and a label by a `fleet_supervisor` node. Wheel position sensors feed the
simulated encoder counts, and three downward-looking cliff sensors read the
floor, so driving a robot's front over the 0.6 m pit in the arena makes its
drop-off guard stop forward motion. Chassis geometry in
`tools/webots/protos/RedBot.proto` is a placeholder until the robot is
measured, and camera, audio and physics are not modeled beyond what Webots
provides. See
[ADR-0021](docs/adr/0021-use-webots-for-virtual-robot-visualization.md).

For Zero deployment, SSH key provisioning, and the boot-supervised tunnel,
follow the required [Zenoh deployment guide](docs/BUS.md). Do not expose the
Zenoh router directly to the LAN.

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

The standalone dry-run host command still performs no I/O. Supply the robot ID,
measured geometry, and a sample body-velocity command:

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
it can execute only the explicitly enabled forward obstacle-guarded task and
the dashboard's live velocity teleoperation.
See [MOTION_TASKS.md](docs/MOTION_TASKS.md) for its configuration, limits, and
server API. The agent requires the binary Pico UART and reports button
state/count, bumpers, and front range from the Pico's 50 Hz snapshots. It also
reports health from the Pico's task telemetry and the Zero host, Pico
firmware, and Pico board versions. It reports raw encoder counts, but measured
motion remains unknown because counts are not yet converted to wheel speed.

Configure the Zero W serial port before connecting it to the Pico:

1. Run `sudo raspi-config`.
2. Under **Interface Options > Serial Port**, disable the serial login shell
   and enable the serial hardware.
3. Reboot, then confirm `/dev/serial0` exists. The agent link uses 460800
   baud, 8N1, with no hardware flow control.

Set `REDBOT_SERIAL_DEVICE=/dev/serial0` for mandatory binary snapshots,
button/bumpers, range telemetry, and LED commands. The agent defaults the Zero
buzzer to BCM GPIO17; install the `pi` extra and wire it as described in
[WIRING.md](docs/WIRING.md). Only one process can own the UART; stop
`redbot-agent` before running any standalone UART tool.

#### Current Zero-to-Pico agent link

The agent requires the static FreeRTOS binary UART firmware described below.
It reports sensor snapshots to the server and forwards server LED targets.
The image supports motor commands for the opt-in forward task; keep motor
power disconnected until the drive and safety hardware have been checked.
Install the optional Pi GPIO extra only if using the button buzzer:

```sh
python3 -m pip install -e "./host[pi]"
```

Set the required agent environment in `/etc/redbot-swarm/agent.env` and keep
the supervised tunnel and agent services enabled:

```ini
REDBOT_ROBOT_CONFIG=/home/<user>/robot.toml
REDBOT_SERIAL_DEVICE=/dev/serial0
REDBOT_BUZZER_GPIO=17
```

See [BUS.md](docs/BUS.md) for the complete service and tunnel installation.
With the HC-SR04 wired as described in [WIRING.md](docs/WIRING.md), the Pico
samples range at 10 Hz and the agent reports range, bumpers, and the persisted
Zero-side button press count. The dashboard's Sensors column displays the
latest reported values.

The [Pico 2 W controller project](firmware/pico2_controller/) supports
open-loop L298N output through binary wheel-target packets; the Zero agent
also sends wheel targets for the opt-in forward task. Use `redbot-uart-test` only for isolated,
explicitly supervised bench experiments. Keep motor power disconnected during
initial bring-up, verify a separate motor-disable path before attaching
motors, and never run a standalone tool while the agent owns `/dev/serial0`.

The LED subsystem can be set independently from the Zero. This command lights
only the left A LED at full brightness; omitted levels default to zero. The
last LED levels remain set until another LED command or a Pico reset, and the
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
firmware core defines PID, H-bridge mapping, wheel-target scaling, HC-SR04
pulse conversion, MPU-6050, SHT41, and INA260 access, and the motor watchdog.

### Hardware check for a new robot

The standalone [hardware check](firmware/hardware_check/) exercises the Pico's
sensors and actuators without the Zero; it does not use the host UART. Check
the wiring against [WIRING.md](docs/WIRING.md) first, including the level
shifter on the HC-SR04's 5 V ECHO output. Results are printed on UART0
(GP16/GP17) at 115200 baud, 8N1:

1. At boot, each LED lights in turn while its name is printed.
2. Button and bumper changes are printed as they happen. Range, IMU,
   SHT41, and INA260 readings, or specific errors, and encoder counts are
   printed once a second. Turn each wheel by hand to check its encoder.
3. Raise the wheels, connect motor power, and press the GP14 button. After
   three seconds the left motor, right motor, then both run forward and
   reverse. Each run ramps from 20% to 100% duty in 10% steps, two seconds
   apart, and prints each value; note the duty at which each wheel starts to
   turn. The sequence takes about two minutes. Press the button or either
   bumper to stop.

The firmware cannot sense whether an LED or motor responded, so compare what
you see with the printed step. The button and bumpers do not replace a
hardware motor-disable path. Flash the bench controller again afterwards.

Build it from the repository root with
`PICO_SDK_PATH` set to the Pico SDK and `PICO_TOOLCHAIN_PATH` set to the
directory containing `arm-none-eabi-gcc`:

```powershell
cmake -S firmware\hardware_check -B firmware\build\hardware-check -G Ninja -DPICO_BOARD=pico2_w -DPICO_NO_PICOTOOL=ON -DPICO_SDK_PATH="$env:PICO_SDK_PATH" -DPICO_TOOLCHAIN_PATH="$env:PICO_TOOLCHAIN_PATH"
cmake --build firmware\build\hardware-check
```

With `picotool` installed, convert the ELF to a UF2:

```powershell
picotool uf2 convert firmware\build\hardware-check\redbot_hardware_check.elf firmware\build\hardware-check\redbot_hardware_check.uf2 --family rp2350-arm-s
```

Load the UF2 in BOOTSEL mode, or program the ELF over SWD with the Debug Probe.

### Static FreeRTOS binary UART bench controller

The separate [Pico 2/2 W bench controller](firmware/pico2_controller/) uses
FreeRTOS and COBS/CRC16 UART at 460800 baud. **Keep motors physically
disconnected or unpowered during initial bring-up**: motor outputs start low,
but a valid wheel-target command drives them open-loop. They stop when no
valid command arrives for 800 ms. It also provides the four LEDs, debounced button
and bumpers, HC-SR04 readings, MPU-6050 samples, SHT41 readings, INA260
supply voltage and current, raw wheel encoder counts, and a once-per-second
firmware version and FreeRTOS task-health report. Sequence-drop counters are
not yet reported. See the [controller README](firmware/pico2_controller/README.md)
for its software stack, tasks and motor stop behavior.

Install the Pico SDK/toolchain as above, and obtain FreeRTOS-Kernel V11.3.3
with its Community-Supported-Ports submodule. Set `FREERTOS_KERNEL_PATH` to
that checkout. For example, from the repository root in PowerShell:

```powershell
$env:FREERTOS_KERNEL_PATH = "C:\path\to\FreeRTOS-Kernel"
cmake -S firmware\pico2_controller -B firmware\build\pico2w-bench -G Ninja -DPICO_BOARD=pico2_w
cmake --build firmware\build\pico2w-bench --parallel
```

Both Pico images assemble a PIO program with `pioasm`. The Raspberry Pi Pico
extension installs it; without the extension, the SDK builds it and needs a
native C++ compiler.

Use `-DPICO_BOARD=pico2` for a Pico 2. Each build embeds the output of
`git describe --tags --always --dirty` (or `unknown` without Git) as the
firmware version that the Zero reports, so rebuild after committing or tagging.
Open `firmware\pico2_controller` as its own VS Code folder to use its
**Compile Project** and **Flash** tasks, which
build in `firmware\pico2_controller\build`. VS Code only reads environment
variables at startup, so set `FREERTOS_KERNEL_PATH` as a persistent user
environment variable and restart VS Code; after one successful configure, the
build folder keeps the path. As with the hardware check project below, do not
accept an offer to import the folder as a Raspberry Pi Pico project. Its Flash
task programs the bench controller ELF, not the hardware check. UART0 debug
output remains at 115200 baud. Hardware operation and long-duration stability
still require bench verification.

The Zero agent uses this firmware unconditionally: binary UART1 at 460800
baud, 50 Hz snapshots, and 10 Hz range sampling. There is no UART
protocol selector or telemetry feature flag. Install the required host
dependencies and configure `REDBOT_ROBOT_CONFIG` and
`REDBOT_SERIAL_DEVICE=/dev/serial0` in the protected service environment;
restart `redbot-agent.service` after flashing. Keep motors disconnected or
unpowered until the drive and safety hardware have been checked, because this
image accepts motor commands. For a standalone LED check, stop the agent and
run `redbot-led-test`. Returning to an older deployment requires a coordinated
software and firmware rollback, not a setting change. Update the
agent and firmware together: an older agent logs and discards this firmware's
version and health packets, and a newer agent reports unknown health and no
firmware version for older firmware.

### VS Code Run and Debug

Open `firmware\hardware_check` as its own VS Code folder with the Raspberry Pi
Pico extension installed, then select **RedBot hardware check (SWD)** from Run
and Debug and press F5. The `Compile Project` task runs
`Configure Project` and builds the ELF in `firmware\hardware_check\build`;
Cortex-Debug uses the Debug Probe over CMSIS-DAP and stops at `main`, where you
can set breakpoints and inspect variables. Continue execution to start the LED
sequence. Halting the CPU does not stop motor PWM, so disconnect motor power
before using breakpoints. The `Flash` task (also used by **Raspberry Pi Pico:
Flash Pico Project (SWD)**) builds, flashes, verifies, and resets the board.
Run it from **Terminal > Run Task > Flash**. UART output remains on the Debug
Probe's serial port at 115200 baud, 8N1, with DTR enabled. This debug UART is
separate from the host link on UART1 GP8/GP9.

The project is already set up for the extension: the header at the top of
`CMakeLists.txt` selects the extension-managed SDK and toolchain under
`~\.pico-sdk` unless `PICO_SDK_PATH` and `PICO_TOOLCHAIN_PATH` are passed to
CMake. Do not accept an offer to import the folder as a Raspberry Pi Pico
project; the import regenerates `CMakeLists.txt`, `pico_sdk_import.cmake`, and
the `.vscode` files. After switching the SDK or toolchain version, delete
`firmware\hardware_check\build` before building again.

The host-side firmware CTest target requires a native C compiler in addition
to CMake; keep it in a separate native build directory from the Pico
cross-build.
