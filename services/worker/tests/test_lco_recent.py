from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.lco import frame_record, query, target_key
from app.lco_host_catalog import build_catalog, catalog, host_key, source_names
from app.lco_recent import DAILY_REQUESTS, RecentTargets, target_record
from test_lco import raw_frame


class LcoRecentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "index.json"

    def archive(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf")  # Tests explicitly run background work.
        archive.samples = {prefix: time.time() for prefix in __import__("app.lco_recent", fromlist=["RECENT_PREFIXES"]).RECENT_PREFIXES}
        return archive

    def test_catalog_includes_candidates_but_excludes_rejected_dispositions(self):
        confirmed = [{"hostname": "WASP-47", "pl_name": "WASP-47 b", "tic_id": "TIC 100"}]
        tois = [{"toi": f"{number}.01", "toipfx": number, "tid": tid, "tfopwg_disp": disposition}
                for number, tid, disposition in [(1, 100, "KP"), (2, 200, "PC"), (3, 300, "APC"),
                                                   (4, 400, "CP"), (5, 500, "FP"), (6, 600, "FA")]]
        hosts = build_catalog(confirmed, tois)
        by_name = {host["name"]: host for host in hosts}
        self.assertEqual(set(by_name), {"WASP-47", "TOI-2", "TOI-3", "TOI-4"})
        self.assertIn("TOI-1.01", by_name["WASP-47"]["aliases"])
        self.assertEqual(by_name["TOI-2"]["status"], "candidate")
        self.assertEqual(by_name["TOI-4"]["status"], "confirmed")

    def test_ambiguous_tic_does_not_merge_distinct_hosts(self):
        rows = [{"hostname": name, "pl_name": name + " b", "tic_id": "TIC 100"} for name in ["WASP-47", "WASP-48"]]
        hosts = build_catalog(rows, [{"toi": "1.01", "toipfx": 1, "tid": 100, "tfopwg_disp": "PC"}])
        self.assertEqual(len(hosts), 3)

    def test_public_metadata_and_candidate_identity_are_validated(self):
        target = target_record(raw_frame())
        self.assertEqual(target["target"], "HAT-P-32")
        self.assertEqual(target["status"], "confirmed")
        for change in [{"target_name": "HAT-P-320"}, {"target_name": "TV Cam"},
                       {"public_date": "2099-01-01T00:00:00Z"}, {"reduction_level": 0},
                       {"configuration_type": "SPECTRUM"}]:
            self.assertIsNone(target_record(raw_frame(**change)), change)
        data, hosts, _ = catalog()
        candidate = next(entry for entry in hosts.values() if entry["status"] == "candidate")
        raw = raw_frame(target_name=candidate["name"] + ".01")
        self.assertEqual(target_record(raw)["target"], candidate["name"])
        self.assertIsNotNone(frame_record(raw, query(candidate["name"])))
        self.assertNotIn("X-Amz", json.dumps(target))
        self.assertNotIn("filename", target)
        self.assertEqual(target_key("TOI-123.01"), target_key("TOI-123"))

    def test_signed_identifiers_are_not_collapsed_by_formatting(self):
        entry = {"name": "OGLE-2018-BLG-0740", "aliases": ["OGLE-2018-BLG-0740"]}
        self.assertNotEqual(host_key("2MASS J123456-123456"), host_key("2MASS J123456123456"))
        for name in source_names(entry):
            self.assertEqual(host_key(name), host_key(entry["name"]))

    def test_all_matches_survive_restart_without_a_32_host_cap(self):
        archive = self.archive()
        _, hosts, _ = catalog()
        names = [entry["name"] for entry in hosts.values()][:45]
        frames = [frame_record(raw_frame(target_name=name, observation_date=f"2020-11-{i % 28 + 1:02}T05:00:00Z"),
                               query(name)) for i, name in enumerate(names)]
        archive.observe(frames)
        result = archive.listing()
        self.assertEqual(len(result["targets"]), 45)
        self.assertEqual(result["targets"], sorted(result["targets"], key=lambda row: (row["observed_at"], row["target"]), reverse=True))
        self.assertTrue(result["partial"])
        reloaded = self.archive().listing()
        self.assertEqual(reloaded["targets"], result["targets"])
        self.assertEqual(reloaded["fetched_at"], result["fetched_at"])

    def test_exact_lookup_finds_old_data_and_persists_allowance_before_request(self):
        archive = self.archive()
        archive.listing()
        key = host_key("WASP-47")
        def lookup(**kwargs):
            params = kwargs["params"]
            self.assertEqual(params["target_name_exact"], "WASP-47")
            self.assertNotIn("target_name", params)
            self.assertEqual(params["public"], "true")
            self.assertEqual(params["limit"], 1)
            self.assertEqual(json.loads(self.path.read_text())["used"], 1)
            return {"results": [raw_frame(target_name="WASP-47", observation_date="2018-09-03T05:00:00Z")]}
        with patch("app.lco_recent.api_json", side_effect=lookup):
            result = archive._lookup(key)
        self.assertEqual(result[1]["record"]["observed_at"], "2018-09-03T05:00:00+00:00")
        self.assertEqual(self.archive().listing()["request_budget_remaining"], DAILY_REQUESTS - 1)

    def test_daily_budget_cannot_be_reset_by_refresh_or_restart(self):
        archive = self.archive()
        archive.listing()
        archive.requests = [time.time()] * DAILY_REQUESTS
        archive._budget()
        archive._save()
        with patch("app.lco_recent.Thread") as thread:
            self.assertEqual(archive.listing(refresh=True)["request_budget_remaining"], 0)
            self.assertEqual(self.archive().listing(refresh=True)["request_budget_remaining"], 0)
            thread.assert_not_called()
        archive.requests = [time.time() - 86401] * DAILY_REQUESTS
        self.assertEqual(archive._budget(), DAILY_REQUESTS)

    def test_negative_names_advance_without_claiming_host_is_fully_checked(self):
        archive = self.archive()
        archive.listing()
        key = host_key("WASP-47")
        with patch("app.lco_recent.source_names", return_value=["WASP-47", "WASP47"]), \
             patch("app.lco_recent.api_json", return_value={"results": []}):
            _, item = archive._lookup(key)
            self.assertFalse(item["complete"])
            archive.entries[key] = item
            _, item = archive._lookup(key)
            self.assertTrue(item["complete"])

    def test_outage_preserves_matches_and_cools_down(self):
        archive = self.archive()
        archive.observe([frame_record(raw_frame(), query("HAT-P-32"))])
        before = archive.listing()["targets"]
        with patch("app.lco_recent.refresh_catalog"), patch("app.lco_recent.api_json", side_effect=ValueError("offline")), \
             patch.object(archive.stop, "wait", return_value=False):
            archive._update()
        result = archive.listing()
        self.assertTrue(result["stale"])
        self.assertEqual(result["targets"], before)
        self.assertIn("saved matches", result["notice"])
        self.assertGreater(archive.next_refresh, time.monotonic())
        self.assertIsNone(archive.thread)

    def test_normal_search_wins_over_inflight_negative_background_lookup(self):
        archive = self.archive()
        archive.listing()
        key = host_key("HAT-P-32")
        data, hosts, aliases = catalog()
        small = (data, {key: hosts[key]}, aliases)
        def lookup(**kwargs):
            archive.observe([frame_record(raw_frame(), query("HAT-P-32"))])
            return {"results": []}
        with patch("app.lco_recent.catalog", return_value=small), patch("app.lco_recent.source_names", return_value=["HAT-P-32"]), \
             patch("app.lco_recent.refresh_catalog"), patch("app.lco_recent.api_json", side_effect=lookup):
            archive._update()
        self.assertEqual(len(archive.listing()["targets"]), 1)

    def test_recent_samples_add_all_valid_matches_without_evicting_old_hosts(self):
        archive = self.archive()
        archive.observe([frame_record(raw_frame(target_name="WASP-47"), query("WASP-47"))])
        archive.samples = {}
        with patch("app.lco_recent.RECENT_PREFIXES", ("HAT",)), \
             patch("app.lco_recent.api_json", return_value={"results": [raw_frame(), raw_frame(target_name="HAT-P-320")]}) as api:
            archive._explore_recent()
        self.assertEqual({row["target"] for row in archive.listing()["targets"]}, {"WASP-47", "HAT-P-32"})
        self.assertEqual(api.call_args.kwargs["params"]["limit"], 100)
        self.assertEqual(archive.used, 1)
        with patch("app.lco_recent.RECENT_PREFIXES", ("HAT",)), patch("app.lco_recent.api_json") as api:
            archive._explore_recent()
            api.assert_not_called()

    def test_listing_returns_immediately_and_coalesces_concurrent_refreshes(self):
        archive = self.archive()
        with patch("app.lco_recent.Thread") as thread:
            first = archive.listing(refresh=True)
            second = archive.listing(refresh=True)
            self.assertTrue(first["refreshing"])
            self.assertTrue(second["refreshing"])
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
