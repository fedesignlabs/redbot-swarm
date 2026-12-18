# ADR-0015: Add an operator-requested camera preview on the Zero

- Status: Accepted
- Date: 2026-12-17

## Context

A Raspberry Pi Camera Module v2.1 (OV5647) is connected to the interim Zero W
host. The long-term design already assigns the camera to the Zero over CSI
(`docs/HARDWARE_PLAN.md`, §5.2 of `docs/SYSTEM_DESIGN.md`: a `redbot-vision`
node publishing throttled JPEG at `swarm/robot/{id}/sensor/camera/jpeg`), but
nothing is implemented: the agent is a single Python process owning the Pico
UART, the interim host is ARMv6 single-core, and all robot traffic rides the
SSH tunnel to the loopback Zenoh router. A camera must not be able to stall
the 50 Hz UART snapshot service, consume power by default, or enter the Pico
safety path. The first need is simply to see what the robot faces during
bring-up.

## Decision

Implement an **opt-in, operator-requested live preview** as the first camera
use case, deliberately without onboard detection or closed-loop behaviour:

- The robot declares the `camera` capability and an optional `[camera]`
  section (fps 1–5, width/height 160–1920, quality 10–95; defaults 2 fps,
  640×480, q75) in `robot.toml`.
- The desired state mirrors LED targets: the dashboard `PUT`s a
  `CameraCommand` (new Protobuf message), the server persists it in SQLite,
  publishes it on `swarm/robot/{id}/cmd/camera`, and answers the agent's
  recovery query. Zero-valued fields mean “robot default”. Streaming is off
  until an operator enables it, and a robot restart resumes the saved state.
- The agent subscribes to the command, applies it on its 1 Hz network step
  (never on the UART service loop), and captures from a dedicated thread
  (`CameraStream`): Picamera2 stills JPEG-encoded with Pillow, published on
  `swarm/robot/{id}/sensor/camera/jpeg` with `image/jpeg` encoding and
  drop congestion control. A size-1 latest-frame slot means a slow consumer
  drops frames instead of blocking capture. Backend open/capture/publish
  failures degrade `sensors.camera` in the existing 1 Hz state report and
  never raise into the agent.
- Frames are raw JPEG payloads (not Protobuf), bounded to 256 KiB with
  SOI/EOI framing checks on both ends. The server caches only the latest
  frame per robot in memory; nothing is persisted. `GET
  /api/robots/{id}/camera.jpg` serves it (bearer-authenticated like the rest
  of the admin API, `Cache-Control: no-store`, 404 when absent or older than
  5 s), and the dashboard polls it only while preview is enabled.
- The camera is a **capability-gated, non-safety input**: it never feeds
  motion tasks, obstacle avoidance, or motor commands. The Pico HC-SR04
  guard and bumpers remain the only safety inputs.

## Alternatives considered

- **Onboard visual behaviour first** (AprilTag/colour following): rejected
  for the MVP. It conflates unproven transport with detector tuning and
  closed-loop motion on a board with no odometry yet, and monocular vision
  must never bypass the Pico guard.
- **Server-side detection first**: still the intended second step, but it
  needs the same capture → Zenoh → tunnel → server pipeline, so preview is
  built first and detection added behind it on the PC (per the offload
  principle in `docs/VISION.md`).
- **MJPEG/HTTP streaming from the Zero**: rejected; it would add a second
  unauthenticated network path and bypass the SSH-tunnel/Zenoh security
  boundary. Zenoh drop-congestion semantics already match preview needs.
- **Protobuf-wrapped frames**: rejected; frames routinely exceed the 64 KiB
  structured-message bound, and `image/jpeg` encoding exists for this.
- **Separate C++ `redbot-vision` process now**: deferred to the target
  architecture. The thread-isolated in-agent stream keeps the interim Zero W
  simple; the interface (keys, capability, command) is unchanged if the
  capture later moves to a sidecar.

## Consequences

- Preview transport, capability gating, desired-state recovery, and health
  reporting are proven before any perception work; exit criteria include the
  existing 49–51 snapshots/s UART target holding while streaming.
- The Zero host image needs `python3-picamera2` and `python3-pil` when the
  `camera` capability is enabled (imported lazily; robots without a camera
  are unaffected). On 64-bit Raspberry Pi OS these are standard packages;
  the ARMv6 interim OS must be checked during bench bring-up.
- Frame size and rate are bounded (≤256 KiB, ≤5 fps, ≤1920×1920), so worst
  case preview traffic through the tunnel stays well under ~1 Mbit/s at the
  defaults; operators remain responsible for privacy on shared LANs.
- Follow-ups: single high-resolution snapshot task; server-side detection
  experiments consuming the same stream; migrating capture to a
  `redbot-vision` sidecar on the Zero 2 W target.
