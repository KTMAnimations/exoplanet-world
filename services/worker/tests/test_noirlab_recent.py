"""noirlab index order budget and persistence"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import noirlab, noirlab_recent
from app.noirlab_recent import RecentTargets

FIXTURES = Path(__file__).parent / "fixtures" / "noirlab"
NOW = 1_797_000_000.0  #date of the index run
HOSTS = {
    "wasp19": {"name": "WASP-19", "status": "confirmed"},
    "wasp4": {"name": "WASP-4", "status": "confirmed"},
    "hatp1": {"name": "HAT-P-1", "status": "confirmed"},
    "gj1214": {"name": "GJ 1214", "status": "confirmed"},
    "kepler10": {"name": "Kepler-10", "status": "confirmed"},
    "toi999": {"name": "TOI-999", "status": "candidate"},
    "toi1000": {"name": "TOI-1000", "status": "candidate"},
    "unplaced": {"name": "WASP-1000", "status": "confirmed"},
}
POSITIONS = {"wasp19": (148.4167672, -45.6591078), "wasp4": (353.5629149, -42.0617794), "hatp1": (344.4, 38.7),
             "gj1214": (258.8313991, 4.9606795), "kepler10": (285.68, 50.24), "toi999": (10.0, -20.0), "toi1000": (11.0, -21.0)}


def rows(name):
    return json.loads((FIXTURES / name).read_text())[1:]


class FakeClient:
    def __init__(self, test):
        self.test, self.calls = test, []
        self.found = {}
        self.nights = {("ct09m", "ccd_imager", "2018-01-06"): rows("night-ct09m-2018-01-06.json"),
                       ("soar", "soi", "2008-08-22"): rows("night-soi-2008-08-22.json")}
        self.headers = json.loads((FIXTURES / "headers-soi-563.json").read_text())
        self.error = None

    def _call(self, item):
        self.test.assert_reserved()
        self.calls.append(item)
        if self.error:
            raise self.error

    def position_search(self, ra, dec, radius):
        key = next(key for key, value in POSITIONS.items() if value == (ra, dec))
        self._call(("host", key))
        self.test.assertEqual(radius, .05)
        return copy.deepcopy(self.found.get(key, [])), False

    def night_rows(self, telescope, instrument, night):
        self._call(("night", telescope, instrument, night))
        return copy.deepcopy(self.nights[(telescope, instrument, night)])

    def header(self, md5):
        self._call(("header", md5))
        return self.headers


def position_rows(night_rows):
    return [{**row, "obs_type": "object"} for row in night_rows if row["obs_type"] == "object"]


class RecentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "noirlab-index.json"
        self.catalog = patch("app.noirlab_recent.catalog", return_value=({}, HOSTS, {}))
        self.catalog.start()
        self.client = FakeClient(self)
        self.index = self.make()

    def tearDown(self):
        self.index.close()
        self.catalog.stop()
        self.directory.cleanup()

    def make(self):
        return RecentTargets(self.path, self.client, lambda: POSITIONS)

    previous = None

    def assert_reserved(self):
        """requests counted and saved before sending"""
        saved = json.loads(self.path.read_text())["requests"]
        self.assertTrue(saved)
        self.assertNotEqual(saved, self.previous)
        self.previous = saved

    def listing(self, now=NOW):
        with patch("app.noirlab_recent.time.time", return_value=now):
            return self.index.listing(background=False)

    def drain(self, now=NOW, limit=100):
        steps = 0
        while self.index.step(now) and steps < limit:
            steps += 1
        return steps

    def test_confirmed_survey_hosts_first_then_confirmed_then_candidates(self):
        self.drain()
        self.assertEqual([call[1] for call in self.client.calls],
                         ["hatp1", "wasp19", "wasp4", "gj1214", "toi1000", "toi999"])
        #kepler-10 too far north wasp-1000 no position
        listing = self.listing()
        self.assertEqual((listing["catalogue_hosts"], listing["searched_hosts"]), (6, 6))
        self.assertFalse(listing["updating"])
        self.assertIsNone(listing["unavailable_reason"])
        self.assertIs(listing["truncated"], False)

    def test_host_nights_are_listed_and_runs_cached_without_download_links(self):
        self.client.found["wasp19"] = position_rows(self.client.nights[("ct09m", "ccd_imager", "2018-01-06")])
        self.drain()
        self.assertIn(("night", "ct09m", "ccd_imager", "2018-01-06"), self.client.calls)
        #night listed right after host search
        self.assertEqual(self.client.calls[2], ("night", "ct09m", "ccd_imager", "2018-01-06"))
        runs = self.listing()["runs"]
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual((run["host"], run["night"], run["frames"], run["filter"]), ("WASP-19", "2018-01-06", 14, "Cousins R"))
        self.assertIsNone(run["import_error"])
        self.assertEqual(run["calibration"], {"bias": 7, "dark": 0, "flat": 5})
        for key in ("files", "science_files", "science_md5"):
            self.assertNotIn(key, run)
        self.assertLessEqual(set(run), set(noirlab_recent.FIELDS))
        self.assertNotIn("retrieve", self.path.read_text())

    def test_soi_sequences_get_their_layout_from_one_header(self):
        self.client.found["wasp4"] = position_rows(self.client.nights[("soar", "soi", "2008-08-22")])
        self.index.step(NOW)  #hat-p-1 test host
        self.index.step(NOW)  #wasp-19 test host
        self.index.step(NOW)  #wasp-4 test host
        self.index.step(NOW)  #the soi night
        run = self.listing()["runs"][0]
        self.assertEqual((run["host"], run["layout"], run["screened"]), ("WASP-4", "", False))
        self.index.step(NOW)
        self.assertEqual(self.client.calls[-1][0], "header")
        run = self.listing()["runs"][0]
        self.assertEqual((run["layout"], run["screened"], run["import_error"]), ("soi-563", True, None))

    def test_every_unscreened_sequence_of_a_night_is_screened(self):
        soi = self.client.nights[("soar", "soi", "2008-08-22")]
        target = [row for row in soi if row["obs_type"] == "object" and row["OBJECT"] == "science_wasp"]
        exposure = max(row["EXPTIME"] for row in target)
        copies = [{**row, "md5sum": row["md5sum"][::-1], "OBJECT": "science_wasp2"} for row in target if row["EXPTIME"] == exposure]
        self.client.nights[("soar", "soi", "2008-08-22")] = soi + copies
        self.client.found["wasp4"] = position_rows(soi + copies)
        self.drain()
        runs = self.listing()["runs"]
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(run["screened"] and run["layout"] == "soi-563" for run in runs))
        self.assertEqual(sum(call[0] == "header" for call in self.client.calls), 2)

    def test_readout_update_refreshes_only_blocked_nights_once_within_budget(self):
        self.client.found["wasp19"] = position_rows(self.client.nights[("ct09m", "ccd_imager", "2018-01-06")])
        self.client.found["wasp4"] = position_rows(self.client.nights[("soar", "soi", "2008-08-22")])
        self.drain()
        state = json.loads(self.path.read_text())
        del state["geometry_revision"]
        run = state["nights"]["soar/soi/2008-08-22"]["runs"][0]
        run.update(layout=None, import_error=noirlab.GEOMETRY_ERROR)
        self.path.write_text(json.dumps(state))
        self.client.calls.clear()
        self.index = self.make()
        with patch.object(noirlab_recent, "DAILY_REQUESTS", len(state["requests"])):
            self.assertFalse(self.index.step(NOW + 1))
            self.assertIn(run, self.listing(NOW + 1)["runs"])
        self.assertEqual(self.drain(NOW + 2), 2)
        self.assertEqual([call[0] for call in self.client.calls], ["night", "header"])
        self.assertTrue(all(r["import_error"] is None for r in self.listing()["runs"]))
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["hosts"], state["hosts"])
        self.assertEqual(len(saved["requests"]), len(state["requests"]) + 2)
        saved["nights"]["soar/soi/2008-08-22"]["runs"][0].update(run)
        self.path.write_text(json.dumps(saved))
        self.assertFalse(self.make().step(NOW + 3))

    def test_requests_are_reserved_before_sending_and_capped_per_day(self):
        with patch.object(noirlab_recent, "DAILY_REQUESTS", 2):
            self.assertTrue(self.index.step(NOW))
            self.assertTrue(self.index.step(NOW + 1))
            self.assertFalse(self.index.step(NOW + 2))
            listing = self.listing(NOW + 2)
            self.assertEqual(listing["next_search_at"], NOW + 86400)
            self.assertEqual(listing["searched_hosts"], 2)
            restarted = self.make()
            self.assertFalse(restarted.step(NOW + 3))  #saved budget survives restart
            self.assertTrue(restarted.step(NOW + 86401))

    def test_pointing_recheck_reuses_only_unchanged_soi_file_sets(self):
        rows = self.client.nights[("soar", "soi", "2008-08-22")]
        self.client.found["wasp4"] = position_rows(rows)
        self.drain()
        original, = self.listing()["runs"]
        for changed in (False, True):
            state = json.loads(self.path.read_text())
            state["geometry_revision"] = 1
            self.path.write_text(json.dumps(state))
            if changed:
                target = next(r for r in rows if r.get("OBJECT") == original["target"] and r.get("EXPTIME") == original["exposure"])
                target.update(ra_center=50., dec_center=-5.)
            self.client.calls.clear()
            self.index = self.make()
            self.drain(NOW + 5)
            self.assertEqual([call[0] for call in self.client.calls], ["night", "header"] if changed else ["night"])
            current, = self.listing()["runs"]
            self.assertEqual(current["frames"], original["frames"] - int(changed))
            self.assertEqual(current["layout"], "soi-563")
            self.assertEqual(current["id"] == original["id"], not changed)

    def test_blocked_readouts_are_checked_before_routine_rechecks(self):
        for host, key in zip(("wasp19", "wasp4"), self.client.nights):
            self.client.found[host] = position_rows(self.client.nights[key])
        self.drain()
        state = json.loads(self.path.read_text())
        for item in state["nights"].values():
            item["checked"] = 0
        state["nights"]["soar/soi/2008-08-22"]["runs"][0].update(layout=None, import_error=noirlab.GEOMETRY_ERROR)
        self.path.write_text(json.dumps(state))
        self.client.calls.clear()
        self.index = self.make()
        self.assertEqual(self.drain(NOW + 10), 3)
        self.assertEqual([c[1] if c[0] == "night" else c[0] for c in self.client.calls], ["soar", "header", "ct09m"])

    def test_archive_outages_pause_the_index(self):
        self.client.error = noirlab.ArchiveUnavailable("NOIRLab's archive is unavailable. Try again later.")
        self.assertTrue(self.index.step(NOW))
        self.assertFalse(self.index.step(NOW + 60))
        listing = self.listing(NOW + 60)
        self.assertEqual(listing["unavailable_reason"], "NOIRLab's archive is unavailable. Try again later.")
        self.assertEqual(listing["next_search_at"], NOW + 3600)
        self.assertEqual(listing["searched_hosts"], 0)
        self.client.error = None
        self.assertTrue(self.index.step(NOW + 3601))
        self.assertEqual(self.client.calls[-1], ("host", "hatp1"))

    def test_one_slow_night_retains_matches_and_allows_other_nights(self):
        for host, key in zip(("wasp19", "wasp4"), self.client.nights):
            self.client.found[host] = position_rows(self.client.nights[key])
        self.drain()
        before = self.listing()["runs"]
        state = json.loads(self.path.read_text())
        for item in state["nights"].values():
            item["checked"] = 0
        self.path.write_text(json.dumps(state))
        self.index = self.make()
        self.client.calls.clear()
        self.client.error = noirlab.ArchiveReadTimeout("slow")
        self.assertTrue(self.index.step(NOW))
        self.assertEqual(self.listing()["runs"], before)
        self.assertIsNone(self.listing()["unavailable_reason"])
        self.client.error = None
        self.index = self.make()
        self.assertEqual(self.drain(NOW + 70), 1)
        self.assertEqual(self.client.calls[1][1], "soar")
        self.assertEqual(self.listing(NOW + 70)["next_search_at"], NOW + 120)
        self.assertEqual(self.drain(NOW + 120), 1)
        self.assertEqual(self.client.calls[-1], self.client.calls[0])
        self.assertEqual(self.listing(NOW + 121)["runs"], before)
        self.assertEqual(len(json.loads(self.path.read_text())["requests"]), len(state["requests"]) + 3)

    def test_repeated_header_timeouts_pause_even_after_restart(self):
        self.client.found["wasp4"] = position_rows(self.client.nights[("soar", "soi", "2008-08-22")])
        for _ in range(4):
            self.assertTrue(self.index.step(NOW))
        self.client.error = noirlab.ArchiveReadTimeout("slow")
        self.assertTrue(self.index.step(NOW))
        self.assertEqual(self.client.calls[-1][0], "header")
        self.assertIsNone(self.listing()["unavailable_reason"])
        self.index = self.make()
        self.assertTrue(self.index.step(NOW + 120))
        self.assertEqual(self.client.calls[-1], self.client.calls[-2])
        self.assertEqual(self.listing(NOW + 121)["unavailable_reason"], "slow")
        self.assertFalse(self.index.step(NOW + 3719))
        self.client.error = None
        self.assertTrue(self.index.step(NOW + 3720))
        self.assertEqual(self.listing(NOW + 3720)["runs"][0]["layout"], "soi-563")
        self.assertIsNone(self.listing(NOW + 3720)["unavailable_reason"])

    def test_other_failures_skip_one_host_for_an_hour(self):
        self.client.error = ValueError("unexpected")
        self.index.step(NOW)
        self.client.error = None
        self.index.step(NOW + 1)
        self.assertEqual([call[1] for call in self.client.calls], ["hatp1", "wasp19"])
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["hosts"]["hatp1"]["error"], "Could not refresh NOIRLab. Saved observations are still available.")

    def test_hosts_and_nights_are_searched_again_after_thirty_days(self):
        self.client.found["wasp19"] = position_rows(self.client.nights[("ct09m", "ccd_imager", "2018-01-06")])
        self.drain()
        count = len(self.client.calls)
        self.assertFalse(self.index.step(NOW + 29 * 86400))
        self.assertTrue(self.index.step(NOW + 31 * 86400))
        self.assertEqual(len(self.client.calls), count + 1)
        self.assertEqual(self.client.calls[-1][0], "host")

    def test_state_is_saved_atomically_and_checked_on_load(self):
        self.drain()
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["version"], noirlab_recent.VERSION)
        self.assertFalse(self.path.with_suffix(".tmp").exists())
        self.assertEqual(self.make().listing(background=False)["searched_hosts"], 6)
        self.path.write_text(json.dumps({**saved, "version": 99}))
        with self.assertRaisesRegex(ValueError, "maintenance"):
            self.make().listing(background=False)
        with patch.object(noirlab_recent, "MAX_BYTES", 10):
            self.path.write_text(json.dumps(saved))
            with self.assertRaisesRegex(ValueError, "maintenance"):
                self.make().listing(background=False)

    def test_listing_starts_one_background_thread_and_close_stops_it(self):
        with patch("app.noirlab_recent.refresh_positions") as refresh:
            listing = self.index.listing()
            thread = self.index.thread
            self.assertTrue(thread.is_alive())
            self.index.listing()
            self.assertIs(self.index.thread, thread)
            self.index.close()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            refresh.assert_called_once_with()
        self.assertEqual(set(listing), {"runs", "truncated", "updating", "catalogue_hosts", "searched_hosts", "next_search_at",
                                        "unavailable_reason"})
        self.assertEqual((noirlab_recent.listing, noirlab_recent.close),
                         (noirlab_recent.recent_targets.listing, noirlab_recent.recent_targets.close))


if __name__ == "__main__":
    unittest.main()
