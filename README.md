# RedBot Swarm

Starter workspace for a network-controlled differential-drive robot, designed
to grow into a multi-robot system.

## First milestone

The initial software boundary is:

- **Remote commands (Zero 2 W):** receive a body-velocity command for one
  robot, using a robot-specific command key.
- **Motion control (Zero 2 W):** convert linear velocity and yaw rate into
  left and right wheel angular-velocity targets.
- **I/O control (Pico 2 W):** drive the two H-bridge channels and stop the
  motors when commands go stale.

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

These tests do not require the Pico SDK or connected hardware. The current
firmware core defines PID, H-bridge signal mapping, and a command watchdog; a
board-specific GPIO/PWM adapter and the remote transport are intentionally not
configured until the exact motor driver and inter-board link are confirmed.
Running the firmware CTest target requires a native C compiler in addition to
CMake. For an embedded cross-build, disable the host test target with
`-DBUILD_TESTING=OFF` and provide the relevant board toolchain.
