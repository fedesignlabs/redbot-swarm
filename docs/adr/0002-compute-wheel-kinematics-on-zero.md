# ADR-0002: Compute wheel kinematics on the Zero

- Status: Accepted
- Date: 2026-12-07

## Context

The first milestone separates remote commands, motion control, and hardware
I/O. The intended host target is a Raspberry Pi Zero 2 W, paired with a Raspberry
Pi Pico 2 W as its low-level controller. Body-velocity commands need to become
left and right wheel targets, while the Pico must keep time-sensitive motor
control independent of remote communication.

## Decision

The Zero performs differential-drive kinematics, converting forward speed and
yaw rate into left and right wheel angular-velocity targets. The Pico handles
wheel-level I/O and control, including H-bridge outputs and the command-loss
stop watchdog.

Wheel radius and track width are configuration values and must be calibrated
for the assembled robot. The host implementation is
`host/src/redbot_swarm/motion/kinematics.py`.

## Alternatives considered

- Perform all kinematics on the Pico: this adds higher-level motion logic to
  the hardware-control layer and would couple that firmware more tightly to
  the command model.
- Send direct motor duty values from the Zero: this bypasses wheel-speed
  targets, making closed-loop wheel control and consistent robot behavior
  harder to establish.

## Consequences

- The Zero-to-Pico interface should carry left/right wheel targets rather than
  raw body-velocity commands.
- The Pico firmware remains responsible for turning those targets into motor
  output and stopping safely when commands expire.
- Geometry calibration and the host-side kinematics can be tested without
  hardware.
- The transport and target-message schema still need to be selected and
  documented.
