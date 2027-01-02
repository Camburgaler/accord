"""Validate Accord POI structure and normalization; live content validation remains separate."""
from __future__ import annotations

import argparse
import copy
import filecmp
import hashlib
import json
import math
import os
from collections import Counter, defaultdict
from typing import Any

from accord_poi.model import canonical_json, json_safe, sha256
from accord_poi.output import paths_alias, write_bytes_atomic

REVIEW_CATEGORIES = {
    "bossArena", "gesture", "heroTombStatue", "impStatue", "painting",
    "mapRegion", "mapFragmentPickup", "mapFragmentReveal", "region",
}
CONTENT_PENDING_REASONS = [
    "independent known-landmark and live-game coordinate samples have not been supplied",
    "boss flags, phases, unnamed arenas, and legacy-unmapped arenas require content review",
    "gesture, Hero's Tomb, painting, imp-statue, and ambiguous-entity heuristics require review",
    "cross-tile remaps, coordinate outliers, and M10/M11 logical-layer assignments require live review",
    "map-region and WorldMapPointParam isAreaIcon coverage requires intentional-coverage review",
    "gathering repick/hidden/one-time semantics and spirit-spring field meanings require live validation",
    "SignPuddleParam/ObjActParam outdated flags, fragment-reveal heuristics, and painting reward derivation remain unresolved",
    "randomizer-effective data and complete effective-data fingerprints are outside this static validation",
]


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as source:
        return json.load(source)


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _finite_vector(value: Any, length: int) -> bool:
    return (
        isinstance(value, list) and len(value) == length
        and all(_finite_number(item) for item in value)
    )


def _counter(values: Any) -> dict:
    return dict(sorted(Counter(str(value) for value in values).items()))


def _sample(ids: list[str], limit: int = 20) -> list[str]:
    return sorted(ids)[:limit]


def _short(value: Any, limit: int = 240) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


class Validation:
    def __init__(self) -> None:
        self.errors: list[dict] = []
        self.checks: dict[str, Any] = {}

    def check(self, condition: bool, code: str, message: str) -> None:
        if not condition:
            self.errors.append({"code": code, "message": message})

    def equal(self, actual: Any, expected: Any, code: str, message: str) -> None:
        self.check(actual == expected, code,
                   f"{message}: expected {_short(expected)}, actual {_short(actual)}")

    def presence(self, actual: dict, expected: dict, field: str,
                 code: str, message: str) -> bool:
        actual_present = field in actual
        expected_present = field in expected
        self.check(actual_present == expected_present, code,
                   f"{message}: field {field} presence differs "
                   f"(runtime/full: {actual_present}/{expected_present})")
        return actual_present and expected_present

    def field(self, actual: dict, expected: dict, field: str,
              code: str, message: str) -> None:
        if self.presence(actual, expected, field, code, message):
            self.equal(actual[field], expected[field], code, f"{message}: field {field}")

    def record_index(self, records: Any, label: str) -> dict[str, dict]:
        index: dict[str, dict] = {}
        self.check(isinstance(records, list), f"{label}Type", f"{label} must be a list")
        if not isinstance(records, list):
            return index
        for position, record in enumerate(records):
            if (not isinstance(record, dict)
                    or not isinstance(record.get("recordSha256"), str)
                    or not record.get("recordSha256")):
                self.errors.append({"code": f"{label}Record", "message": f"invalid record at {position}"})
                continue
            record_hash = record["recordSha256"]
            full_record = {key: value for key, value in record.items() if key != "recordSha256"}
            try:
                actual_hash = sha256(canonical_json(full_record))
            except (TypeError, ValueError) as error:
                self.errors.append({"code": f"{label}Malformed",
                                    "message": f"{label} record {position}: {error}"})
                continue
            self.equal(actual_hash, record_hash,
                       f"{label}Hash", f"{label} hash mismatch at {position}")
            self.check(record_hash not in index, f"{label}Duplicate",
                       f"duplicate {label} record hash {record_hash}")
            index[record_hash] = full_record
        self.checks[f"{label}RecordCount"] = len(index)
        return index

    def resolve(self, reference: Any, index: dict[str, dict], label: str,
                poi_id: str, exact_reference: bool = True) -> dict | None:
        if not isinstance(reference, dict) or not isinstance(reference.get("recordSha256"), str):
            self.errors.append({"code": f"{label}Reference", "message": f"{poi_id}: invalid {label} reference"})
            return None
        if exact_reference and set(reference) != {"recordSha256"}:
            self.errors.append({"code": f"{label}ReferenceFields", "message": f"{poi_id}: unexpected {label} reference fields"})
        record_hash = reference["recordSha256"]
        record = index.get(record_hash)
        self.check(record is not None, f"{label}ReferenceMissing",
                   f"{poi_id}: missing {label} record {record_hash}")
        return copy.deepcopy(record) if record is not None else None


