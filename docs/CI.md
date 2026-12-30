# Continuous integration

The CI pipeline is defined in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).
This document explains what each job checks, how the jobs relate, and how to
run the same checks locally. The workflow is the source of truth; update this
page in the same change when jobs, commands, timeouts or artifacts change.

## Triggers and workflow-level settings

The workflow runs on:

- every `push`;
- every `pull_request`;
- a manual `workflow_dispatch` from the GitHub Actions page;
- a weekly `schedule` (Mondays at 06:00 UTC).

The scheduled run exists to notice two things a pull request cannot: an
advisory published against a dependency that is already released, and an
upstream release that breaks the unpinned dependency ranges in the two
`pyproject.toml` files. It runs the whole pipeline, including the
[dependency audit](#dependency-audit-pip-audit--vulnerabilities), which is the
only job that does not also run on pushes and pull requests.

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
    trigger["Trigger<br/>push · pull_request · workflow_dispatch · weekly schedule"] --> guard["Concurrency: latest run per ref wins<br/>permissions: contents read only"]

    guard --> hygiene
    guard --> tests
    guard --> firmware
    guard --> contracts

    subgraph hygiene["Repository and workflow hygiene"]
        direction LR
        ruff["Lint (Ruff)<br/>ruff check + format --check"] --- typecheck["Type check<br/>mypy"] --- actionlint["Workflow lint<br/>actionlint + shellcheck"]
        ruff --- requirements["Requirement links<br/>check_requirements.py"]
        typecheck -.- audit["Dependency audit<br/>pip-audit · scheduled only"]
    end

    subgraph tests["Python test suites"]
        direction LR
        host["Host tests<br/>host/tests"] --- server["Server tests<br/>server/tests"] --- sil["Software-in-the-loop tests<br/>tests/sil"]
    end

    subgraph firmware["Firmware checks"]
        direction LR
        fwcore["Firmware core tests<br/>ctest + ASan/UBSan"] --- cppcheck["Static analysis<br/>cppcheck"] --- tidy["Static analysis<br/>clang-tidy"] --- pico["Pico cross-build<br/>4-entry matrix"]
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
        pysrc["host/ · server/ · tests/ · tools/"]
        fwcore["firmware/src · drivers · include"]
        picoproj["firmware/pico2_controller<br/>firmware/hardware_check"]
        protofile["proto/redbot/v1/robot.proto<br/>host/src/redbot/v1/robot_pb2.py"]
        unit["deploy/systemd<br/>config/zenoh-ssh.example.conf"]
        req["docs/REQUIREMENTS.md<br/>Verifies tags in tests"]
        deps["host/pyproject.toml<br/>server/pyproject.toml"]
    end

    wf --> j_actionlint["Workflow lint"]
    pysrc --> j_ruff["Lint (Ruff)"]
    pysrc --> j_typecheck["Type check (mypy)"]
    pysrc --> j_host["Host tests"]
    pysrc --> j_server["Server tests"]
    fwcore --> j_fwcore["Firmware core tests"]
    fwcore --> j_cppcheck["cppcheck"]
    fwcore --> j_tidy["clang-tidy"]
    picoproj --> j_pico["Pico build matrix"]
    pysrc --> j_sil["Software-in-the-loop tests"]
    fwcore --> j_sil
    picoproj --> j_sil
    protofile --> j_proto["Protobuf contract generation"]
    unit --> j_tunnel["Supervised SSH tunnel"]
    req --> j_req["Requirement links"]
    deps --> j_audit["Dependency audit"]
```

## Jobs

Each job starts by checking out the repository. The summary below lists the
job name as shown in GitHub Actions, its key, timeout and purpose.

| Job key | Display name | Timeout | Purpose |
| --- | --- | --- | --- |
| `lint` | Lint (Ruff) | 5 min | Python lint and formatting |
| `typecheck` | Type check (mypy) | 10 min | Static type checking for `host/` and `server/` |
| `vulnerabilities` | Dependency audit (pip-audit) | 10 min | Check the installed dependencies for known advisories |
| `actionlint` | Workflow lint (actionlint) | 5 min | Validate `.github/workflows` |
| `requirements` | Requirement links | 5 min | Keep requirements and test tags in sync |
| `host-tests` | Host tests (Python) | 10 min | Unit tests for `host/` |
| `server-tests` | Server tests (Python) | 10 min | Unit and integration tests for `server/` |
| `firmware-tests` | Firmware core tests (C) | 10 min | Portable C tests under ASan and UBSan |
| `sil-tests` | Software-in-the-loop tests | 10 min | Run the server, Zero agent and Pico controller code together |
| `firmware-static-analysis` | Firmware static analysis (cppcheck) | 10 min | Static analysis of the firmware core and drivers |
| `firmware-clang-tidy` | Firmware static analysis (clang-tidy) | 10 min | Clang analyzer and bug-finding checks on the firmware core |
| `pico-build` | Pico build (`${{ matrix.name }}`) | 15 min | Cross-compile the Pico targets and upload firmware |
| `bus-tests` | Protobuf contract generation | 10 min | Verify generated contracts match the schema |
| `tunnel-tests` | Supervised SSH tunnel (Linux) | 5 min | Exercise the systemd SSH tunnel end to end |

### Lint (Ruff) — `lint`

Lints and format-checks the Python code in `host`, `server`, `tests` and
`tools` (package `ruff>=0.9,<1`, Python 3.11):

```sh
ruff check host server tests tools
ruff format --check host server tests tools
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

### Dependency audit (pip-audit) — `vulnerabilities`

Installs the host package, the server with its test extra and `pip-audit`, then
audits the installed environment against the published advisory databases:

```sh
python -m pip install --upgrade pip setuptools -e ./host -e "./server[test]" "pip-audit>=2.9,<3"
python -m pip_audit --skip-editable --desc
```

- `--skip-editable` ignores the two local packages `redbot-swarm-host` and
  `redbot-swarm-server`, which are installed in editable mode and are not on
  PyPI.
- `--desc` prints the advisory description so the CI log is readable without
  looking up each ID.
- The command exits non-zero if any known vulnerability is reported, which
  fails the job.
- `pip` and `setuptools` are upgraded in the same step: a fresh virtual
  environment can ship a `setuptools` old enough to have advisories of its own,
  and without the upgrade the audit would report the build tool instead of the
  project's dependencies.
- `--strict` is not used: it is incompatible with `--skip-editable` and fails
  the audit on the two local editable packages.
- The job carries `if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'`,
  so it runs on the weekly schedule and on manual runs only, not on pushes or
  pull requests. A newly published advisory must not turn an unrelated pull
  request red.

The two `pyproject.toml` files declare compatibility ranges rather than pinned
versions, and the repository has no lockfile, so the audit resolves the
current environment on every run: it reports advisories for whatever the ranges
install that day. It audits the test extra as well because that extra is what
CI installs; if `httpx2` is not a runtime requirement of a deployment, ignore
its findings deliberately rather than by dropping the extra. The `pi` extra
(`gpiozero`, `lgpio`) is not installed here: it is hardware-only and `lgpio`
is a C extension, so the job audits the dependencies CI and the server
actually install.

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
in `host/tests/test_*.py`, `server/tests/test_*.py`, `tests/sil/test_*.py`,
`tools/test_*.py` and `firmware/tests/test_*.c`. It rejects unknown requirement IDs, tags that are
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
the forward task, kinematics and teleop limits, remote keys, camera handling,
task audio,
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

### Software-in-the-loop tests — `sil-tests`

Builds the Pico controller as a Linux program and runs it with the real server
and Zero agent. The job checks out FreeRTOS-Kernel `V11.3.3` for its POSIX
port; the Pico SDK is not needed. To run it on Linux or WSL, with
`FREERTOS_KERNEL_PATH` set to a kernel checkout:

```sh
python -m pip install -e ./host -e ./server
cmake -S firmware/sim -B build/sim -DCMAKE_BUILD_TYPE=Debug
cmake --build build/sim --parallel
REDBOT_PICO_SIM="$PWD/build/sim/redbot_pico_sim" python -m unittest discover -s tests/sil -v
```

The tests are skipped when `REDBOT_PICO_SIM` is not set. They queue a forward
task through the HTTP API and check the simulated motor outputs when an obstacle
approaches, the agent is killed, the front bumper is pressed, the range sensor
stops responding, the task is cancelled, and the Zenoh router is down. They also
check that the motors stay off after boot, and after a stalled `uart` task resets
the Pico. The stall test uses `redbot_pico_sim_stall`, which the same build
places next to `redbot_pico_sim`. Another test checks that MPU-6050 and SHT41
readings, errors and recovery reach the server. The last one starts a second robot
with `tools/virtual_robot.py` and drives it to an obstacle. The job also runs
the Webots bridge conversion tests with `python -m unittest discover -s tools
-p "test_webots_bridge.py" -v`, which need no Webots installation. See
[ARCHITECTURE.md](ARCHITECTURE.md#software-in-the-loop-test) for what is real
and what is simulated.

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

### Firmware static analysis (clang-tidy) — `firmware-clang-tidy`

Installs `clang-tidy` from the Ubuntu package repository and runs it over the
firmware core and driver sources:

```sh
clang-tidy firmware/src/*.c firmware/drivers/*.c \
  -- -std=c11 -Wall -Wextra -Ifirmware/include -Ifirmware/drivers
```

The check list, warning policy and header filter live in the repository
[`.clang-tidy`](../.clang-tidy), which clang-tidy picks up from the working
directory. It enables the `clang-analyzer-*` path-sensitive checks,
`bugprone-*`, `clang-diagnostic-*`, `performance-*` and `portability-*`, and
sets `WarningsAsErrors: "*"`, so any finding fails the job.

- Two noisy checks are disabled: `bugprone-signed-bitwise` (the CRC and
  register math intentionally mixes signed and unsigned operands) and
  `clang-analyzer-security.insecureAPI.DeprecatedOrUnsafeBufferHandling`
  (it asks for the optional C11 Annex K `memcpy_s`, which neither the host
  build nor the Pico toolchain provides).
- `-- -std=c11 -Wall -Wextra -Ifirmware/include -Ifirmware/drivers` supplies
  the same flags the `firmware-tests` build uses instead of a
  `compile_commands.json`; no CMake configure step is needed.
- `HeaderFilterRegex` in `.clang-tidy` limits findings to the firmware
  headers, drivers and sources, so system headers stay silent.
- The job covers `firmware/src` and `firmware/drivers` only. The Pico
  `main.c` files need the Arm cross toolchain and Pico SDK headers, and the
  test file pulls in host-only deprecation noise, so neither is checked here.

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

The Arm toolchain packages (about 575 MB) are kept in the GitHub Actions cache,
so most runs do not depend on the Ubuntu package mirror. On a cache miss, the
job downloads them with up to three attempts of two minutes each. After a failed
attempt it stops using the runner's preferred mirror. The cache key
contains the Ubuntu release; to pick up newer packages within a release, raise
the `-v1` suffix of the key in `ci.yml`.

Artifacts are uploaded with `actions/upload-artifact@v7`, fail the job if no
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

## Dependency updates (Dependabot)

[`.github/dependabot.yml`](../.github/dependabot.yml) keeps the manifests
current without a lockfile. It opens weekly pull requests (Mondays 06:00 UTC)
for:

- Python dependencies in `/host` and `/server`, grouped per directory so one
  pull request bumps all of a package's dependencies together;
- the GitHub Actions used in `.github/workflows`, in a separate
  `github-actions` ecosystem entry.

Every Dependabot pull request runs the normal pipeline, so an upgrade that
breaks the type check, a test or the Pico cross-build fails before merge. The
scheduled [`vulnerabilities`](#dependency-audit-pip-audit--vulnerabilities) job
covers advisories that appear between those pull requests. Dependabot pull
requests are opened by GitHub, so the branch-protection and merge rules apply
to them like any other pull request.

## What CI does not do

- It does not run the firmware on a Pico or any other hardware and does not
  flash devices; the hardware bench procedures are in
  [REQUIREMENTS.md](REQUIREMENTS.md) and
  [firmware/pico2_controller/README.md](../firmware/pico2_controller/README.md).
- It does not run the Zenoh tunnel test on Windows; the job is Linux-only.
- It does not type-check the test suites or `tools/`.
- It does not run the dependency audit on pushes or pull requests, and it does
  not automatically open issues or pull requests for advisories it finds;
  Dependabot only opens pull requests for outdated versions.

## Running the checks locally

| Check | Command |
| --- | --- |
| Ruff lint | `ruff check host server tests tools` |
| Ruff format | `ruff format --check host server tests tools` |
| Type check | `python -m mypy` |
| Dependency audit | `python -m pip_audit --skip-editable --desc` in an environment with the packages installed |
| Workflow lint | `actionlint .github/workflows` (install shellcheck for script checks) |
| Requirement links | `python tools/check_requirements.py` |
| Host tests | `$env:PYTHONPATH = "host\src"; python -m unittest discover -s host\tests -v` |
| Server tests | `python -m unittest discover -s server\tests -v` |
| Firmware core tests | the `cmake`, `cmake --build` and `ctest` commands in the `firmware-tests` section |
| Software-in-the-loop tests | the commands in the `sil-tests` section, on Linux or WSL |
| cppcheck | the `cppcheck` command in the `firmware-static-analysis` section |
| clang-tidy | the `clang-tidy` command in the `firmware-clang-tidy` section |
| Protobuf contracts | `python tools/generate_proto.py --cpp-out <directory>` then `c++ -std=c++17 -I<directory> -c <directory>/redbot/v1/robot.pb.cc -o robot.pb.o` |
| SSH tunnel test | `sudo python3 tools/test_zenoh_tunnel.py` on Linux with systemd |

`ruff format --check` verifies formatting; `ruff format host server tests tools`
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
