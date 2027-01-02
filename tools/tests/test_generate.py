import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from generate_vanilla_pois import (
    DEFAULT_EMEVD_LIST,
    DEFAULT_LAYOUTS,
    DEFAULT_MAP_LIST,
    VANILLA_EMEVD_LIST_SHA256,
    VANILLA_LAYOUTS_SHA256,
    VANILLA_MAP_LIST_SHA256,
    file_sha256,
    validate_list_rows,
)


class GeneratorInputTests(unittest.TestCase):
    def test_list_validation_accepts_unique_complete_rows(self):
        validate_list_rows([["m10_00_00_00", "1", "Data2"], ["common", "2", "Data0"]], 2, "test")

    def test_list_validation_rejects_duplicate_identities(self):
        with self.assertRaisesRegex(ValueError, "duplicate identities"):
            validate_list_rows([["same", "1", "Data2"], ["same", "2", "Data2"]], 2, "test")

    def test_list_validation_rejects_malformed_rows_and_count_changes(self):
        with self.assertRaisesRegex(ValueError, "malformed row"):
            validate_list_rows([["only-id"]], 1, "test")
        with self.assertRaisesRegex(ValueError, "expected the exhaustive"):
            validate_list_rows([], 1, "test")

    def test_tracked_inputs_match_pinned_hashes(self):
        for path, expected in (
            (DEFAULT_MAP_LIST, VANILLA_MAP_LIST_SHA256),
            (DEFAULT_EMEVD_LIST, VANILLA_EMEVD_LIST_SHA256),
            (DEFAULT_LAYOUTS, VANILLA_LAYOUTS_SHA256),
        ):
            with self.subTest(path=os.path.basename(path)):
                self.assertEqual(expected, file_sha256(path))


if __name__ == "__main__":
    unittest.main()
