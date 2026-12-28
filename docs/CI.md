# Continuous integration

The CI pipeline is defined in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).
This document explains what each job checks, how the jobs relate, and how to
run the same checks locally. The workflow is the source of truth; update this
page in the same change when jobs, commands, timeouts or artifacts change.

## Triggers and workflow-level settings

The workflow runs on:

- every `push`;
- every `pull_request`;
- a manual `workflow_dispatch` from the GitHub Actions page.

All jobs run on `ubuntu-latest` with no dependency between them, so a failure
in one job does not hide the result of another. The workflow sets:

- `permissions: contents: read` — jobs cannot push or change repository
  settings;
- a concurrency group of `${{ github.workflow }}-${{ github.ref }}` with
  `cancel-in-progress: true` — a newer push or pull-request update cancels the
  older run for the same ref;
- a `timeout-minutes` on every job so a stalled step cannot hold a runner
  indefinitely.

## Pipeline overview

```mermaid
flowchart TB
    trigger["Trigger<br/>push · pull_request · workflow_dispatch"] --> guard["Concurrency: latest run per ref wins<br/>permissions: contents read only"]

    guard --> hygiene
    guard --> tests
    guard --> firmware
    guard --> contracts

    subgraph hygiene["Repository and workflow hygiene"]
        direction LR
        ruff["Lint (Ruff)<br/>ruff check + format --check"] --- typecheck["Type check<br/>mypy"] --- actionlint["Workflow lint<br/>actionlint + shellcheck"]
        ruff --- requirements["Requirement links<br/>check_requirements.py"]
    end

    subgraph tests["Python test suites"]
        direction LR
        host["Host tests<br/>host/tests"] --- server["Server tests<br/>server/tests"]
    end

    subgraph firmware["Firmware checks"]
        direction LR
        fwcore["Firmware core tests<br/>ctest + ASan/UBSan"] --- cppcheck["Static analysis<br/>cppcheck"] --- pico["Pico cross-build<br/>4-entry matrix"]
    end

    subgraph contracts["Contracts and deployment"]
        direction LR
        proto["Protobuf contract generation<br/>Python + C++ codegen check"] --- tunnel["Supervised SSH tunnel<br/>real systemd + sshd test"]
    end

    pico --> artifacts[("Run artifacts<br/>pico-firmware-*.uf2 and .elf<br/>14-day retention")]
```

## What each job protects

```mermaid
flowchart LR
    subgraph inputs["Repository inputs"]
        wf[".github/workflows/ci.yml"]
        pysrc["host/ · server/ · tools/"]
        fwcore["firmware/src · drivers · include"]
        picoproj["firmware/pico2_controller<br/>firmware/hardware_check"]
        protofile["proto/redbot/v1/robot.proto<br/>host/src/redbot/v1/robot_pb2.py"]
        unit["deploy/systemd<br/>config/zenoh-ssh.example.conf"]
        req["docs/REQUIREMENTS.md<br/>Verifies tags in tests"]
    end

    wf --> j_actionlint["Workflow lint"]
    pysrc --> j_ruff["Lint (Ruff)"]
    pysrc --> j_typecheck["Type check (mypy)"]
    pysrc --> j_host["Host tests"]
    pysrc --> j_server["Server tests"]
    fwcore --> j_fwcore["Firmware core tests"]
    fwcore --> j_cppcheck["cppcheck"]
    picoproj --> j_pico["Pico build matrix"]
    protofile --> j_proto["Protobuf contract generation"]
    unit --> j_tunnel["Supervised SSH tunnel"]
    req --> j_req["Requirement links"]
```

## Jobs

Each job starts by checking out the repository. The summary below lists the
job name as shown in GitHub Actions, its key, timeout and purpose.

