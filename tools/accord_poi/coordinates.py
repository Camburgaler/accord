from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .binary import FormatError

TILE_WORLD = 256.0
MASTER_OFFSET_X = -7168.0
MASTER_OFFSET_Y = 16640.0
MASTER_SIZE = 10496.0
OVERWORLD_AREAS = frozenset(range(50, 90))
UNDERGROUND_BLOCKS = frozenset({(12, 1), (12, 2), (12, 3), (12, 4), (12, 5), (12, 7)})
PART_PREFIX = re.compile(r"^(m\d{2}_\d{2}_\d{2}_\d{2})-")


@dataclass(frozen=True)
class MapId:
    area: int
    grid_x: int
    grid_z: int
    suffix: str

    @classmethod
    def parse(cls, name: str) -> "MapId":
        parts = name.split("_")
        if len(parts) != 4 or not parts[0].startswith("m"):
            raise FormatError(f"invalid map name {name!r}")
        try:
            area = int(parts[0][1:])
            grid_x = int(parts[1])
            grid_z = int(parts[2])
        except ValueError as exc:
            raise FormatError(f"invalid map name {name!r}") from exc
        suffix = parts[3]
        if len(suffix) != 2 or not suffix.isdigit():
            raise FormatError(f"invalid map suffix {name!r}")
        return cls(area, grid_x, grid_z, suffix)

    @property
    def name(self) -> str:
        return f"m{self.area:02d}_{self.grid_x:02d}_{self.grid_z:02d}_{self.suffix}"

    @property
    def variant(self) -> int:
        return int(self.suffix[0])

    @property
    def lod(self) -> int:
        return int(self.suffix[1])

    @property
    def debug(self) -> bool:
        return self.suffix == "99"

    @property
    def block(self) -> tuple[int, int, int]:
        return self.area, self.grid_x, self.grid_z

    def tile_name(self) -> str:
        return f"m{self.area:02d}_{self.grid_x:02d}_{self.grid_z:02d}"


def world_position(map_id: MapId, position: Iterable[float]) -> tuple[float, float, float]:
    x, y, z = position
    size = TILE_WORLD * (2 ** map_id.lod)
    return (
        map_id.grid_x * size + size / 2 + x,
        y,
        map_id.grid_z * size + size / 2 + z,
    )


def master_pixel(world: Iterable[float]) -> tuple[float, float]:
    x, _, z = world
    return x + MASTER_OFFSET_X, MASTER_OFFSET_Y - z


def project(map_id: MapId, position: Iterable[float]) -> dict:
    if map_id.area not in (60, 61):
        raise FormatError(f"{map_id.name}: not an overworld map")
    world = world_position(map_id, position)
    pixel = master_pixel(world)
    return {
        "map": map_id.name,
        "local": list(position),
        "world": list(world),
        "pixel": list(pixel),
        "pixelSpace": "M10" if map_id.area == 61 else "M00",
    }


def disaster_flag(map_id: MapId) -> int:
    if map_id.area not in OVERWORLD_AREAS:
        return 0
    ancestor_x = map_id.grid_x >> 2
    ancestor_z = map_id.grid_z >> 2
    if map_id.area == 61:
        return 330 if (ancestor_x, ancestor_z) == (11, 11) else 0
    if ancestor_x == 11 and ancestor_z == 13:
        return 300
    if ancestor_x == 11 and ancestor_z == 9:
        return 310
    return 0


