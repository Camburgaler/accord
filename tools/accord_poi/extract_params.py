from __future__ import annotations

from collections import Counter
import hashlib

from .codecs import decompress_dcx
from .coordinates import LegacyConverter, MapId, place_position
from .fmg import load_msgbnd
from .model import DatasetBuilder, flag_record, name_record
from .regulation import Layouts, ParamRow, Regulation

MESSAGE_PATHS = [
    "/msg/engus/item.msgbnd.dcx",
    "/msg/engus/item_dlc01.msgbnd.dcx",
    "/msg/engus/item_dlc02.msgbnd.dcx",
    "/msg/engus/menu.msgbnd.dcx",
    "/msg/engus/menu_dlc01.msgbnd.dcx",
    "/msg/engus/menu_dlc02.msgbnd.dcx",
]
REQUIRED_MESSAGE_PATHS = {
    "/msg/engus/item.msgbnd.dcx", "/msg/engus/menu.msgbnd.dcx",
}
CATEGORY_TABLES = {
    1: "GoodsName", 2: "WeaponName", 3: "ProtectorName",
    4: "AccessoryName", 5: "GemName",
}
EQUIP_TABLES = {
    1: "EquipParamGoods", 2: "EquipParamWeapon", 3: "EquipParamProtector",
    4: "EquipParamAccessory", 5: "EquipParamGem",
}


class Names:
    def __init__(self, builder: DatasetBuilder, archives, oodle):
        self.tables: dict[str, dict[int, str]] = {}
        self.origins: dict[tuple[str, int], str] = {}
        self.files = []
        bundles = []
        for path in MESSAGE_PATHS:
            candidates = archives.candidates(path)
            if not candidates:
                self.files.append({"path": path, "present": False})
                if path in REQUIRED_MESSAGE_PATHS:
                    raise FileNotFoundError(f"required message bundle {path} is missing")
                builder.warn("messageBundleMissing", path, path=path)
                continue
            selected = candidates[-1]
            raw, entry = archives.read(path, selected.archive)
            content = decompress_dcx(raw, oodle)
            bundle = load_msgbnd(raw, oodle)
            bundles.append((path, bundle))
            record = {
                "path": path,
                "present": True,
                "selectedArchive": entry.archive,
                "archiveCandidates": [candidate.archive for candidate in candidates],
                "rawSize": len(raw),
                "contentSize": len(content),
                "tables": {name: len(table.entries) for name, table in sorted(bundle.items())},
            }
            record["rawSha256"] = hashlib.sha256(raw).hexdigest()
            record["contentSha256"] = hashlib.sha256(content).hexdigest()
            self.files.append(record)
            builder.add_source("messageBundle", path, raw, content,
                               selectedArchive=entry.archive,
                               archiveCandidates=[candidate.archive for candidate in candidates])
            if len(candidates) > 1:
                builder.warn("messageBundleArchiveOverride", path,
                             selected=entry.archive,
                             candidates=[candidate.archive for candidate in candidates])
        for path, bundle in bundles:
            for table_name, table in bundle.items():
                base_name = table_name.split("_dlc")[0]
                destination = self.tables.setdefault(base_name, {})
                for text_id, text in table.entries.items():
                    destination[text_id] = text
                    self.origins[(base_name, text_id)] = f"{path}#{table_name}"
        self.merged_sizes = {name: len(rows) for name, rows in self.tables.items()}

    def get(self, table: str, text_id: int | None) -> dict:
        if text_id is None:
            return name_record(None, None, table, status="missingId")
        text = self.tables.get(table, {}).get(text_id)
        origin = self.origins.get((table, text_id))
        if text is None:
            return name_record(None, text_id, table, origin, "missingEntry")
        if not text or text.startswith("%null%") or text == "[ERROR]":
            return name_record(None, text_id, table, origin, "emptyOrErrorText")
        return name_record(text, text_id, table, origin, "resolved")


