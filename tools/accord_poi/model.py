from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from typing import Any, Iterable

from .output import write_json_atomic, write_json_atomic_many

GENERATOR_VERSION = "accord-poi-generator/v2"
DATASET_SCHEMA = "accord.poi-dataset/v1"
SOURCE_ORDER = [
    "validated scanned effective data",
    "fingerprint-matched static global data",
    "local process-memory cache",
    "unavailable",
]
DEFERRED_SOURCES = [
    "dialogue and talk rewards",
    "scripted awards without a supported direct placement",
    "enemy-drop rewards",
    "hostile-NPC overlays",
    "strong-enemy overlays",
]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, bytes):
        return {"size": len(value), "sha256": sha256(value)}
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite float in dataset")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"unsupported dataset value {type(value).__name__}")


def name_record(text: str | None, name_id: int | None = None, table: str | None = None,
                source: str | None = None, status: str = "resolved") -> dict:
    return {
        "text": text,
        "nameId": name_id,
        "table": table,
        "source": source,
        "status": status if text or status != "resolved" else "unresolved",
    }


def flag_record(flag_id: int | None, role: str, provenance: str,
                validation: str = "derived") -> dict:
    return {
        "id": flag_id,
        "role": role,
        "provenance": provenance,
        "validation": validation,
    }


