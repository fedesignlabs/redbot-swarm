# Server-originated forward motion task

The first executable motion task is `forward_until_obstacle`. It drives both
wheels forward at a capped open-loop speed, relies on the Pico's local range
guard to taper speed near an obstacle, and stops when the front range reaches
50 mm. It also stops on stale/invalid range data, a pressed front bumper, a
front drop-off sensor reporting a drop or stale drop-off data, or the task's
duration limit. Turning, battery cutoffs, and general `wander`
behavior are not implemented.

The active-high bumper inputs read unpressed if a switch is disconnected.
Verify both press and release with motor power disconnected before driving;
the bumpers are not an emergency stop.

## Enable motion on the Zero

Motion is opt-in. Do not add the `drive_open_loop` capability until the motor
driver and wiring have been checked. The agent requires `drive_open_loop`, `front_range`, `front_drop_off`, and the
measured wheel radius before it will execute the task:

```toml
capabilities = [
  "leds",
  "button",
  "front_range",
  "front_drop_off",
  "drive_open_loop",
]

[drive]
wheel_radius_m = 0.03 # Replace with the measured radius of the fitted wheel.
```

`0.03` is an example only. The task maps linear speed to equal open-loop wheel
angular targets using this radius; encoder counts are not used, so actual
speed depends on the motor, supply, load, and surface.

## Enable task voice announcements

The Zero agent can speak the task type when a task successfully enters
`running`. This uses the robot's I2S speaker and the host's `espeak-ng`
command. It currently announces task starts only; it does not announce task
completion, failure, or cancellation. Only supported tasks that reach the
running state are announced.

Install the speech synthesizer on the Zero:

```sh
sudo apt install espeak-ng
```

Configure the MAX98357A (or compatible I2S DAC/amplifier) for the Zero's
default ALSA output. The proposed Zero 2 W I2S pins and amplifier power
requirements are in the [hardware plan](HARDWARE_PLAN.md). Test audio playback
on the Zero before enabling the capability:

```sh
espeak-ng "Speaker test"
```

Add `speaker_i2s` to the robot's existing `capabilities` list:

```toml
capabilities = [
  "leds",
  "button",
  "front_range",
  "drive_open_loop",
  "speaker_i2s",
]
```

The agent speaks the task type with underscores replaced by spaces (for
example, `forward_until_obstacle` becomes “Starting task: forward until
obstacle”) after the server confirms the running status. If `speaker_i2s` is
configured but `espeak-ng` is not installed, the agent reports the setup error
and exits. A playback error is reported to stderr without changing task
execution.

## Queue and cancel a task

The server accepts the task through its existing task endpoint:

```sh
curl -X POST http://127.0.0.1:8000/api/robots/robot-01/tasks \
  -H "Content-Type: application/json" \
  -d '{"task_type":"forward_until_obstacle","parameters":{"speed_m_s":0.05,"max_duration_s":30}}'
```

If `REDBOT_SERVER_TOKEN` is configured, include
`-H "Authorization: Bearer <token>"`. The speed defaults to `0.05 m/s` and is
capped at `0.25 m/s`; the duration defaults to 30 seconds and is capped at
60 seconds. Invalid parameters fail the task without issuing a nonzero motor
target.

Cancel a queued or active task with:

```sh
curl -X POST \
  http://127.0.0.1:8000/api/robots/robot-01/tasks/<task-id>/cancel
```

The Zero reconciles task status on its normal server interval (one second by
default) and sends zero wheel targets when cancellation is observed. A bounded
task continues locally during a server/bus outage; a cancellation submitted
while disconnected takes effect when the Zero reconnects and reconciles task
status. Cancellation is a software control, not an emergency stop; use a
physical power disconnect for bench testing. The Pico's existing motor
watchdog and local obstacle guard remain independent safety layers.

No motors are connected in the current setup, so this path has only been
validated in software. Verify the motor wiring and stopping distance at low
speed before operating on the floor.
