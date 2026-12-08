# RedBot Swarm

Starter workspace for a network-controlled differential-drive robot, designed
to grow into a multi-robot system.

## First milestone

The initial software boundary is:

- **Remote commands (Zero W interim / Zero 2 W target):** receive a
  body-velocity command for one robot, using a robot-specific command key.
- **Motion control (Zero W interim / Zero 2 W target):** convert linear
  velocity and yaw rate into left and right wheel angular-velocity targets.
- **I/O control (Pico 2 W):** drive the two H-bridge channels and stop the
  motors when commands go stale.

The Zero 2 W remains the intended host target. An original Zero W can be used
for interim development with an ARMv6-compatible 32-bit OS and Python 3.11 or
newer. The current host package has no runtime dependencies, but validate
future transport dependencies and command rates on the Zero W before relying
on it for the complete robot. See
[ADR-0005](docs/adr/0005-use-zero-w-as-interim-host.md).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the architecture and
[docs/WIRING.md](docs/WIRING.md) for the hardware details that must be confirmed
before connecting motors. See [docs/adr/](docs/adr/README.md) for architecture
decisions and their rationale.

## Develop

The [CI workflow](.github/workflows/ci.yml) runs both test suites on every push
and pull request, and can be started manually from GitHub Actions. Its firmware
build uses Debug mode to keep assertions active and treats compiler warnings
as errors. Outdated runs are cancelled, and job and test timeouts bound stalled
runs. CTest fails if no tests are discovered.

Run the host-side unit tests from the repository root:

```powershell
$env:PYTHONPATH = "host\src"
python -m unittest discover -s host\tests -v
```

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
outputs off. It exercises direction/PWM mapping and command-loss stopping, but
not encoder feedback, closed-loop PID, transport, or real motor-driver
behavior. It does not connect to a Zero or PC while running and is not a
motor-driver firmware image. It sends progress messages over UART0 on GP16/GP17
at 115200 baud, 8N1.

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
[docs/WIRING.md](docs/WIRING.md) for the temporary LED/button pin map and
electrical requirements. The host-side firmware CTest target requires a
native C compiler in addition to CMake; keep it in a separate native build
directory from the Pico cross-build.