def _validate_summary(dataset: dict, accounting: list, validation: Validation) -> None:
    pois = dataset.get("pois", [])
    summary = dataset.get("summary", {})
    if not isinstance(summary, dict):
        validation.errors.append({"code": "SummaryType", "message": "summary must be an object"})
        return
    validation.equal(summary.get("poiCount"), len(pois), "SummaryPois", "POI count")
    validation.equal(summary.get("poisByCategory"), _counter(poi.get("category") for poi in pois),
                     "SummaryCategories", "POI category summary")
    validation.equal(summary.get("lotRecordCount"), len(dataset.get("lots", [])),
                     "SummaryLots", "lot record count")
    validation.equal(summary.get("sourceCount"), len(dataset.get("sources", [])),
                     "SummarySources", "source count")
    validation.equal(summary.get("duplicateCandidateGroups"), len(dataset.get("duplicateCandidates", [])),
                     "SummaryDuplicates", "duplicate candidate count")
    validation.equal(summary.get("warningCount"), len(dataset.get("warnings", [])),
                     "SummaryWarnings", "warning count")
    validation.equal(summary.get("accountingByDisposition"),
                     _counter(row.get("disposition") for row in accounting),
                     "SummaryAccounting", "accounting disposition summary")


def _validate_fingerprints(dataset: dict, accounting: list, validation: Validation) -> None:
    unsigned = {key: value for key, value in dataset.items() if key != "contentFingerprint"}
    validation.equal(sha256(canonical_json(unsigned)), dataset.get("contentFingerprint"),
                     "ContentFingerprint", "runtime content fingerprint")
    validation.equal(sha256(canonical_json(dataset.get("sources"))), dataset.get("sourceFingerprint"),
                     "SourceFingerprint", "source fingerprint")
    validation.equal(sha256(canonical_json(accounting)), dataset.get("accountingFingerprint"),
                     "AccountingFingerprint", "accounting fingerprint")
    validation.equal(dataset.get("accountingRecordCount"), len(accounting),
                     "AccountingCount", "accounting record count")
    validation.check("accounting" not in dataset,
                     "AccountingEmbedded", "runtime dataset must not contain an accounting key")
    validation.check(dataset.get("accountingIncluded") is False,
                     "AccountingMode", "runtime accountingIncluded must be false")
    validation.check(dataset.get("accountingDetailMode") == "full",
                     "AccountingRetention", "runtime must reference a full-detail accounting sidecar")
    normalization = dataset.get("recordNormalization")
    validation.check(isinstance(normalization, dict)
                     and normalization.get("mode", "").startswith("compact exact-record references"),
                     "RecordNormalizationMode", "runtime record normalization mode is not compact")


def _validate_position(position: Any, poi_id: str, legacy_rows: dict[str, dict],
                       referenced_legacy: set[str], validation: Validation) -> None:
    if not isinstance(position, dict):
        validation.errors.append({"code": "Position", "message": f"{poi_id}: missing position"})
        return
    validation.check(isinstance(position.get("status"), str), "PositionStatus",
                     f"{poi_id}: missing position status")
    raw = position.get("raw")
    if raw is not None:
        validation.check(isinstance(raw, dict) and isinstance(raw.get("map"), str)
                         and _finite_vector(raw.get("local"), 3),
                         "PositionRaw", f"{poi_id}: invalid raw position")
    effective = position.get("effective")
    if effective is not None:
        validation.check(isinstance(effective, dict)
                         and _finite_vector(effective.get("local"), 3)
                         and _finite_vector(effective.get("world"), 3)
                         and _finite_vector(effective.get("pixel"), 2),
                         "PositionEffective", f"{poi_id}: invalid effective position")
        if isinstance(effective, dict):
            validation.check(effective.get("logicalLayer") is None
                             or isinstance(effective.get("logicalLayer"), str),
                             "PositionLayerType", f"{poi_id}: logicalLayer must be a string or null")
    cross_tile = position.get("crossTile")
    if cross_tile is not None:
        validation.check(isinstance(cross_tile, dict)
                         and isinstance(cross_tile.get("status"), str),
                         "PositionCrossTileType", f"{poi_id}: crossTile must be an object with a status")
    chain = position.get("legacyChain", [])
    validation.check(isinstance(chain, list), "LegacyChain", f"{poi_id}: legacyChain must be a list")
    if not isinstance(chain, list):
        return
    for entry in chain:
        if not isinstance(entry, dict):
            validation.errors.append({"code": "LegacyEntry", "message": f"{poi_id}: non-object legacy entry"})
            continue
        record_hash = entry.get("legacyRecordSha256")
        validation.check(isinstance(record_hash, str) and bool(record_hash),
                         "LegacyReference", f"{poi_id}: legacy entry lacks a string record reference")
        validation.check("rowId" not in entry and "rowSha256" not in entry,
                         "LegacyEmbeddedStatic", f"{poi_id}: static legacy fields remain embedded")
        if not isinstance(record_hash, str) or not record_hash:
            continue
        referenced_legacy.add(record_hash)
        static = validation.resolve(
            {"recordSha256": record_hash}, legacy_rows, "legacyRow", poi_id,
        )
        if static is None:
            continue
        validation.check("rowId" in static and "rowSha256" in static,
                         "LegacyRowFields", f"{poi_id}: incomplete legacy row")
        validation.check(_finite_vector(entry.get("inputPosition"), 3)
                         and _finite_vector(entry.get("outputPosition"), 3),
                         "LegacyDynamicPosition", f"{poi_id}: invalid dynamic legacy position")


