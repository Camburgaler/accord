from __future__ import annotations

from collections import Counter, defaultdict
import hashlib

from .binary import FormatError
from .codecs import decompress_dcx
from .coordinates import MapId, place_position
from .model import DatasetBuilder, flag_record, name_record
from .msb import Msb
from .extract_params import Names, ParamExtractor

GATHERING_ROW_FAMILIES = ("AEG099", "AEG463", "AEG777")
IMP_MODELS = {"AEG027_078", "AEG027_079", "AEG099_295"}
IMP_SUFFIXES = {570, 575, 565, 611}
SUPPORTED_REGION_TYPES = {26, 33, 37, 38, 39, 43, 51}
LANDING_REGION_TYPES = {52, 55}


def geometry_model(row_id: int) -> str | None:
    if 99000 <= row_id <= 99999:
        return f"AEG099_{row_id - 99000:03d}"
    if 463000 <= row_id <= 464000:
        return f"AEG463_{row_id - 463000}"
    if row_id == 777800:
        return "AEG777_800"
    return None


def map_info_dict(map_id: MapId) -> dict:
    return {
        "map": map_id.name, "area": map_id.area,
        "gridX": map_id.grid_x, "gridZ": map_id.grid_z,
        "suffix": map_id.suffix, "variant": map_id.variant,
        "lod": map_id.lod, "debug": map_id.debug,
    }


def compact_part(map_record: dict, part: dict) -> dict:
    return {
        "kind": "part",
        "map": map_record["map"],
        "mapInfo": map_record["mapInfo"],
        "mapContentSha256": map_record["contentSha256"],
        "archive": map_record["archive"],
        "partIndex": part["index"],
        "name": part["name"], "model": part["model"],
        "type": part["type"], "typeName": part["typeName"],
        "instanceId": part["instanceId"], "entityId": part["entityId"],
        "position": part["position"], "rotation": part["rotation"],
        "scale": part["scale"], "disabled": part["disabled"],
        "mapStudioLayer": part["mapStudioLayer"],
        "headerSha256": part["headerSha256"],
        "entityDataSha256": part["entityDataSha256"],
        "typeDataOffset": part["typeDataOffset"],
    }


def compact_region(map_record: dict, region: dict) -> dict:
    return {
        "kind": "region",
        "map": map_record["map"],
        "mapInfo": map_record["mapInfo"],
        "mapContentSha256": map_record["contentSha256"],
        "archive": map_record["archive"],
        "regionIndex": region["index"],
        "name": region["name"], "type": region["type"],
        "typeName": region["typeName"], "entityId": region["entityId"],
        "position": region["position"], "rotation": region["rotation"],
        "regionId": region["regionId"],
        "mapStudioLayer": region["mapStudioLayer"],
        "headerSha256": region["headerSha256"],
        "entityDataSha256": region["entityDataSha256"],
        "typeDataOffset": region["typeDataOffset"],
    }