def cross_tile_position(map_id: MapId, part_name: str, position: Iterable[float]) -> dict:
    x, y, z = position
    match = PART_PREFIX.match(part_name or "")
    if not match:
        return {"status": "notCrossTile"}
    owner = MapId.parse(match.group(1))
    result = {
        "status": "alreadyOwner" if owner.name == map_id.name else "unremapped",
        "ownerMap": owner.name,
        "owner": {
            "area": owner.area, "gridX": owner.grid_x, "gridZ": owner.grid_z,
            "suffix": owner.suffix, "variant": owner.variant, "lod": owner.lod,
        },
        "sourceMap": map_id.name,
        "originalPosition": [x, y, z],
    }
    if owner.name == map_id.name:
        result["effectivePosition"] = [x, y, z]
        return result
    if owner.area != map_id.area:
        result["status"] = "crossAreaNeedsReview"
        return result
    if map_id.debug or map_id.variant not in (0, 1) or map_id.lod not in (1, 2):
        result["status"] = "unsupportedSourceMapNeedsReview"
        return result
    if owner.lod != 0:
        result["status"] = "ownerLodNeedsReview"
        return result
    scale = 2 ** map_id.lod
    aggregate = TILE_WORLD * scale
    effective = (
        x + map_id.grid_x * aggregate + aggregate / 2 - owner.grid_x * TILE_WORLD - TILE_WORLD / 2,
        y,
        z + map_id.grid_z * aggregate + aggregate / 2 - owner.grid_z * TILE_WORLD - TILE_WORLD / 2,
    )
    result.update({
        "status": "remapped",
        "effectivePosition": list(effective),
        "effectiveMap": owner.name,
        "scale": scale,
        "validation": "pendingPoiSpecificLiveValidation" if map_id.variant == 1 else "formulaDerived",
    })
    if abs(effective[0]) > TILE_WORLD or abs(effective[2]) > TILE_WORLD:
        result["status"] = "outlierQuarantined"
        result["validation"] = "outlierRequiresReview"
    return result


def _anchor_rank(row: dict) -> tuple:
    return (
        0 if row["dstAreaNo"] in (60, 61) else 1,
        0 if row["isBasePoint"] else 1,
        0 if (row["srcPosX"] or row["srcPosZ"]) else 1,
        0 if (row["dstPosX"] or row["dstPosZ"]) else 1,
        row["rowId"],
    )


class LegacyConverter:
    def __init__(self, rows: Iterable[dict]):
        self.by_block: dict[tuple[int, int, int], list[dict]] = {}
        for values in rows:
            row = dict(values)
            key = (row["srcAreaNo"], row["srcGridXNo"], row["srcGridZNo"])
            self.by_block.setdefault(key, []).append(row)
        for rows_for_block in self.by_block.values():
            rows_for_block.sort(key=_anchor_rank)

    @classmethod
    def from_param(cls, table, layout) -> "LegacyConverter":
        rows = []
        for row in table.rows:
            values = layout.values(row)
            values["rowId"] = row.id
            values["rowSha256"] = row.sha256
            rows.append(values)
        return cls(rows)

    def _rows_for(self, area: int, block: int, mapno: int) -> list[dict]:
        return (self.by_block.get((area, block, mapno))
                or self.by_block.get((area, block, 0)) or [])

    def convert(self, map_id: MapId, position: Iterable[float]) -> dict:
        x, y, z = position
        chain = []
        visited = set()
        current = map_id
        current_position = (x, y, z)
        depth = 0
        while current.area not in (60, 61):
            key = (current.area, current.grid_x, current.grid_z, current.lod)
            if key in visited:
                return {"status": "cycle", "chain": chain}
            visited.add(key)
            if depth >= 4:
                return {"status": "depthExceeded", "chain": chain}
            rows = self._rows_for(current.area, current.grid_x, current.grid_z)
            if not rows:
                return {"status": "unmapped", "chain": chain}
            row = rows[0]
            cx, cy, cz = current_position
            next_position = (
                cx - row["srcPosX"] + row["dstPosX"],
                cy - row["srcPosY"] + row["dstPosY"],
                cz - row["srcPosZ"] + row["dstPosZ"],
            )
            chain.append({
                "rowId": row["rowId"],
                "rowSha256": row.get("rowSha256"),
                "source": [current.area, current.grid_x, current.grid_z],
                "sourceAnchor": [row["srcPosX"], row["srcPosY"], row["srcPosZ"]],
                "destination": [row["dstAreaNo"], row["dstGridXNo"], row["dstGridZNo"]],
                "destinationAnchor": [row["dstPosX"], row["dstPosY"], row["dstPosZ"]],
                "isBasePoint": row["isBasePoint"],
                "inputPosition": list(current_position),
                "outputPosition": list(next_position),
                "alternativeRowIds": [alternative["rowId"] for alternative in rows[1:]],
            })
            current = MapId(row["dstAreaNo"], row["dstGridXNo"], row["dstGridZNo"], "00")
            current_position = next_position
            depth += 1
        projected = project(current, current_position)
        return {
            "status": "projected",
            "chain": chain,
            "destinationMap": current.name,
            "destinationPosition": list(current_position),
            "projected": projected,
        }


