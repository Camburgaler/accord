from __future__ import annotations

import hashlib
from typing import Any

from .binary import FormatError, Reader
from .coordinates import MapId

PART_TYPE_NAMES = {
    0: "mapPiece", 2: "enemy", 4: "player", 5: "collision",
    9: "dummyAsset", 10: "dummyEnemy", 11: "connectCollision", 13: "asset",
}
EVENT_TYPE_NAMES = {
    4: "treasure", 5: "generator", 7: "objAct", 10: "navmesh",
    12: "pseudoMultiplayer", 15: "platoonInfo", 20: "patrolInfo",
    21: "mount", 23: "signPool", 24: "retryPoint", 25: "areaTeam",
    0xFFFFFFFF: "other",
}
REGION_TYPE_NAMES = {
    1: "invasionPoint", 2: "environmentMapPoint", 4: "sound", 5: "sfx",
    6: "windSfx", 8: "spawnPoint", 9: "message", 17: "environmentMapEffectBox",
    18: "windArea", 21: "connection", 22: "patrolRoute22", 26: "buddySummonPoint",
    27: "disableTumbleweed", 28: "mufflingBox", 29: "mufflingPortal",
    30: "soundRegion", 31: "mufflingPlane", 32: "patrolRoute", 33: "mapPoint",
    35: "weatherOverride", 36: "autoDrawGroupPoint", 37: "groupDefeatReward",
    38: "mapPointDiscoveryOverride", 39: "mapPointParticipationOverride",
    40: "hitset", 41: "fastTravelRestriction", 42: "weatherCreateAssetPoint",
    43: "playArea", 44: "environmentMapOutput", 46: "mountJump", 48: "dummy",
    49: "fallPreventionRemoval", 50: "navmeshCutting", 51: "mapNameOverride",
    52: "mountJumpFall", 53: "horseRideOverride", 54: "lockedMountJump",
    55: "lockedMountJumpFall", 0xFFFFFFFF: "other",
}


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Msb:
    def __init__(self, data: bytes, label: str = "MSB", max_lists: int = 64, max_entries: int = 20000):
        self.data = data
        self.reader = Reader(data, label)
        reader = self.reader
        if reader.slice(0, 4, "magic") != b"MSB ":
            raise FormatError(f"{label}: invalid magic")
        self.version = reader.i32(4)
        self.header_size = reader.i32(8)
        if self.version != 1 or self.header_size != 16 or reader.u8(12) != 0:
            raise FormatError(f"{label}: unsupported MSB header")
        self.lists: list[dict[str, Any]] = []
        self.by_name: dict[str, dict[str, Any]] = {}
        offset = self.header_size
        seen = set()
        while offset:
            if offset in seen:
                raise FormatError(f"{label}: cyclic list chain at 0x{offset:x}")
            if len(seen) >= max_lists:
                raise FormatError(f"{label}: too many lists")
            seen.add(offset)
            version = reader.i32(offset)
            offset_count = reader.i32(offset + 4)
            if offset_count < 0 or offset_count - 1 > max_entries:
                raise FormatError(f"{label}: invalid list offset count {offset_count}")
            count = max(0, offset_count - 1)
            name_offset = reader.i64(offset + 8)
            name = reader.utf16_z(name_offset) if name_offset else ""
            table_end = offset + 0x10 + (count + 1) * 8
            reader.require(table_end, 0, "list table")
            entries = [reader.i64(offset + 0x10 + i * 8) for i in range(count)]
            next_offset = reader.i64(offset + 0x10 + count * 8)
            if next_offset and next_offset <= offset:
                raise FormatError(f"{label}: non-forward list chain at 0x{offset:x}")
            item = {
                "offset": offset, "version": version, "name": name,
                "entries": entries, "next": next_offset,
            }
            if name in self.by_name:
                raise FormatError(f"{label}: duplicate list {name!r}")
            self.lists.append(item)
            self.by_name[name] = item
            offset = next_offset

    def entries(self, name: str) -> list[int]:
        item = self.by_name.get(name)
        return list(item["entries"]) if item else []

    def entry_name(self, offset: int) -> str:
        relative = self.reader.i64(offset)
        return self.reader.utf16_z(offset + relative) if relative else ""

    def models(self) -> list[dict[str, Any]]:
        result = []
        for index, offset in enumerate(self.entries("MODEL_PARAM_ST")):
            result.append({
                "index": index,
                "offset": offset,
                "name": self.entry_name(offset),
                "type": self.reader.u32(offset + 8),
                "id": self.reader.i32(offset + 12),
            })
        return result

    def parts(self, models: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        models = self.models() if models is None else models
        reader = self.reader
        result = []
        for index, offset in enumerate(self.entries("PARTS_PARAM_ST")):
            reader.require(offset, 0xC0, "part header")
            entity_relative = reader.i64(offset + 0x60)
            type_relative = reader.i64(offset + 0x68)
            if not entity_relative:
                raise FormatError(f"part {index} has no entity data")
            entity_offset = offset + entity_relative
            reader.require(entity_offset, 0x40, "part entity data")
            model_index = reader.i32(offset + 0x14)
            model_name = models[model_index]["name"] if 0 <= model_index < len(models) else None
            type_offset = offset + type_relative if type_relative else None
            sib_relative = reader.i64(offset + 0x18)
            result.append({
                "index": index,
                "offset": offset,
                "name": self.entry_name(offset),
                "instanceId": reader.i32(offset + 8),
                "type": reader.u32(offset + 0x0C),
                "typeName": PART_TYPE_NAMES.get(reader.u32(offset + 0x0C), f"unknown:{reader.u32(offset + 0x0C)}"),
                "typeSlot": reader.i32(offset + 0x10),
                "modelIndex": model_index,
                "model": model_name,
                "sibPath": reader.utf16_z(offset + sib_relative) if sib_relative else "",
                "position": reader.vec3(offset + 0x20),
                "rotation": reader.vec3(offset + 0x2C),
                "scale": reader.vec3(offset + 0x38),
                "disabled": reader.u32(offset + 0x44),
                "mapStudioLayer": reader.u32(offset + 0x48),
                "entityDataOffset": entity_offset,
                "entityId": reader.u32(entity_offset),
                "entityGroups": [reader.u32(entity_offset + 0x1C + i * 4) for i in range(8)],
                "typeDataOffset": type_offset,
                "headerSha256": _hash(reader.slice(offset, 0xC0, "part header")),
                "entityDataSha256": _hash(reader.slice(entity_offset, 0x40, "part entity data")),
            })
        return result

    def regions(self) -> list[dict[str, Any]]:
        reader = self.reader
        result = []
        for index, offset in enumerate(self.entries("POINT_PARAM_ST")):
            reader.require(offset, 0x68, "region header")
            region_type = reader.u32(offset + 8)
            entity_relative = reader.i64(offset + 0x50)
            type_relative = reader.i64(offset + 0x58)
            if not entity_relative:
                raise FormatError(f"region {index} has no entity data")
            entity_offset = offset + entity_relative
            reader.require(entity_offset, 16, "region entity data")
            type_offset = offset + type_relative if type_relative else None
            region = {
                "index": index,
                "offset": offset,
                "name": self.entry_name(offset),
                "type": region_type,
                "typeName": REGION_TYPE_NAMES.get(region_type, f"unknown:{region_type}"),
                "typeSlot": reader.i32(offset + 0x0C),
                "shape": reader.u32(offset + 0x10),
                "position": reader.vec3(offset + 0x14),
                "rotation": reader.vec3(offset + 0x20),
                "regionId": reader.i32(offset + 0x2C),
                "mapStudioLayer": reader.u32(offset + 0x44),
                "entityDataOffset": entity_offset,
                "activationPartIndex": reader.i32(entity_offset),
                "entityId": reader.u32(entity_offset + 4),
                "typeDataOffset": type_offset,
                "headerSha256": _hash(reader.slice(offset, 0x68, "region header")),
                "entityDataSha256": _hash(reader.slice(entity_offset, 16, "region entity data")),
            }
            if type_offset is not None:
                if region_type == 46:
                    reader.require(type_offset, 8, "mount jump type data")
                    region["jumpHeight"] = reader.f32(type_offset)
                    region["unknown04"] = reader.i32(type_offset + 4)
                elif region_type == 52:
                    reader.require(type_offset, 8, "mount jump fall type data")
                    region["unknown00"] = reader.i32(type_offset)
                    region["unknown04"] = reader.i32(type_offset + 4)
                elif region_type == 54:
                    reader.require(type_offset, 16, "locked mount jump type data")
                    region["jumpHeight"] = reader.f32(type_offset)
                    region["unknown04"] = reader.i32(type_offset + 4)
                    region["unlockFlagCandidate"] = reader.i32(type_offset + 8)
                    region["unknown0C"] = reader.i32(type_offset + 12)
                elif region_type == 55:
                    reader.require(type_offset, 12, "locked mount jump fall type data")
                    region["unknown00"] = reader.i32(type_offset)
                    region["unknown04"] = reader.i32(type_offset + 4)
                    region["unlockFlagCandidate"] = reader.i32(type_offset + 8)
            result.append(region)
        return result

    def events(self) -> list[dict[str, Any]]:
        reader = self.reader
        result = []
        for index, offset in enumerate(self.entries("EVENT_PARAM_ST")):
            reader.require(offset, 0x28, "event header")
            event_type = reader.u32(offset + 0x0C)
            base_relative = reader.i64(offset + 0x18)
            type_relative = reader.i64(offset + 0x20)
            if not base_relative:
                raise FormatError(f"event {index} has no base data")
            base = offset + base_relative
            reader.require(base, 16, "event base data")
            type_offset = offset + type_relative if type_relative else None
            event = {
                "index": index,
                "offset": offset,
                "name": self.entry_name(offset),
                "eventId": reader.i32(offset + 8),
                "type": event_type,
                "typeName": EVENT_TYPE_NAMES.get(event_type, f"unknown:{event_type}"),
                "otherId": reader.i32(offset + 0x10),
                "baseDataOffset": base,
                "partIndex": reader.i32(base),
                "regionIndex": reader.i32(base + 4),
                "entityId": reader.u32(base + 8),
                "typeDataOffset": type_offset,
                "headerSha256": _hash(reader.slice(offset, 0x28, "event header")),
                "baseDataSha256": _hash(reader.slice(base, 16, "event base data")),
            }
            if type_offset is not None:
                if event_type == 4:
                    reader.require(type_offset, 0x42, "Treasure type data")
                    event.update({
                        "treasurePartIndex": reader.i32(type_offset + 0x08),
                        "lotId": reader.i32(type_offset + 0x10),
                        "actionButtonId": reader.i32(type_offset + 0x38),
                        "pickupAnimId": reader.i32(type_offset + 0x3C),
                        "inChest": reader.u8(type_offset + 0x40),
                        "startDisabled": reader.u8(type_offset + 0x41),
                        "typeDataSha256": _hash(reader.slice(type_offset, 0x42, "Treasure type data")),
                    })
                elif event_type == 7:
                    reader.require(type_offset, 0x20, "ObjAct type data")
                    event.update({
                        "objActEntityId": reader.u32(type_offset),
                        "objActPartIndex": reader.i32(type_offset + 4),
                        "objActId": reader.i32(type_offset + 8),
                        "stateType": reader.u8(type_offset + 12),
                        "eventFlagId": reader.u32(type_offset + 16),
                        "typeDataSha256": _hash(reader.slice(type_offset, 0x20, "ObjAct type data")),
                    })
                elif event_type == 23:
                    reader.require(type_offset, 16, "SignPool type data")
                    event.update({
                        "signPartIndex": reader.i32(type_offset),
                        "signPuddleParamId": reader.i32(type_offset + 4),
                        "typeDataSha256": _hash(reader.slice(type_offset, 16, "SignPool type data")),
                    })
                elif event_type == 24:
                    reader.require(type_offset, 16, "RetryPoint type data")
                    event.update({
                        "retryPartIndex": reader.i32(type_offset),
                        "triggerEventFlagId": reader.u32(type_offset + 4),
                        "retryDistance": reader.f32(type_offset + 8),
                        "retryRegionIndex": reader.i16(type_offset + 12),
                        "typeDataSha256": _hash(reader.slice(type_offset, 16, "RetryPoint type data")),
                    })
                elif event_type == 21:
                    reader.require(type_offset, 8, "Mount type data")
                    event.update({
                        "riderPartIndex": reader.i32(type_offset),
                        "mountPartIndex": reader.i32(type_offset + 4),
                        "typeDataSha256": _hash(reader.slice(type_offset, 8, "Mount type data")),
                    })
            result.append(event)
        return result

    def list_counts(self) -> dict[str, int]:
        return {item["name"]: len(item["entries"]) for item in self.lists}


def split_map_name(name: str) -> MapId:
    return MapId.parse(name)
