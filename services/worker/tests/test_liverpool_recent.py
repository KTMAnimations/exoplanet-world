import copy
from datetime import date
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from app.liverpool import ArchiveUnavailable, SEARCH as ARCHIVE_ENDPOINT, parse_listing, group_runs
from app.liverpool_recent import RecentTargets, identity, public_run, search_key, initial_windows, host_names, DAILY_REQUESTS
from app.lco_host_catalog import catalog
from test_liverpool import listing, SEARCH


class LiverpoolIdentityTests(unittest.TestCase):
    def test_catalogue_matches_exact_hosts_and_explicit_pointing_suffixes(self):
        for name in ("WASP-3", "WASP-3_field_center", "HAT-P-15_fld1"):
            self.assertEqual(identity(name)["host_status"], "confirmed")
        for name in ("WASP-3 comparison", "not-WASP-3", "Uncatalogued star"):
            self.assertIsNone(identity(name))

    def test_aliases_cover_host_planets_and_format_variants(self):
        host = catalog()[1]["wasp12"]
        names = host_names(host)
        self.assertIn("WASP-12", names)
        self.assertIn("WASP12", names)
        self.assertNotIn("WASP-12 b", names)
        self.assertTrue(any(n.startswith("TIC") for n in names))


class LiverpoolIndexTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "index.json"
        self.client = Mock()
        self.index = RecentTargets(self.path, self.client)
        self.index.loaded = True
        self.index.state["archive_endpoint"] = ARCHIVE_ENDPOINT
        self.now = time.time()
        self.frames, _ = parse_listing(listing(), SEARCH)
        self.run = group_runs(self.frames, SEARCH)[0]
        data, hosts, aliases = catalog()
        self.host = hosts["wasp12"]
        self.catalog = patch("app.liverpool_recent.catalog", return_value=(data, {"wasp12": self.host}, aliases)).start()
        self.seeds = patch("app.liverpool_recent.seed_entries", return_value=[]).start()
        self.addCleanup(patch.stopall)
        self.client.scan.return_value = ([], False)

    def pending(self, *, checked=0, runs=None):
        self.index.state["queries"][search_key(SEARCH)] = {"query": SEARCH, "checked": checked, "runs": runs or [],
                                                           "screened": bool(checked)}

    def window(self, start="2019-01-01", end="2020-01-01"):
        self.index.state["hosts"]["wasp12"] = {"names": host_names(self.host), "checked": 0,
            "windows": [{"instrument": "IO:O", "start": start, "end": end}]}

    def test_cached_and_fresh_lists_screen_the_legacy_short_shutter_exposures(self):
        for exposure, blocked in ((19.9, True), (20., False)):
            frames = [{**frame, "exposure":exposure} for frame in self.frames]
            run = group_runs(frames, SEARCH)[0]
            self.assertEqual(bool(run["import_error"]), blocked)
            self.assertEqual(public_run({**run, "import_error": None})["import_error"], run["import_error"])

    def test_metadata_contains_no_transport_urls_or_files_and_rechecks_filters(self):
        run = public_run(self.run)
        self.assertEqual(run["query"], SEARCH)
        self.assertEqual(run["frames"], 12)
        self.assertEqual(run["host"], "WASP-12")
        self.assertNotIn("files", run)
        self.assertNotIn("science_files", run)
        self.assertNotIn("scratch", json.dumps(run))
        self.assertIsNone(public_run({**self.run, "frames": 9}))
        self.assertIsNone(public_run({**run, "filter": "clear,sdss-z", "import_error": "Old filter warning"})["import_error"])
        current_rise = {**run, "camera": "RISE", "filter": "og515+kg5", "night": "2025-08-18",
                        "query": {**SEARCH, "night": "2025-08-18", "instrument": "RISE"},
                        "import_error": "RISE filter documentation conflicts with its FITS label."}
        self.assertIsNone(public_run(current_rise)["import_error"])
        self.assertIsNotNone(public_run({**current_rise, "filter": "IR720"})["import_error"])

    def test_partial_host_window_splits_depth_first_and_verifies_nights_before_display(self):
        self.window()
        self.client.scan.return_value = (self.frames, True)
        self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["runs"], [])
        windows = self.index.state["hosts"]["wasp12"]["windows"]
        self.assertEqual(len(windows), 3)
        self.assertEqual((windows[0]["start"], windows[0]["end"]), ("2019-01-25", "2019-01-26"))
        ordered = sorted(windows, key=lambda w: w["start"])
        self.assertEqual(ordered[0]["start"], "2019-01-01")
        self.assertEqual(ordered[-1]["end"], "2020-01-01")
        self.assertTrue(all(a["end"] == b["start"] for a, b in zip(ordered, ordered[1:])))
        self.client.listing.return_value = {"runs": [self.run], "truncated": False}
        self.index.step(self.now + 1)
        self.client.listing.assert_called_once_with(**SEARCH, fresh=True)
        result = self.index.listing(background=False)
        self.assertEqual(result["runs"][0]["frames"], 12)
        self.assertEqual(result["searched_hosts"], 0)
        self.client.get.assert_not_called()
        self.assertNotIn("scratch", self.path.read_text())

    def test_complete_host_requires_both_instruments_and_survives_restart(self):
        self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["searched_hosts"], 0)
        self.index.step(self.now + 1)
        restarted = RecentTargets(self.path, self.client)
        result = restarted.listing(background=False)
        self.assertEqual((result["searched_hosts"], result["catalogue_hosts"]), (1, 1))
        self.assertFalse(restarted.step(self.now + 2))
        self.assertEqual([call.args[0] for call in self.client.scan.call_args_list], ["IO:O", "RISE"])
        self.assertEqual(self.client.scan.call_args.kwargs["targets"], host_names(self.host))

    def test_catalogue_refresh_keeps_unchanged_host_progress(self):
        self.index.step(self.now)
        self.index.step(self.now + 1)
        data, hosts, aliases = self.catalog.return_value
        self.catalog.return_value = ({**data, "retrieved": "2026-10-30"},
                                     {**hosts, "wasp13": {**self.host, "name": "WASP-13"}}, aliases)
        result = self.index.listing(background=False)
        self.assertEqual((result["searched_hosts"], result["catalogue_hosts"]), (1, 2))
        self.assertEqual(result["catalogue_date"], "2026-10-30")

    def test_capped_engineering_only_window_still_splits_without_losing_coverage(self):
        self.window()
        self.client.scan.return_value = ([], True)
        self.index.step(self.now)
        windows = sorted(self.index.state["hosts"]["wasp12"]["windows"], key=lambda w: w["start"])
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0]["end"], windows[1]["start"])
        self.assertEqual((windows[0]["start"], windows[1]["end"]), ("2019-01-01", "2020-01-01"))

    def test_oversized_night_keeps_saved_rows_without_reporting_a_failed_refresh(self):
        self.pending(runs=[public_run(self.run)])
        self.client.listing.return_value = {"runs": [], "truncated": True}
        with self.assertLogs("app.liverpool_recent", level="WARNING"):
            self.index.step(self.now)
        listing = self.index.listing(background=False)
        self.assertEqual(listing["runs"][0]["frames"], 12)
        self.assertIsNone(listing["unavailable_reason"])
        self.index.step(self.now + 3601)
        self.assertEqual(self.client.listing.call_count, 1, "The night is not retried every hour")

    def test_failed_refresh_preserves_old_complete_rows(self):
        self.pending(runs=[public_run(self.run)])
        self.client.listing.side_effect = ValueError("Unreadable listing")
        with self.assertLogs("app.liverpool_recent", level="ERROR"):
            self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["runs"][0]["frames"], 12)
        restarted = RecentTargets(self.path, self.client)
        self.assertEqual(restarted.listing(background=False)["runs"][0]["id"], self.run["id"])
        self.assertEqual(restarted.state["requests"], [self.now])
        self.assertIsNotNone(restarted.state["error"])

    def test_saved_night_without_a_header_check_is_listed_again_and_blocked_before_import(self):
        self.pending(checked=self.now, runs=[public_run(self.run)])
        del self.index.state["queries"][search_key(SEARCH)]["screened"]
        self.client.listing.return_value = {"runs": [{**self.run, "header_error": "Liverpool bias, trim or flat calibration is incomplete."}], "truncated": False}
        self.assertTrue(self.index.step(self.now))
        self.client.listing.assert_called_once()
        run = self.index.listing(background=False)["runs"][0]
        self.assertEqual(run["import_error"], "Liverpool bias, trim or flat calibration is incomplete.")
        self.index.step(self.now + 1)
        self.client.listing.assert_called_once()

    def test_night_whose_header_could_not_be_read_is_retried_the_next_day(self):
        self.pending(checked=self.now, runs=[public_run(self.run)])
        del self.index.state["queries"][search_key(SEARCH)]["screened"]
        self.client.listing.return_value = {"runs": [self.run], "truncated": False}
        self.index.step(self.now)
        self.assertIsNone(self.index.listing(background=False)["runs"][0]["import_error"])
        self.index.step(self.now + 3600)
        self.assertEqual(self.client.listing.call_count, 1)
        self.client.listing.return_value = {"runs": [{**self.run, "header_error": None}], "truncated": False}
        self.index.step(self.now + 86401)
        self.assertEqual(self.client.listing.call_count, 2)
        self.assertTrue(self.index.state["queries"][search_key(SEARCH)]["screened"])

    def test_a_live_read_that_finds_a_night_unusable_marks_it_in_the_saved_list(self):
        self.pending(checked=self.now, runs=[public_run(self.run)])
        self.assertIsNone(self.index.listing(background=False)["runs"][0]["import_error"])
        self.index.learn({"query": SEARCH, "truncated": False,
                          "runs": [{**self.run, "header_error": "Liverpool bias, trim or flat calibration is incomplete."}]})
        saved = RecentTargets(self.path, self.client).listing(background=False)["runs"][0]
        self.assertEqual(saved["import_error"], "Liverpool bias, trim or flat calibration is incomplete.")
        self.index.learn({"query": {**SEARCH, "night": "2011-01-01"}, "truncated": False, "runs": []})
        self.assertEqual(len(self.index.listing(background=False)["runs"]), 1, "Nights outside the saved list are ignored")

    def test_verified_empty_night_replaces_stale_metadata(self):
        self.pending(runs=[public_run(self.run)])
        self.client.listing.return_value = {"runs": [], "truncated": False}
        self.index.step(self.now)
        self.assertEqual(self.index.listing(background=False)["runs"], [])

    def test_provider_outage_pauses_all_searches_and_survives_restart(self):
        self.pending(runs=[public_run(self.run)])
        message = "Liverpool's archive is out of temporary storage. Try again later."
        self.client.listing.side_effect = ArchiveUnavailable(message)
        with self.assertLogs("app.liverpool_recent", level="ERROR"):
            self.index.step(self.now)
        restarted = RecentTargets(self.path, self.client)
        result = restarted.listing(background=False)
        self.assertEqual(result["unavailable_reason"], message)
        self.assertEqual(result["next_search_at"], self.now + 3600)
        self.assertEqual(len(result["runs"]), 1)
        # Once the pause has passed, the old failure is no longer reported as current.
        paused_until = restarted.state["retry_after"]
        restarted.state["retry_after"] = 1
        self.assertIsNone(restarted.listing(background=False)["unavailable_reason"])
        restarted.state["retry_after"] = paused_until
        self.assertFalse(restarted.step(self.now + 1))
        self.client.scan.assert_not_called()

    def test_endpoint_recovery_clears_only_old_outage_delays(self):
        self.window()
        self.pending(checked=self.now, runs=[public_run(self.run)])
        self.index.state.update(archive_endpoint="https://telescope.livjm.ac.uk/archive/cgi-bin/lt_search",
                                retry_after=self.now + 3600, error="Old endpoint unavailable", requests=[self.now - 1])
        self.index.state["hosts"]["wasp12"]["windows"][0].update(retry_after=self.now + 3600, error="Old endpoint unavailable")
        self.index._save()
        restarted = RecentTargets(self.path, self.client)
        result = restarted.listing(background=False)
        self.assertIsNone(result["next_search_at"])
        self.assertIsNone(result["unavailable_reason"])
        self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(restarted.state["requests"], [self.now - 1])
        self.assertEqual(restarted.state["queries"][search_key(SEARCH)]["checked"], self.now)
        self.assertTrue(restarted.step(self.now))
        self.client.scan.assert_called_once()

    def test_migration_retains_verified_rows_and_request_allowance(self):
        self.pending(checked=self.now, runs=[public_run(self.run)])
        old = {**self.index.state, "version": 1, "windows": [{"done": True}]}
        old.pop("hosts")
        old["requests"] = [self.now - 1] * DAILY_REQUESTS
        self.path.write_text(json.dumps(old))
        restarted = RecentTargets(self.path, self.client)
        result = restarted.listing(background=False)
        self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(result["searched_hosts"], 0)  # Old time-window checks were not host searches.
        self.assertEqual(result["next_search_at"], self.now - 1 + 86400)
        self.assertFalse(restarted.step(self.now))
        self.client.scan.assert_not_called()
        self.assertEqual(restarted.state["version"], 2)

    def test_new_seed_nights_merge_without_overwriting_saved_progress(self):
        self.pending(checked=self.now, runs=[public_run(self.run)])
        self.index._save()
        original = self.index.state["queries"][search_key(SEARCH)]
        added = {"query": {**SEARCH, "night": "2019-01-11"}, "checked": self.now, "runs": []}
        self.seeds.return_value = [{**original, "checked": 1, "runs": []}, added]
        restarted = RecentTargets(self.path, self.client)
        result = restarted.listing(background=False)
        self.assertEqual(len(restarted.state["queries"]), 2)
        self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(restarted.state["queries"][search_key(SEARCH)]["checked"], self.now)

    def test_idle_or_rate_limited_thread_does_not_claim_search_is_active(self):
        self.index.state["requests"] = [self.now] * DAILY_REQUESTS
        with patch("app.liverpool_recent.Thread") as thread:
            thread.return_value.is_alive.return_value = True
            self.assertFalse(self.index.listing()["updating"])
        self.client.scan.assert_not_called()

    def test_single_night_over_limit_remains_unfinished_and_retries_later(self):
        self.window("2019-01-25", "2019-01-26")
        self.client.scan.return_value = (self.frames, True)
        with self.assertLogs("app.liverpool_recent", level="WARNING") as logs:
            self.index.step(self.now)
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"], "Too many frames is not a failed refresh")
        self.assertEqual(self.client.scan.call_args.kwargs["limit"], 20000)
        window, = self.index.state["hosts"]["wasp12"]["windows"]
        self.assertEqual(window["retry_after"], self.now + 30 * 86400)
        self.assertIsNone(self.index.state["error"])
        self.assertTrue(self.index.state["queries"], "The night's listed frames are saved")
        self.assertEqual(self.index.listing(background=False)["searched_hosts"], 0)
        # The night is asked for again in a month, not every hour.
        self.client.scan.reset_mock()
        self.client.listing.return_value = {"runs": [], "truncated": False}
        while self.index.step(self.now + 2 * 86400):
            pass
        self.client.scan.assert_not_called()

    def test_background_continues_after_24_requests_without_browser_polling(self):
        self.index.step = Mock(return_value=True)
        self.index.stopping = Mock()
        self.index.stopping.is_set.return_value = False
        self.index.stopping.wait.side_effect = [False] * 30 + [True]
        self.index._run()
        self.assertEqual(self.index.step.call_count, 31)

    def test_bad_saved_index_is_preserved_instead_of_reset(self):
        original = '{"version":999,"windows":[],"queries":{}}'
        self.path.write_text(original)
        with self.assertRaisesRegex(ValueError, "preserved"):
            RecentTargets(self.path, self.client).listing(background=False)
        self.assertEqual(self.path.read_text(), original)

    def test_scan_cap_counts_ignored_engineering_frames_and_separates_nights(self):
        html = listing(count=1).replace("h_e_", "h_q_")
        frames, capped = parse_listing(html, {"instrument": "IO:O", "start": "2019-01-01", "end": "2020-01-01", "target": "WASP-12"}, limit=1)
        self.assertEqual(frames, [])
        self.assertTrue(capped)
        changed = copy.deepcopy(self.frames)
        changed[0]["night"] = "2019-01-24"
        self.assertEqual(len(group_runs(changed, SEARCH)), 2)
        self.assertEqual(initial_windows(date(2027, 1, 1))[0]["end"], "2027-01-02")


if __name__ == "__main__":
    unittest.main()
