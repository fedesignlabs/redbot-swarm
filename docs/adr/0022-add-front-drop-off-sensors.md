# ADR-0022: Add front drop-off sensors on an MCP23017 expander

- Status: Proposed
- Date: 2026-12-29

## Context

The robot needs to stop before driving off a step or stair edge. The HC-SR04
measures an obstacle ahead but cannot see a drop in the floor. Three downward
looking digital cliff sensors cover a narrow left, center and right band ahead
of the bumper.

Almost every Pico GPIO is already assigned; only a few are free and they are
needed for the battery divider and future work. Adding three discrete inputs
directly to the Pico would consume them.

## Decision

- Use three digital reflective cliff sensors (for example TCRT5000 or
  QRE1113 modules) mounted low at the front left, center and right, looking
  downward.
- Connect them to a TCA-style MCP23017 I2C GPIO expander at address `0x20` on
  the existing I2C1 bus (GP26/GP27, shared with the MPU-6050, SHT41 and
  INA260), so no further Pico GPIOs are consumed.
- Configure GPA0-GPA2 as inputs with internal pull-ups. A sensor output that
  reads high means no floor, so a disconnected or unpowered module reports a
  drop, which fails safe for forward motion.
- Sample the expander in the existing `imu` task, which owns I2C1, and report a
  `TEL_DROP_OFF` packet (status and 3-bit mask) at 10 Hz with the safety/range
  telemetry.
- Enforce the drop-off guard on the Pico (`drop_off_guard`), blocking forward
  targets on any drop, a stale sample (500 ms) or a missing expander, and
  allowing reverse; after a drop, forward stays latched until the forward
  request is released and the floor stays clear for 250 ms.
- Require the `front_drop_off` capability for `drive_open_loop` and fail the
  forward task on a drop or invalid drop-off data, mirroring bumper handling.
- Treat the readings as non-safety-rated; the bumper and obstacle guard remain.

## Alternatives considered

- **Sharp GP2Y0A41SK0F + ADS1115 ADC:** needs calibration, is sensitive to
  ambient light and surface finish, and adds an ADC.
- **3x VL53L1X ToF via TCA9548A:** gives millimetre distance for steps and
  drops, but costs more and needs a mux; deferred.
- **Direct GPIO inputs:** simpler but exhausts the remaining free pins and
  blocks the battery divider.
- **Only two corner sensors:** misses a narrow center drop.

## Consequences

- The MCP23017 shares I2C1 and must be fitted for `front_drop_off`; without it
  the Pico reports `error` and blocks forward motion.
- Digital cliff sensors depend on surface reflectivity and mounting height;
  thresholds must be checked on the bench before driving near edges.
- Bench validation on hardware is still required; no bench records exist yet.
