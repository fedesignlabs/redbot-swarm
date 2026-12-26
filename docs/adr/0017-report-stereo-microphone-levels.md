# ADR-0017: Report stereo microphone levels from the Zero

- Status: Proposed
- Date: 2026-12-25

## Context

Two Adafruit 6049 (ICS-43434) I2S microphones are being added to the Zero.
The Zero has one I2S peripheral, whose clocks the optional MAX98357A speaker
also uses. The interim Zero W has a single ARMv6 core, and audio work must not
stall the 50 Hz UART snapshot service. Continuous audio streaming would also
raise privacy and bandwidth concerns.

## Decision

- Wire both microphones to one stereo I2S bus, using SEL to choose the left or
  right channel, and use the stock `googlevoicehat-soundcard` overlay. It
  supports capture and playback together, so the speaker can share the bus.
- Gate capture on the `mic` capability, with an optional ALSA device in the
  `[mic]` table.
- Read ALSA through an `arecord` child process on a dedicated thread. Report
  only per-channel RMS levels in `sensors.microphones`, using the existing
  1 Hz state report. Audio is neither stored nor sent off the robot.
- Treat microphones as non-safety inputs. A failure degrades that sensor only.

## Alternatives considered

- **Pico I2S through PIO:** the UART link cannot carry stereo audio, and most
  Pico GPIOs are already assigned.
- **USB microphones:** they use the OTG port proposed for the lidar.
- **A Python audio library:** it would add a native dependency that may lack
  ARMv6 wheels; `arecord` is a standard Raspberry Pi OS package.
- **Streaming or recording audio now:** deferred until a feature needs it and
  its consent and access controls are designed.

## Consequences

- Both channels can be checked from the dashboard before voice work begins.
- Capture runs whenever the capability is configured.
- The overlay fixes the bus at 48 kHz and claims BCM GPIO16.
- `arecord` holds the capture device, so other recorders need the agent stopped.
- Wake words, voice commands and sound direction remain future work.