class MsbExtractor:
    def __init__(self, builder: DatasetBuilder, regulation, layouts, names: Names,
                 params: ParamExtractor, converter, oodle, emevd_index=None):
        self.builder = builder
        self.regulation = regulation
        self.layouts = layouts
        self.names = names
        self.params = params
        self.converter = converter
        self.oodle = oodle
        self.emevd_index = emevd_index
        self.entity_index: dict[int, list[dict]] = defaultdict(list)
        self.aggregate_parts = Counter()
        self.aggregate_regions = Counter()
        self.treasure_identities = []
        self.shared_lots: dict[int, list[dict]] = defaultdict(list)
        self.geometry_rows: dict[str, list] = defaultdict(list)
        geometry = regulation.param("AssetEnvironmentGeometryParam")
        for row in geometry.rows:
            model = geometry_model(row.id)
            if model:
                self.geometry_rows[model].append(row)
        for model, rows in self.geometry_rows.items():
            if len(rows) > 1:
                builder.warn("duplicateGeometryModelRows", model,
                             rowIds=[row.id for row in rows])
        self.fragment_flags: dict[int, list[int]] = defaultdict(list)
        piece = regulation.param("WorldMapPieceParam")
        piece_layout = layouts.tables["WorldMapPieceParam"]
        for row in piece.rows:
            values = piece_layout.values(row)
            for field in ("openEventFlagId", "acquisitionEventFlagId"):
                if values[field]:
                    self.fragment_flags[values[field]].append(row.id)

    def source_part(self, map_record: dict, part: dict) -> dict:
        return {
            "kind": "msbPart", "map": map_record["map"],
            "mapContentSha256": map_record["contentSha256"],
            "compressedSha256": map_record["rawSha256"],
            "archive": map_record["archive"],
            "partIndex": part["index"], "partName": part["name"],
            "partInstanceId": part["instanceId"], "partEntityId": part["entityId"],
            "partType": part["typeName"], "model": part["model"],
            "headerSha256": part["headerSha256"],
            "entityDataSha256": part["entityDataSha256"],
            "typeDataOffset": part["typeDataOffset"],
            "disabled": part["disabled"], "mapStudioLayer": part["mapStudioLayer"],
        }

    def source_region(self, map_record: dict, region: dict) -> dict:
        return {
            "kind": "msbRegion", "map": map_record["map"],
            "mapContentSha256": map_record["contentSha256"],
            "compressedSha256": map_record["rawSha256"],
            "archive": map_record["archive"],
            "regionIndex": region["index"], "regionName": region["name"],
            "regionType": region["typeName"], "regionEntityId": region["entityId"],
            "regionId": region["regionId"],
            "headerSha256": region["headerSha256"],
            "entityDataSha256": region["entityDataSha256"],
            "typeDataOffset": region["typeDataOffset"],
        }

    def source_event(self, map_record: dict, event: dict) -> dict:
        return {
            "kind": "msbEvent", "map": map_record["map"],
            "mapContentSha256": map_record["contentSha256"],
            "compressedSha256": map_record["rawSha256"],
            "archive": map_record["archive"],
            "eventIndex": event["index"], "eventName": event["name"],
            "eventId": event["eventId"], "eventType": event["typeName"],
            "eventEntityId": event["entityId"],
            "headerSha256": event["headerSha256"],
            "baseDataSha256": event["baseDataSha256"],
            "typeDataOffset": event["typeDataOffset"],
            "typeDataSha256": event.get("typeDataSha256"),
        }

    def position(self, map_record: dict, position, part_name: str = "") -> dict:
        return place_position(MapId.parse(map_record["map"]), position,
                              self.converter, part_name=part_name)

    def emit(self, poi_id: str, category: str, source: dict, account_kind: str,
             account_id: str, position: dict, name: dict, flags: list[dict],
             reason: str, record_status: str | None = None, **extra) -> None:
        status = record_status or position.get("status", "projected")
        disposition = "emitted"
        if status == "debugExcluded":
            disposition = "debugExcluded"
        elif status in ("disabled", "overridden"):
            disposition = status
        elif status not in ("projected", "revealRectangleOnly"):
            disposition = "quarantined"
        elif not position.get("effective"):
            disposition = "quarantined"
        record = {
            "id": poi_id, "category": category, "name": name,
            "source": source, "position": position,
            "recordStatus": status, "flags": [flag for flag in flags if flag.get("id")],
            **extra,
        }
        self.builder.add_poi(record)
        self.builder.account(account_kind, account_id, disposition, reason, [poi_id])

    def index_entities(self, map_record: dict) -> None:
        for part in map_record["parts"]:
            if part["entityId"]:
                self.entity_index[part["entityId"]].append(compact_part(map_record, part))
        for region in map_record["regions"]:
            if region["entityId"]:
                self.entity_index[region["entityId"]].append(compact_region(map_record, region))

    def extract_treasure(self, map_record: dict, event: dict, parts: list[dict],
                         overridden: dict | None = None) -> None:
        source_event = self.source_event(map_record, event)
        account_id = f"{map_record['map']}:event:{event['index']}"
        part_index = event.get("treasurePartIndex", -1)
        part = parts[part_index] if 0 <= part_index < len(parts) else None
        lot_id = event.get("lotId", 0)
        lot = self.params.lot(lot_id) if lot_id > 0 else {"status": "invalidLotId", "lotId": lot_id}
        if part is None:
            disposition = "unpositioned" if part_index == -1 else "quarantined"
            self.builder.account(
                "msbTreasure", account_id, disposition,
                "valid unpositioned Treasure record (part index -1)" if part_index == -1
                else f"Treasure part index {part_index} is outside the map's part list",
                event=source_event, lotId=lot_id, lotStatus=lot["status"],
            )
            return
        source_part = self.source_part(map_record, part)
        position = self.position(map_record, part["position"], part["name"])
        primary = None
        if lot.get("primarySlot"):
            primary = lot["slots"][lot["primarySlot"] - 1]
        name = primary["name"] if primary else name_record(None, None, None, status="unresolved")
        fragment_rows = sorted({
            row_id
            for flag in [lot.get("flag"), *(slot["flag"] for slot in lot.get("slots", []))]
            if flag in self.fragment_flags
            for row_id in self.fragment_flags[flag]
        })
        category = "mapFragmentPickup" if fragment_rows else "loot"
        flags = []
        if lot.get("flag"):
            flags.append(flag_record(lot["flag"], "collectionCandidate", "ItemLotParam_map.getItemFlagId"))
        for slot in lot.get("slots", []):
            if slot["flag"]:
                flags.append(flag_record(slot["flag"], f"lotSlot{slot['slot']}Collection", "ItemLotParam_map"))
        status = position.get("status", "projected")
        if part["disabled"]:
            status = "disabled"
        if lot["status"] != "resolved":
            status = "contentsUnresolved"
        override = (overridden or {}).get(event["index"])
        if override:
            status = "overridden"
        poi_id = f"treasure:{map_record['map']}:event:{event['index']}"
        self.emit(
            poi_id, category, {"event": source_event, "part": source_part},
            "msbTreasure", account_id, position, name, flags,
            "direct Treasure event joined to its part and complete ItemLotParam_map row",
            record_status=status,
            lot=lot, lotId=lot_id, fragmentRowIds=fragment_rows,
            inChest=event.get("inChest"), startDisabled=event.get("startDisabled"),
            actionButtonId=event.get("actionButtonId"), pickupAnimId=event.get("pickupAnimId"),
            nameSelection="first non-empty lot slot; all eight slots retained",
            overriddenBy=override,
            partDisabled=bool(part["disabled"]),
        )
        identity = {
            "poiId": poi_id, "map": map_record["map"],
            "mapInfo": map_record["mapInfo"], "eventIndex": event["index"],
            "eventName": event["name"], "eventEntityId": event["entityId"],
            "partIndex": part_index, "partName": part["name"],
            "partInstanceId": part["instanceId"], "partEntityId": part["entityId"],
            "lotId": lot_id, "lotFlag": lot.get("flag"),
            "lotRowSha256": lot.get("rowSha256"),
            "position": position.get("effectiveLocal"),
            "positionStatus": position.get("status"),
        }
        self.treasure_identities.append(identity)
        self.shared_lots[lot_id].append(identity)

    def extract_gathering(self, map_record: dict, part: dict, rows: list) -> None:
        account_id = f"{map_record['map']}:part:{part['index']}"
        source_part = self.source_part(map_record, part)
        position = self.position(map_record, part["position"], part["name"])
        if not rows:
            self.builder.account("msbGathering", account_id, "deferred",
                                 "geometry family model has no AssetEnvironmentGeometryParam row",
                                 part=source_part)
            return
        for row in rows:
            values = self.layouts.tables["AssetEnvironmentGeometryParam"].values(row)
            param_source = self.params.source("AssetEnvironmentGeometryParam", row)
            lot_id = values["pickUpItemLotParamId"]
            if lot_id in (0, -1):
                self.builder.account(
                    "msbGathering", f"{account_id}:row:{row.id}", "deferred",
                    "AssetEnvironmentGeometryParam row has no pickup item lot; not a gathering node",
                    part=source_part, paramSource=param_source, geometryValues=values,
                )
                continue
            lot = self.params.lot(lot_id)
            primary = lot.get("slots", [])[lot["primarySlot"] - 1] if lot.get("primarySlot") else None
            if primary and primary["category"] == 1 and primary["itemId"] in (0, 17000):
                self.builder.account(
                    "msbGathering", f"{account_id}:row:{row.id}", "deferred",
                    "pickup lot resolves to empty goods ID 0 or 17000, not a named collectible",
                    part=source_part, paramSource=param_source, lotId=lot_id,
                    itemId=primary["itemId"], positionStatus=position.get("status"),
                )
                continue
            name = primary["name"] if primary else name_record(None, None, None, status="unresolved")
            status = position.get("status", "projected")
            if part["disabled"]:
                status = "disabled"
            if lot["status"] != "resolved":
                status = "contentsUnresolved"
            flags = []
            if lot.get("flag"):
                flags.append(flag_record(lot["flag"], "collectionCandidate", "ItemLotParam_map.getItemFlagId"))
            poi_id = f"gathering:{map_record['map']}:part:{part['index']}:row:{row.id}"
            self.emit(
                poi_id, "gatheringNode", {"part": source_part, "geometry": param_source},
                "msbGathering", f"{account_id}:row:{row.id}", position, name, flags,
                "direct asset joined through AssetEnvironmentGeometryParam to all ItemLotParam_map slots",
                record_status=status, lot=lot, lotId=lot_id,
                behavior={
                    "enableRepick": values["isEnableRepick"],
                    "breakOnPickUp": values["isBreakOnPickUp"],
                    "hiddenOnRepick": values["isHiddenOnRepick"],
                    "actionButtonId": values["pickUpActionButtonParamId"],
                    "interpretation": "raw validated fields retained; respawn/one-time semantics pending live validation",
                },
            )

    def activation_flag_candidate(self, map_id: MapId, suffix: int) -> tuple[int, str]:
        if map_id.area in (60, 61):
            prefix = 10 if map_id.area == 60 else 20
            base = prefix * 100000000 + map_id.grid_x * 1000000 + map_id.grid_z * 10000
            formula = "(10 or 20)*100000000 + gridX*1000000 + gridZ*10000 + suffix"
        else:
            base = map_id.area * 1000000 + map_id.grid_x * 10000
            formula = "area*1000000 + gridX*10000 + suffix"
        return base + suffix, formula

    def extract_special_asset(self, map_record: dict, part: dict, kind: str) -> None:
        map_id = MapId.parse(map_record["map"])
        source = self.source_part(map_record, part)
        account_id = f"{map_record['map']}:part:{part['index']}"
        position = self.position(map_record, part["position"], part["name"])
        status = "disabled" if part["disabled"] else position.get("status", "projected")
        flags = []
        extra = {}
        if kind == "stake":
            category = "stakeOfMarika"
            name = self.names.get("TutorialTitle", 301540)
            extra["clearFlag"] = {"id": None, "status": "notInvented"}
        elif kind == "spiritSpringAsset":
            category = "spiritSpring"
            name = self.names.get("TutorialTitle", 301620)
            extra["unlockFlag"] = {"id": None, "status": "unresolved"}
        elif kind == "impStatue":
            category = "impStatue"
            suffix = part["entityId"] % 1000
            flag, formula = self.activation_flag_candidate(map_id, suffix)
            imbued = suffix == 565 or part["model"] == "AEG099_295"
            key_id = 8186 if imbued else 8000
            name = self.names.get("ActionButtonText", 9503)
            flags.append(flag_record(flag, "activationCandidate", formula, "formulaAndEmevdAssociationPendingValidation"))
            references = []
            if self.emevd_index is not None:
                references = self.emevd_index.references(map_record["map"], {part["entityId"], flag})
            extra.update({
                "entitySuffix": suffix, "activationFlagFormula": formula,
                "activationFlagValidation": "pendingKnownLandmarkAndInstructionValidation",
                "emevdReferences": references,
                "emevdAssociationStatus": "structuredInstructionValidationPending" if references else "noReferenceFound",
                "requiredKey": self.names.get("GoodsName", key_id),
            })
        else:
            raise ValueError(kind)
        poi_id = f"{kind}:{map_record['map']}:part:{part['index']}"
        self.emit(
            poi_id, category, source, "msbAsset", account_id, position, name, flags,
            f"direct enabled-model candidate ({kind}); disabled and unresolved states are retained",
            record_status=status, entityId=part["entityId"], model=part["model"], **extra,
        )

    def extract_region(self, map_record: dict, region: dict) -> None:
        region_type = region["type"]
        account_id = f"{map_record['map']}:region:{region['index']}"
        source = self.source_region(map_record, region)
        if region_type in LANDING_REGION_TYPES:
            self.builder.account("msbRegion", account_id, "duplicateLandingExcluded",
                                 "landing region mirrors a launch region and is excluded only as a duplicate landing point",
                                 region=source)
            return
        position = self.position(map_record, region["position"])
        if region_type in (46, 54):
            name = self.names.get("TutorialTitle", 301620)
            flags = []
            extra = {"jumpHeight": region.get("jumpHeight")}
            if region_type == 54:
                flags.append(flag_record(region.get("unlockFlagCandidate"), "unlockCandidate",
                                         "MSB LockedMountJump type data +8", "fieldMeaningPendingLiveValidation"))
                extra["unlockFlagCandidate"] = region.get("unlockFlagCandidate")
            self.emit(
                f"spirit-spring-region:{map_record['map']}:region:{region['index']}",
                "spiritSpring", source, "msbRegion", account_id, position, name, flags,
                "launch region (MountJump or LockedMountJump); landing regions are accounted separately",
                record_status=position.get("status", "projected"), regionType=region["typeName"], **extra,
            )
            return
        if region_type in SUPPORTED_REGION_TYPES:
            self.emit(
                f"region:{map_record['map']}:region:{region['index']}",
                "mapRegion", source, "msbRegion", account_id, position,
                name_record(None, None, None, status="unresolved"), [],
                "direct supported MSB region; reward/name semantics remain explicit unresolved fields",
                record_status=position.get("status", "projected"), regionType=region["typeName"],
                entityId=region["entityId"], activationPartIndex=region["activationPartIndex"],
                rewardContentsDeferred=region_type == 37,
            )
            return
        self.aggregate_regions[(map_record["map"], region["typeName"],
                                "deferred" if region["entityId"] else "ignored",
                                "unsupported region class for this POI dataset version")] += 1

    def extract_objact(self, map_record: dict, event: dict, parts: list[dict], regions: list[dict]) -> None:
        source_event = self.source_event(map_record, event)
        account_id = f"{map_record['map']}:event:{event['index']}"
        part_index = event.get("objActPartIndex", -1)
        part = parts[part_index] if 0 <= part_index < len(parts) else None
        region_index = event.get("regionIndex", -1)
        region = regions[region_index] if 0 <= region_index < len(regions) else None
        if part:
            source = {"event": source_event, "part": self.source_part(map_record, part)}
            position = self.position(map_record, part["position"], part["name"])
        elif region:
            source = {"event": source_event, "region": self.source_region(map_record, region)}
            position = self.position(map_record, region["position"])
        else:
            self.builder.account("msbObjAct", account_id, "unpositioned",
                                 "ObjAct event has no valid part or region position", event=source_event)
            return
        objact_row = self.regulation.param("ObjActParam").by_id.get(event.get("objActId", -1))
        objact_values = None
        objact_source = None
        action_name = name_record(None, None, "ActionButtonText", status="unresolved")
        action_candidates = []
        if objact_row:
            objact_values = self.layouts.tables["ObjActParam"].values(objact_row)
            objact_source = self.params.source("ObjActParam", objact_row)
            action_row = self.regulation.param("ActionButtonParam").by_id.get(objact_values["actionButtonParamId"])
            if action_row:
                action_values = self.layouts.tables["ActionButtonParam"].values(action_row)
                self.params.use("ActionButtonParam", action_row.id)
                action_name = self.names.get("ActionButtonText", action_values["textId"])
                action_candidates.append({"source": "ActionButtonParam.textId", "name": action_name})
            for field in ("actionEnableMsgId", "actionFailedMsgId"):
                candidate = self.names.get("ActionButtonText", objact_values[field])
                action_candidates.append({"source": field, "name": candidate})
                if action_name["status"] != "resolved" and candidate["status"] == "resolved":
                    action_name = {**candidate, "status": "resolvedFallback"}
        flags = [flag_record(event.get("eventFlagId"), "interaction", "MSB ObjAct.EventFlagID")]
        self.emit(
            f"interaction:{map_record['map']}:event:{event['index']}", "interaction",
            {**source, "objActParam": objact_source}, "msbObjAct", account_id,
            position, action_name, flags, "direct ObjAct event with param/action-button name candidates",
            record_status=position.get("status", "projected"),
            objActId=event.get("objActId"), objActEntityId=event.get("objActEntityId"),
            stateType=event.get("stateType"), objActValues=objact_values,
            actionNameCandidates=action_candidates,
            flagSchemaStatus="MSB event flag retained; ObjActParam flag fields not read from outdated definitions",
        )

    def extract_sign_pool(self, map_record: dict, event: dict, parts: list[dict]) -> None:
        source_event = self.source_event(map_record, event)
        account_id = f"{map_record['map']}:event:{event['index']}"
        part_index = event.get("signPartIndex", -1)
        part = parts[part_index] if 0 <= part_index < len(parts) else None
        if part is None:
            self.builder.account("msbSignPool", account_id, "quarantined",
                                 "SignPool effigy part index is missing or invalid", event=source_event)
            return
        source_part = self.source_part(map_record, part)
        position = self.position(map_record, part["position"], part["name"])
        puddle_id = event.get("signPuddleParamId", 0)
        puddle_row = self.regulation.param("SignPuddleParam").by_id.get(puddle_id)
        puddle_source = None
        puddle_values = None
        if puddle_row:
            puddle_values = self.layouts.tables["SignPuddleParam"].values(puddle_row)
            puddle_source = self.params.source("SignPuddleParam", puddle_row)
        flags = [flag_record(puddle_id, "activationCandidate", "MSB SignPool.SignPuddleParamID",
                             "unresolvedCurrentSignPuddleSchema")]
        status = "disabled" if part["disabled"] else position.get("status", "projected")
        self.emit(
            f"summoning-pool:{map_record['map']}:event:{event['index']}", "summoningPool",
            {"event": source_event, "effigy": source_part, "signPuddleParam": puddle_source},
            "msbSignPool", account_id, position, self.names.get("TutorialTitle", 301690), flags,
            "pool marker placed on the effigy named by the event, not on the event region coordinates",
            record_status=status, signPuddleParamId=puddle_id,
            signPuddleValues=puddle_values,
            flagSchemaStatus="SignPuddleParam flag fields are unresolved; the event ID is retained as a candidate only",
        )

    def extract_retry_point(self, map_record: dict, event: dict, parts: list[dict], regions: list[dict]) -> None:
        source_event = self.source_event(map_record, event)
        account_id = f"{map_record['map']}:event:{event['index']}"
        part_index = event.get("retryPartIndex", -1)
        part = parts[part_index] if 0 <= part_index < len(parts) else None
        region_index = event.get("retryRegionIndex", -1)
        region = regions[region_index] if 0 <= region_index < len(regions) else None
        if part:
            source = {"event": source_event, "part": self.source_part(map_record, part)}
            position = self.position(map_record, part["position"], part["name"])
        elif region:
            source = {"event": source_event, "region": self.source_region(map_record, region)}
            position = self.position(map_record, region["position"])
        else:
            self.builder.account("msbRetryPoint", account_id, "unpositioned",
                                 "RetryPoint has no valid part or region position", event=source_event)
            return
        name = (self.names.get("TutorialTitle", 301540) if part and part["model"] == "AEG099_060"
                else name_record(None, None, None, status="unresolved"))
        flags = [flag_record(event.get("triggerEventFlagId"), "availability",
                             "MSB RetryPoint.TriggerEventFlagID")]
        self.emit(
            f"retry-point:{map_record['map']}:event:{event['index']}", "retryPoint",
            source, "msbRetryPoint", account_id, position, name, flags,
            "direct RetryPoint event; trigger flag is availability, not an invented clear flag",
            record_status=position.get("status", "projected"),
            retryDistance=event.get("retryDistance"), triggerEventFlagId=event.get("triggerEventFlagId"),
        )

    def extract_map(self, map_record: dict) -> None:
        self.index_entities(map_record)
        parts = map_record["parts"]
        regions = map_record["regions"]
        events = map_record["events"]
        treasure_groups = defaultdict(list)
        for event in events:
            if event["type"] != 4:
                continue
            part_index = event.get("treasurePartIndex", -1)
            if 0 <= part_index < len(parts):
                treasure_groups[parts[part_index]["name"]].append(event)
        overridden = {}
        for group in treasure_groups.values():
            group.sort(key=lambda event: event["index"])
            final = group[-1]
            if len({event.get("lotId") for event in group}) > 1:
                for earlier in group[:-1]:
                    overridden[earlier["index"]] = {
                        "finalLotId": final.get("lotId"),
                        "finalEventIndex": final["index"],
                        "reason": "later Treasure event on the same part overrides this lot; earlier record preserved",
                    }
        for event in events:
            event_type = event["type"]
            account_id = f"{map_record['map']}:event:{event['index']}"
            if event_type == 4:
                self.extract_treasure(map_record, event, parts, overridden)
            elif event_type == 7:
                self.extract_objact(map_record, event, parts, regions)
            elif event_type == 23:
                self.extract_sign_pool(map_record, event, parts)
            elif event_type == 24:
                self.extract_retry_point(map_record, event, parts, regions)
            else:
                reason = {
                    5: "enemy generator; hostile/enemy-drop overlays are deferred",
                    21: "mount relationship is retained as source data but not emitted as a separate POI",
                    10: "navmesh event is not a POI",
                    12: "multiplayer event is outside the direct-placement scope",
                    15: "platoon metadata is outside the direct-placement scope",
                    20: "patrol metadata is outside the direct-placement scope",
                    25: "area-team metadata is outside the direct-placement scope",
                    0xFFFFFFFF: "unclassified event is retained in accounting only",
                }.get(event_type, "unsupported event class")
                self.builder.account("msbEvent", account_id, "deferred", reason,
                                     event=self.source_event(map_record, event))
        for part in parts:
            model = part["model"] or ""
            account_id = f"{map_record['map']}:part:{part['index']}"
            if model in self.geometry_rows:
                self.extract_gathering(map_record, part, self.geometry_rows[model])
            elif model == "AEG099_060":
                self.extract_special_asset(map_record, part, "stake")
            elif model == "AEG463_200":
                self.extract_special_asset(map_record, part, "spiritSpringAsset")
            elif model in IMP_MODELS and part["entityId"] % 1000 in IMP_SUFFIXES:
                self.extract_special_asset(map_record, part, "impStatue")
            elif part["entityId"] and not MapId.parse(map_record["map"]).debug:
                self.builder.account("msbPart", account_id, "indexed",
                                     "entity index candidate retained for direct EMEVD resolution",
                                     part=self.source_part(map_record, part))
            else:
                self.aggregate_parts[(map_record["map"], part["typeName"], model,
                                      "debugExcluded" if MapId.parse(map_record["map"]).debug else "ignored",
                                      "no supported direct POI class or nonzero entity ID")] += 1
        for region in regions:
            before = len(self.builder.accounting)
            self.extract_region(map_record, region)
            if len(self.builder.accounting) == before and region["entityId"] and not MapId.parse(map_record["map"]).debug:
                self.builder.account("msbRegion", f"{map_record['map']}:region:{region['index']}", "indexed",
                                     "region entity index candidate retained for direct EMEVD resolution",
                                     region=self.source_region(map_record, region))

    def run(self, archives, map_list_path: str) -> None:
        with open(map_list_path, encoding="ascii") as source:
            rows = [line.rstrip("\n").split("\t") for line in source if line.strip()]
        for index, (name, expected_size, archive) in enumerate(rows, 1):
            path = f"/map/mapstudio/{name}.msb.dcx"
            raw, entry = archives.read(path, archive)
            if len(raw) != int(expected_size):
                raise FormatError(f"{name}: compressed size {len(raw)} != map list {expected_size}")
            content = decompress_dcx(raw, self.oodle)
            map_id = MapId.parse(name)
            map_record = {
                "map": name, "mapInfo": map_info_dict(map_id),
                "archive": entry.archive, "rawSha256": hashlib.sha256(raw).hexdigest(),
                "contentSha256": hashlib.sha256(content).hexdigest(),
            }
            self.builder.add_source(
                "msb", path, raw, content, map=name, archive=entry.archive,
                expectedCompressedSize=int(expected_size), mapInfo=map_record["mapInfo"],
            )
            msb = Msb(content, name)
            models = msb.models()
            map_record.update({
                "models": models, "parts": msb.parts(models),
                "regions": msb.regions(), "events": msb.events(),
                "listCounts": msb.list_counts(),
            })
            map_record["listCounts"] = msb.list_counts()
            self.builder.sources[-1]["listCounts"] = map_record["listCounts"]
            self.extract_map(map_record)
            if index % 100 == 0 or index == len(rows):
                print(f"MSB {index}/{len(rows)} maps; POIs={len(self.builder.pois)}", flush=True)
        self.finish()

    def finish(self) -> None:
        for (map_name, part_type, model, disposition, reason), count in sorted(self.aggregate_parts.items()):
            self.builder.account("msbPartAggregate", f"{map_name}:{part_type}:{model}:{disposition}",
                                 disposition, reason, count=count)
        for (map_name, region_type, disposition, reason), count in sorted(self.aggregate_regions.items()):
            self.builder.account("msbRegionAggregate", f"{map_name}:{region_type}:{disposition}",
                                 disposition, reason, count=count)
        groups = defaultdict(list)
        for identity in self.treasure_identities:
            position = identity.get("position") or {}
            local = position.get("local") or [None, None, None]
            owner = position.get("map") or identity["map"]
            variant = identity["mapInfo"]["variant"]
            key = (
                variant, owner, identity["eventName"], identity["eventEntityId"],
                identity["partName"], identity["partInstanceId"], identity["partEntityId"],
                identity["lotId"], identity["lotFlag"],
                tuple(round(value, 5) if value is not None else None for value in local),
                identity["lotRowSha256"],
            )
            groups[key].append(identity)
        for key, records in groups.items():
            if len(records) > 1:
                self.builder.duplicate_group(
                    {"variant": key[0], "ownerMap": key[1], "eventName": key[2],
                     "eventEntityId": key[3], "partName": key[4], "partInstanceId": key[5],
                     "partEntityId": key[6], "lotId": key[7], "lotFlag": key[8],
                     "normalizedLocal": key[9], "lotRowSha256": key[10]},
                    records, "all strict identity, position, variant, and raw lot payload fields match",
                )
        for lot_id, records in sorted(self.shared_lots.items()):
            if len(records) > 1:
                self.builder.warn("sharedLotIdPreserved", f"lot {lot_id} occurs in {len(records)} records",
                                  lotId=lot_id, recordCount=len(records),
                                  mapCount=len({record["map"] for record in records}),
                                  poiIds=[record["poiId"] for record in records])
