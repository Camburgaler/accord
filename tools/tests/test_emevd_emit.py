import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.coordinates import LegacyConverter
from accord_poi.extract_emevd import EmevdIndex
from accord_poi.model import DatasetBuilder, name_record


def candidate(map_name, disabled=0, part_index=1):
    return {
        "map": map_name,
        "mapInfo": {"debug": False},
        "position": [0.0, 0.0, 0.0],
        "kind": "part",
        "partIndex": part_index,
        "name": "AEG099_000",
        "disabled": disabled,
    }


class EmevdEmitterTests(unittest.TestCase):
    def emit(self, candidates):
        index = EmevdIndex.__new__(EmevdIndex)
        index.builder = DatasetBuilder("2.7.2.0", "cd" * 32)
        index.converter = LegacyConverter([])
        index.entity_index = {123: candidates}
        index.call_source = lambda *args: {"kind": "test"}
        ids = index.emit_entity_placements(
            "test", "gesture", {"map": "m60_00_00_00"}, SimpleNamespace(id=0),
            0, object(), 123, name_record("Test"), [], "test reason",
        )
        return index.builder, ids

    def test_disabled_candidate_is_not_projected_or_emitted(self):
        builder, ids = self.emit([candidate("m60_00_00_00", disabled=3)])

        self.assertEqual(1, len(ids))
        self.assertEqual("disabled", builder.pois[0]["recordStatus"])
        self.assertEqual("disabled", builder.accounting[-1]["disposition"])

    def test_cross_map_candidate_is_quarantined_with_matching_status(self):
        builder, ids = self.emit([candidate("m60_01_00_00")])

        self.assertEqual(1, len(ids))
        self.assertEqual("crossMapCandidate", builder.pois[0]["recordStatus"])
        self.assertEqual("quarantined", builder.accounting[-1]["disposition"])

    def test_ambiguous_variant_candidates_are_preserved_separately(self):
        builder, ids = self.emit([
            candidate("m60_00_00_00", part_index=1),
            candidate("m60_00_00_10", part_index=2),
        ])

        self.assertEqual(2, len(ids))
        self.assertEqual(2, len(builder.pois))
        self.assertEqual({"ambiguousEntity"}, {poi["recordStatus"] for poi in builder.pois})
        self.assertEqual({"quarantined"}, {row["disposition"] for row in builder.accounting})


if __name__ == "__main__":
    unittest.main()
