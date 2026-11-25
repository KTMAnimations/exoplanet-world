import tempfile
import unittest
from pathlib import Path

from app.aavso_records import FIRST, LOOKAHEAD, RECHECK, SEED_ERRORS, SEED_NEXT, RecordCount


class AavsoRecordCountTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "count.json"
        self.pages = {FIRST: 200}
        self.requests = []
        self.count = self.counter()

    def counter(self):
        def status(number):
            self.requests.append(number)
            return self.pages.get(number, 404)
        return RecordCount(self.path, status=status, pause=0)

    def summary(self):
        return self.count.summary(background=False)

    def test_seed_matches_the_checked_range(self):
        summary = self.summary()
        self.assertEqual((summary["first"], summary["through"], summary["records"]), (FIRST, 20123, 1404))
        self.assertEqual(len(summary["excluded"]), 47)

    def test_new_records_are_counted_and_error_pages_are_not(self):
        self.pages.update({SEED_NEXT: 200, SEED_NEXT + 1: 500, SEED_NEXT + 2: 200})
        self.assertTrue(self.count.refresh(1000))
        summary = self.summary()
        self.assertEqual((summary["through"], summary["records"]), (SEED_NEXT + 2, 1406))
        self.assertIn(SEED_NEXT + 1, summary["excluded"])
        self.assertEqual(self.counter().summary(background=False), summary, "The count survives a restart")

    def test_an_outage_never_marks_records_as_errors(self):
        self.pages.update({FIRST: 500, SEED_NEXT: 500})
        self.assertFalse(self.count.refresh(1000))
        self.assertEqual(self.summary()["through"], SEED_NEXT - 1)
        self.pages[SEED_NEXT] = None
        self.assertFalse(self.count.refresh(2000))
        self.assertIsNone(self.summary()["checked"])

    def test_a_missing_number_before_later_records_is_skipped_not_counted(self):
        self.pages[SEED_NEXT + 2] = 200
        self.assertTrue(self.count.refresh(1000))
        summary = self.summary()
        self.assertEqual((summary["through"], summary["records"]), (SEED_NEXT + 2, 1405))
        self.assertEqual(self.requests[-LOOKAHEAD:], list(range(SEED_NEXT + 4, SEED_NEXT + 4 + LOOKAHEAD)))

    def test_weekly_recheck_counts_a_repaired_record(self):
        self.count.summary(background=False)
        self.count.state["rechecked"] = 0
        self.pages.update({number: 500 for number in SEED_ERRORS})
        self.pages[SEED_ERRORS[0]] = 200
        self.assertTrue(self.count.refresh(RECHECK + 1))
        self.assertEqual(self.summary()["records"], 1405)

    def test_a_newer_submission_of_ours_asks_for_an_early_recount(self):
        self.count.summary(background=False, seen=SEED_NEXT - 1)
        self.assertFalse(self.count.wake.is_set())
        self.count.summary(background=False, seen=SEED_NEXT)
        self.assertTrue(self.count.wake.is_set())


if __name__ == "__main__":
    unittest.main()
