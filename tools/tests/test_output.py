import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.output import paths_alias, write_bytes_atomic, write_bytes_atomic_many, write_json_atomic


class OutputTests(unittest.TestCase):
    def test_atomic_json_write_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "dataset.json")

            write_json_atomic(path, {"b": 2, "a": 1})

            with open(path, "rb") as source:
                self.assertEqual(b'{"a":1,"b":2}\n', source.read())
            self.assertEqual(["dataset.json"], os.listdir(directory))

    def test_replace_failure_preserves_existing_file_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "dataset.json")
            with open(path, "wb") as target:
                target.write(b"original\n")

            with mock.patch("accord_poi.output.os.replace", side_effect=OSError("simulated")):
                with self.assertRaisesRegex(OSError, "simulated"):
                    write_bytes_atomic(path, b"replacement\n")

            with open(path, "rb") as source:
                self.assertEqual(b"original\n", source.read())
            self.assertEqual(["dataset.json"], os.listdir(directory))

    def test_multi_file_failure_rolls_back_all_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, "first.json")
            second = os.path.join(directory, "second.json")
            for path, payload in ((first, b"old-first\n"), (second, b"old-second\n")):
                with open(path, "wb") as target:
                    target.write(payload)
            real_replace = os.replace
            calls = 0

            def fail_fourth_replace(source, destination):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise OSError("simulated multi-file failure")
                return real_replace(source, destination)

            with mock.patch("accord_poi.output.os.replace", side_effect=fail_fourth_replace):
                with self.assertRaisesRegex(OSError, "simulated multi-file failure"):
                    write_bytes_atomic_many([(first, b"new-first\n"), (second, b"new-second\n")])

            for path, expected in ((first, b"old-first\n"), (second, b"old-second\n")):
                with open(path, "rb") as source:
                    self.assertEqual(expected, source.read())
            self.assertEqual({"first.json", "second.json"}, set(os.listdir(directory)))

    def test_hardlinked_destinations_are_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, "first.json")
            second = os.path.join(directory, "second.json")
            with open(first, "wb") as target:
                target.write(b"original\n")
            try:
                os.link(first, second)
            except OSError as error:
                self.skipTest(f"hardlinks unavailable: {error}")

            with self.assertRaisesRegex(ValueError, "alias each other"):
                write_bytes_atomic_many([(first, b"new-first\n"), (second, b"new-second\n")])

            with open(first, "rb") as source:
                self.assertEqual(b"original\n", source.read())
            self.assertEqual({"first.json", "second.json"}, set(os.listdir(directory)))

    def test_in_flight_restore_failure_preserves_backup_and_reports_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "dataset.json")
            with open(path, "wb") as target:
                target.write(b"original\n")
            real_replace = os.replace
            calls = 0

            def fail_install_and_restore(source, destination):
                nonlocal calls
                calls += 1
                if calls in (2, 3):
                    raise OSError(f"simulated failure {calls}")
                return real_replace(source, destination)

            with mock.patch("accord_poi.output.os.replace", side_effect=fail_install_and_restore):
                with self.assertRaisesRegex(RuntimeError, "backups preserved"):
                    write_bytes_atomic(path, b"replacement\n")

            backups = [name for name in os.listdir(directory) if name.endswith(".backup")]
            self.assertEqual(1, len(backups))
            with open(os.path.join(directory, backups[0]), "rb") as source:
                self.assertEqual(b"original\n", source.read())
            self.assertFalse(os.path.exists(path))

    def test_path_alias_detects_identity_and_hardlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "input.json")
            other = os.path.join(directory, "other.json")
            with open(path, "wb") as target:
                target.write(b"data")

            self.assertTrue(paths_alias(path, path))
            self.assertFalse(paths_alias(path, other))
            hardlink = os.path.join(directory, "hardlink.json")
            try:
                os.link(path, hardlink)
            except OSError as error:
                self.skipTest(f"hardlinks unavailable: {error}")
            self.assertTrue(paths_alias(path, hardlink))

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive path check")
    def test_path_alias_uses_windows_case_normalization(self):
        self.assertTrue(paths_alias(r"C:\Accord\Data.json", r"c:\accord\data.JSON"))


if __name__ == "__main__":
    unittest.main()