def _source_indexes(dataset: dict, validation: Validation) -> dict:
    sources = dataset.get("sources")
    validation.check(isinstance(sources, list), "SourcesType", "sources must be a list")
    if not isinstance(sources, list):
        return {"msb": {}, "emevd": {}}
    identities = set()
    msb_by_map: dict[str, dict] = {}
    emevd_by_path: dict[str, dict] = {}
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            validation.errors.append({"code": "SourceType", "message": f"invalid source at {index}"})
            continue
        role = source.get("role")
        path = source.get("path")
        if not isinstance(role, str) or not role or not isinstance(path, str) or not path:
            validation.errors.append({"code": "SourceFields",
                                      "message": f"source at {index} needs string role and path"})
            continue
        identity = (role, path)
        validation.check(identity not in identities, "SourceIdentityDuplicate",
                         f"duplicate source identity {identity}")
        identities.add(identity)
        if role in ("msb", "emevd"):
            for field in ("rawSha256", "contentSha256"):
                validation.check(isinstance(source.get(field), str) and bool(source.get(field)),
                                 "SourceHashFields", f"{identity}: missing {field}")
        if role == "msb":
            map_id = source.get("map")
            validation.check(isinstance(map_id, str) and bool(map_id),
                             "SourceMapField", f"{identity}: missing map identity")
            if isinstance(map_id, str) and map_id:
                validation.check(map_id not in msb_by_map, "SourceMapDuplicate",
                                 f"duplicate MSB source map {map_id}")
                msb_by_map[map_id] = source
        elif role == "emevd":
            emevd_by_path[path] = source
    return {"msb": msb_by_map, "emevd": emevd_by_path}


def _validate_pois(dataset: dict, validation: Validation) -> dict:
    lots = validation.record_index(dataset.get("lots"), "lot")
    names = validation.record_index(dataset.get("names"), "name")
    behaviors = validation.record_index(dataset.get("behaviors"), "behavior")
    legacy_rows = validation.record_index(dataset.get("legacyRows"), "legacyRow")
    referenced = {"lot": set(), "name": set(), "behavior": set()}
    referenced_legacy: set[str] = set()
    poi_ids: set[str] = set()
    resolved_names: dict[str, dict] = {}
    pois = dataset.get("pois", [])
    validation.check(isinstance(pois, list), "PoisType", "pois must be a list")
    if not isinstance(pois, list):
        pois = []
    for index, poi in enumerate(pois):
        if not isinstance(poi, dict):
            validation.errors.append({"code": "Poi", "message": f"non-object POI at {index}"})
            continue
        raw_poi_id = poi.get("id")
        valid_id = isinstance(raw_poi_id, str) and bool(raw_poi_id)
        validation.check(valid_id, "PoiId", f"POI at {index} missing stable string ID")
        poi_id = raw_poi_id if valid_id else f"<invalid row {index}>"
        if valid_id:
            validation.check(poi_id not in poi_ids, "PoiDuplicate", f"duplicate POI ID {poi_id}")
            poi_ids.add(poi_id)
        for field in ("category", "recordStatus", "source", "position"):
            validation.check(field in poi, "PoiFields", f"{poi_id}: missing {field}")
        for field in ("category", "recordStatus"):
            validation.check(isinstance(poi.get(field), str) and bool(poi.get(field)),
                             "PoiFieldTypes", f"{poi_id}: {field} must be a non-empty string")
        validation.check(isinstance(poi.get("source"), dict),
                         "PoiSourceType", f"{poi_id}: source must be an object")
        if "flags" in poi:
            validation.check(isinstance(poi["flags"], list)
                             and all(isinstance(flag, dict) for flag in poi["flags"]),
                             "PoiFlagsType", f"{poi_id}: flags must be a list of objects")
        lot_ref = poi.get("lot")
        if lot_ref is not None:
            lot = validation.resolve(lot_ref, lots, "lot", poi_id, exact_reference=False)
            if lot is not None:
                referenced["lot"].add(lot_ref["recordSha256"])
                expected_reference = {
                    key: lot[key]
                    for key in ("lotId", "rowSha256", "status")
                    if key in lot
                }
                expected_reference["recordSha256"] = lot_ref["recordSha256"]
                validation.equal(lot_ref, expected_reference, "LotReferenceProjection",
                                 f"{poi_id}: lot reference must exactly project its resolved lot")
        name = validation.resolve(poi.get("name"), names, "name", poi_id)
        if name is not None:
            referenced["name"].add(poi["name"]["recordSha256"])
            resolved_names[poi_id] = name
        if "behavior" in poi:
            behavior = validation.resolve(poi["behavior"], behaviors, "behavior", poi_id)
            if behavior is not None:
                referenced["behavior"].add(poi["behavior"]["recordSha256"])
        _validate_position(poi.get("position"), poi_id, legacy_rows,
                           referenced_legacy, validation)
    for label, index in (("lot", lots), ("name", names), ("behavior", behaviors)):
        orphans = set(index) - referenced[label]
        validation.check(not orphans, f"Orphan{label}", f"{len(orphans)} unreferenced {label} records")
    legacy_orphans = set(legacy_rows) - referenced_legacy
    validation.check(not legacy_orphans, "OrphanLegacyRow",
                     f"{len(legacy_orphans)} unreferenced legacy rows")
    validation.checks["poiIdCount"] = len(poi_ids)
    return {"names": resolved_names, "poiIds": poi_ids}


