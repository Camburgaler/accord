from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import struct
from typing import Iterable

from .codecs import decompress_dcx
from .coordinates import MapId, place_position
from .emevd import Emevd, Event, Instruction
from .model import DatasetBuilder, flag_record, name_record

GESTURE_TEMPLATE = 90005570
SEAL_CONTROLLER = 90006050
SEAL_SEAL = 90006051
HERO_TOMB_TEMPLATE = 90005683
PAINTING_PICKUP_TEMPLATES = {90005632, 2046402550, 2047422550, 21002600}
PAINTING_REWARD_TEMPLATES = {90005633, 2045432550}
EXTRA_PUZZLES = [
    ("m60_49_39_00", 1049392302, 0, 1, "Sellia chalice (big variant)"),
    ("m60_49_39_00", 1049392303, 0, 1, "Sellia chalice (small variant)"),
    ("m60_50_39_00", 1050392303, 0, 1, "Sellia chalice (m60_50)"),
    ("m60_48_57_00", 1048572370, 0, 2, "Snow Town seal-release statue"),
    ("m12_02_00_00", 12022601, 1, 0, "Siofra lower-layer lantern"),
    ("m12_02_00_00", 12022621, 1, 0, "Siofra upper-layer lantern"),
]


def tile_base(map_name: str) -> str:
    return map_name.rsplit("_", 1)[0] if map_name.startswith("m") else map_name


