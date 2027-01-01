# Accord

Live Elden Ring telemetry: an injected DLL reads the player's position and
map-screen location from the running game and streams them over TCP to a map
GUI.

> I'm no network engineer, please don't judge me

## Current scope

- Windows and Elden Ring executable `2.7.2.0`.
- `TelemetryV3` frames (`ACD3`, version 3, 72 bytes), emitted every 100 ms.
- Native M00 overworld and M01 underground map artwork and player marker.
- Automatic, always-overworld, and always-underground display modes.
- Pan, zoom, snap-to-player/follow, and a coordinate debug overlay.
- ModEngine2 is the tested launcher. ME3 currently crashes before the title
  screen even without Accord; that independent issue is tracked on GitHub.

Runtime POI markers, debug gameplay tools, progression/build planning, and
routing are future work, not features of the current DLL. See the
[open Issues](https://github.com/Camburgaler/accord/issues) and
[Mistral Project](https://github.com/users/Camburgaler/projects/1/views/1).

## Architecture

    eldenring.exe --(DLL, port 5555)--> bridge --(port 5556)--> GUI

- `crates/telemetry` - frame types and the socket wrapper shared by all three
  binaries. V1 and V2 definitions remain for reference; the current wire
  format is V3.
- `src/lib.rs` - the injected cdylib; registers a recurring game task in the
  `ChrIns_PostPhysics` task group and emits a telemetry frame every 100 ms.
- `crates/bridge` - accepts the game on `127.0.0.1:5555`, relays frames to the
  GUI on `127.0.0.1:5556`, and prints `t=` telemetry lines at 1 Hz and when
  the map cell or layer changes.
- `crates/gui` - egui app that draws the native player marker on the M00/M01
  map masters using the game's map-screen position when available.

The current listeners accept one game client and one GUI client. Restart the
bridge and GUI before reconnecting a new client.

## Requirements

- A stable Rust toolchain.
- Elden Ring executable `2.7.2.0`. The `fromsoftware-rs` dependency is pinned
  to revision `8f76807d4bb5df9e71cedf35592a12cb11c7888c` for this executable.
- A loader/config that injects `accord.dll`; ModEngine2 is tested.
- Local map and marker artwork extracted from the game. These assets are not
  redistributed in the repository.

The GUI requires all three files below in `.map-assets/cache/` at the
repository root, or next to the GUI executable:

```text
master_M00.png    10496 x 10496 px, overworld master
master_M01.png    10496 x 10496 px, underground master
player_marker.png 72 x 150 px, native MENU_MAP_Player_01 sprite
```

The GUI reports every searched path if an asset is missing or has unexpected
dimensions. Automated, reproducible asset extraction is future work.

## Build and test

Run from the repository root:

```bash
cargo check --workspace --locked
cargo test --workspace --locked
cargo build --release --workspace --locked
```

On Windows, the release build writes `target\release\accord.dll`,
`target\release\bridge.exe`, and `target\release\gui.exe`.

## Run

Start the GUI in one terminal:

```bash
cargo run --locked --release -p gui
```

Start the bridge in a second terminal:

```bash
cargo run --locked --release -p bridge
```

Then launch Elden Ring with `target\release\accord.dll` injected through the
tested ModEngine2 setup. The GUI will center on the player once telemetry
arrives.

The built binaries can also be run directly:

```powershell
.\target\release\gui.exe
.\target\release\bridge.exe
```

Run each command in a separate terminal. The ports are fixed at 5555 and
5556; there are currently no command-line port options.

## GUI controls

| Action | Input |
|---|---|
| Zoom | Mouse scroll |
| Pan freely | Click-drag the map; this stops following |
| Snap to player and resume following | **F** or **Snap to player (F)** |
| Cycle display mode | **M** |
| Toggle coordinate debug overlay | **D** |

**M** cycles through:

1. **Automatic** - use the current native M00/M01 layer when available.
2. **Always overworld** - display M00 even while underground.
3. **Always underground** - display M01 even while in the overworld.

M00 and M01 share the same base-game master-pixel space, so switching between
them does not require an additional numeric coordinate transform.

## The map coordinate system

The game tracks position in several coordinate spaces (block-local, global
world, havok physics, map screen). A single raw position is therefore not
enough to place the player on a map; V3 sends both the pieces needed to
rebuild a world position and the game's own map-screen location:

| Field | Source | Meaning |
|---|---|---|
| `local_x/y/z` | physics position minus `ChrIns::chunk_position` | position relative to the current map chunk anchor |
| `block_origin` | `ChrIns::block_origin` | current map cell, packed as `area << 24 \| block << 16 \| region << 8 \| index` |
| `chunk_x/y/z` | `ChrIns::chunk_position` | the map chunk anchor itself |
| `map_x/y` | game map view model | native position in the 10496-square master-pixel space |
| `map_angle_deg` | game map view model | native marker angle |
| `map_id`, `underground` | game map view model | requested map family and layer |
| `map_valid` | Accord sanity checks | whether the native position is accepted |

The overworld is divided into cells of 256 world units named
`m60_<grid_x>_<grid_z>_<index>`; the cell's local origin sits at its center:

```text
world_x = grid_x * 256 + 128 + local_x
world_z = grid_z * 256 + 128 + local_z
```

The shared base-game master image is 10496 x 10496 px, one pixel per world
unit. Its projection uses a master-pixel offset of (-7168, 16640), counting Y
down:

```text
master_x = world_x - 7168
master_y = 16640 - world_z
```

The GUI prefers `map_x/y` and `map_angle_deg` for native M00/M01 positioning.
The world formulas above are the fallback and a debug cross-check. World
fallback is unverified for legacy dungeons and DLC M10/M11 artwork; the debug
overlay labels that case instead of presenting it as calibrated.

These formulas match the independently reverse-engineered references
[EldenRingMap](https://github.com/egormagurin/EldenRingMap) (see its
docs/HOW-IT-WORKS.md) and the
[Soulsmodding wiki](https://soulsmodding.github.io/soulsmods/wiki/Map%20Overview/).

### Calibration

Press **D** in the GUI to toggle the debug overlay. It shows the current cell,
grid digits, local/chunk/world coordinates, native and projected map pixels,
marker angle, active layer, position source, and the game-minus-world pixel
delta. Stand at a known landmark and compare both position sources. A world
fallback warning means the native map pixel is unavailable or its artwork is
not loaded; it is not a prompt to tune the old bundled-JPG scale constants.

## Logs

The DLL writes flushed checkpoints to the current user's temporary directory:

```text
%TEMP%\accord-crash-2.7.2-8f76807d-mapv3-<process-id>.log
```

To follow the newest DLL log in PowerShell:

```powershell
$latestLog = Get-ChildItem "$env:TEMP\accord-crash-*.log" |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 1
Get-Content $latestLog.FullName -Wait
```

Bridge and GUI diagnostics go to their terminal's stdout/stderr. Bridge `t=`
lines include the cell, local/chunk coordinates, yaw, native map layer and
pixel, and underground flag.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for release notes. Versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html), and the changelog
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