def _validate_accounting(accounting: Any, poi_ids: set[str], validation: Validation) -> None:
    validation.check(isinstance(accounting, list), "AccountingType", "accounting must be a list")
    if not isinstance(accounting, list):
        return
    missing_poi_references: list[str] = []
    for index, row in enumerate(accounting):
        if not isinstance(row, dict):
            validation.errors.append({"code": "AccountingRow", "message": f"invalid row {index}"})
            continue
        for field in ("sourceKind", "sourceId", "disposition", "reason", "poiIds", "details"):
            validation.check(field in row, "AccountingFields", f"accounting row {index}: missing {field}")
        for field in ("sourceKind", "sourceId", "disposition", "reason"):
            validation.check(isinstance(row.get(field), str), "AccountingFieldTypes",
                             f"accounting row {index}: {field} must be a string")
        references = row.get("poiIds")
        validation.check(isinstance(references, list), "AccountingPoiIds",
                         f"accounting row {index}: poiIds must be a list")
        validation.check(isinstance(row.get("details"), dict), "AccountingDetails",
                         f"accounting row {index}: details must be an object")
        if not isinstance(references, list):
            continue
        for poi_id in references:
            if not isinstance(poi_id, str):
                validation.errors.append({"code": "AccountingPoiIdType",
                                          "message": f"accounting row {index}: non-string POI reference"})
            elif poi_id not in poi_ids:
                missing_poi_references.append(poi_id)
    validation.check(not missing_poi_references, "AccountingPoiReference",
                     f"{len(missing_poi_references)} accounting POI references are unresolved; "
                     f"samples {_sample(missing_poi_references)}")


def _resolve_legacy_position(position: dict, legacy_rows: dict[str, dict],
                             poi_id: str, validation: Validation) -> dict:
    resolved = copy.deepcopy(position)
    chain = resolved.get("legacyChain", [])
    if not isinstance(chain, list):
        return resolved
    for index, entry in enumerate(chain):
        if not isinstance(entry, dict) or "legacyRecordSha256" not in entry:
            continue
        record_hash = entry["legacyRecordSha256"]
        if not isinstance(record_hash, str):
            validation.errors.append({"code": "FullAuditLegacyReferenceType",
                                      "message": f"{poi_id}: non-string legacy reference"})
            continue
        static = legacy_rows.get(record_hash)
        validation.check(static is not None, "FullAuditLegacyReference",
                         f"{poi_id}: missing legacy row {record_hash}")
        if static is None:
            continue
        dynamic = {key: value for key, value in entry.items() if key != "legacyRecordSha256"}
        overlap = set(static) & set(dynamic)
        validation.check(not overlap, "FullAuditLegacyOverlap",
                         f"{poi_id}: duplicate legacy fields {sorted(overlap)}")
        chain[index] = {**copy.deepcopy(static), **dynamic}
    return resolved


def _compare_source(full: Any, compact: Any, path: str, poi_id: str,
                    msb_by_map: dict[str, dict], emevd_by_path: dict[str, dict],
                    validation: Validation) -> None:
    if isinstance(full, list) or isinstance(compact, list):
        validation.check(isinstance(full, list) and isinstance(compact, list)
                         and len(full) == len(compact),
                         "FullAuditSourceList", f"{poi_id}: source list mismatch at {path}")
        if isinstance(full, list) and isinstance(compact, list) and len(full) == len(compact):
            for index, (full_item, compact_item) in enumerate(zip(full, compact)):
                _compare_source(full_item, compact_item, f"{path}[{index}]", poi_id,
                                msb_by_map, emevd_by_path, validation)
        return
    if not isinstance(full, dict) or not isinstance(compact, dict):
        validation.equal(compact, full, "FullAuditSourceValue", f"{poi_id}: source mismatch at {path}")
        return
    for key in sorted(set(full) - set(compact)):
        full_value = full[key]
        expected = None
        allowed = False
        if key == "mapContentSha256":
            allowed = True
            expected = msb_by_map.get(full.get("map"), {}).get("contentSha256")
        elif key == "compressedSha256":
            emevd = emevd_by_path.get(full.get("path"))
            if emevd is not None:
                allowed = True
                expected = emevd.get("rawSha256")
            elif "mapContentSha256" in full:
                allowed = True
                expected = msb_by_map.get(full.get("map"), {}).get("rawSha256")
        elif key == "contentSha256" and full.get("path") in emevd_by_path:
            allowed = True
            expected = emevd_by_path[full["path"]].get("contentSha256")
        validation.check(allowed, "FullAuditSourceOmission",
                         f"{poi_id}: undocumented source omission {path}.{key}")
        if allowed:
            validation.check(isinstance(expected, str) and bool(expected),
                             "FullAuditSourceMissing",
                             f"{poi_id}: no resolved source hash for omitted {path}.{key}")
            if isinstance(expected, str) and expected:
                validation.equal(full_value, expected, "FullAuditSourceHash",
                                 f"{poi_id}: omitted source hash {path}.{key}")
    for key in sorted(set(compact) - set(full)):
        validation.errors.append({"code": "FullAuditSourceAddition",
                                  "message": f"{poi_id}: unexpected source addition {path}.{key}"})
    for key in sorted(set(full) & set(compact)):
        _compare_source(full[key], compact[key], f"{path}.{key}", poi_id,
                        msb_by_map, emevd_by_path, validation)


