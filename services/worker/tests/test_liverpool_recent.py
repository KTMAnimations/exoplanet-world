import copy
from datetime import date
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from app.liverpool import parse_listing, group_runs
from app.liverpool_recent import RecentTargets, identity, public_run, search_key, initial_windows, DAILY_REQUESTS
from test_liverpool import listing, SEARCH


class LiverpoolIndexTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "index.json"
        self.client = Mock()
        self.index = RecentTargets(self.path, self.client)
        self.index.loaded = True
        self.now = 1800000000
        self.frames, _ = parse_listing(listing(), SEARCH)
        self.run = group_runs(self.frames, SEARCH)[0]

    def pending(self, *, checked=0, runs=None):
        self.index.state["queries"][search_key(SEARCH)] = {"query": SEARCH, "checked": checked, "runs": runs or []}

    def window(self, start="2019-01-01", end="2020-01-01"):
        self.index.state["windows"] = [{"instrument": "IO:O", "start": start, "end": end, "checked": 0}]

    def test_catalogue_matches_exact_hosts_and_explicit_pointing_suffixes(self):
        for name in ("WASP-3", "WASP-3_field_center", "HAT-P-15_fld1"):
            with self.subTest(name=name):
                self.assertEqual(identity(name)["host_status"], "confirmed")
        self.assertIsNone(identity("WASP-3 comparison"))
        self.assertIsNone(identity("not-WASP-3"))
        self.assertIsNone(identity("Uncatalogued star"))

    def test_metadata_contains_no_transport_urls_or_files(self):
        run = public_run(self.run)
        self.assertEqual(run["query"], SEARCH)
        self.assertEqual(run["frames"], 12)
        self.assertEqual(run["host"], "WASP-12")
        self.assertNotIn("files", run)
        self.assertNotIn("science_files", run)
        self.assertNotIn("scratch", json.dumps(run))
        self.assertIsNone(public_run({**self.run, "frames": 9}))

    def test_partial_window_splits_and_only_queues_complete_night_checks(self):
        self.window()
        self.client.scan.return_value = (self.frames, True)
        self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["runs"], [])
        windows = self.index.state["windows"]
        self.assertEqual(len(windows), 3)
        self.assertTrue(windows[0]["split"])
        self.assertEqual(windows[1]["start"], windows[2]["end"])
        self.client.listing.return_value = {"runs": [self.run], "truncated": False}
        self.index.step(self.now + 1)
        self.client.listing.assert_called_once_with(**SEARCH, fresh=True)
        self.assertEqual(self.index.listing(background=False)["runs"][0]["frames"], 12)
        self.client.get.assert_not_called()
        self.assertNotIn("scratch", self.path.read_text())

    def test_error_or_truncated_refresh_preserves_old_complete_rows(self):
        self.pending(runs=[public_run(self.run)])
        self.client.listing.return_value = {"runs": [], "truncated": True}
        with self.assertLogs("app.liverpool_recent", level="ERROR"):
            self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["runs"][0]["frames"], 12)
        self.assertFalse(self.index.step(self.now + 1))
        restarted = RecentTargets(self.path, self.client)
        self.assertEqual(restarted.listing(background=False)["runs"][0]["id"], self.run["id"])
        self.assertEqual(restarted.state["requests"], [self.now])
        self.assertIsNotNone(restarted.state["error"])

    def test_verified_empty_night_replaces_stale_metadata(self):
        self.pending(runs=[public_run(self.run)])
        self.client.listing.return_value = {"runs": [], "truncated": False}
        self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["runs"], [])

    def test_request_budget_survives_restart(self):
        self.pending()
        self.index.state["requests"] = [self.now - 1] * DAILY_REQUESTS
        self.index._save()
        restarted = RecentTargets(self.path, self.client)
        self.assertFalse(restarted.step(self.now))
        self.client.scan.assert_not_called()
        self.client.listing.assert_not_called()

    def test_idle_or_rate_limited_index_does_not_claim_it_is_updating(self):
        self.assertFalse(self.index.listing()["updating"])
        self.window()
        self.index.state["requests"] = [time.time()] * DAILY_REQUESTS
        self.assertFalse(self.index.listing()["updating"])
        self.assertIsNone(self.index.thread)

    def test_single_night_over_limit_is_incomplete_and_not_split_forever(self):
        self.window("2019-01-25", "2019-01-26")
        self.client.scan.return_value = ([], True)
        self.index.step(self.now)
        self.client.scan.assert_called_once_with("IO:O", "2019-01-25", "2019-01-26", limit=10000)
        self.assertEqual(len(self.index.state["windows"]), 1)
        self.assertTrue(self.index.state["windows"][0]["incomplete"])

    def test_bad_saved_index_is_preserved_instead_of_reset(self):
        original = '{"version":999,"windows":[],"queries":{}}'
        self.path.write_text(original)
        with self.assertRaisesRegex(ValueError, "preserved"):
            RecentTargets(self.path, self.client).listing(background=False)
        self.assertEqual(self.path.read_text(), original)

    def test_scan_cap_counts_ignored_engineering_frames_and_separates_nights(self):
        html = listing(count=1).replace("h_e_", "h_q_")
        frames, capped = parse_listing(html, {"instrument": "IO:O", "start": "2019-01-01", "end": "2020-01-01"}, limit=1)
        self.assertEqual(frames, [])
        self.assertTrue(capped)
        changed = copy.deepcopy(self.frames)
        changed[0]["night"] = "2019-01-24"
        self.assertEqual(len(group_runs(changed, SEARCH)), 2)
        years = initial_windows(date(2027, 1, 1))
        self.assertEqual(years[0]["start"], "2027-01-01")


if __name__ == "__main__":
    unittest.main()