def _layer_from_masks(masks: dict | None) -> tuple[str | None, list[str], str]:
    if not masks:
        return None, [], "underived"
    enabled = []
    if masks.get("dispMask00"):
        enabled.append("M00")
    if masks.get("dispMask01"):
        enabled.append("M01")
    if masks.get("dispMask02"):
        enabled.append("M10")
    if not enabled:
        return None, [], "hidden"
    if len(enabled) > 1:
        return None, enabled, "ambiguous"
    layer = enabled[0]
    note = "displayMaskDerived"
    if layer == "M10":
        note = "displayMaskDerived; M11 logical use remains live-validation pending"
    return layer, enabled, note


def place_position(
    map_id: MapId,
    position: Iterable[float],
    converter: LegacyConverter,
    part_name: str = "",
    display_masks: dict | None = None,
) -> dict:
    raw_position = tuple(position)
    result = {
        "raw": {"map": map_id.name, "local": list(raw_position)},
        "crossTile": cross_tile_position(map_id, part_name, raw_position),
        "legacyChain": [],
        "validation": "pendingIndependentLiveSample",
    }
    if map_id.area in (60, 61):
        result["raw"].update(project(map_id, raw_position))
    cross = result["crossTile"]
    effective_map = map_id
    effective_position = raw_position
    if cross.get("status") in ("remapped", "outlierQuarantined"):
        effective_map = MapId.parse(cross["effectiveMap"])
        effective_position = tuple(cross["effectivePosition"])
        result["effectiveLocal"] = {
            "map": effective_map.name,
            "local": list(effective_position),
        }
    elif cross.get("status") == "alreadyOwner":
        result["effectiveLocal"] = {"map": map_id.name, "local": list(raw_position)}
    elif cross.get("status") == "notCrossTile":
        result["effectiveLocal"] = {"map": map_id.name, "local": list(raw_position)}
    else:
        result["status"] = cross["status"]
        result["effective"] = None
        return result
    if map_id.debug:
        result["status"] = "debugExcluded"
        result["effective"] = None
        return result
    if cross.get("status") == "outlierQuarantined":
        result["status"] = "outlierQuarantined"
    if cross.get("validation") == "pendingPoiSpecificLiveValidation":
        result["status"] = "crossTileValidationPending"
    converted = converter.convert(effective_map, effective_position)
    result["legacyChain"] = converted.get("chain", [])
    if converted["status"] != "projected":
        result["status"] = "legacy " + converted["status"]
        result["effective"] = None
        return result
    projected = converted["projected"]
    logical_layer, layer_candidates, layer_status = _layer_from_masks(display_masks)
    if logical_layer is None and layer_status == "underived":
        if (map_id.area, map_id.grid_x) in UNDERGROUND_BLOCKS:
            logical_layer = "M01"
            layer_candidates = ["M01"]
            layer_status = "undergroundBlockDerived"
        elif projected["pixelSpace"] == "M10":
            logical_layer = "M10"
            layer_candidates = ["M10", "M11"]
            layer_status = "provisional; M11 shares M10 pixels and needs a live layer sample"
        elif projected["pixelSpace"] == "M00":
            logical_layer = "M00"
            layer_candidates = ["M00"]
            layer_status = "overworldDerived"
    result["effective"] = {
        **projected,
        "local": list(converted["destinationPosition"]),
        "map": converted["destinationMap"],
        "logicalLayer": logical_layer,
        "logicalLayerCandidates": layer_candidates,
        "logicalLayerStatus": layer_status,
        "worldStateFlag": disaster_flag(map_id),
        "worldStateVariant": map_id.variant,
        "worldStateStatus": "sourceDerivedPendingLiveValidation",
        "worldStateCandidates": {
            "status": "pendingLiveValidation",
            "destinationMap": converted["destinationMap"],
            "destinationFlag": disaster_flag(MapId.parse(converted["destinationMap"])),
            "canonicalOwnerMap": effective_map.name,
            "canonicalOwnerVariant": effective_map.variant,
        },
    }
    if logical_layer is None and layer_status == "ambiguous":
        result["status"] = "ambiguousLogicalLayer"
    result.setdefault("status", "projected")
    return result