def _validate_full_audit_fingerprints(full: dict, validation: Validation) -> None:
    error_count = len(validation.errors)
    validation.check(full.get("accountingIncluded") is True,
                     "FullAuditAccountingMode", "full audit accountingIncluded must be true")
    validation.check(full.get("accountingDetailMode") == "full",
                     "FullAuditAccountingRetention", "full audit accounting must retain full details")
    normalization = full.get("recordNormalization")
    validation.check(isinstance(normalization, dict)
                     and normalization.get("mode") == "embedded except normalized lots",
                     "FullAuditNormalizationMode", "full audit must embed records except lots")
    for field in ("names", "behaviors", "legacyRows"):
        validation.check(field not in full, "FullAuditSchema",
                         f"full audit must not contain compact-only {field}")
    unsigned = {key: value for key, value in full.items() if key != "contentFingerprint"}
    validation.equal(sha256(canonical_json(unsigned)), full.get("contentFingerprint"),
                     "FullAuditContentFingerprint", "full-audit content fingerprint")
    accounting = full.get("accounting")
    validation.check(isinstance(accounting, list), "FullAuditAccountingType",
                     "full audit accounting must be a list")
    if isinstance(accounting, list):
        validation.equal(sha256(canonical_json(accounting)), full.get("accountingFingerprint"),
                         "FullAuditAccountingFingerprint", "full-audit accounting fingerprint")
        validation.equal(full.get("accountingRecordCount"), len(accounting),
                         "FullAuditAccountingRecordCount", "full-audit accounting record count")
    validation.checks["fullAuditFingerprintErrors"] = len(validation.errors) - error_count


def _compare_full_audit(dataset: dict, accounting: list, full: dict,
                        source_indexes: dict, validation: Validation) -> None:
    error_count = len(validation.errors)
    _validate_full_audit_fingerprints(full, validation)
    compared_sections = {
        "sources", "layoutValidation", "lots", "duplicateCandidates", "warnings", "summary",
    }
    for field in sorted(compared_sections):
        validation.field(dataset, full, field, "FullAuditSection",
                         f"full-audit section {field}")
    intentionally_different = compared_sections | {
        "pois", "accounting", "names", "behaviors", "legacyRows",
        "contentFingerprint", "recordNormalization", "accountingIncluded",
    }
    for field in sorted((set(dataset) | set(full)) - intentionally_different):
        validation.field(dataset, full, field, "FullAuditMetadata",
                         f"full-audit metadata {field}")
    full_pois = full.get("pois")
    runtime_pois = dataset.get("pois", [])
    validation.check(isinstance(full_pois, list), "FullAuditPoisType",
                     "full-audit pois must be a list")
    if not isinstance(full_pois, list):
        return
    validation.equal(len(runtime_pois), len(full_pois), "FullAuditPoiCount", "full-audit POI count")
    full_by_id: dict[str, dict] = {}
    for index, poi in enumerate(full_pois):
        if not isinstance(poi, dict) or not isinstance(poi.get("id"), str):
            validation.errors.append({"code": "FullAuditPoiId",
                                      "message": f"invalid full-audit POI at {index}"})
            continue
        poi_id = poi["id"]
        validation.check(poi_id not in full_by_id, "FullAuditPoiDuplicate",
                         f"duplicate full-audit POI ID {poi_id}")
        full_by_id[poi_id] = poi
    msb_by_map = source_indexes["msb"]
    emevd_by_path = source_indexes["emevd"]
    names = validation.record_index(dataset.get("names"), "fullAuditName")
    behaviors = validation.record_index(dataset.get("behaviors"), "fullAuditBehavior")
    legacy_rows = validation.record_index(dataset.get("legacyRows"), "fullAuditLegacyRow")
    for runtime in runtime_pois:
        poi_id = runtime["id"]
        full_poi = full_by_id.get(poi_id)
        validation.check(full_poi is not None, "FullAuditPoiMissing", f"{poi_id}: missing full-audit POI")
        if full_poi is None:
            continue
        for field in sorted((set(runtime) | set(full_poi)) - {"name", "behavior", "position", "source"}):
            validation.field(runtime, full_poi, field, "FullAuditPoiField", poi_id)
        for field, index in (("name", names), ("behavior", behaviors)):
            if validation.presence(runtime, full_poi, field, "FullAuditPoiPresence", poi_id):
                resolved = validation.resolve(runtime[field], index, f"fullAudit_{field}", poi_id)
                validation.equal(resolved, full_poi[field], "FullAuditPoiRecord",
                                 f"{poi_id}: resolved {field}")
        if validation.presence(runtime, full_poi, "position", "FullAuditPoiPresence", poi_id):
            runtime_position = runtime["position"]
            if isinstance(runtime_position, dict):
                resolved_position = _resolve_legacy_position(
                    runtime_position, legacy_rows, poi_id, validation,
                )
                validation.equal(resolved_position, full_poi["position"], "FullAuditPosition",
                                 f"{poi_id}: resolved position")
            else:
                validation.equal(runtime_position, full_poi["position"], "FullAuditPosition", poi_id)
        if validation.presence(runtime, full_poi, "source", "FullAuditPoiPresence", poi_id):
            _compare_source(full_poi["source"], runtime["source"], "source", poi_id,
                            msb_by_map, emevd_by_path, validation)
    full_accounting = full.get("accounting")
    if not isinstance(full_accounting, list):
        return
    validation.equal(len(accounting), len(full_accounting), "FullAuditAccountingCount",
                     "full-audit accounting count")
    for index, (runtime_row, full_row) in enumerate(zip(accounting, full_accounting)):
        validation.equal(runtime_row, full_row, "FullAuditAccountingRow",
                         f"accounting row {index}")
    validation.checks["fullAuditComparison"] = (
        "completed" if len(validation.errors) == error_count else "completedWithErrors"
    )