| Job key | Display name | Timeout | Purpose |
| --- | --- | --- | --- |
| `lint` | Lint (Ruff) | 5 min | Python lint and formatting |
| `typecheck` | Type check (mypy) | 10 min | Static type checking for `host/` and `server/` |
| `actionlint` | Workflow lint (actionlint) | 5 min | Validate `.github/workflows` |
| `requirements` | Requirement links | 5 min | Keep requirements and test tags in sync |
| `host-tests` | Host tests (Python) | 10 min | Unit tests for `host/` |
| `server-tests` | Server tests (Python) | 10 min | Unit and integration tests for `server/` |
| `firmware-tests` | Firmware core tests (C) | 10 min | Portable C tests under ASan and UBSan |
| `firmware-static-analysis` | Firmware static analysis (cppcheck) | 10 min | Static analysis of the firmware core and drivers |
| `pico-build` | Pico build (`${{ matrix.name }}`) | 15 min | Cross-compile the Pico targets and upload firmware |
| `bus-tests` | Protobuf contract generation | 10 min | Verify generated contracts match the schema |
| `tunnel-tests` | Supervised SSH tunnel (Linux) | 5 min | Exercise the systemd SSH tunnel end to end |

### Lint (Ruff) — `lint`

Lints and format-checks the Python code in `host`, `server` and `tools`
(package `ruff>=0.9,<1`, Python 3.11):

```sh
ruff check host server tools
ruff format --check host server tools
```

Both commands read the repository [`ruff.toml`](../ruff.toml):
`line-length = 88`, `target-version = "py311"`, the generated bindings in
`host/src/redbot/v1` excluded, and the rule families `E4`, `E7`, `E9`, `F`,
`I`, `UP`, `B` enabled. The job fails on any lint finding or any file that is
not Ruff-formatted.

### Type check (mypy) — `typecheck`

Installs both packages, mypy and the stub packages for the typed third-party
dependencies, then type-checks the host and server packages:

```sh
python -m mypy
```

The configuration is in the repository [`mypy.ini`](../mypy.ini). It sets
`python_version = 3.11`, limits the check to `host/src/redbot_swarm` and
`server/src/redbot_swarm_server`, excludes the generated bindings in
`host/src/redbot/v1`, and ignores missing imports for the optional or
hardware-only `gpiozero`, `picamera2` and `PIL` modules. The stub packages
`types-protobuf` and `types-pyserial` supply the types for the Protobuf and
serial runtime dependencies.

The job does not check the test suites or `tools/`; it checks the shipped host
and server modules. Start no broader than this and widen `files` in `mypy.ini`
as modules gain annotations.

### Workflow lint (actionlint) — `actionlint`

Downloads actionlint `v1.7.12` for Linux from the release page, verifies the
tarball's SHA-256 checksum before extracting it, and runs it over the
workflows in `.github/workflows`:

```sh
actionlint -color
```

The GitHub-hosted Ubuntu runner includes `shellcheck`, which actionlint
detects automatically, so `run:` script blocks are shell-linted as well. This
job catches invalid workflow expressions, unknown contexts, bad YAML structure,
deprecated runner/action patterns and shell script mistakes before a branch is
pushed.

### Requirement links — `requirements`

Runs the repository's requirement traceability check:

```sh
python tools/check_requirements.py
```

The script parses [REQUIREMENTS.md](REQUIREMENTS.md) and the `Verifies:` tags
in `host/tests/test_*.py`, `server/tests/test_*.py`, `tools/test_*.py` and
`firmware/tests/test_*.c`. It rejects unknown requirement IDs, tags that are
not directly above a test, implemented requirements that claim `Test` without
a tagged test, and tagged tests for requirements that do not list `Test`. It
confirms the links exist; judging whether a test is adequate remains a review
responsibility.

### Host tests (Python) — `host-tests`

Installs the host package and runs its unit tests with `unittest` (Python
3.11, `PYTHONPATH=host/src`):

```sh
python -m pip install -e ./host
python -m unittest discover -s host/tests -v
```

These tests cover the agent state machine, UART packet decoding and encoding,
the forward task, kinematics and remote keys, camera handling, task audio,
the GPIO buzzer, the LED and UART test commands, robot configuration and the
shared UART test vectors. The bus is mocked in these tests, so they need no
hardware and no Zenoh router.

### Server tests (Python) — `server-tests`

