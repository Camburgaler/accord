import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.archives import GameArchives, archive_input_paths


class ArchiveInputTests(unittest.TestCase):
    def test_archive_input_paths_require_complete_pairs(self):
        with tempfile.TemporaryDirectory() as directory:
            for extension in (".bhd", ".bdt"):
                with open(os.path.join(directory, "Data0" + extension), "wb") as target:
                    target.write(b"test")
            with open(os.path.join(directory, "Data1.bhd"), "wb") as target:
                target.write(b"incomplete")

            with self.assertRaisesRegex(FileNotFoundError, "Data1"):
                archive_input_paths(directory, ("Data0", "Data1", "Data2"))
            paths = archive_input_paths(directory, ("Data0", "Data2"))
            self.assertEqual(2, len(paths))
            self.assertTrue(all(os.path.basename(path).startswith("Data0") for path in paths))

    def test_snapshot_report_tracks_open_handle_and_path_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            bhd_path = os.path.join(directory, "Data0.bhd")
            bdt_path = os.path.join(directory, "Data0.bdt")
            for path in (bhd_path, bdt_path):
                with open(path, "wb") as target:
                    target.write(b"test")
            archives = GameArchives.__new__(GameArchives)
            archives.game_dir = directory
            archives._files = {"Data0": open(bdt_path, "rb")}
            archives._bhd_files = [open(bhd_path, "rb")]
            archives.input_paths = [bhd_path, bdt_path]
            try:
                initial = archives.snapshot_report()
                self.assertTrue(all(row["sameFile"] for row in initial))
                self.assertEqual(initial, archives.snapshot_report())
                os.utime(bdt_path, (1, 1))
                self.assertNotEqual(initial, archives.snapshot_report())
            finally:
                archives.close()


if __name__ == "__main__":
    unittest.main()
