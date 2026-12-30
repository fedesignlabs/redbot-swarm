# Requirements

This document lists what the current system must do and how each requirement is
verified. It starts with safety, task, communication and access requirements;
it is not yet a complete list. Planned features are described in
[SYSTEM_DESIGN.md](SYSTEM_DESIGN.md) and are added here when work on them starts.

## Verification

Each requirement uses one or more of these entries, separated by semicolons:

- `Test`: at least one automated test is tagged with the requirement ID.
- `Bench: <link>`: a documented hardware procedure covers it. This does not mean
  the procedure has been run; see [Bench records](#bench-records).
- `Gap: <reason>`: something is not verified yet. A requirement can have both a
  test and a gap.

To link a test, put the tag on the line directly above it. Separate several IDs
with commas:

```python
# Verifies: SAF-002
def test_forward_task_stops_when_front_bumper_is_pressed(self) -> None:
```

Use `// Verifies: SAF-001` in C. Search for an ID to find its tests. CI runs the
following check, which rejects unknown IDs, misplaced tags, and implemented
requirements without the verification they claim:

```powershell
python tools\check_requirements.py
```

The check confirms that links exist, not that a test is adequate. Review that
when changing a requirement or its tests.

## Adding or changing requirements

- State one observable behavior per row, including its limits.
- Use the next free number in the group. Never reuse or renumber an ID.
- Set the status to `Planned` or `Implemented`. Planned requirements need no
  verification yet; use `-`.
- Remove a requirement and its tags together when the behavior is removed.

## Safety

| ID | Requirement | Status | Verification |
| --- | --- | --- | --- |
| SAF-001 | The Pico stops both motors when no valid wheel command arrives for 800 ms. | Implemented | Test; Bench: [motor stop test](../firmware/pico2_controller/README.md#motor-stop-bench-test) |
| SAF-002 | The forward task sends zero wheel targets and fails when the front bumper is pressed. | Implemented | Test; Bench: [motor stop test](../firmware/pico2_controller/README.md#motor-stop-bench-test) |
| SAF-003 | The forward task sends zero wheel targets and fails when front range data is invalid or older than 300 ms. | Implemented | Test |
| SAF-004 | The forward task sends zero wheel targets and completes at its maximum duration. | Implemented | Test |
| SAF-005 | The forward task sends zero wheel targets and completes when front range is 50 mm or less. | Implemented | Test; Gap: physical stopping distance is not measured |
| SAF-006 | The Pico tapers forward speed from 100 mm to zero at 50 mm, resumes at 75 mm, and blocks forward motion when range is invalid or older than 300 ms. | Implemented | Test; Bench: [motor stop test](../firmware/pico2_controller/README.md#motor-stop-bench-test) |
| SAF-007 | When the Zero observes that its forward task was cancelled, it sends zero wheel targets. | Implemented | Test |
| SAF-008 | After an agent restart, a task that was running is failed and zero wheel targets are sent. | Implemented | Test |
| SAF-009 | Forward task speed is limited to 0.25 m/s and duration to 60 s; requests outside the limits are rejected. | Implemented | Test |
| SAF-010 | Motion requires the `drive_open_loop`, `front_range`, and `front_drop_off` capabilities and a valid wheel radius. | Implemented | Test |
| SAF-011 | Motor outputs stay off after boot until a valid open-loop wheel command arrives. | Implemented | Test; Bench: [motor stop test](../firmware/pico2_controller/README.md#motor-stop-bench-test) |
| SAF-012 | If the Pico's `uart` task stalls for 500 ms, the Pico resets and keeps the motors off until it is reset again. | Implemented | Test; Bench: [motor stop test](../firmware/pico2_controller/README.md#motor-stop-bench-test) |
| SAF-013 | The Pico blocks forward targets when any front drop-off sensor reports a drop, when the drop-off sample is older than 500 ms, or when the MCP23017 is unavailable; reverse targets pass; forward resumes after 250 ms of clear samples. | Implemented | Test; Bench: [drop-off guard check](WIRING.md#drop-off-guard-check) |
| SAF-014 | The forward task sends zero wheel targets and fails when a front drop-off sensor reports a drop or drop-off data is stale or invalid. | Implemented | Test |
| SAF-015 | The robot detects an edge or stair drop ahead and prevents driving over it: the Pico blocks forward wheel targets while any front drop-off sensor sees no floor, keeps forward blocked after a detection until the forward request is released and the floor stays clear for 250 ms, and still allows reverse. | Implemented | Test; Bench: [drop-off guard check](WIRING.md#drop-off-guard-check) |

## Tasks

| ID | Requirement | Status | Verification |
| --- | --- | --- | --- |
| TASK-001 | The Zero stores a task locally before acknowledging it. | Implemented | Test |
| TASK-002 | The Zero keeps its active task during a bus outage and reports it again after reconnecting. | Implemented | Test; Bench: [BUS.md](BUS.md#acceptance-on-hardware) |
| TASK-003 | A forward task is reported as running only after its configuration and parameters are validated. | Implemented | Test |
| TASK-004 | The Zero fails unsupported task types and reports the reason. | Implemented | Test |
| TASK-005 | A cancelled task cannot be resumed. | Implemented | Test |

## Communication

| ID | Requirement | Status | Verification |
| --- | --- | --- | --- |
| COM-001 | Both UART receivers reject corrupt or oversized frames and recover at the next valid frame. | Implemented | Test |
| COM-002 | The host and firmware encode and decode the shared UART test vectors identically. | Implemented | Test |
| COM-003 | Bus messages with the wrong schema version or robot identity, malformed content, or more than 64 KiB are rejected. | Implemented | Test |
| COM-004 | A blocked bus request does not interrupt UART servicing on the Zero. | Implemented | Test |
| COM-005 | Robot state publication recovers after a router restart, and the saved LED target is restored after a server or agent restart. | Implemented | Test; Bench: [BUS.md](BUS.md#acceptance-on-hardware) |
| COM-006 | In steady operation, 49-51 snapshots/s and 9-11 range results/s arrive, with no gaps, duplicates or reordering. | Implemented | Bench: [BUS.md](BUS.md#acceptance-on-hardware) |
| COM-007 | The SSH tunnel retries at boot and after connection loss, and rejects an unknown host key. | Implemented | Test; Bench: [BUS.md](BUS.md#acceptance-on-hardware) |
| COM-008 | A robot is shown as offline when its state reports stop for longer than the configured limit (5 s by default). | Implemented | Test |

## Telemetry

| ID | Requirement | Status | Verification |
| --- | --- | --- | --- |
| TEL-001 | The robot reports supply voltage in volts and signed current in amperes from the INA260. | Implemented | Test; Bench: [WIRING.md](WIRING.md#adafruit-4226-ina260-voltage-and-current-monitor) |
| TEL-002 | A missing or failed INA260 is reported as `error`, and power readings become `unknown` after 1 s without a packet or when the Pico reboots. | Implemented | Test |
| TEL-003 | The robot reports a signed count of every quadrature edge for each wheel, rising when channel A leads B. | Implemented | Test; Bench: [WIRING.md](WIRING.md#wheel-encoders); Gap: the PIO counting program has no automated test, and missed edges at full motor speed are not measured |
| TEL-004 | Encoder counts become `unknown` after 1 s without a packet or when the Pico reboots. | Implemented | Test |
| TEL-005 | The robot reports separate left, center, and right front drop-off states from the MCP23017. | Implemented | Test; Bench: [front drop-off sensors](WIRING.md#front-drop-off-sensors) |
| TEL-006 | A missing or failed MCP23017 is reported as `error`, and drop-off readings become `unknown` after 1 s without a packet or when the Pico reboots. | Implemented | Test |
| TEL-007 | Dashboard teleoperation accepts only finite body velocities within ±0.25 m/s and ±2 rad/s, rejecting anything else. | Implemented | Test |
| TEL-008 | A teleop velocity command is converted to wheel targets and expires to a zero target if no new command arrives, for physical and simulated robots. | Implemented | Test |
| TEL-009 | Teleop motion is refused during an active task, on stale range, bumper, or drop-off data, when the relevant bumper is pressed, when a forward drop-off is detected, or when the robot lacks drive capabilities. | Implemented | Test |

## Access

| ID | Requirement | Status | Verification |
| --- | --- | --- | --- |
| SEC-001 | The server refuses to bind beyond loopback without a token of at least 32 characters. | Implemented | Test |
| SEC-002 | When a token is configured, the robot API and the live state and audio WebSockets reject missing or wrong tokens. | Implemented | Test |
| SEC-003 | The robot accepts only a loopback TCP address as its Zenoh endpoint. | Implemented | Test |
| SEC-004 | The server starts with HTTPS only when both the certificate and key files are given and exist. | Implemented | Test |

## Audio

| ID | Requirement | Status | Verification |
| --- | --- | --- | --- |
| AUD-001 | A robot with the `mic` capability reports separate left and right sound levels. | Implemented | Test; Bench: [BUS.md](BUS.md#microphone-levels) |
| AUD-002 | Microphone status is `error` when capture fails and `stale` after 5 s without a reading. | Implemented | Test |
| AUD-003 | Microphone audio is never stored, and leaves the robot only during a live audio session. | Implemented | Test; Gap: that audio is never stored is checked by code review only |
| AUD-004 | The robot stops streaming when the session ends, or 3 s after the last lease renewal. | Implemented | Test; Bench: [BUS.md](BUS.md#live-audio) |
| AUD-005 | Live audio requires a robot with the `mic` capability and allows one operator per robot. | Implemented | Test |
| AUD-006 | On a robot with a speaker, a chime plays when a session starts and the microphone stream is muted during playback. | Implemented | Test; Bench: [BUS.md](BUS.md#live-audio) |

## Bench records

Add a row each time a bench procedure is run, including failures. Record the
commit or firmware version that was tested, and the measured values.

| Date | IDs | Robot | Version | Result | Measurements and notes |
| --- | --- | --- | --- | --- | --- |

No runs are recorded yet.