class DatasetBuilder:
    def __init__(self, game_version: str, regulation_sha256: str):
        self.metadata = {
            "schema": DATASET_SCHEMA,
            "datasetVersion": "vanilla-v1",
            "game": "Elden Ring",
            "gameVersion": game_version,
            "regulationSha256": regulation_sha256,
            "generatorVersion": GENERATOR_VERSION,
            "scope": "direct MSB and param placements; EMEVD may resolve names, flags, and interactions for those placements",
            "sourceOrder": SOURCE_ORDER,
            "sourceOrderExpression": "validated scanned effective data > fingerprint-matched static global data > local process-memory cache > unavailable",
            "coverageLadder": [
                "static dataset and validation",
                "local resident-map caching across transitions",
                "effective data-file scanning and complete fingerprints",
                "fallback, protocol, and GUI implementation",
            ],
            "deferredSources": DEFERRED_SOURCES,
            "deduplication": "none; every source record is preserved and duplicate candidates are reported",
            "coordinateModel": {
                "tileWorldUnits": 256,
                "masterSize": 10496,
                "masterOffsetX": -7168,
                "masterOffsetY": 16640,
                "undergroundBlocks": [[12, 1], [12, 2], [12, 3], [12, 4], [12, 5], [12, 7]],
                "m11": "logical layer only; shares M10 pixel space",
                "worldState": "worldStateFlag/Variant remain source-derived; worldStateCandidates records destination-flag and canonical-owner alternatives pending live validation",
            },
        }
        self.sources: list[dict] = []
        self.pois: list[dict] = []
        self.accounting: list[dict] = []
        self.duplicate_candidates: list[dict] = []
        self.warnings: list[dict] = []
        self.layout_reports: list[dict] = []
        self._poi_ids = set()

    def add_source(self, role: str, path: str, raw: bytes | None = None,
                   content: bytes | None = None, **extra) -> dict:
        record = {"role": role, "path": path, **json_safe(extra)}
        if raw is not None:
            record.update({"rawSize": len(raw), "rawSha256": sha256(raw)})
        if content is not None:
            record.update({"contentSize": len(content), "contentSha256": sha256(content)})
        self.sources.append(record)
        return record

    def add_poi(self, record: dict) -> dict:
        record = json_safe(record)
        poi_id = record.get("id")
        if not isinstance(poi_id, str) or not poi_id:
            raise ValueError("POI is missing a stable string id")
        if poi_id in self._poi_ids:
            raise ValueError(f"duplicate POI id {poi_id}")
        if not record.get("category"):
            raise ValueError(f"{poi_id}: missing category")
        if not record.get("source"):
            raise ValueError(f"{poi_id}: missing source provenance")
        self._poi_ids.add(poi_id)
        self.pois.append(record)
        return record

    def account(self, source_kind: str, source_id: str, disposition: str,
                reason: str, poi_ids: Iterable[str] = (), **details) -> None:
        self.accounting.append(json_safe({
            "sourceKind": source_kind,
            "sourceId": source_id,
            "disposition": disposition,
            "reason": reason,
            "poiIds": list(poi_ids),
            "details": details,
        }))

    def warn(self, code: str, message: str, **details) -> None:
        self.warnings.append(json_safe({"code": code, "message": message, "details": details}))

    def duplicate_group(self, key: dict, records: Iterable[dict], reason: str) -> None:
        self.duplicate_candidates.append(json_safe({
            "key": key,
            "reason": reason,
            "records": list(records),
            "resolution": "preserved separately; no destructive merge",
        }))

    def finalize(self, compact_accounting: bool = False,
                 include_accounting: bool = True,
                 compact_records: bool = False) -> dict:
        sources = sorted(
            (json_safe(source) for source in self.sources),
            key=lambda row: (row["role"], row["path"], row.get("map", ""), canonical_json(row)),
        )
        source_identities = set()
        for source in sources:
            identity = (source["role"], source["path"])
            if identity in source_identities:
                raise ValueError(f"duplicate source identity {identity}")
            source_identities.add(identity)
        source_fingerprint = sha256(canonical_json(sources))
        pois = sorted((json_safe(poi) for poi in self.pois),
                      key=lambda row: (row["id"], canonical_json(row)))
        lots = self._normalize_lots(pois)
        normalized = self._compact_records(pois, sources) if compact_records else {}
        accounting = self.accounting_records(compact_accounting)
        accounting_fingerprint = sha256(canonical_json(accounting))
        dataset = {
            **json_safe(self.metadata),
            "lotNormalization": (
                "complete lot payloads are stored once per canonical record SHA-256; "
                "POI lot references retain lotId, rowSha256, status, and recordSha256; "
                "normalization does not deduplicate placements"
            ),
            "recordNormalization": self._normalization_metadata(compact_records),
            "accountingDetailMode": "compact" if compact_accounting else "full",
            "accountingIncluded": include_accounting,
            "accountingFingerprint": accounting_fingerprint,
            "accountingRecordCount": len(accounting),
            "sources": sources,
            "sourceFingerprint": source_fingerprint,
            "layoutValidation": sorted(
                (json_safe(row) for row in self.layout_reports),
                key=lambda row: (row["name"], canonical_json(row)),
            ),
            "lots": lots,
            **normalized,
            "pois": pois,
            "duplicateCandidates": sorted(
                (json_safe(row) for row in self.duplicate_candidates),
                key=lambda row: (canonical_json(row["key"]), canonical_json(row)),
            ),
            "warnings": sorted(
                (json_safe(row) for row in self.warnings),
                key=lambda row: (row["code"], row["message"], canonical_json(row)),
            ),
        }
        if include_accounting:
            dataset["accounting"] = accounting
        dataset["summary"] = {
            "poiCount": len(dataset["pois"]),
            "poisByCategory": dict(sorted(Counter(
                poi["category"] for poi in dataset["pois"]
            ).items())),
            "lotRecordCount": len(lots),
            "accountingByDisposition": dict(sorted(Counter(
                row["disposition"] for row in accounting
            ).items())),
            "sourceCount": len(sources),
            "duplicateCandidateGroups": len(dataset["duplicateCandidates"]),
            "warningCount": len(dataset["warnings"]),
        }
        dataset["contentFingerprint"] = sha256(canonical_json(dataset))
        return dataset

    @staticmethod
    def _normalization_metadata(compact_records: bool) -> dict:
        if not compact_records:
            return {"mode": "embedded except normalized lots"}
        return {
            "mode": "compact exact-record references; no placement deduplication",
            "referenceRule": "recordSha256 is the SHA-256 of the complete canonical record; distinct payloads remain distinct",
            "names": "POI name references resolve through top-level names",
            "behaviors": "POI behavior references resolve through top-level behaviors",
            "legacyRows": "per-POI inputPosition/outputPosition remain embedded; static row data resolves through legacyRows",
            "sourceHashes": "repeated MSB hashes resolve through role=msb sources; EMEVD raw/content hashes resolve through the explicit role=emevd path; ambiguous hashes remain embedded",
        }

    @classmethod
    def _compact_records(cls, pois: list[dict], sources: list[dict]) -> dict:
        names: dict[str, dict] = {}
        behaviors: dict[str, dict] = {}
        legacy_rows: dict[str, dict] = {}
        msb_by_map: dict[str, dict] = {}
        emevd_by_path: dict[str, dict] = {}
        for source in sources:
            if source.get("role") == "msb" and source.get("map"):
                map_id = source["map"]
                if map_id in msb_by_map:
                    raise ValueError(f"duplicate MSB source map {map_id}")
                msb_by_map[map_id] = source
            if source.get("role") == "emevd" and source.get("path"):
                path = source["path"]
                if path in emevd_by_path:
                    raise ValueError(f"duplicate EMEVD source path {path}")
                emevd_by_path[path] = source
        static_legacy_keys = {
            "rowId", "rowSha256", "source", "destination", "sourceAnchor",
            "destinationAnchor", "isBasePoint", "alternativeRowIds",
        }
        for poi in pois:
            for field, records in (("name", names), ("behavior", behaviors)):
                value = poi.get(field)
                if isinstance(value, dict):
                    poi[field] = cls._store_record(value, records, poi["id"], field)
            position = poi.get("position")
            if isinstance(position, dict):
                chain = position.get("legacyChain")
                if isinstance(chain, list):
                    for index, entry in enumerate(chain):
                        if not isinstance(entry, dict) or not {"rowId", "rowSha256"} <= entry.keys():
                            continue
                        static = {key: json_safe(value) for key, value in entry.items()
                                  if key in static_legacy_keys}
                        reference = cls._store_record(static, legacy_rows, poi["id"], "legacyRow")
                        dynamic = {key: value for key, value in entry.items()
                                   if key not in static_legacy_keys}
                        dynamic["legacyRecordSha256"] = reference["recordSha256"]
                        chain[index] = dynamic
            source = poi.get("source")
            if isinstance(source, dict):
                cls._remove_verified_source_hashes(
                    source, msb_by_map, emevd_by_path, poi["id"],
                )
        return {
            "names": cls._stored_records(names),
            "behaviors": cls._stored_records(behaviors),
            "legacyRows": sorted(
                ({"recordSha256": record_sha256, **record}
                 for record_sha256, record in legacy_rows.items()),
                key=lambda row: (row["rowId"], row["recordSha256"]),
            ),
        }

    @staticmethod
    def _store_record(value: dict, records: dict[str, dict],
                      poi_id: str, field: str) -> dict:
        full_record = json_safe(value)
        record_sha256 = sha256(canonical_json(full_record))
        previous = records.get(record_sha256)
        if previous is not None and previous != full_record:
            raise ValueError(f"{field} record hash collision for {poi_id}")
        records[record_sha256] = full_record
        return {"recordSha256": record_sha256}

    @staticmethod
    def _stored_records(records: dict[str, dict]) -> list[dict]:
        return [
            {"recordSha256": record_sha256, **records[record_sha256]}
            for record_sha256 in sorted(records)
        ]

    @classmethod
    def _remove_verified_source_hashes(
        cls, value: Any, msb_by_map: dict[str, dict],
        emevd_by_path: dict[str, dict], poi_id: str,
    ) -> None:
        if isinstance(value, list):
            for item in value:
                cls._remove_verified_source_hashes(
                    item, msb_by_map, emevd_by_path, poi_id,
                )
            return
        if not isinstance(value, dict):
            return
        map_id = value.get("map")
        map_source = msb_by_map.get(map_id)
        path = value.get("path")
        emevd_source = emevd_by_path.get(path)
        has_msb_content_hash = "mapContentSha256" in value
        if has_msb_content_hash:
            if map_source is None:
                raise ValueError(f"{poi_id}: missing top-level MSB source for {map_id}")
            if value["mapContentSha256"] != map_source.get("contentSha256"):
                raise ValueError(f"{poi_id}: map content hash mismatch for {map_id}")
            del value["mapContentSha256"]
        if "compressedSha256" in value:
            raw_source = emevd_source or (map_source if has_msb_content_hash else None)
            if raw_source is not None:
                if value["compressedSha256"] != raw_source.get("rawSha256"):
                    raise ValueError(f"{poi_id}: compressed source hash mismatch for {path or map_id}")
                del value["compressedSha256"]
        if emevd_source is not None and "contentSha256" in value:
            if value["contentSha256"] != emevd_source.get("contentSha256"):
                raise ValueError(f"{poi_id}: EMEVD content hash mismatch for {path}")
            del value["contentSha256"]
        for item in value.values():
            cls._remove_verified_source_hashes(
                item, msb_by_map, emevd_by_path, poi_id,
            )

    @staticmethod
    def _normalize_lots(pois: list[dict]) -> list[dict]:
        lots_by_record: dict[str, dict] = {}
        for poi in pois:
            lot = poi.get("lot")
            if not isinstance(lot, dict):
                continue
            full_lot = json_safe(lot)
            record_sha256 = sha256(canonical_json(full_lot))
            previous = lots_by_record.get(record_sha256)
            if previous is not None and previous != full_lot:
                raise ValueError(f"lot record hash collision for {poi['id']}")
            lots_by_record[record_sha256] = full_lot
            reference = {
                key: full_lot[key]
                for key in ("lotId", "rowSha256", "status")
                if key in full_lot
            }
            reference["recordSha256"] = record_sha256
            poi["lot"] = reference
        return [
            {"recordSha256": record_sha256, **lot}
            for record_sha256, lot in sorted(
                lots_by_record.items(),
                key=lambda item: (item[1].get("lotId", -1), item[0]),
            )
        ]

    def accounting_records(self, compact: bool = False) -> list[dict]:
        accounting = sorted(
            (json_safe(row) for row in self.accounting),
            key=lambda row: (
                row["sourceKind"], row["sourceId"], row["disposition"], canonical_json(row),
            ),
        )
        return [self._compact_accounting(row) for row in accounting] if compact else accounting

    @staticmethod
    def _compact_accounting(row: dict) -> dict:
        detail_keys = {
            "count", "rowSha256", "referenceCount", "lotId", "lotStatus",
            "itemId", "positionStatus", "pickupFlag", "bank", "instructionId",
            "label", "map", "eventId",
        }
        compact = {key: value for key, value in row.items() if key != "details"}
        compact["details"] = {
            key: value for key, value in row.get("details", {}).items()
            if key in detail_keys
        }
        return compact

    def write(self, path: str, compact_accounting: bool = False,
              pretty: bool = False, include_accounting: bool = True,
              compact_records: bool = False) -> dict:
        dataset = self.finalize(
            compact_accounting=compact_accounting,
            include_accounting=include_accounting,
            compact_records=compact_records,
        )
        self._write_json(path, dataset, pretty)
        return dataset

    def write_accounting(self, path: str, compact: bool = False) -> list[dict]:
        records = self.accounting_records(compact)
        self._write_json(path, records, False)
        return records

    def write_generation(self, runtime_path: str, accounting_path: str,
                         full_audit_path: str | None = None) -> tuple[dict, list[dict], dict | None]:
        dataset = self.finalize(
            compact_accounting=False, include_accounting=False, compact_records=True,
        )
        accounting = self.accounting_records(compact=False)
        if sha256(canonical_json(accounting)) != dataset["accountingFingerprint"]:
            raise ValueError("accounting sidecar fingerprint does not match the runtime dataset")
        outputs = [(accounting_path, accounting), (runtime_path, dataset)]
        full_dataset = None
        if full_audit_path:
            full_dataset = self.finalize(
                compact_accounting=False, include_accounting=True, compact_records=False,
            )
            if full_dataset["accountingFingerprint"] != dataset["accountingFingerprint"]:
                raise ValueError("full-audit accounting fingerprint does not match the runtime dataset")
            outputs.append((full_audit_path, full_dataset))
        write_json_atomic_many(outputs)
        return dataset, accounting, full_dataset

    @staticmethod
    def _write_json(path: str, value: Any, pretty: bool) -> None:
        write_json_atomic(path, value, pretty)