def _content_review(dataset: dict, resolved: dict, accounting: list) -> dict:
    pois = dataset.get("pois", [])
    names = resolved["names"]
    categories: dict[str, list[dict]] = defaultdict(list)
    for poi in pois:
        categories[poi.get("category")].append(poi)
    category_review = {}
    for category in sorted(REVIEW_CATEGORIES):
        rows = categories.get(category, [])
        record_statuses = _counter(row.get("recordStatus") for row in rows)
        unnamed = [row["id"] for row in rows
                   if not (names.get(row["id"], {}).get("text"))]
        category_review[category] = {
            "count": len(rows),
            "recordStatuses": record_statuses,
            "nameStatuses": _counter(names.get(row["id"], {}).get("status") for row in rows),
            "unnamedCount": len(unnamed),
            "unnamedSamples": _sample(unnamed),
        }
    boss_rows = categories.get("bossArena", [])
    defeat_flags: dict[Any, list[str]] = defaultdict(list)
    for row in boss_rows:
        for flag in row.get("flags", []):
            if flag.get("role") == "defeat":
                defeat_flags[str(flag.get("id"))].append(row["id"])
    repeated_defeat_flags = {str(key): value for key, value in defeat_flags.items() if len(value) > 1}
    position_statuses = _counter(row.get("position", {}).get("status") for row in pois)
    record_statuses = _counter(row.get("recordStatus") for row in pois)
    cross_tile = _counter(row.get("position", {}).get("crossTile", {}).get("status", "absent")
                          for row in pois)
    logical_layers = _counter(row.get("position", {}).get("effective", {}).get("logicalLayer")
                              for row in pois if row.get("position", {}).get("effective") is not None)
    legacy_unmapped = [row["id"] for row in pois if row.get("position", {}).get("status") == "legacy unmapped"]
    ambiguous = [row["id"] for row in pois if row.get("recordStatus") == "ambiguousEntity"]
    pixel_outliers: dict[str, int] = Counter()
    pixel_outlier_samples: list[str] = []
    for row in pois:
        effective = row.get("position", {}).get("effective")
        if not isinstance(effective, dict) or not _finite_vector(effective.get("pixel"), 2):
            continue
        x, y = effective["pixel"]
        if 0.0 <= x <= 10496.0 and 0.0 <= y <= 10496.0:
            continue
        category = str(row.get("category"))
        pixel_outliers[category] += 1
        if len(pixel_outlier_samples) < 20:
            pixel_outlier_samples.append(row["id"])
    world_state_flag_differences: dict[str, int] = Counter()
    world_state_variant_differences: dict[str, int] = Counter()
    world_state_samples: list[dict] = []
    world_state_statuses = _counter(
        row.get("position", {}).get("effective", {}).get("worldStateStatus")
        for row in pois if row.get("position", {}).get("effective") is not None
    )
    for row in pois:
        effective = row.get("position", {}).get("effective")
        if not isinstance(effective, dict):
            continue
        candidates = effective.get("worldStateCandidates")
        if not isinstance(candidates, dict):
            continue
        flag_differs = effective.get("worldStateFlag") != candidates.get("destinationFlag")
        variant_differs = effective.get("worldStateVariant") != candidates.get("canonicalOwnerVariant")
        if flag_differs:
            world_state_flag_differences[str(row.get("category"))] += 1
        if variant_differs:
            world_state_variant_differences[str(row.get("category"))] += 1
        if (flag_differs or variant_differs) and len(world_state_samples) < 20:
            world_state_samples.append({
                "id": row["id"],
                "sourceFlag": effective.get("worldStateFlag"),
                "destinationFlag": candidates.get("destinationFlag"),
                "sourceVariant": effective.get("worldStateVariant"),
                "canonicalOwnerVariant": candidates.get("canonicalOwnerVariant"),
                "destinationMap": candidates.get("destinationMap"),
                "canonicalOwnerMap": candidates.get("canonicalOwnerMap"),
            })
    record_status_by_id = {row["id"]: row.get("recordStatus") for row in pois}
    accounting_statuses: dict[str, int] = Counter()
    quarantined_projected: list[str] = []
    for row in accounting:
        disposition = row.get("disposition")
        for poi_id in row.get("poiIds", []):
            status = record_status_by_id.get(poi_id, "missing")
            accounting_statuses[f"{disposition}/{status}"] += 1
            if disposition == "quarantined" and status == "projected":
                quarantined_projected.append(poi_id)
    area_icons = _counter((row.get("category"), row.get("isAreaIcon"))
                          for row in pois if "isAreaIcon" in row)
    region_types = _counter(row.get("regionType") for row in categories.get("mapRegion", []))
    health_bar_candidates = dataset.get("bossHealthBarCandidates", [])
    return {
        "status": "pending",
        "reasons": CONTENT_PENDING_REASONS,
        "reviewCategories": category_review,
        "bossArenas": {
            "uniqueDefeatFlags": len(defeat_flags),
            "repeatedDefeatFlags": repeated_defeat_flags,
        },
        "bossHealthBarCandidateReview": {
            "count": len(health_bar_candidates),
            "joinStatuses": _counter(candidate.get("joinStatus") for candidate in health_bar_candidates),
            "parameterizedCount": sum(bool(candidate.get("parameterized")) for candidate in health_bar_candidates),
            "resolvedNameCount": sum(bool(candidate.get("name", {}).get("text")) for candidate in health_bar_candidates),
        },
        "positions": {
            "positionStatuses": position_statuses,
            "recordStatuses": record_statuses,
            "crossTileStatuses": cross_tile,
            "logicalLayers": logical_layers,
            "worldStateStatuses": world_state_statuses,
            "worldStateFlagDifferences": dict(sorted(world_state_flag_differences.items())),
            "worldStateVariantDifferences": dict(sorted(world_state_variant_differences.items())),
            "worldStateDifferenceSamples": world_state_samples,
            "legacyUnmappedIds": _sample(legacy_unmapped, 50),
            "legacyUnmappedCount": len(legacy_unmapped),
            "ambiguousEntityIds": _sample(ambiguous, 50),
            "ambiguousEntityCount": len(ambiguous),
            "pixelOutsideMasterCount": dict(sorted(pixel_outliers.items())),
            "pixelOutsideMasterSamples": pixel_outlier_samples,
        },
        "mapRegionTypes": region_types,
        "isAreaIconByCategory": {str(key): value for key, value in area_icons.items()},
        "warningCodes": _counter(row.get("code") for row in dataset.get("warnings", [])),
        "accountingRecordStatuses": dict(sorted(accounting_statuses.items())),
        "quarantinedProjectedCount": len(quarantined_projected),
        "quarantinedProjectedSamples": _sample(quarantined_projected),
    }