def boss_name_record(candidates: list[dict], shared_flag: bool) -> tuple[dict, str]:
    resolved = [candidate for candidate in candidates if candidate.get("name", {}).get("text")]
    if not resolved:
        return name_record(None, None, "NpcName", status="unresolved"), "noRawFlagHealthBarCandidate"
    texts = []
    for candidate in resolved:
        text = candidate["name"]["text"]
        if text not in texts:
            texts.append(text)
    if shared_flag:
        status = "ambiguousSharedDefeatFlagJoin"
        return name_record(None, None, "NpcName",
                           "structured EMEVD DisplayBossHealthBar", status), status
    status = ("resolvedMultiPhaseRawFlagJoinUnvalidated" if len(texts) > 1
              else "resolvedRawFlagJoinUnvalidated")
    return name_record(" / ".join(texts), None, "NpcName",
                       "structured EMEVD DisplayBossHealthBar", status), status


class ParamExtractor:
    def __init__(self, builder: DatasetBuilder, regulation: Regulation, layouts: Layouts,
                 names: Names, converter: LegacyConverter, boss_names: dict | None = None):
        self.builder = builder
        self.regulation = regulation
        self.layouts = layouts
        self.names = names
        self.converter = converter
        self.boss_names = boss_names or {}
        self.usage = Counter()

    def use(self, param: str, row_id: int) -> None:
        self.usage[(param, row_id)] += 1

    def source(self, param: str, row: ParamRow) -> dict:
        self.use(param, row.id)
        return {
            "kind": "param",
            "param": param,
            "paramType": self.regulation.param(param).param_type,
            "rowId": row.id,
            "rowName": row.name,
            "rowSha256": row.sha256,
            "dataOffset": row.data_offset,
        }

    def values(self, param: str, row: ParamRow) -> dict:
        return self.layouts.tables[param].values(row)

    def position(self, values: dict, prefix: str = "", mask_mode: str = "read") -> dict:
        area = values[f"{prefix}areaNo"] if prefix else values["areaNo"]
        gx = values[f"{prefix}gridXNo"] if prefix else values["gridXNo"]
        gz = values[f"{prefix}gridZNo"] if prefix else values["gridZNo"]
        x = values[f"{prefix}posX"] if prefix else values["posX"]
        y = values[f"{prefix}posY"] if prefix else values["posY"]
        z = values[f"{prefix}posZ"] if prefix else values["posZ"]
        masks = None
        if mask_mode == "read":
            masks = {
                "dispMask00": values.get("dispMask00", 0),
                "dispMask01": values.get("dispMask01", 0),
                "dispMask02": values.get("dispMask02", 0),
            }
        elif mask_mode != "derive":
            raise ValueError(f"unknown mask mode {mask_mode}")
        return place_position(MapId(area, gx, gz, "00"), (x, y, z), self.converter,
                              display_masks=masks)

    def disposition(self, position: dict) -> str:
        status = position.get("status", "projected")
        if status == "projected" and position.get("effective"):
            layer_status = position["effective"].get("logicalLayerStatus", "")
            if layer_status == "hidden":
                return "hidden"
            return "emitted"
        if status == "debugExcluded":
            return "debugExcluded"
        return "quarantined"

    def add_positioned(self, poi_id: str, category: str, source: dict, position: dict,
                       name: dict, values: dict, flags: list[dict], **extra) -> str:
        disposition = self.disposition(position)
        record = {
            "id": poi_id,
            "category": category,
            "name": name,
            "source": source,
            "position": position,
            "recordStatus": position.get("status", "projected"),
            "flags": flags,
            "rawValues": values,
            **extra,
        }
        self.builder.add_poi(record)
        self.builder.account(source["param"], str(source["rowId"]), disposition,
                             position.get("status", "projected"), [poi_id])
        return disposition

    def extract_graces(self) -> None:
        param = "BonfireWarpParam"
        table = self.regulation.param(param)
        for row in table.rows:
            values = self.values(param, row)
            source = self.source(param, row)
            if row.id <= 0 or not values["eventflagId"] or not values["areaNo"]:
                self.builder.account(param, str(row.id), "dropped",
                                     "non-positive row ID, missing activation flag, or missing map area")
                continue
            position = self.position(values)
            primary = self.names.get("PlaceName", values["textId1"])
            fallback = self.names.get("PlaceName", values["bonfireSubCategoryId"])
            if values["bonfireSubCategoryId"] in self.regulation.param("BonfireWarpSubCategoryParam").by_id:
                self.use("BonfireWarpSubCategoryParam", values["bonfireSubCategoryId"])
            name = primary
            if primary["status"] != "resolved" and fallback["status"] == "resolved":
                name = {**fallback, "status": "resolvedFallback", "fallbackFromTextId1": values["textId1"]}
            flags = [
                flag_record(values["eventflagId"], "activation", "BonfireWarpParam.eventflagId"),
                flag_record(values["clearedEventFlagId"], "cleared", "BonfireWarpParam.clearedEventFlagId"),
            ]
            flags = [flag for flag in flags if flag["id"]]
            self.add_positioned(
                f"grace:{row.id}", "grace", source, position, name, values, flags,
                fallbackName=fallback,
                entityId=values["bonfireEntityId"],
                subCategoryId=values["bonfireSubCategoryId"],
                iconId=values["iconId"], altIconId=values["altIconId"],
            )

    def extract_bosses(self) -> None:
        param = "GameAreaParam"
        table = self.regulation.param(param)
        values_by_row = {row.id: self.values(param, row) for row in table.rows}
        flag_counts = Counter(
            values["defeatBossFlagId"] for values in values_by_row.values()
            if values["defeatBossFlagId"]
        )
        self.builder.metadata["bossNameJoin"] = {
            "strategy": "raw defeatBossFlagId only; shared-flag names withheld; every join requires entity-centric verification",
            "sharedFlagGroups": sum(1 for count in flag_counts.values() if count > 1),
            "sharedFlagRows": sum(count for count in flag_counts.values() if count > 1),
            "maximumRowsPerFlag": max(flag_counts.values(), default=0),
        }
        for row in table.rows:
            values = values_by_row[row.id]
            source = self.source(param, row)
            flag = values["defeatBossFlagId"] or values["bossChallengeFlagId"]
            if (not flag or not values["bossMapAreaNo"]
                    or (values["bossPosX"] == 0 and values["bossPosZ"] == 0)):
                self.builder.account(param, str(row.id), "dropped",
                                     "no boss flag/map, or zero X/Z arena position")
                continue
            position_values = {
                "areaNo": values["bossMapAreaNo"],
                "gridXNo": values["bossMapBlockNo"],
                "gridZNo": values["bossMapMapNo"],
                "posX": values["bossPosX"], "posY": values["bossPosY"], "posZ": values["bossPosZ"],
                "dispMask00": 0, "dispMask01": 0, "dispMask02": 0,
            }
            position = self.position(position_values, mask_mode="derive")
            candidates = self.boss_names.get(values["defeatBossFlagId"], [])
            shared_flag_count = flag_counts.get(values["defeatBossFlagId"], 0)
            name, name_derivation = boss_name_record(candidates, shared_flag_count > 1)
            flags = [
                flag_record(values["defeatBossFlagId"], "defeat", "GameAreaParam.defeatBossFlagId"),
                flag_record(values["bossChallengeFlagId"], "challenge", "GameAreaParam.bossChallengeFlagId"),
                flag_record(values["foundBossFlagId"], "found", "GameAreaParam.foundBossFlagId"),
            ]
            self.add_positioned(
                f"boss-arena:{row.id}", "bossArena", source, position, name, values,
                [flag for flag in flags if flag["id"]],
                nameCandidates=candidates,
                nameDerivationStatus=name_derivation,
                sharedDefeatFlagRowCount=shared_flag_count,
                foundBossTextId=values["foundBossTextId"],
                notFindBossTextId=values["notFindBossTextId"],
            )

    def extract_world_points(self) -> None:
        param = "WorldMapPointParam"
        table = self.regulation.param(param)
        for row in table.rows:
            values = self.values(param, row)
            source = self.source(param, row)
            if not values["areaNo"]:
                self.builder.account(param, str(row.id), "dropped", "map area is zero")
                continue
            position = self.position(values)
            candidates = []
            for slot in range(1, 9):
                text_id = values[f"textId{slot}"]
                resolved = self.names.get("PlaceName", text_id)
                candidates.append({
                    "slot": slot, "textId": text_id, "name": resolved,
                    "enableFlag": values[f"textEnableFlagId{slot}"],
                    "disableFlag": values[f"textDisableFlagId{slot}"],
                    "textType": values[f"textType{slot}"],
                })
            selected = next((candidate for candidate in candidates
                             if candidate["name"]["status"] == "resolved"), None)
            name = selected["name"] if selected else name_record(None, None, "PlaceName", status="unresolved")
            category = "region" if values["isAreaIcon"] else ("poi" if selected else "landmark")
            flags = [
                flag_record(values["eventFlagId"], "discovery", "WorldMapPointParam.eventFlagId"),
                flag_record(values["clearedEventFlagId"], "cleared", "WorldMapPointParam.clearedEventFlagId"),
                flag_record(values["distViewEventFlagId"], "distantView", "WorldMapPointParam.distViewEventFlagId"),
            ]
            flags.extend(
                flag_record(candidate["disableFlag"], f"textDisable{slot}", "WorldMapPointParam")
                for slot, candidate in enumerate(candidates, 1) if candidate["disableFlag"]
            )
            extra = {
                "nameCandidates": candidates,
                "selectedNameSlot": selected["slot"] if selected else None,
                "iconId": values["iconId"], "distViewIconId": values["distViewIconId"],
                "angle": values["angle"], "isAreaIcon": values["isAreaIcon"],
                "selectMinZoomStep": values["selectMinZoomStep"],
                "dispMinZoomStep": values["dispMinZoomStep"],
                "entryFEType": values["entryFEType"],
            }
            if values["isOverrideDistViewMarkPos"] or values["areaNo_forDistViewMark"]:
                dist_values = {
                    "areaNo": values["areaNo_forDistViewMark"],
                    "gridXNo": values["gridXNo_forDistViewMark"],
                    "gridZNo": values["gridZNo_forDistViewMark"],
                    "posX": values["posX_forDistViewMark"],
                    "posY": values["posY_forDistViewMark"],
                    "posZ": values["posZ_forDistViewMark"],
                    "dispMask00": values["dispMask00"],
                    "dispMask01": values["dispMask01"],
                    "dispMask02": values["dispMask02"],
                }
                extra["distantViewPosition"] = self.position(dist_values)
            self.add_positioned(
                f"world-point:{row.id}", category, source, position, name, values,
                [flag for flag in flags if flag["id"]], **extra,
            )

    def extract_fragments(self) -> None:
        param = "WorldMapPieceParam"
        table = self.regulation.param(param)
        for row in table.rows:
            values = self.values(param, row)
            source = self.source(param, row)
            flag = values["openEventFlagId"] or values["acquisitionEventFlagId"]
            left = values["openTravelAreaLeft"]
            right = values["openTravelAreaRight"]
            top = values["openTravelAreaTop"]
            bottom = values["openTravelAreaBottom"]
            pixel_space = "M00" if row.id < 100 else ("M01" if row.id < 1000 else "M10")
            poi_id = f"map-fragment-reveal:{row.id}"
            record = {
                "id": poi_id,
                "category": "mapFragmentReveal",
                "name": name_record(None, None, "PlaceName", status="derivedFromLinkedPickupRequired"),
                "source": source,
                "position": {
                    "status": "revealRectangleOnly",
                    "pixelSpace": pixel_space,
                    "pixelSpaceStatus": "rowIdRangeHeuristicPendingValidation",
                    "rectangle": [left, top, right, bottom],
                    "centroid": [(left + right) / 2, (top + bottom) / 2],
                    "pickupPosition": None,
                },
                "recordStatus": "revealRectangleOnly",
                "flags": [
                    flag_record(values["openEventFlagId"], "inventory", "WorldMapPieceParam.openEventFlagId"),
                    flag_record(values["acquisitionEventFlagId"], "acquisitionAnimation", "WorldMapPieceParam.acquisitionEventFlagId"),
                ],
                "rawValues": values,
            }
            record["flags"] = [flag for flag in record["flags"] if flag["id"]]
            self.builder.add_poi(record)
            self.builder.account(param, str(row.id), "emitted" if flag else "deferred",
                                 "reveal rectangle emitted; pickup position requires a separate direct placement",
                                 [poi_id], pickupFlag=flag)

    def extract_play_regions(self) -> None:
        param = "PlayRegionParam"
        table = self.regulation.param(param)
        for row in table.rows:
            values = self.values(param, row)
            source = self.source(param, row)
            if not values["areaNo"]:
                self.builder.account(param, str(row.id), "deferred",
                                     "matchmaking-only row has no direct map position")
                continue
            position = self.position(values, mask_mode="derive")
            flags = [
                flag_record(values["signPuddleOpenEventFlagId"], "summoningPool", "PlayRegionParam.signPuddleOpenEventFlagId"),
                flag_record(values["mapMenuUnlockEventId"], "mapMenuUnlock", "PlayRegionParam.mapMenuUnlockEventId"),
            ]
            self.add_positioned(
                f"play-region:{row.id}", "playRegion", source, position,
                name_record(None, None, "PlaceName", status="unresolved"), values,
                [flag for flag in flags if flag["id"]],
                matchAreaId=values["matchAreaId"], bossAreaId=values["bossAreaId"],
                bossIds=[values[f"bossId_{index}"] for index in range(1, 17)],
            )

    def extract_all(self) -> None:
        self.extract_graces()
        self.extract_bosses()
        self.extract_world_points()
        self.extract_fragments()
        self.extract_play_regions()

    def lot(self, lot_id: int) -> dict:
        param = "ItemLotParam_map"
        table = self.regulation.param(param)
        row = table.by_id.get(lot_id)
        if row is None:
            return {"status": "missingLotRow", "lotId": lot_id}
        source = self.source(param, row)
        values = self.values(param, row)
        slots = []
        for slot in range(1, 9):
            suffix = f"{slot:02d}"
            item_id = values[f"lotItemId{suffix}"]
            category = values[f"lotItemCategory{suffix}"]
            table_name = CATEGORY_TABLES.get(category)
            resolved = self.names.get(table_name, item_id) if table_name else name_record(None, item_id, None, status="uncategorized")
            equip = None
            equip_param = EQUIP_TABLES.get(category)
            if equip_param and item_id and item_id in self.regulation.param(equip_param).by_id:
                equip_row = self.regulation.param(equip_param).by_id[item_id]
                equip_values = self.values(equip_param, equip_row)
                equip = {
                    "param": equip_param, "rowId": item_id,
                    "rowSha256": equip_row.sha256, "values": equip_values,
                }
                self.use(equip_param, item_id)
            slots.append({
                "slot": slot,
                "itemId": item_id,
                "category": category,
                "count": values[f"lotItemNum{suffix}"],
                "basePoint": values[f"lotItemBasePoint{suffix}"],
                "cumulatePoint": values[f"cumulateLotPoint{suffix}"],
                "flag": values[f"getItemFlagId{suffix}"],
                "enableLuck": values[f"enableLuck{suffix}"],
                "name": resolved,
                "equip": equip,
            })
        primary = next((slot for slot in slots if slot["itemId"] and slot["category"]), None)
        return {
            "status": "resolved" if primary else "noItemSlot",
            "lotId": lot_id,
            "source": source,
            "rowSha256": row.sha256,
            "flag": values["getItemFlagId"],
            "cumulateNumFlagId": values["cumulateNumFlagId"],
            "cumulateNumMax": values["cumulateNumMax"],
            "rarity": values["lotItem_Rarity"],
            "slots": slots,
            "primarySlot": primary["slot"] if primary else None,
        }

    def account_reference_rows(self) -> None:
        marker_params = {
            "BonfireWarpParam", "GameAreaParam", "WorldMapPointParam",
            "WorldMapPieceParam", "PlayRegionParam", "WorldMapLegacyConvParam",
        }
        for param, layout in self.layouts.tables.items():
            if param in marker_params:
                continue
            table = self.regulation.param(param)
            for row in table.rows:
                count = self.usage.get((param, row.id), 0)
                self.builder.account(
                    param, str(row.id), "indexed" if count else "deferred",
                    "reference row used by direct-placement joins" if count
                    else "reference row has no supported direct-placement consumer in this dataset version",
                    referenceCount=count, rowSha256=row.sha256,
                )
        for row in self.regulation.param("WorldMapLegacyConvParam").rows:
            self.builder.account(
                "WorldMapLegacyConvParam", str(row.id), "indexed",
                "legacy coordinate conversion input; all alternative anchor rows are retained",
                rowSha256=row.sha256,
            )
