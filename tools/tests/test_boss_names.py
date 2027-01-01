import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accord_poi.extract_params import boss_name_record
from accord_poi.model import name_record


def candidate(text):
    return {"name": name_record(text, None, "NpcName")}


class BossNameTests(unittest.TestCase):
    def test_shared_flag_group_is_withheld(self):
        name, derivation = boss_name_record(
            [candidate("Crucible Knight Ordovis"), candidate("Crucible Knight")],
            shared_flag=True,
        )

        self.assertIsNone(name["text"])
        self.assertEqual("ambiguousSharedDefeatFlagJoin", name["status"])
        self.assertEqual("ambiguousSharedDefeatFlagJoin", derivation)

    def test_unique_raw_flag_join_is_explicitly_unvalidated(self):
        name, derivation = boss_name_record([candidate("Margit")], shared_flag=False)

        self.assertEqual("Margit", name["text"])
        self.assertEqual("resolvedRawFlagJoinUnvalidated", name["status"])
        self.assertEqual("resolvedRawFlagJoinUnvalidated", derivation)

    def test_multiple_phase_text_is_preserved_but_unvalidated(self):
        name, derivation = boss_name_record(
            [candidate("Radagon"), candidate("Elden Beast")], shared_flag=False,
        )

        self.assertEqual("Radagon / Elden Beast", name["text"])
        self.assertEqual("resolvedMultiPhaseRawFlagJoinUnvalidated", name["status"])
        self.assertEqual("resolvedMultiPhaseRawFlagJoinUnvalidated", derivation)

    def test_no_candidate_remains_unresolved(self):
        name, derivation = boss_name_record([], shared_flag=False)

        self.assertIsNone(name["text"])
        self.assertEqual("unresolved", name["status"])
        self.assertEqual("noRawFlagHealthBarCandidate", derivation)


if __name__ == "__main__":
    unittest.main()
