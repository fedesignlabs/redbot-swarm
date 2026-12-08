# Architecture

## First milestone

Build a single teleoperated differential-drive robot with a clear boundary
between remote input, motion math, and hardware I/O. Use the same robot-scoped
command namespace for each robot so fleet support does not require redesigning
the command model.

```text
Host: Zero W (interim) / Zero 2 W (target)
Remote command  ->  Motion control  ->  Wheel targets
                                          |
                                   transport not selected
                                          v
                                    I/O control
                                     Pico 2 W
```

The Zero 2 W remains the intended host target. The original Zero W is an
interim development option if it can run an ARMv6-compatible 32-bit OS and
Python 3.11 or newer. Its ARMv6 runtime and performance may limit future
transport dependencies or command rates, so validate those on the Zero W
before relying on it for the complete robot. See
[ADR-0005](adr/0005-use-zero-w-as-interim-host.md).

### Remote commands

The host receives a robot-specific body-velocity command:

- `linear_m_s`: forward speed in metres per second.
- `angular_rad_s`: yaw rate in radians per second; positive turns left.

The planned command key is `swarm/robot/{robot_id}/cmd/vel`. Robot IDs are
validated by the helper in `host/src/redbot_swarm/remote/keys.py`.

The Zenoh subscriber and Pico transport are not wired up yet. Their boundary
should be implemented once the inter-board link is selected; this avoids
coupling the motion math to an unconfirmed UART, USB, or direct-Zenoh setup.

### Motion control

The Zero converts the body-velocity command into left/right wheel angular
velocities. For track width `b`, wheel radius `r`, forward speed `v`, and yaw
rate `w`:

```text
left_rad_s  = (v - w * b / 2) / r
right_rad_s = (v + w * b / 2) / r
```

Geometry is configuration, not assumed hardware truth. The implementation is
in `host/src/redbot_swarm/motion/kinematics.py`.

### I/O control

The Pico-side portable firmware core currently provides:

- A bounded PID controller for wheel-speed feedback.
- A signed command-to-H-bridge direction/PWM mapping.
- A wrap-safe command freshness watchdog; motors must be commanded to zero
  whenever it expires.

The board-specific GPIO/PWM adapter, encoder sampling, closed-loop control
loop, and inter-board receiver remain to be added after confirming the board
and driver interfaces. Keep the watchdog and motor-disable behavior below the
remote transport so a network or host failure cannot leave stale motor output
active.

## Scale-out conventions

- Every robot has a distinct `robot_id`.
- Commands are addressed under `swarm/robot/{robot_id}/...`.
- Fleet-wide status and heartbeat topics can be added without changing the
  single-robot velocity command.
- A future server can publish commands to a specific robot or fan out to
  multiple robot keys.

## Bring-up order

1. Confirm the exact Pico, H-bridge board(s), motors, encoder channels, and
   power arrangement; record the verified pin map.
2. Bench-test one H-bridge output with the wheels raised and an accessible
   hardware motor-disable path.
3. Add the Pico GPIO/PWM and encoder adapter, then validate the motor stop
   watchdog without a network connection.
4. Add the Zero-to-Pico transport and command freshness propagation.
5. Add the Zero-side Zenoh command subscriber and verify robot-specific keys.
6. Calibrate wheel radius, track width, and encoder scale; test straight and
   in-place turns at low speed before enabling higher commands.

Do not treat the current portable firmware core as a complete motor-control
firmware image; it does not yet configure hardware pins or communicate with a
host.
