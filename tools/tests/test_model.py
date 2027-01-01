import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.model import DatasetBuilder, canonical_json, sha256


def lot(lot_id=1000, name="Test item"):
    return {
        "lotId": lot_id,
        "rowSha256": "ab" * 32,
        "status": "resolved",
        "resolvedName": {"text": name, "status": "resolved"},
        "slots": [{"itemId": 2000, "quantity": 1}],
    }


class DatasetBuilderTests(unittest.TestCase):
    def builder(self):
        return DatasetBuilder("2.7.2.0", "cd" * 32)

    def add_poi(self, builder, poi_id, lot_record):
        builder.add_poi({
            "id": poi_id,
            "category": "loot",
            "source": {"kind": "test", "id": poi_id},
            "lot": lot_record,
        })

    def test_identical_lot_payload_is_stored_once_without_merging_placements(self):
        builder = self.builder()
        self.add_poi(builder, "poi:a", lot())
        self.add_poi(builder, "poi:b", lot())

        dataset = builder.finalize()

        self.assertEqual(2, dataset["summary"]["poiCount"])
        self.assertEqual(1, dataset["summary"]["lotRecordCount"])
        self.assertEqual(2, len(dataset["pois"]))
        references = [poi["lot"] for poi in dataset["pois"]]
        self.assertEqual(references[0], references[1])
        self.assertEqual(1000, references[0]["lotId"])
        self.assertNotIn("slots", references[0])
        record_hash = references[0]["recordSha256"]
        self.assertEqual(record_hash, dataset["lots"][0]["recordSha256"])
        self.assertEqual("Test item", dataset["lots"][0]["resolvedName"]["text"])

    def test_same_lot_id_with_distinct_payloads_keeps_distinct_records(self):
        builder = self.builder()
        first = lot(name="First variant")
        second = lot(name="Second variant")
        self.assertEqual(first["rowSha256"], second["rowSha256"])
        self.add_poi(builder, "poi:a", first)
        self.add_poi(builder, "poi:b", second)

        dataset = builder.finalize()

        self.assertEqual(2, dataset["summary"]["lotRecordCount"])
        self.assertEqual(2, len(dataset["lots"]))
        self.assertNotEqual(
            dataset["pois"][0]["lot"]["recordSha256"],
            dataset["pois"][1]["lot"]["recordSha256"],
        )
        self.assertEqual(
            {"First variant", "Second variant"},
            {record["resolvedName"]["text"] for record in dataset["lots"]},
        )

    def test_lot_reference_hash_matches_canonical_full_payload(self):
        builder = self.builder()
        full_lot = lot()
        self.add_poi(builder, "poi:a", full_lot)

        dataset = builder.finalize()

        reference = dataset["pois"][0]["lot"]
        stored = dict(dataset["lots"][0])
        stored.pop("recordSha256")
        self.assertEqual(sha256(canonical_json(stored)), reference["recordSha256"])

    def test_finalize_does_not_mutate_builder_and_is_repeatable(self):
        builder = self.builder()
        self.add_poi(builder, "poi:a", lot())
        builder.account(
            "test", "row", "emitted", "kept", ["poi:a"],
            count=1, lotId=1000, bulkyPayload="x" * 1000,
        )

        first = builder.finalize(compact_accounting=True)
        second = builder.finalize(compact_accounting=True)
        full = builder.finalize()

        self.assertEqual(first, second)
        self.assertIn("slots", builder.pois[0]["lot"])
        self.assertNotIn("bulkyPayload", first["accounting"][0]["details"])
        self.assertEqual(1, first["accounting"][0]["details"]["count"])
        self.assertEqual(1000, first["accounting"][0]["details"]["lotId"])
        self.assertEqual("x" * 1000, full["accounting"][0]["details"]["bulkyPayload"])
        self.assertEqual("compact", first["accountingDetailMode"])
        self.assertEqual("full", full["accountingDetailMode"])

    def test_non_string_poi_id_is_rejected(self):
        builder = self.builder()

        with self.assertRaisesRegex(ValueError, "stable string id"):
            builder.add_poi({"id": 123, "category": "poi", "source": {"kind": "test"}})

    def test_duplicate_source_identities_are_rejected(self):
        builder = self.builder()
        builder.add_source("msb", "/same", map="m10_00_00_00")
        builder.add_source("msb", "/same", map="m10_00_00_01")

        with self.assertRaisesRegex(ValueError, "duplicate source identity"):
            builder.finalize()

    def test_duplicate_msb_map_identities_are_rejected_during_compaction(self):
        builder = self.builder()
        builder.add_source("msb", "/first", map="m10_00_00_00")
        builder.add_source("msb", "/second", map="m10_00_00_00")

        with self.assertRaisesRegex(ValueError, "duplicate MSB source map"):
            builder.finalize(compact_records=True)

    def test_sort_ties_are_deterministic_and_returned_data_is_detached(self):
        first_builder = self.builder()
        second_builder = self.builder()
        for builder, reverse in ((first_builder, False), (second_builder, True)):
            layouts = [{"name": "layout", "value": 1}, {"name": "layout", "value": 2}]
            rows = [1, 2]
            if reverse:
                layouts.reverse()
                rows.reverse()
            builder.layout_reports.extend(layouts)
            for value in rows:
                builder.account("test", "row", "emitted", "kept", value=value)

        first = first_builder.finalize()
        second = second_builder.finalize()
        baseline = first_builder.finalize()

        self.assertEqual(first, second)
        first["layoutValidation"][0]["value"] = 999
        first["accounting"][0]["details"]["value"] = 999
        self.assertEqual(baseline, first_builder.finalize())

    def test_compact_records_preserve_references_and_dynamic_positions(self):
        builder = self.builder()
        builder.add_source(
            "msb", "/map/mapstudio/m10_00_00_00.msb.dcx", map="m10_00_00_00",
            contentSha256="11" * 32, rawSha256="22" * 32,
        )
        name = {"text": "Shared name", "nameId": 42, "status": "resolved"}
        behavior = {"actionButtonId": 7810, "enableRepick": 1}
        for poi_id, x in (("poi:a", 1.0), ("poi:b", 2.0)):
            builder.add_poi({
                "id": poi_id,
                "category": "gatheringNode",
                "name": name,
                "behavior": behavior,
                "source": {"part": {
                    "map": "m10_00_00_00",
                    "mapContentSha256": "11" * 32,
                    "compressedSha256": "22" * 32,
                    "headerSha256": "33" * 32,
                }},
                "position": {
                    "raw": {"map": "m10_00_00_00", "local": [x, 0.0, 0.0]},
                    "effectiveLocal": {"map": "m10_00_00_00", "local": [x, 0.0, 0.0]},
                    "validation": "pendingIndependentLiveSample",
                    "crossTile": {"status": "notCrossTile"},
                    "legacyChain": [{
                        "rowId": 100,
                        "rowSha256": "44" * 32,
                        "source": [10, 0, 0],
                        "destination": [60, 39, 39],
                        "inputPosition": [x, 0.0, 0.0],
                        "outputPosition": [x + 10.0, 0.0, 0.0],
                    }],
                },
            })
        builder.account("test", "row", "emitted", "kept", ["poi:a", "poi:b"])

        dataset = builder.finalize(include_accounting=False, compact_records=True)

        self.assertNotIn("accounting", dataset)
        self.assertEqual(
            sha256(canonical_json(builder.accounting_records())),
            dataset["accountingFingerprint"],
        )
        self.assertEqual(1, len(dataset["names"]))
        self.assertEqual(1, len(dataset["behaviors"]))
        self.assertEqual(1, len(dataset["legacyRows"]))
        self.assertEqual(2, len(dataset["pois"]))
        for poi, x in zip(dataset["pois"], (1.0, 2.0)):
            self.assertEqual({"recordSha256"}, set(poi["name"]))
            self.assertEqual({"recordSha256"}, set(poi["behavior"]))
            position = poi["position"]
            self.assertEqual("pendingIndependentLiveSample", position["validation"])
            self.assertEqual({"status": "notCrossTile"}, position["crossTile"])
            self.assertEqual(position["raw"], position["effectiveLocal"])
            entry = position["legacyChain"][0]
            self.assertEqual([x, 0.0, 0.0], entry["inputPosition"])
            self.assertEqual([x + 10.0, 0.0, 0.0], entry["outputPosition"])
            self.assertNotIn("rowId", entry)
            self.assertIn("legacyRecordSha256", entry)
            part = poi["source"]["part"]
            self.assertNotIn("mapContentSha256", part)
            self.assertNotIn("compressedSha256", part)
            self.assertEqual("33" * 32, part["headerSha256"])

    def test_compact_records_keep_distinct_name_payloads(self):
        builder = self.builder()
        for poi_id, text in (("poi:a", "First"), ("poi:b", "Second")):
            builder.add_poi({
                "id": poi_id, "category": "poi", "source": {"kind": "test"},
                "name": {"text": text, "status": "resolved"},
            })

        dataset = builder.finalize(compact_records=True)

        self.assertEqual(2, len(dataset["names"]))
        self.assertNotEqual(
            dataset["pois"][0]["name"]["recordSha256"],
            dataset["pois"][1]["name"]["recordSha256"],
        )

    def test_emevd_hashes_use_event_path_and_ambiguous_hashes_remain(self):
        builder = self.builder()
        builder.add_source(
            "msb", "/map/mapstudio/m10_00_00_00.msb.dcx", map="m10_00_00_00",
            contentSha256="11" * 32, rawSha256="22" * 32,
        )
        builder.add_source(
            "emevd", "/event/m10_00_00_00.emevd.dcx", map="m10_00_00_00",
            contentSha256="aa" * 32, rawSha256="bb" * 32,
        )
        builder.add_poi({
            "id": "poi:a", "category": "gesture",
            "source": {
                "call": {
                    "path": "/event/m10_00_00_00.emevd.dcx",
                    "map": "m10_00_00_00",
                    "compressedSha256": "bb" * 32,
                    "contentSha256": "aa" * 32,
                },
                "ambiguous": {
                    "map": "m10_00_00_00",
                    "compressedSha256": "cc" * 32,
                },
            },
        })

        dataset = builder.finalize(compact_records=True)

        source = dataset["pois"][0]["source"]
        self.assertNotIn("compressedSha256", source["call"])
        self.assertNotIn("contentSha256", source["call"])
        self.assertEqual("cc" * 32, source["ambiguous"]["compressedSha256"])

    def test_compact_records_reject_map_hash_mismatch(self):
        builder = self.builder()
        builder.add_source(
            "msb", "/map/mapstudio/m10_00_00_00.msb.dcx", map="m10_00_00_00",
            contentSha256="11" * 32, rawSha256="22" * 32,
        )
        builder.add_poi({
            "id": "poi:a", "category": "poi",
            "source": {"part": {
                "map": "m10_00_00_00", "mapContentSha256": "ff" * 32,
            }},
        })

        with self.assertRaisesRegex(ValueError, "map content hash mismatch"):
            builder.finalize(compact_records=True)


if __name__ == "__main__":
    unittest.main()