def validate_dataset(dataset: dict, accounting: list, full_audit: dict | None = None) -> dict:
    validation = Validation()
    if not isinstance(dataset, dict):
        validation.errors.append({"code": "DatasetType", "message": "runtime dataset must be an object"})
        dataset = {}
    if not isinstance(accounting, list):
        validation.errors.append({"code": "AccountingType", "message": "accounting sidecar must be a list"})
        accounting = []
    if full_audit is not None and not isinstance(full_audit, dict):
        validation.errors.append({"code": "FullAuditType", "message": "full audit must be an object"})
        full_audit = None
    resolved = {"names": {}, "poiIds": set()}
    source_indexes = {"msb": {}, "emevd": {}}
    if dataset:
        try:
            resolved = _validate_pois(dataset, validation)
            _validate_accounting(accounting, resolved["poiIds"], validation)
            source_indexes = _source_indexes(dataset, validation)
        except (AttributeError, OverflowError, TypeError, ValueError) as error:
            validation.errors.append({"code": "RuntimeStructureMalformed",
                                      "message": f"{type(error).__name__}: {error}"})
    runtime_structure_valid = not validation.errors
    if runtime_structure_valid:
        try:
            _validate_fingerprints(dataset, accounting, validation)
            _validate_summary(dataset, accounting, validation)
        except (AttributeError, OverflowError, TypeError, ValueError) as error:
            runtime_structure_valid = False
            validation.errors.append({"code": "RuntimeMalformed",
                                      "message": f"{type(error).__name__}: {error}"})
    if runtime_structure_valid and full_audit is not None:
        try:
            _compare_full_audit(dataset, accounting, full_audit, source_indexes, validation)
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as error:
            validation.errors.append({"code": "FullAuditMalformed",
                                      "message": f"{type(error).__name__}: {error}"})
            validation.checks["fullAuditComparison"] = "malformed"
    elif full_audit is None:
        validation.checks["fullAuditComparison"] = (
            "notRun" if runtime_structure_valid else "notRunStructuralErrors"
        )
    else:
        validation.checks["fullAuditComparison"] = "notRunStructuralErrors"
    if runtime_structure_valid:
        try:
            content_validation = _content_review(dataset, resolved, accounting)
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as error:
            runtime_structure_valid = False
            validation.errors.append({"code": "ContentReviewMalformed",
                                      "message": f"{type(error).__name__}: {error}"})
    if not runtime_structure_valid:
        content_validation = {
            "status": "notRun-validation-errors",
            "reasons": CONTENT_PENDING_REASONS,
        }
    if validation.errors:
        status = "error"
    elif full_audit is None:
        status = "partial-structural-pass-content-pending"
    else:
        status = "structural-pass-content-pending"
    return {
        "status": status,
        "contentFingerprint": dataset.get("contentFingerprint"),
        "sourceFingerprint": dataset.get("sourceFingerprint"),
        "accountingFingerprint": dataset.get("accountingFingerprint"),
        "checks": validation.checks,
        "errorCount": len(validation.errors),
        "errors": validation.errors[:200],
        "contentValidation": content_validation,
    }


