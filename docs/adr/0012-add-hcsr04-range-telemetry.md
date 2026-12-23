# ADR-0012: Add HC-SR04 front-range telemetry

- Status: Accepted
- Date: 2026-12-10

> The ASCII messages below are superseded by
> [ADR-0016](0016-use-binary-packets-as-only-uart-protocol.md).

## Context

The Pico-to-Zero UART already carries button telemetry, and the server accepts
generic sensor fields in robot state reports. Add a front-facing HC-SR04 so
the Zero can include measured distance in the state it reports to the server.
The sensor's ECHO signal is 5 V on common modules, while Pico GPIO is 3.3 V
only.

## Decision

- Connect HC-SR04 TRIG to Pico GP20 and ECHO to GP21 through a verified
  resistor divider or level shifter. Power the sensor from regulated 5 V and
  share ground with the Pico.
- Trigger measurements every 100 ms. Treat echo timeout, out-of-range, and
  stale data as statuses, not as zero distance.
- Send Pico-to-Zero UART frames as `R,<distance_mm>\n`, `R,timeout\n`, or
  `R,out_of_range\n`.
- Have the Zero report valid measurements as `sensors.front_range_m` and
  include `sensors.front_range_status` in the existing robot state POST.
  Stale readings are reported with a null distance and `unknown` status.
- Keep using the generic sensor JSON already stored and shown by the server.

## Alternatives considered

- Connect ECHO directly to GP21: rejected because the common HC-SR04 outputs
  5 V and Pico GPIO is not 5 V tolerant.
- Report raw pulse duration to the server: rejected because the Pico can
  convert the measurement to millimetres and the Zero already reports SI
  units.
- Report missing echoes as zero distance: rejected because zero would look
  like a valid collision distance.

## Consequences

- Verify the specific sensor's supply and trigger thresholds, and verify the
  ECHO divider before connecting it to the Pico.
- The Pico accepts measurements from 20 to 4000 mm, with a 30 ms echo timeout.
  It samples at 10 Hz to avoid overlapping HC-SR04 pings.
- The Zero marks button and range telemetry unknown after one second without
  a valid frame of the corresponding type.
- The existing server state schema and dashboard sensor display require no
  range-specific storage format; they retain and show the reported fields.

The later bumper telemetry and Zero-side button buzzer are recorded in
[ADR-0013](0013-report-bumpers-and-drive-zero-buzzer.md).