Installs the host package and the server with its test extra, then runs the
server suite:

```sh
python -m pip install -e ./host -e "./server[test]"
python -m unittest discover -s server/tests -v
```

The suite covers the FastAPI application, SQLite store, CLI, director and the
Zenoh integration tests; the integration tests open an in-process Zenoh router
on a loopback port, so no external `zenohd` is required.

### Firmware core tests (C) — `firmware-tests`

Configures the portable firmware core in Debug mode with warnings as errors
and both sanitizers enabled:

```sh
cmake -S firmware -B firmware/build \
  -DBUILD_TESTING=ON \
  -DCMAKE_BUILD_TYPE=Debug \
  -DCMAKE_C_FLAGS="-Wall -Wextra -Werror -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all" \
  -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=address,undefined"
cmake --build firmware/build --parallel
ctest --test-dir firmware/build --output-on-failure --no-tests=error --timeout 60
```

- Debug keeps `assert` active; `-Wall -Wextra -Werror` treats compiler warnings
  as errors.
- AddressSanitizer and UndefinedBehaviorSanitizer catch out-of-bounds access,
  use of uninitialized state and undefined behavior in the portable code.
  `-fno-sanitize-recover=all` makes any sanitizer report fail the test run
  instead of continuing.
- `--no-tests=error` fails the job if no test is discovered; `--timeout 60`
  bounds a hung test.

The tests cover PID, H-bridge mapping, wheel-target scaling, the obstacle
guard, COBS/CRC packet protocol, the motor watchdog, and the HC-SR04, MPU-6050
and SHT41 drivers. The shared UART vectors in
`protocol/uart_v1_test_vectors.tsv` are exercised by both this C suite and the
host Python suite. The suite does not need the Pico SDK or connected hardware.

### Firmware static analysis (cppcheck) — `firmware-static-analysis`

Installs `cppcheck` from the Ubuntu package repository and scans the firmware
core, drivers and headers:

```sh
cppcheck \
  --enable=warning,style,performance,portability \
  --std=c11 \
  --inline-suppr \
  --error-exitcode=1 \
  --suppress=missingIncludeSystem \
  -Ifirmware/include -Ifirmware/drivers \
  firmware/src firmware/drivers firmware/include
```

- `warning,style,performance,portability` is used instead of `--enable=all`:
  `--enable=all` reports `staticFunction` findings for functions that are used
  by the Pico `main.c` but are not in the analysed file set.
- `--error-exitcode=1` makes any finding fail the job.
- `--inline-suppr` allows a targeted `// cppcheck-suppress <id>` comment when
  a finding is intentional.
- `missingIncludeSystem` is suppressed because system headers and the Pico SDK
  are not present in this host build.

### Pico build matrix — `pico-build`

Cross-compiles the Pico firmware projects for each board and configuration.
Each matrix entry is a separate job (`fail-fast: false`, so one failing entry
does not cancel the others). Every entry checks out the repository, checks out
the Pico SDK `2.3.1`, installs `gcc-arm-none-eabi`, configures CMake with
`PICO_BOARD` and any extra option, builds, and uploads the resulting
`*.uf2` and `*.elf` files:

| Matrix name | Project | Board | Options | Artifact |
| --- | --- | --- | --- | --- |
| controller, Pico 2 W | `pico2_controller` | `pico2_w` | — | `pico-firmware-pico2_controller-pico2_w` |
| controller, Pico 2 | `pico2_controller` | `pico2` | — | `pico-firmware-pico2_controller-pico2` |
| controller stall test | `pico2_controller` | `pico2_w` | `-DREDBOT_STALL_TEST=ON` | `pico-firmware-pico2_controller-pico2_w-stall-test` |
| hardware check | `hardware_check` | `pico2_w` | — | `pico-firmware-hardware_check-pico2_w` |

The `pico2_controller` entries also check out FreeRTOS-Kernel `V11.3.3` with
its submodules and set `FREERTOS_KERNEL_PATH`; the `hardware_check` entry
skips that checkout. The stall-test entry builds the same controller with
`REDBOT_STALL_TEST`, a bench-only image that stalls the UART task on a button
press for the motor stop test described in the
[controller README](../firmware/pico2_controller/README.md).