def serialize_report(report: dict) -> str:
    return json.dumps(json_safe(report), ensure_ascii=False, sort_keys=True,
                      indent=2, allow_nan=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset")
    parser.add_argument("--accounting", required=True)
    parser.add_argument("--full-audit")
    parser.add_argument("--second-dataset")
    parser.add_argument("--second-accounting")
    parser.add_argument("--second-full-audit")
    parser.add_argument("--report-output")
    parser.add_argument("--max-file-bytes", type=int, default=100_000_000)
    args = parser.parse_args()
    if bool(args.second_dataset) != bool(args.second_accounting):
        parser.error("--second-dataset and --second-accounting must be supplied together")
    if args.second_full_audit and not (
        args.full_audit and args.second_dataset and args.second_accounting
    ):
        parser.error("--second-full-audit requires --full-audit, --second-dataset, and --second-accounting")
    if args.report_output:
        for input_path in (args.dataset, args.accounting, args.full_audit,
                           args.second_dataset, args.second_accounting, args.second_full_audit):
            if input_path and paths_alias(args.report_output, input_path):
                parser.error(f"report output aliases an input: {args.report_output} and {input_path}")

    dataset = load_json(args.dataset)
    accounting = load_json(args.accounting)
    full_audit = load_json(args.full_audit) if args.full_audit else None
    report = validate_dataset(dataset, accounting, full_audit)
    report["files"] = {
        "dataset": {"path": os.path.abspath(args.dataset), "bytes": os.path.getsize(args.dataset),
                    "sha256": file_sha256(args.dataset)},
        "accounting": {"path": os.path.abspath(args.accounting), "bytes": os.path.getsize(args.accounting),
                       "sha256": file_sha256(args.accounting)},
    }
    if args.full_audit:
        report["files"]["fullAudit"] = {
            "path": os.path.abspath(args.full_audit),
            "bytes": os.path.getsize(args.full_audit),
            "sha256": file_sha256(args.full_audit),
        }
    for label, path in (("dataset", args.dataset), ("accounting", args.accounting)):
        size = os.path.getsize(path)
        if size > args.max_file_bytes:
            report["errors"].append({"code": "FileSize", "message": f"{label} is {size} bytes"})
            report["errorCount"] += 1
    if args.second_dataset:
        determinism = {
            "scope": "runtime and accounting only",
            "datasetByteIdentical": filecmp.cmp(args.dataset, args.second_dataset, shallow=False),
            "accountingByteIdentical": filecmp.cmp(args.accounting, args.second_accounting, shallow=False),
            "secondDatasetSha256": file_sha256(args.second_dataset),
            "secondAccountingSha256": file_sha256(args.second_accounting),
        }
        comparisons = [determinism["datasetByteIdentical"], determinism["accountingByteIdentical"]]
        if args.second_full_audit:
            determinism["scope"] = "runtime, accounting, and full audit"
            determinism["fullAuditByteIdentical"] = filecmp.cmp(
                args.full_audit, args.second_full_audit, shallow=False,
            )
            determinism["secondFullAuditSha256"] = file_sha256(args.second_full_audit)
            comparisons.append(determinism["fullAuditByteIdentical"])
        report["determinism"] = determinism
        if not all(comparisons):
            report["errors"].append({"code": "Determinism", "message": "repeated generation differs"})
            report["errorCount"] += 1
    if report["errorCount"]:
        report["status"] = "error"
    output = serialize_report(report)
    if args.report_output:
        write_bytes_atomic(args.report_output, (output + "\n").encode("utf-8"))
    print(output)
    return 1 if report["errorCount"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
