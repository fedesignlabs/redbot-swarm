# Server-originated forward motion task

The first executable motion task is `forward_until_obstacle`. It drives both
wheels forward at a capped open-loop speed, relies on the Pico's local range
guard to taper speed near an obstacle, and stops when the front range reaches
50 mm. It also stops on stale/invalid range data, a pressed front bumper, or
the task's duration limit. Turning, battery cutoffs, and general `wander`
behavior are not implemented.

The active-high bumper inputs read unpressed if a switch is disconnected.
Verify both press and release with motor power disconnected before driving;
the bumpers are not an emergency stop.

## Enable motion on the Zero

Motion is opt-in. Do not add the `drive_open_loop` capability until the motor
driver and wiring have been checked. The agent requires both that capability
and `front_range`, plus the measured wheel radius, before it will execute the
task:

```toml
capabilities = ["leds", "button", "front_range", "drive_open_loop"]

[drive]
wheel_radius_m = 0.03 # Replace with the measured radius of the fitted wheel.
```

`0.03` is an example only. The task maps linear speed to equal open-loop wheel
angular targets using this radius; there is no encoder feedback, so actual
speed depends on the motor, supply, load, and surface.

## Queue and cancel a task

The server accepts the task through its existing task endpoint:

```sh
curl -X POST http://127.0.0.1:8000/api/robots/robot-01/tasks \
  -H "Content-Type: application/json" \
  -d '{"task_type":"forward_until_obstacle","parameters":{"speed_m_s":0.05,"max_duration_s":30}}'
```

If `REDBOT_SERVER_TOKEN` is configured, include
`-H "Authorization: Bearer <token>"`. The speed defaults to `0.05 m/s` and is
capped at `0.05 m/s`; the duration defaults to 30 seconds and is capped at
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