class EmevdIndex:
    def __init__(self, builder: DatasetBuilder, regulation, layouts, names, converter, oodle):
        self.builder = builder
        self.regulation = regulation
        self.layouts = layouts
        self.names = names
        self.converter = converter
        self.oodle = oodle
        self.files: dict[str, dict] = {}
        self.boss_names: dict[int, list[dict]] = defaultdict(list)
        self.boss_health_bar_candidates: list[dict] = []
        self.supported_instructions = set()
        self.entity_index: dict[int, list[dict]] = {}
        self._word_cache: dict[str, dict[int, list[dict]]] = {}
        self.boss_report = Counter()
        self.reference_usage = Counter()

    def run(self, archives, list_path: str) -> None:
        with open(list_path, encoding="ascii") as source:
            rows = [line.rstrip("\n").split("\t") for line in source if line.strip()]
        for index, (name, expected_size, archive) in enumerate(rows, 1):
            path = f"/event/{name}.emevd.dcx"
            raw, entry = archives.read(path, archive)
            if len(raw) != int(expected_size):
                raise ValueError(f"{name}: EMEVD size {len(raw)} != list {expected_size}")
            content = decompress_dcx(raw, self.oodle)
            parsed = Emevd(content, name)
            record = {
                "map": name, "path": path, "archive": entry.archive,
                "rawSha256": hashlib.sha256(raw).hexdigest(),
                "contentSha256": hashlib.sha256(content).hexdigest(),
                "parsed": parsed,
            }
            self.files[name] = record
            self.builder.add_source(
                "emevd", path, raw, content, map=name, archive=entry.archive,
                expectedCompressedSize=int(expected_size),
                eventCount=len(parsed.events), instructionCount=parsed.instruction_count,
                parameterCount=parsed.parameter_count,
            )
            if index % 100 == 0 or index == len(rows):
                print(f"EMEVD {index}/{len(rows)} files", flush=True)
        self.extract_boss_names()

    def call_source(self, file: dict, event: Event, instruction_index: int,
                    instruction: Instruction) -> dict:
        substitutions = [
            {
                "instructionIndex": parameter.instruction_index,
                "targetStartByte": parameter.target_start_byte,
                "sourceStartByte": parameter.source_start_byte,
                "byteCount": parameter.byte_count,
                "unknownId": parameter.unknown_id,
                "offset": parameter.offset,
            }
            for parameter in event.parameters
            if parameter.instruction_index == instruction_index
        ]
        return {
            "kind": "emevdInstruction", "map": file["map"], "path": file["path"],
            "archive": file["archive"], "contentSha256": file["contentSha256"],
            "compressedSha256": file["rawSha256"],
            "eventId": event.id, "eventOffset": event.offset,
            "restBehavior": event.rest_behavior,
            "instructionIndex": instruction_index,
            "instructionOffset": instruction.offset,
            "bank": instruction.bank, "instructionId": instruction.id,
            "argsOffset": instruction.args_offset,
            "argsSha256": hashlib.sha256(instruction.args).hexdigest(),
            "argsSize": len(instruction.args),
            "parameterSubstitutions": substitutions,
        }

    def account_call(self, file: dict, event: Event, instruction_index: int,
                     instruction: Instruction, disposition: str, reason: str,
                     poi_ids: Iterable[str] = (), **details) -> None:
        key = (file["map"], event.id, instruction_index)
        self.supported_instructions.add(key)
        self.builder.account(
            "emevdCall", f"{file['map']}:event:{event.id}:instruction:{instruction_index}",
            disposition, reason, poi_ids,
            call=self.call_source(file, event, instruction_index, instruction), **details,
        )

    def extract_boss_names(self) -> None:
        boss_flags = {
            row.id: row
            for row in self.regulation.param("GameAreaParam").rows
            if self.layouts.tables["GameAreaParam"].get(row, "defeatBossFlagId")
        }
        flag_to_row = {
            self.layouts.tables["GameAreaParam"].get(row, "defeatBossFlagId"): row
            for row in boss_flags.values()
        }
        for file_name in sorted(self.files):
            file = self.files[file_name]
            for event in file["parsed"].events:
                for instruction_index, instruction in enumerate(event.instructions):
                    if instruction.bank != 2003 or instruction.id != 11:
                        continue
                    self.boss_report["healthBarInstructions"] += 1
                    if len(instruction.args) < 16:
                        self.account_call(file, event, instruction_index, instruction,
                                          "quarantined", "DisplayBossHealthBar argument payload is shorter than 16 bytes")
                        continue
                    state = instruction.args[0]
                    entity = instruction.u32(4)
                    slot = struct.unpack_from("<h", instruction.args, 8)[0]
                    name_id = instruction.i32(12)
                    resolved = self.names.get("NpcName", name_id)
                    parameterized = any(
                        parameter.instruction_index == instruction_index
                        for parameter in event.parameters
                    )
                    candidate = {
                        "name": resolved, "entityId": entity, "slot": slot, "state": state,
                        "nameId": name_id, "parameterized": parameterized,
                        "joinStatus": "entityJoinUnresolved",
                        "call": self.call_source(file, event, instruction_index, instruction),
                    }
                    self.boss_health_bar_candidates.append(candidate)
                    if parameterized:
                        self.boss_report["parameterizedHealthBarCandidates"] += 1
                    boss_row = flag_to_row.get(entity)
                    if boss_row is None:
                        self.boss_report["nonGameAreaEntities"] += 1
                        self.account_call(file, event, instruction_index, instruction, "deferred",
                                          "health-bar candidate retained; entity-to-GameArea/death-flag join unresolved",
                                          entityId=entity, nameId=name_id,
                                          joinStatus=candidate["joinStatus"])
                        continue
                    flag = self.layouts.tables["GameAreaParam"].get(boss_row, "defeatBossFlagId")
                    candidate.update({
                        "joinStatus": "rawDefeatFlagJoinUnvalidated",
                        "gameAreaRowId": boss_row.id,
                        "rawDefeatFlag": flag,
                    })
                    self.boss_names[flag].append(candidate)
                    self.boss_report["linkedBossRows"] += 1
                    if resolved["status"] == "resolved":
                        self.boss_report["resolvedNames"] += 1
                    else:
                        self.boss_report["unresolvedNames"] += 1
                    self.account_call(
                        file, event, instruction_index, instruction,
                        "indexed" if resolved["status"] == "resolved" else "deferred",
                        "structured DisplayBossHealthBar 2003[11] name candidate",
                        entityId=entity, bossFlag=flag, bossRowId=boss_row.id,
                        slot=slot, state=state, nameId=name_id, name=resolved,
                    )
        self.boss_report["retainedHealthBarCandidates"] = len(self.boss_health_bar_candidates)
        self.builder.metadata["bossNameExtraction"] = {
            "instruction": "DisplayBossHealthBar 2003[11]",
            "argumentLayout": {"state": "u8@0", "entity": "u32@4", "slot": "s16@8", "nameId": "s32@12"},
            "counts": dict(sorted(self.boss_report.items())),
            "candidateRetention": "all structured candidates retained in bossHealthBarCandidates; every join remains unvalidated",
            "rawByteWindowScanUsed": False,
        }
        self.builder.metadata["bossHealthBarCandidates"] = self.boss_health_bar_candidates

    def words_for_map(self, map_name: str) -> dict[int, list[dict]]:
        if map_name in self._word_cache:
            return self._word_cache[map_name]
        words: dict[int, list[dict]] = defaultdict(list)
        file = self.files.get(map_name)
        if file:
            for event in file["parsed"].events:
                for instruction_index, instruction in enumerate(event.instructions):
                    for offset, value in instruction.words():
                        if len(words[value]) < 200:
                            words[value].append({
                                "eventId": event.id, "instructionIndex": instruction_index,
                                "bank": instruction.bank, "instructionId": instruction.id,
                                "argOffset": offset,
                            })
        self._word_cache[map_name] = words
        return words

    def references(self, map_name: str, values: set[int]) -> list[dict]:
        names = [map_name]
        if map_name.startswith("m") and not map_name.endswith("_00"):
            names.append(map_name[:-2] + "00")
        references = []
        for name in dict.fromkeys(names):
            words = self.words_for_map(name)
            for value in sorted(values):
                for reference in words.get(value, []):
                    references.append({"map": name, "value": value, **reference})
        return references

    def set_entity_index(self, entity_index: dict[int, list[dict]]) -> None:
        self.entity_index = entity_index

    def resolve_entities(self, entity_id: int, preferred_map: str) -> list[dict]:
        resolved = []
        for candidate in self.entity_index.get(entity_id, []):
            map_name = candidate["map"]
            map_id = MapId.parse(map_name)
            position = place_position(
                map_id, candidate["position"], self.converter,
                part_name=candidate.get("name", "") if candidate["kind"] == "part" else "",
            )
            if map_name == preferred_map:
                selection = "preferredMap"
            elif tile_base(map_name) == tile_base(preferred_map):
                selection = "variantFallback"
            else:
                selection = "crossMapCandidate"
            resolved.append({
                "candidate": candidate, "position": position, "selection": selection,
                "candidateId": (f"{map_name}:part:{candidate.get('partIndex')}"
                                if candidate["kind"] == "part"
                                else f"{map_name}:region:{candidate.get('regionIndex')}"),
            })
        return resolved

    def emit_entity_placements(self, kind: str, category: str, file: dict, event: Event,
                               instruction_index: int, instruction: Instruction,
                               entity_id: int, name: dict, flags: list[dict],
                               reason: str, **extra) -> list[str]:
        call = self.call_source(file, event, instruction_index, instruction)
        candidates = self.resolve_entities(entity_id, file["map"])
        base_account = f"{file['map']}:event:{event.id}:instruction:{instruction_index}:entity:{entity_id}"
        if not candidates:
            self.builder.account("emevdEntityPlacement", base_account, "quarantined",
                                 "template entity ID has no MSB part or region candidate",
                                 call=call, entityId=entity_id)
            return []
        poi_ids = []
        for resolved in candidates:
            candidate = resolved["candidate"]
            position = resolved["position"]
            candidate_id = resolved["candidateId"]
            poi_id = f"{kind}:{file['map']}:event:{event.id}:instruction:{instruction_index}:entity:{entity_id}:{candidate_id}"
            ambiguous = len(candidates) > 1
            status = position.get("status", "projected")
            if candidate["mapInfo"].get("debug"):
                status = "debugExcluded"
            elif candidate.get("disabled"):
                status = "disabled"
            elif ambiguous:
                status = "ambiguousEntity"
            elif resolved["selection"] == "crossMapCandidate" and status == "projected":
                status = "crossMapCandidate"
            disposition = "emitted"
            if status == "debugExcluded":
                disposition = "debugExcluded"
            elif status in ("disabled", "overridden"):
                disposition = status
            elif status != "projected" or resolved["selection"] == "crossMapCandidate":
                disposition = "quarantined"
            elif not position.get("effective"):
                disposition = "quarantined"
            record = {
                "id": poi_id, "category": category, "name": name,
                "source": {"call": call, "entity": candidate},
                "position": position, "recordStatus": status,
                "selection": resolved["selection"],
                "entityCandidateCount": len(candidates),
                "flags": [flag for flag in flags if flag.get("id")],
                **extra,
            }
            self.builder.add_poi(record)
            poi_ids.append(poi_id)
            self.builder.account(
                "emevdEntityPlacement", f"{base_account}:{candidate_id}", disposition,
                reason + f"; selection={resolved['selection']}; candidates={len(candidates)}",
                [poi_id], call=call, entityId=entity_id, candidateId=candidate_id,
            )
        return poi_ids

    def extract_gestures(self) -> None:
        for file_name in sorted(self.files):
            file = self.files[file_name]
            for event in file["parsed"].events:
                if event.id != 0:
                    continue
                for instruction_index, instruction in enumerate(event.instructions):
                    if instruction.bank != 2000 or instruction.id not in (0, 6) or len(instruction.args) < 20:
                        continue
                    if instruction.u32(4) != GESTURE_TEMPLATE:
                        continue
                    values = [value for _, value in instruction.words()]
                    params = values[2:]
                    if len(params) < 3:
                        self.account_call(file, event, instruction_index, instruction,
                                          "quarantined", "gesture template call has fewer than three parameters")
                        continue
                    flag, gesture_param, entity = params[:3]
                    row = self.regulation.param("GestureParam").by_id.get(gesture_param)
                    item_id = None
                    gesture_source = None
                    if row:
                        gesture_source = {
                            "param": "GestureParam", "rowId": row.id,
                            "rowSha256": row.sha256, "dataOffset": row.data_offset,
                        }
                        item_id = self.layouts.tables["GestureParam"].get(row, "itemId")
                        self.reference_usage[("GestureParam", row.id)] += 1
                    name = self.names.get("GoodsName", item_id) if item_id and item_id > 0 else name_record(None, item_id, "GoodsName", status="unresolved")
                    poi_ids = self.emit_entity_placements(
                        "gesture", "gesture", file, event, instruction_index, instruction,
                        entity, name,
                        [flag_record(flag, "collectionCandidate", "EMEVD gesture template parameter 0")],
                        "event 0 gesture template 90005570 joined to GestureParam and MSB entity candidates",
                        gestureParamId=gesture_param, gestureItemId=item_id,
                        gestureParamSource=gesture_source, collectionFlag=flag,
                    )
                    self.account_call(file, event, instruction_index, instruction,
                                      "indexed" if poi_ids else "quarantined",
                                      "gesture template 90005570", poi_ids,
                                      flag=flag, gestureParamId=gesture_param, entityId=entity)

    def extract_seal_puzzles(self) -> None:
        for file_name in sorted(self.files):
            file = self.files[file_name]
            controllers = []
            seals = []
            for event in file["parsed"].events:
                for instruction_index, instruction in enumerate(event.instructions):
                    if instruction.bank != 2000 or instruction.id != 6 or len(instruction.args) < 8:
                        continue
                    target = instruction.u32(4)
                    if target not in (SEAL_CONTROLLER, SEAL_SEAL):
                        continue
                    params = [value for _, value in instruction.words()][2:]
                    record = (event, instruction_index, instruction, params)
                    if target == SEAL_CONTROLLER:
                        controllers.append(record)
                    else:
                        seals.append(record)
            matched_seal_keys = set()
            for event, instruction_index, instruction, params in controllers:
                if len(params) < 2:
                    self.account_call(file, event, instruction_index, instruction,
                                      "quarantined", "seal controller has fewer than two parameters")
                    continue
                door_entity, group_id = params[0], params[1]
                matching = [seal for seal in seals if len(seal[3]) >= 4 and seal[3][-1] == group_id]
                if not matching:
                    self.account_call(file, event, instruction_index, instruction, "deferred",
                                      "seal controller has no matching per-seal template call",
                                      doorEntityId=door_entity, groupId=group_id)
                    continue
                poi_ids = []
                if door_entity:
                    poi_ids.extend(self.emit_entity_placements(
                        "seal-door", "sealPuzzleDoor", file, event, instruction_index, instruction,
                        door_entity, self.names.get("ActionButtonText", 9503), [],
                        "seal controller door entity", groupId=group_id,
                    ))
                self.account_call(file, event, instruction_index, instruction, "indexed",
                                  "seal controller 90006050 with matching seals", poi_ids,
                                  doorEntityId=door_entity, groupId=group_id,
                                  matchedSealCount=len(matching))
                for seal_event, seal_index, seal_instruction, seal_params in matching:
                    matched_seal_keys.add((seal_event.id, seal_index))
                    seal_entity, activation_flag = seal_params[0], seal_params[1]
                    sfx_entity = seal_params[2] if len(seal_params) > 2 else None
                    seal_poi_ids = self.emit_entity_placements(
                        "seal", "sealPuzzleInteraction", file, seal_event, seal_index, seal_instruction,
                        seal_entity, self.names.get("ActionButtonText", 9503),
                        [flag_record(activation_flag, "activationCandidate", "EMEVD seal template 90006051 parameter 1")],
                        "per-seal template 90006051 joined to controller group and MSB entity candidates",
                        groupId=group_id, activationFlag=activation_flag, sfxEntityId=sfx_entity,
                    )
                    self.account_call(file, seal_event, seal_index, seal_instruction,
                                      "indexed" if seal_poi_ids else "quarantined",
                                      "per-seal template 90006051", seal_poi_ids,
                                      groupId=group_id, activationFlag=activation_flag,
                                      entityId=seal_entity, sfxEntityId=sfx_entity)
            for event, instruction_index, instruction, params in seals:
                if (event.id, instruction_index) not in matched_seal_keys:
                    self.account_call(file, event, instruction_index, instruction, "deferred",
                                      "per-seal template has no matching controller group",
                                      params=params)
        self.extract_extra_puzzles()

    def extract_extra_puzzles(self) -> None:
        for map_name, target_event, entity_index, flag_index, label in EXTRA_PUZZLES:
            file = self.files.get(map_name)
            if not file:
                self.builder.warn("supplementalPuzzleMapMissing", label, map=map_name, eventId=target_event)
                continue
            found = False
            for event in file["parsed"].events:
                for instruction_index, instruction in enumerate(event.instructions):
                    if instruction.bank != 2000 or len(instruction.args) < 8 or instruction.u32(4) != target_event:
                        continue
                    found = True
                    params = [value for _, value in instruction.words()][2:]
                    if entity_index >= len(params) or flag_index >= len(params):
                        self.account_call(file, event, instruction_index, instruction,
                                          "quarantined", "supplemental puzzle parameters are truncated", label=label)
                        continue
                    entity, flag = params[entity_index], params[flag_index]
                    poi_ids = self.emit_entity_placements(
                        "supplemental-seal", "sealPuzzleInteraction", file, event,
                        instruction_index, instruction, entity,
                        self.names.get("ActionButtonText", 9520),
                        [flag_record(flag, "activationCandidate", "documented supplemental puzzle handler")],
                        "documented supplemental seal-puzzle handler", label=label,
                        groupId=target_event, activationFlag=flag,
                    )
                    self.account_call(file, event, instruction_index, instruction,
                                      "indexed" if poi_ids else "quarantined",
                                      "supplemental seal-puzzle handler", poi_ids,
                                      label=label, entityId=entity, activationFlag=flag)
            if not found:
                self.builder.warn("supplementalPuzzleHandlerMissing", label,
                                  map=map_name, eventId=target_event)

    def extract_hero_tombs(self) -> None:
        point_layout = self.layouts.tables["WorldMapPointParam"]
        point_rows = self.regulation.param("WorldMapPointParam").rows
        for file_name in sorted(self.files):
            file = self.files[file_name]
            for event in file["parsed"].events:
                for instruction_index, instruction in enumerate(event.instructions):
                    if instruction.bank != 2000 or instruction.id != 6 or len(instruction.args) < 8:
                        continue
                    if instruction.u32(4) != HERO_TOMB_TEMPLATE:
                        continue
                    params = [value for _, value in instruction.words()][2:]
                    if len(params) < 4:
                        self.account_call(file, event, instruction_index, instruction,
                                          "quarantined", "Hero's Tomb template has fewer than four parameters")
                        continue
                    discovery_flag, entity, sfx_entity, activated_flag = params[:4]
                    clear_candidate = None
                    clear_provenance = "unresolved"
                    for row in point_rows:
                        values = point_layout.values(row)
                        if values["eventFlagId"] != discovery_flag:
                            continue
                        clear_candidate = values["textDisableFlagId4"] or (values["textId1"] * 1000 + 800 if values["textId1"] > 0 else 0)
                        clear_provenance = "WorldMapPointParam.textDisableFlagId4 or textId1*1000+800 heuristic; unvalidated"
                        break
                    poi_ids = self.emit_entity_placements(
                        "hero-tomb", "heroTombStatue", file, event, instruction_index, instruction,
                        entity, self.names.get("ActionButtonText", 1000),
                        [flag_record(discovery_flag, "discoveryCandidate", "EMEVD Hero's Tomb template parameter 0"),
                         flag_record(activated_flag, "examined", "EMEVD Hero's Tomb template parameter 3")],
                        "Hero's Tomb template 90005683; clear-flag heuristic is stored but not adopted",
                        discoveryFlag=discovery_flag, activatedFlag=activated_flag,
                        sfxEntityId=sfx_entity,
                        clearFlagCandidate={
                            "id": clear_candidate or None,
                            "provenance": clear_provenance,
                            "validation": "heuristicUnvalidated",
                        },
                        rawParameters=params,
                    )
                    self.account_call(file, event, instruction_index, instruction,
                                      "indexed" if poi_ids else "quarantined",
                                      "Hero's Tomb template 90005683", poi_ids,
                                      entityId=entity, discoveryFlag=discovery_flag,
                                      activatedFlag=activated_flag,
                                      clearFlagCandidate=clear_candidate,
                                      clearFlagValidation="heuristicUnvalidated")

    def extract_paintings(self) -> None:
        pickups = []
        rewards = []
        for file_name in sorted(self.files):
            file = self.files[file_name]
            for event in file["parsed"].events:
                if event.id != 0:
                    continue
                for instruction_index, instruction in enumerate(event.instructions):
                    if instruction.bank != 2000 or len(instruction.args) < 20:
                        continue
                    values = [value for _, value in instruction.words()]
                    if len(values) < 5:
                        continue
                    target, first, second, third = values[1:5]
                    call = (file, event, instruction_index, instruction, values)
                    if 580000 <= first <= 580199 and third == first - 500000 and second > 0:
                        pickups.append(call)
                    elif 580200 <= first <= 580999 and 580000 <= second <= 580199 and third > 0:
                        rewards.append(call)
        pickup_flags = {
            values[2] for _, _, _, _, values in pickups
            if values[1] in PAINTING_PICKUP_TEMPLATES
        }
        for file, event, instruction_index, instruction, values in pickups:
            target, flag, entity, text_id = values[1], values[2], values[3], values[4]
            if target not in PAINTING_PICKUP_TEMPLATES:
                self.account_call(file, event, instruction_index, instruction, "deferred",
                                  "painting-like pattern uses an undocumented template ID",
                                  paintingFlag=flag, entityId=entity, templateId=target)
                continue
            goods_id = (2008200 + (flag - 580100) // 10 if flag >= 580100
                        else 8200 + (flag - 580000) // 10)
            goods_name = self.names.get("GoodsName", goods_id)
            text_name = self.names.get("PlaceName", text_id)
            name = goods_name if goods_name["status"] == "resolved" else text_name
            poi_ids = self.emit_entity_placements(
                "painting", "painting", file, event, instruction_index, instruction,
                entity, name, [flag_record(flag, "collectionCandidate", "documented painting pickup pattern")],
                "painting pickup pattern; all entity candidates preserved",
                paintingFlag=flag, paintingTextId=text_id, paintingGoodsId=goods_id,
                goodsName=goods_name, textName=text_name,
                nameDerivationStatus="goodsIdFormulaAndTextIdBothRetainedPendingValidation",
                templateId=target,
            )
            self.account_call(file, event, instruction_index, instruction,
                              "indexed" if poi_ids else "quarantined",
                              "documented painting pickup pattern", poi_ids,
                              paintingFlag=flag, entityId=entity, textId=text_id,
                              goodsId=goods_id, templateId=target)
        for file, event, instruction_index, instruction, values in rewards:
            target, reward_flag, painting_flag, entity = values[1], values[2], values[3], values[4]
            if painting_flag in pickup_flags:
                self.account_call(file, event, instruction_index, instruction, "deferred",
                                  "painting reward location is not substituted for its pickup location",
                                  paintingFlag=painting_flag, rewardFlag=reward_flag, entityId=entity)
                continue
            self.account_call(file, event, instruction_index, instruction, "deferred",
                              "painting has no pickup pattern; reward-only placement remains unvalidated",
                              paintingFlag=painting_flag, rewardFlag=reward_flag, entityId=entity)

    def extract_templates(self) -> None:
        self.extract_gestures()
        self.extract_seal_puzzles()
        self.extract_hero_tombs()
        self.extract_paintings()
        self.finish_accounting()

    def finish_accounting(self) -> None:
        aggregates = Counter()
        for file_name in sorted(self.files):
            file = self.files[file_name]
            for event in file["parsed"].events:
                self.builder.account(
                    "emevdEvent", f"{file_name}:event:{event.id}", "indexed",
                    "EMEVD event scanned; supported instructions and placements are accounted separately",
                    instructionCount=len(event.instructions),
                    parameterCount=len(event.parameters), eventOffset=event.offset,
                    restBehavior=event.rest_behavior,
                )
                for instruction_index, instruction in enumerate(event.instructions):
                    key = (file_name, event.id, instruction_index)
                    if key not in self.supported_instructions:
                        aggregates[(file_name, instruction.bank, instruction.id)] += 1
        for (file_name, bank, instruction_id), count in sorted(aggregates.items()):
            self.builder.account(
                "emevdInstructionAggregate", f"{file_name}:bank:{bank}:instruction:{instruction_id}",
                "ignored", "instruction has no supported direct POI consumer in this dataset version",
                count=count, bank=bank, instructionId=instruction_id,
            )