Artifacts are uploaded with `actions/upload-artifact@v4`, fail the job if no
`*.uf2` or `*.elf` file is found, and are kept for 14 days. CI builds the
images but never flashes or runs them on hardware.

### Protobuf contract generation — `bus-tests`

Installs the Protobuf compiler, `libprotobuf-dev` and the host `codegen`
extra, then regenerates the contract and checks it in place:

```sh
python tools/generate_proto.py --cpp-out "$RUNNER_TEMP/redbot-proto"
git diff --exit-code -- host/src/redbot/v1/robot_pb2.py host/src/redbot/v1/robot_pb2.pyi
c++ -std=c++17 -I"$RUNNER_TEMP/redbot-proto" -c "$RUNNER_TEMP/redbot-proto/redbot/v1/robot.pb.cc" -o "$RUNNER_TEMP/robot.pb.o"
```

- `git diff --exit-code` fails if the checked-in `robot_pb2.py` or
  `robot_pb2.pyi` does not match what `proto/redbot/v1/robot.proto` generates.
- Compiling the generated C++ checks that the schema produces valid C++
  bindings.

### Supervised SSH tunnel (Linux) — `tunnel-tests`

Installs `openssh-server` and runs the integration test as root:

```sh
sudo python3 tools/test_zenoh_tunnel.py
```

The test requires root and a running Linux systemd manager, which the Ubuntu
runner provides. It starts an isolated `sshd` on a loopback port, renders a
runtime systemd unit from `deploy/systemd/redbot-zenoh-tunnel@.service` and a
client configuration from `config/zenoh-ssh.example.conf`, then verifies boot
retries before the server is reachable, strict host-key verification (the
tunnel stays blocked until the host key is in `known_hosts`), a loopback-only
listener, and recovery after the SSH connection process is terminated. It
verifies requirement COM-007.

## What CI does not do

- It does not run the firmware on a Pico or any other hardware and does not
  flash devices; the hardware bench procedures are in
  [REQUIREMENTS.md](REQUIREMENTS.md) and
  [firmware/pico2_controller/README.md](../firmware/pico2_controller/README.md).
- It does not run the Zenoh tunnel test on Windows; the job is Linux-only.
- It does not type-check the test suites or `tools/`, and dependency
  vulnerability auditing is not configured yet.

## Running the checks locally

| Check | Command |
| --- | --- |
| Ruff lint | `ruff check host server tools` |
| Ruff format | `ruff format --check host server tools` |
| Type check | `python -m mypy` |
| Workflow lint | `actionlint .github/workflows` (install shellcheck for script checks) |
| Requirement links | `python tools/check_requirements.py` |
| Host tests | `$env:PYTHONPATH = "host\src"; python -m unittest discover -s host\tests -v` |
| Server tests | `python -m unittest discover -s server\tests -v` |
| Firmware core tests | the `cmake`, `cmake --build` and `ctest` commands in the `firmware-tests` section |
| cppcheck | the `cppcheck` command in the `firmware-static-analysis` section |
| Protobuf contracts | `python tools/generate_proto.py --cpp-out <directory>` then `c++ -std=c++17 -I<directory> -c <directory>/redbot/v1/robot.pb.cc -o robot.pb.o` |
| SSH tunnel test | `sudo python3 tools/test_zenoh_tunnel.py` on Linux with systemd |

`ruff format --check` verifies formatting; `ruff format host server tools`
rewrites the Python files to match [`ruff.toml`](../ruff.toml).

## Changing the pipeline

When you add, remove or change a job:

1. Update `.github/workflows/ci.yml`.
2. Update the diagram, job table and job section in this document, and the
   summary in the [README](../README.md#develop) if the change is visible
   there.
3. Keep job timeouts and the concurrency settings in place; a new job should
   include its own timeout.
4. Pin external tool downloads by version and verify checksums where practical,
   as the `actionlint` job does.
