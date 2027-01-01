import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.coordinates import LegacyConverter, MapId, cross_tile_position, place_position


class CoordinateTests(unittest.TestCase):
    def test_suffix_variant_and_lod_are_independent(self):
        map_id = MapId.parse("m60_01_02_11")

        self.assertEqual(1, map_id.variant)
        self.assertEqual(1, map_id.lod)
        self.assertFalse(map_id.debug)
        self.assertTrue(MapId.parse("m60_01_02_99").debug)

    def test_multiple_display_masks_are_quarantined_as_ambiguous(self):
        position = place_position(
            MapId.parse("m60_00_00_00"),
            (0.0, 0.0, 0.0),
            LegacyConverter([]),
            display_masks={"dispMask00": 1, "dispMask01": 1, "dispMask02": 0},
        )

        self.assertEqual("ambiguousLogicalLayer", position["status"])
        self.assertIsNone(position["effective"]["logicalLayer"])
        self.assertEqual(["M00", "M01"], position["effective"]["logicalLayerCandidates"])
        self.assertEqual("ambiguous", position["effective"]["logicalLayerStatus"])

    def test_variant_one_lod_remaps_are_pending_live_validation(self):
        cases = (
            ("11", "m60_22_18_10-AEG", (128.0, 0.0, 128.0)),
            ("12", "m60_44_36_10-AEG", (-128.0, 0.0, -128.0)),
        )
        for suffix, part_name, position in cases:
            with self.subTest(suffix=suffix):
                result = cross_tile_position(
                    MapId.parse(f"m60_11_09_{suffix}"), part_name, position,
                )
                self.assertEqual("remapped", result["status"])
                self.assertEqual("pendingPoiSpecificLiveValidation", result["validation"])

        variant_zero = cross_tile_position(
            MapId.parse("m60_11_09_02"),
            "m60_44_36_00-AEG",
            (-128.0, 0.0, -128.0),
        )
        self.assertEqual("remapped", variant_zero["status"])
        self.assertEqual("formulaDerived", variant_zero["validation"])

    def test_world_state_candidates_preserve_source_and_owner_alternatives(self):
        position = place_position(
            MapId.parse("m60_11_09_12"),
            (-128.0, 0.0, -128.0),
            LegacyConverter([]),
            part_name="m60_44_36_10-AEG",
        )

        effective = position["effective"]
        self.assertEqual("crossTileValidationPending", position["status"])
        self.assertEqual(0, effective["worldStateFlag"])
        self.assertEqual(310, effective["worldStateCandidates"]["destinationFlag"])
        self.assertEqual(1, effective["worldStateVariant"])
        self.assertEqual(1, effective["worldStateCandidates"]["canonicalOwnerVariant"])
        self.assertEqual("pendingLiveValidation", effective["worldStateCandidates"]["status"])

        variant_mismatch = place_position(
            MapId.parse("m60_11_09_02"),
            (-128.0, 0.0, -128.0),
            LegacyConverter([]),
            part_name="m60_44_36_10-AEG",
        )["effective"]
        self.assertEqual(0, variant_mismatch["worldStateVariant"])
        self.assertEqual(1, variant_mismatch["worldStateCandidates"]["canonicalOwnerVariant"])

    def test_all_zero_display_masks_remain_explicitly_hidden(self):
        position = place_position(
            MapId.parse("m60_00_00_00"),
            (0.0, 0.0, 0.0),
            LegacyConverter([]),
            display_masks={"dispMask00": 0, "dispMask01": 0, "dispMask02": 0},
        )

        self.assertEqual("projected", position["status"])
        self.assertIsNone(position["effective"]["logicalLayer"])
        self.assertEqual("hidden", position["effective"]["logicalLayerStatus"])


if __name__ == "__main__":
    unittest.main()
