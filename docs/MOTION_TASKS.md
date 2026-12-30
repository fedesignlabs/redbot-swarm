# Server-originated forward motion task

The first executable motion task is `forward_until_obstacle`. It drives both
wheels forward at a capped open-loop speed, relies on the Pico's local range
guard to taper speed near an obstacle, and stops when the front range reaches
50 mm. It also stops on stale/invalid range data, a pressed front bumper, a
front drop-off sensor reporting a drop or stale drop-off data, or the task's
duration limit. Turning is available only through live dashboard teleoperation,
not as an autonomous task; battery cutoffs and general `wander`
behavior are not implemented.

The active-high bumper inputs read unpressed if a switch is disconnected.
Verify both press and release with motor power disconnected before driving;
the bumpers are not an emergency stop.

## Enable motion on the Zero

Motion is opt-in. Do not add the `drive_open_loop` capability until the motor
driver and wiring have been checked. The agent requires `drive_open_loop`,
`front_range`, `front_drop_off`, and the measured wheel radius before it will
execute the task or accept live teleoperation:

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
track_width_m = 0.13 # Replace with the measured distance between wheel centres.
```

`0.03` and `0.13` are examples only. The forward task maps linear speed to equal
open-loop wheel angular targets using this radius; live teleoperation also uses
the track width for turns. Encoder counts are not used, so actual speed depends
on the motor, supply, load, and surface.

## Live remote control

The dashboard's **Remote control** section drives the selected robot with the
keyboard or on-screen buttons:

| Key | Action |
| --- | --- |
| W | Drive forward |
| S | Drive backward |
| A | Turn left |
| D | Turn right |
| Space | Stop (zero target) |

The speed fields default to `0.10 m/s` and `1.0 rad/s` and are limited to
`0.25 m/s` and `2.0 rad/s`. Holding a key repeats the command every 150 ms;
releasing it sends a zero target. Commands are published on
`swarm/robot/{robot_id}/cmd/vel` as `VelocityCommand` and expire on the robot
after 0.5 s without a newer command, so a lost browser or network connection
stops the motors. Teleop is refused while a task is active, when front range,
bumper, or front drop-off data is stale, when the matching bumper is pressed,
when a forward drop-off is detected, and for robots that do not report
`drive_open_loop`, `front_range`, and `front_drop_off`.

A velocity command is a motion-level command and is not persisted as a task;
it works for physical robots (when drive is configured) and the server's
simulated robot. It is not an emergency stop; keep the Pico watchdog and the
independent motor power cutoff as the safety layers. The direct HTTP API is:

```sh
curl -X POST http://127.0.0.1:8000/api/robots/robot-01/velocity \
  -H "Content-Type: application/json" \
  -d '{"linear_m_s":0.10,"angular_rad_s":0.0}'
```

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
