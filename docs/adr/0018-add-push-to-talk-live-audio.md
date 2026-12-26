# ADR-0018: Add push-to-talk live audio

- Status: Proposed
- Date: 2026-12-25

## Context

Operators want to hear and speak to people near a robot from the dashboard.
ADR-0017 deliberately kept microphone audio on the robot until its access
controls were designed. The microphones sit close to the robot's own speaker,
the interim Zero W has one slow core, and browsers allow microphone access only
on localhost or over HTTPS.

## Decision

- Carry 16 kHz mono 16-bit PCM in 40 ms frames, about 256 kbit/s each way, over
  the existing Zenoh session and an authenticated dashboard WebSocket. Old
  frames are dropped rather than delayed.
- Work half duplex: the operator holds a button to talk, and the robot's
  microphone stream is muted while its speaker plays.
- Stream only under a three-second lease that the server renews while an
  operator is connected. The lease is never saved, so audio cannot resume after
  a restart or disconnection. This differs from the camera preview.
- Allow one operator per robot. Sound a chime when a session starts on a robot
  with a speaker, and never store audio.
- Offer HTTPS in the server through certificate options. Keep the bearer token,
  because HTTPS does not identify the client.

ADR-0017 still applies when no session is live.

## Alternatives considered

- **WebRTC:** offers echo cancellation and Opus, but needs a large native
  dependency on the Zero and a network path outside the SSH tunnel.
- **Opus over Zenoh:** saves bandwidth but adds a native codec on ARMv6. It can
  be added if Wi-Fi capacity is a problem.
- **Open two-way audio:** needs echo cancellation on the robot first.
- **Replacing the bearer token with HTTPS:** anyone on the LAN could then listen
  and command robots. Client certificates would work but are harder to set up.

## Consequences

- No new Python dependencies are needed; playback uses `aplay`.
- Only one side can be heard at a time.
- Robots without a speaker give no audible sign that someone is listening.
- Any Zenoh client on the router can request audio, so the router must stay on
  loopback.
- Operators must create and trust a certificate, or use an SSH tunnel.
