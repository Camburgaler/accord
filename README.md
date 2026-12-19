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
