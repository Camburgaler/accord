# Accord

Live Elden Ring telemetry: an injected DLL reads the player's position from
the running game and streams it over TCP to a map GUI.

> I'm no network engineer, please don't judge me

## Architecture

    eldenring.exe --(DLL, port 5555)--> bridge --(port 5556)--> GUI

- `crates/telemetry` - frame types and the socket wrapper shared by all three binaries
- `src/lib.rs` - the injected cdylib; registers a recurring game task in the
  `ChrIns_PostPhysics` task group and emits a telemetry frame every 100 ms
- `crates/bridge` - relays frames from the game (5555) to any connected tool (5556)
  and pretty-prints the current map cell
- `crates/gui` - egui app that draws the player on the overworld map image;
  scroll to zoom, D toggles the debug overlay

## The map coordinate system

The game tracks position in several coordinate spaces (block-local, global
world, havok physics, map screen). A single raw position is therefore not
enough to place the player on a map; the DLL sends every piece needed to
rebuild a stable world position:

| Field | Source | Meaning |
|---|---|---|
| `local_x/y/z` | physics position minus `ChrIns::chunk_position` | position relative to the current map chunk anchor |
| `block_origin` | `ChrIns::block_origin` | current map cell, packed as `area << 24 \| block << 16 \| region << 8 \| index` |
| `chunk_x/y/z` | `ChrIns::chunk_position` | the map chunk anchor itself |

The overworld is divided into cells of 256 world units named
`m60_<grid_x>_<grid_z>_<index>`; the cell's local origin sits at its center:

    world_x = grid_x * 256 + 128 + local_x
    world_z = grid_z * 256 + 128 + local_z

The game's master map image is 10496 x 10496 px, one pixel per world unit,
with the world origin at pixel (7168, 16640) counting Y down:

    master_x = world_x - 7168
    master_y = 16640 - world_z

The bundled map jpg is a scaled copy of the master map, so the GUI rescales
master px to image px before drawing. These formulas match the independently
reverse-engineered references
[EldenRingMap](https://github.com/egormagurin/EldenRingMap) (see its
docs/HOW-IT-WORKS.md) and the
[Soulsmodding wiki](https://soulsmodding.github.io/soulsmods/wiki/Map%20Overview/).

Legacy dungeons (map ids where the area digit is not 60 or 61) use their own
local frames; the debug overlay flags those areas until per-dungeon
conversion params are supported.

### Calibration

Press D in the GUI to toggle the debug overlay, which shows the current cell,
grid digits, local/chunk/world coordinates, projected image pixels and yaw.
Stand at a known landmark and compare the projected image px against the map;
if the bundled image is ever replaced, tune `IMG_SCALE_*` / `IMG_ORIGIN_*`
in `crates/gui/src/main.rs`.

## Building

    cargo build --release --workspace

Build the DLL, start `bridge`, start `gui`, inject the DLL into the game and
the GUI will center on the player. The GUI looks for
`tlb_overworld_map_half.jpg` next to the executable and falls back to
`crates/gui/src/assets/`.

### Save-isolated debug DLL

The workspace also builds `target/release/accord_debug.dll`. This is a separate
debug binary; the save-redirection code is not linked into `accord.dll`. The
first debug round contains save isolation and the existing telemetry only, not
gameplay cheats.

ModEngine2 calls the debug DLL's exported `modengine_ext_init` after
`LoadLibrary` returns and before the game entry point. Cloning and patching finish
in that callback. Direct injection without this callback leaves the DLL inert.
Returning false from the callback is intentional, so ModEngine2 may log that the
DLL is not a modengine extension after initialization succeeds.

The debug DLL requires both file and product versions 2.7.2.0 and the exact
executable SHA-256 `f9118fea2cfd8fa3901e8060bfadb1552cb2471771ded8a5b662c4e298ffb328`.
It validates the pinned UTF-16 `.sl2` literal at RVA `0x3200830`, its read-only
`.rdata` section, and 32 preceding plus 16 following bytes. The site is checked
before cloning and again before writing. It changes the literal to `.ad2` for the
lifetime of the debug process and logs the evidence. Any initialization failure
shows an error and terminates the process before game entry rather than falling
back to a normal-save session.

Set `ACCORD_DEBUG_SAVE_DIR` to the absolute folder containing `ER0000.sl2` (or an
existing `ER0000.ad2`) before every debug launch. Automatic profile selection is
deliberately disabled so Accord cannot clone an ambiguous or unintended character.

When `ER0000.ad2` does not exist, the DLL locks the source against new sharing,
copies it to a temporary file in the same directory, and compares the copy using
the same locked source handle. It flushes and atomically renames the verified
file without replacing an existing file. An available backup is committed first,
the main save second, and `ER0000.ad2.accord-complete` last. The versioned marker
records the initial hashes and sizes. Existing unmarked or incomplete debug saves
are rejected; a valid marker is required on later launches. Marker hashes describe
the initial clone only and are not expected to match later debug progress.
Reparse points, hardlinks, and aliased files are rejected. Existing debug saves
are never overwritten. Close every Elden Ring instance before the first clone.

To validate save isolation:

1. Back up the normal save and close all Elden Ring instances. Use an offline
   test profile and do not use Steam Cloud during this validation.
2. Set `ACCORD_DEBUG_SAVE_DIR` to the exact save folder. Use a separate ModEngine2
   config containing only `accord_debug.dll`. Do not load normal Accord, the MSB
   probe, Seamless Co-op, or another save-changing mod, and disable file mods.
3. Launch and inspect `%TEMP%\accord-crash-2.7.2-8f76807d-debug-save3-<pid>.log`.
   The first run should report `cloned_save=true` and the pinned `.sl2` to `.ad2`
   patch. Later runs should report `cloned_save=false`.
4. Load the cloned character, play briefly, and quit through the game. Confirm
   that `ER0000.ad2` changes while the normal `ER0000.sl2` hash remains unchanged.
5. Relaunch and confirm that debug progress persists and the normal save still
   remains unchanged. Also check enumeration and backup recovery.

If initialization fails, the process closes before game entry. Send the log
before retrying or using any future gameplay-debug functions. Save enumeration,
backup behavior, Steam Cloud exclusion, and the literal's actual I/O role remain
live-validation items even though its build identity and location are pinned.
Never load the normal and debug DLLs into the same process.
