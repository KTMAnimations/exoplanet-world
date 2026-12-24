import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app import eso, eso_recent
from app.eso_recent import DAILY_REQUESTS, MAX_INDEX, REBUILD, RECHECK, RecentSequences, matches, public_run
from test_eso import NOW, SCIENCE_ROWS, rows

LISTED = {"id", "provider", "target", "host", "host_status", "status", "night", "telescope", "site", "camera", "filter",
          "exposure", "dataset_scope", "frames", "darks", "calibrated", "start", "end", "span_minutes", "airmass_min",
          "airmass_max", "seeing", "programme", "import_error", "query"}


def records(extra_rows=()):
    return [{**run, "object": label} for label, run in eso._group([*SCIENCE_ROWS, *extra_rows], now=NOW, files=False)]


class Client:
    """The two archive calls the index makes, with no network."""
    def __init__(self, saved=None):
        self.saved = records() if saved is None else saved
        self.rebuilds, self.screened, self.missing, self.failure = 0, [], set(), None

    def index_runs(self, *, now=None):
        self.rebuilds += 1
        if self.failure:
            raise self.failure
        return [dict(record) for record in self.saved], 180_375

    def calibration_for(self, run, *, now=None):
        self.screened.append(run["id"])
        if self.failure:
            raise self.failure
        if run["host"] in self.missing:
            raise ValueError(eso.MISSING_CALIBRATION)
        return []


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "eso-index.json"
        self.client = Client()
        self.index = RecentSequences(self.path, self.client)
        self.now = time.time()

    def listing(self):
        return self.index.listing(background=False)

    def test_the_full_archive_query_runs_at_most_once_a_day(self):
        self.assertTrue(self.index.step(self.now))
        self.assertEqual(self.client.rebuilds, 1)
        for offset in (10, 20, 30):
            self.index.step(self.now + offset)
        self.assertEqual(self.client.rebuilds, 1)
        self.index.step(self.now + REBUILD + 1)
        self.assertEqual(self.client.rebuilds, 2)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["scanned_frames"], 180_375)
        self.assertFalse(self.path.with_suffix(".tmp").exists())
        self.assertNotIn("files", self.path.read_text())

    def test_listing_contains_metadata_only_and_survives_a_restart(self):
        self.index.step(self.now)
        result = self.listing()
        self.assertEqual(sorted(run["target"] for run in result["runs"]), ["WASP-157", "WASP-163"])
        run = next(run for run in result["runs"] if run["host"] == "WASP-163")
        self.assertEqual(set(run), LISTED)
        self.assertEqual(run["query"], {"target": "WASP-163", "night": "2021-07-06", "instrument": "SPECULOOS3"})
        self.assertEqual((result["truncated"], result["indexed_frames"], result["scanned_frames"], result["screened_sequences"]),
                         (False, 26, 180_375, 0))
        self.assertEqual(result["matched_hosts"], 2)
        self.assertGreater(result["catalogue_hosts"], 1000)
        self.assertIsNotNone(result["fetched_at"])
        self.assertIsNone(result["unavailable_reason"])
        restarted = RecentSequences(self.path, Client(saved=[])).listing(background=False)
        self.assertEqual(restarted["runs"], result["runs"])

    def test_calibration_screening_records_verdicts_and_unscreened_runs_have_none(self):
        self.client.missing = {"WASP-157"}
        self.index.step(self.now)
        self.assertTrue(all("calibration_error" not in run for run in self.listing()["runs"]))
        self.index.step(self.now + 10)
        self.index.step(self.now + 20)
        self.assertFalse(self.index.step(self.now + 30))  # Nothing left to screen.
        runs = {run["host"]: run for run in self.listing()["runs"]}
        self.assertEqual(self.client.screened, [runs["WASP-157"]["id"], runs["WASP-163"]["id"]])  # Newest night first.
        self.assertEqual((runs["WASP-157"]["calibration_error"], runs["WASP-157"]["import_error"]),
                         (eso.MISSING_CALIBRATION, eso.MISSING_CALIBRATION))
        self.assertEqual((runs["WASP-163"]["calibration_error"], runs["WASP-163"]["import_error"]), (None, None))
        self.assertEqual(self.listing()["screened_sequences"], 2)
        # A missing verdict is checked again after a month; a complete one is kept.
        self.index.step(self.now + RECHECK + 40)
        self.index.step(self.now + RECHECK + 50)
        self.assertEqual(self.client.screened[2:], [runs["WASP-157"]["id"]])
        # A rebuild keeps verdicts for unchanged sequences only.
        self.client.saved = [record for record in self.client.saved if record["id"] != runs["WASP-163"]["id"]]
        self.index.step(self.now + 2 * RECHECK)
        self.assertEqual(set(self.index.state["screens"]), {runs["WASP-157"]["id"]})

    def test_unverified_filters_are_listed_but_never_screened(self):
        self.client.saved = records([{**row, "filter_path": "Exo", "dp_id": row["dp_id"].replace("SPECU3", "SPECU2"),
                                      "instrument": "SPECULOOS2"} for row in rows()])
        self.index.step(self.now)
        while self.index.step(self.now + 10 + len(self.client.screened)):
            pass
        unverified = [run for run in self.listing()["runs"] if run["filter"] == "Exo"]
        self.assertEqual(len(unverified), 1)
        self.assertEqual(unverified[0]["import_error"], "This SPECULOOS filter is not verified yet.")
        self.assertNotIn(unverified[0]["id"], self.client.screened)

    def test_request_budget_and_outages_pause_the_index_and_keep_saved_rows(self):
        self.index.step(self.now)
        self.index.state["requests"] = [self.now] * DAILY_REQUESTS
        self.assertFalse(self.index.step(self.now + 1))
        result = self.listing()
        self.assertAlmostEqual(result["next_search_at"], self.now + 86400, delta=1)
        self.assertEqual(len(result["runs"]), 2)
        self.index.state["requests"] = []
        self.client.failure = eso.ArchiveUnavailable("ESO archive search is unavailable. Try again later.")
        self.assertTrue(self.index.step(self.now + 10))
        result = self.listing()
        self.assertEqual(result["unavailable_reason"], "ESO archive search is unavailable. Try again later.")
        self.assertEqual(len(result["runs"]), 2)
        self.assertFalse(self.index.step(self.now + 20))
        self.client.failure = None
        self.assertTrue(self.index.step(self.now + 10 + eso_recent.RETRY + 1))
        self.assertEqual(json.loads(self.path.read_text())["requests"][-1], self.now + 10 + eso_recent.RETRY + 1)

    def test_saved_rows_are_rechecked_against_the_catalogue_and_rules(self):
        record = next(r for r in records() if r["object"] == "CH_WASP-163")
        self.assertEqual(public_run(record)["host_status"], "confirmed")
        self.assertIsNone(public_run({**record, "object": "CH_WD138-332"}))
        self.assertIsNone(public_run({**record, "frames": 9}))
        self.assertEqual(public_run({**record, "filter": "Exo"})["import_error"], "This SPECULOOS filter is not verified yet.")
        self.assertIsNone(public_run({**record, "filter": "I+z"})["import_error"])
        self.assertEqual(public_run({**record, "object": "CH_WASP-163B"})["target"], "WASP-163 b")
        for change in ({"provider": "liverpool"}, {"id": "x"}, {"camera": "SPECULOOS9"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                public_run({**record, **change})
        unusual = {**eso.label_host("CH_WASP-163"), "target": "WASP-163/b"}
        with patch.object(eso_recent, "label_host", return_value=unusual):
            self.assertIsNone(public_run(record))

    def test_saved_index_limits_fail_closed(self):
        self.path.write_text(json.dumps({"version": 99, "runs": [], "screens": {}, "requests": []}))
        with self.assertRaisesRegex(ValueError, "needs maintenance"):
            RecentSequences(self.path, self.client).listing(background=False)
        self.path.write_bytes(b" " * (MAX_INDEX + 1))
        with self.assertRaisesRegex(ValueError, "needs maintenance"):
            RecentSequences(self.path, self.client).listing(background=False)

    def test_background_thread_starts_lazily_and_stops_on_close(self):
        index = RecentSequences(self.path, self.client)
        self.assertIsNone(index.thread)
        result = index.listing()
        self.assertTrue(index.thread.is_alive())
        self.assertIn("updating", result)
        index.close()
        index.thread.join(timeout=5)
        self.assertFalse(index.thread.is_alive())

    def test_search_by_host_alias_planet_and_night(self):
        self.index.step(self.now)
        runs = self.listing()["runs"]
        for text, hosts in (("WASP-163", {"WASP-163"}), ("wasp163", {"WASP-163"}), ("WASP-163 b", {"WASP-163"}),
                            ("157", {"WASP-157"}), ("", {"WASP-157", "WASP-163"}), ("HATS-24", set())):
            with self.subTest(text=text):
                self.assertEqual({run["host"] for run in runs if matches(run, text)}, hosts)
        self.assertEqual({run["host"] for run in runs if matches(run, None, "2021-07-07")}, {"WASP-157"})
        with patch.object(eso_recent, "index", self.index):
            self.assertEqual([run["host"] for run in eso_recent.search("WASP-163", "2021-07-06", background=False)["runs"]],
                             ["WASP-163"])
            self.assertEqual([run["host"] for run in eso.archive.listing("WASP-157", background=False)["runs"]], ["WASP-157"])
            with self.assertRaises(ValueError):
                eso_recent.search("WASP-163", "2021-7-6", background=False)


if __name__ == "__main__":
    unittest.main()
