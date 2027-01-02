import copy
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.model import DatasetBuilder, canonical_json, sha256
from validate_vanilla_pois import load_json, main as validator_main, serialize_report, validate_dataset


def build_outputs(directory):
    builder = DatasetBuilder("2.7.2.0", "cd" * 32)
    builder.metadata["nullableMetadata"] = None
    builder.add_source(
        "msb", "/map/mapstudio/m10_00_00_00.msb.dcx", map="m10_00_00_00",
        contentSha256="11" * 32, rawSha256="22" * 32,
    )
    builder.add_source(
        "emevd", "/event/m10_00_00_00.emevd.dcx", map="m10_00_00_00",
        contentSha256="aa" * 32, rawSha256="bb" * 32,
    )
    for poi_id, x in (("poi:a", 1.0), ("poi:b", 2.0)):
        builder.add_poi({
            "id": poi_id,
            "category": "gatheringNode",
            "recordStatus": "projected",
            "nullableField": None,
            "name": {"text": "Shared name", "nameId": 42, "status": "resolved"},
            "behavior": {"actionButtonId": 7810, "enableRepick": 1},
            "lot": {
                "lotId": 1000, "rowSha256": "ab" * 32, "status": "resolved",
                "slots": [{"itemId": 2000, "quantity": 1}],
            },
            "source": {
                "part": {
                    "kind": "msbPart", "map": "m10_00_00_00",
                    "mapContentSha256": "11" * 32,
                    "compressedSha256": "22" * 32,
                    "headerSha256": "33" * 32,
                },
                "call": {
                    "kind": "emevdInstruction",
                    "path": "/event/m10_00_00_00.emevd.dcx",
                    "map": "m10_00_00_00",
                    "compressedSha256": "bb" * 32,
                    "contentSha256": "aa" * 32,
                },
            },
            "position": {
                "status": "projected",
                "validation": "pendingIndependentLiveSample",
                "raw": {"map": "m10_00_00_00", "local": [x, 0.0, 0.0]},
                "effectiveLocal": {"map": "m10_00_00_00", "local": [x, 0.0, 0.0]},
                "effective": {
                    "map": "m10_00_00_00", "local": [x, 0.0, 0.0],
                    "world": [x, 0.0, 0.0], "pixel": [100.0 + x, 100.0],
                    "logicalLayer": "M00",
                },
                "crossTile": {"status": "notCrossTile"},
                "legacyChain": [{
                    "rowId": 100, "rowSha256": "44" * 32,
                    "source": [10, 0, 0], "destination": [60, 39, 39],
                    "inputPosition": [x, 0.0, 0.0],
                    "outputPosition": [x + 10.0, 0.0, 0.0],
                }],
            },
        })
    builder.account(
        "test", "row", "emitted", "kept", ["poi:a", "poi:b"],
        count=2, lotId=1000, bulkyPayload="x" * 100, nullableDetail=None,
    )
    runtime_path = os.path.join(directory, "runtime.json")
    accounting_path = os.path.join(directory, "accounting.json")
    full_path = os.path.join(directory, "full.json")
    builder.write_generation(runtime_path, accounting_path, full_path)
    return load_json(runtime_path), load_json(accounting_path), load_json(full_path)


def rehash_pair(runtime, full):
    for dataset in (runtime, full):
        dataset["sourceFingerprint"] = sha256(canonical_json(dataset["sources"]))
        unsigned = {key: value for key, value in dataset.items() if key != "contentFingerprint"}
        dataset["contentFingerprint"] = sha256(canonical_json(unsigned))


class ValidateDatasetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.runtime, self.accounting, self.full = build_outputs(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_compact_runtime_sidecar_and_full_audit_round_trip(self):
        report = validate_dataset(self.runtime, self.accounting, self.full)

        self.assertEqual([], report["errors"], report["errors"][:5])
        self.assertEqual("structural-pass-content-pending", report["status"])
        self.assertEqual("completed", report["checks"]["fullAuditComparison"])
        self.assertEqual(2, report["checks"]["poiIdCount"])
        self.assertEqual("pending", report["contentValidation"]["status"])

    def test_coordinate_tampering_is_rejected(self):
        tampered = copy.deepcopy(self.runtime)
        tampered["pois"][0]["position"]["effective"]["pixel"][0] += 1.0

        report = validate_dataset(tampered, self.accounting, self.full)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("ContentFingerprint", codes)
        self.assertIn("FullAuditPosition", codes)
        self.assertEqual("error", report["status"])

    def test_accounting_tampering_is_rejected(self):
        tampered = copy.deepcopy(self.accounting)
        tampered[0]["disposition"] = "dropped"

        report = validate_dataset(self.runtime, tampered, self.full)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("AccountingFingerprint", codes)
        self.assertIn("SummaryAccounting", codes)
        self.assertIn("FullAuditAccountingRow", codes)

    def test_full_audit_source_hash_tampering_is_rejected(self):
        tampered = copy.deepcopy(self.full)
        tampered["pois"][0]["source"]["part"]["mapContentSha256"] = "ff" * 32

        report = validate_dataset(self.runtime, self.accounting, tampered)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("FullAuditSourceHash", codes)

    def test_missing_normalized_record_is_rejected(self):
        tampered = copy.deepcopy(self.runtime)
        tampered["names"] = []

        report = validate_dataset(tampered, self.accounting, self.full)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("nameReferenceMissing", codes)
        self.assertEqual("error", report["status"])
        self.assertEqual("notRun-validation-errors", report["contentValidation"]["status"])

    def test_without_full_audit_is_only_a_partial_structural_pass(self):
        report = validate_dataset(self.runtime, self.accounting)

        self.assertEqual("partial-structural-pass-content-pending", report["status"])
        self.assertEqual("notRun", report["checks"]["fullAuditComparison"])

    def test_runtime_embedded_accounting_is_rejected(self):
        tampered = copy.deepcopy(self.runtime)
        tampered["accounting"] = []

        report = validate_dataset(tampered, self.accounting, self.full)

        self.assertIn("AccountingEmbedded", {error["code"] for error in report["errors"]})

    def test_full_audit_detail_tampering_is_rejected(self):
        tampered = copy.deepcopy(self.full)
        tampered["accounting"][0]["details"]["bulkyPayload"] = "tampered"

        report = validate_dataset(self.runtime, self.accounting, tampered)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("FullAuditContentFingerprint", codes)
        self.assertIn("FullAuditAccountingRow", codes)

    def test_null_and_absent_fields_are_distinct(self):
        cases = (
            ("metadata", "nullableMetadata", "FullAuditMetadata"),
            ("poi", "nullableField", "FullAuditPoiField"),
            ("accounting", "nullableDetail", "FullAuditAccountingRow"),
        )
        for kind, field, expected_code in cases:
            with self.subTest(kind=kind):
                tampered = copy.deepcopy(self.full)
                if kind == "metadata":
                    del tampered[field]
                elif kind == "poi":
                    del tampered["pois"][0][field]
                else:
                    del tampered["accounting"][0]["details"][field]

                report = validate_dataset(self.runtime, self.accounting, tampered)

                self.assertIn(expected_code, {error["code"] for error in report["errors"]})

    def test_malformed_records_return_errors_instead_of_raising(self):
        runtime_position = copy.deepcopy(self.runtime)
        runtime_position["pois"][0]["position"] = None
        runtime_id = copy.deepcopy(self.runtime)
        runtime_id["pois"][0]["id"] = 123
        accounting_references = copy.deepcopy(self.accounting)
        accounting_references[0]["poiIds"] = None

        for dataset, accounting in (
            (runtime_position, self.accounting),
            (runtime_id, self.accounting),
            (self.runtime, accounting_references),
        ):
            with self.subTest():
                report = validate_dataset(dataset, accounting, self.full)
                self.assertEqual("error", report["status"])
                self.assertGreater(report["errorCount"], 0)

    def test_embedded_legacy_static_fields_are_rejected(self):
        tampered = copy.deepcopy(self.runtime)
        tampered["pois"][0]["position"]["legacyChain"][0] = copy.deepcopy(
            self.full["pois"][0]["position"]["legacyChain"][0]
        )

        report = validate_dataset(tampered, self.accounting, self.full)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("LegacyReference", codes)
        self.assertIn("LegacyEmbeddedStatic", codes)

    def test_self_consistent_duplicate_sources_are_rejected(self):
        runtime = copy.deepcopy(self.runtime)
        full = copy.deepcopy(self.full)
        runtime_msb = next(source for source in runtime["sources"] if source["role"] == "msb")
        full_msb = next(source for source in full["sources"] if source["role"] == "msb")
        runtime["sources"].append(copy.deepcopy(runtime_msb))
        full["sources"].append(copy.deepcopy(full_msb))
        rehash_pair(runtime, full)

        report = validate_dataset(runtime, self.accounting, full)

        codes = {error["code"] for error in report["errors"]}
        self.assertIn("SourceIdentityDuplicate", codes)
        self.assertIn("SourceMapDuplicate", codes)

    def test_self_consistent_incomplete_lot_projection_is_rejected(self):
        runtime = copy.deepcopy(self.runtime)
        full = copy.deepcopy(self.full)
        for dataset in (runtime, full):
            del dataset["pois"][0]["lot"]["rowSha256"]
        rehash_pair(runtime, full)

        report = validate_dataset(runtime, self.accounting, full)

        self.assertIn("LotReferenceProjection", {error["code"] for error in report["errors"]})

    def test_null_summary_and_huge_integer_coordinates_do_not_crash(self):
        null_summary = copy.deepcopy(self.runtime)
        null_summary["summary"] = None
        huge_coordinate = copy.deepcopy(self.runtime)
        huge_coordinate["pois"][0]["position"]["effective"]["local"][0] = 10 ** 1000

        null_report = validate_dataset(null_summary, self.accounting, self.full)
        huge_report = validate_dataset(huge_coordinate, self.accounting, self.full)

        self.assertIn("SummaryType", {error["code"] for error in null_report["errors"]})
        self.assertEqual("error", huge_report["status"])
        self.assertNotIn("OverflowError", {error["code"] for error in huge_report["errors"]})

    def test_missing_source_hash_cannot_be_hidden_by_null(self):
        runtime = copy.deepcopy(self.runtime)
        full = copy.deepcopy(self.full)
        for dataset in (runtime, full):
            dataset["sources"] = [source for source in dataset["sources"]
                                  if source["role"] != "msb"]
        full["pois"][0]["source"]["part"]["mapContentSha256"] = None
        rehash_pair(runtime, full)

        report = validate_dataset(runtime, self.accounting, full)

        self.assertIn("FullAuditSourceMissing", {error["code"] for error in report["errors"]})

    def test_second_full_audit_requires_a_complete_second_set(self):
        argv = [
            "validate_vanilla_pois.py", "dataset.json",
            "--accounting", "accounting.json",
            "--full-audit", "full.json",
            "--second-full-audit", "full-second.json",
        ]
        with mock.patch.object(sys, "argv", argv):
            with self.assertRaises(SystemExit) as raised:
                validator_main()

        self.assertEqual(2, raised.exception.code)

    def test_report_serializes_missing_and_string_counter_keys(self):
        tampered = copy.deepcopy(self.runtime)
        del tampered["pois"][0]["position"]["effective"]["logicalLayer"]

        report = validate_dataset(tampered, self.accounting)
        serialized = serialize_report(report)

        self.assertIn("logicalLayers", serialized)
        self.assertIn('"None": 1', serialized)


if __name__ == "__main__":
    unittest.main()
