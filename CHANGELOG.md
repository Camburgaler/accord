# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

## 0.2.0 - 2027-01-01

### Added

- TelemetryV3 frames (`ACD3`, version 3, 72 bytes) with native map-screen
  position, marker angle, map family, and underground state.
- Support for locally extracted M00 overworld and M01 underground map masters
  and the in-game player marker sprite.
- Automatic, always-overworld, and always-underground display modes on **M**.
- Click-drag panning, scroll zoom, and **F** snap-to-player/follow controls.
- The **D** coordinate debug overlay with native-versus-world position
  diagnostics.
- Windows CI and README commands for building, testing, running, and inspecting
  logs.

### Changed

- **Breaking:** the DLL, bridge, and GUI now use TelemetryV3 on the wire.
  Upgrade all three components together; current consumers require the `ACD3`
  header and 72-byte V3 layout. V1/V2 definitions remain for reference.
- Native game map pixels and marker angle are preferred for M00/M01 positioning.
  The world projection remains a labeled fallback for unverified legacy dungeon
  and DLC M10/M11 cases.
- The `fromsoftware-rs` dependency is pinned to revision `8f76807d` for Elden
  Ring executable 2.7.2.0, and startup waits for system initialization and up
  to 30 seconds for `CSTaskImp`.
- Bridge telemetry logging is limited to 1 Hz and map-cell or layer changes;
  every frame is still forwarded to the GUI.

### Fixed

- Elden Ring 2.7.2.0 startup compatibility and task-runner initialization.
- Bridge relay behavior, map asset path resolution, and snap-back/follow input.
- Player positioning across the base-game overworld and underground layers.

### Removed

- Trial-and-error map projection constants and the hardcoded map asset path.
- Commented-out dependency entries from the Cargo manifests.

## 0.1.0 - 2026-01-16

### Added

- Initial injected Elden Ring DLL with a recurring `ChrIns_PostPhysics` task
  that emits TelemetryV1 every 100 ms.
- TelemetryV1 frames containing a timestamp, chunk-relative X/Y/Z position,
  and player yaw over loopback TCP.
- A TCP bridge that accepts game frames on port 5555 and forwards them to the
  GUI on port 5556.
- A shared telemetry crate and Cargo workspace for the DLL, bridge, and GUI.
- An egui live minimap with a bundled overworld image, trial-and-error map
  projection, red direction marker, and scroll zoom.

### Changed

- Reduced the telemetry payload to the timestamp, position, and yaw used by
  the bridge and GUI.
- Moved socket connection attempts outside the socket mutex so connecting does
  not hold the lock.
