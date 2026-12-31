from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.lco import frame_record, group_runs, query, target_key
from app.lco_host_catalog import archive_host, archive_target, build_catalog, catalog, host_key, source_names
from app.lco_credentials import ANONYMOUS_DAILY_REQUESTS as DAILY_REQUESTS
from app.lco_recent import RecentTargets, target_record, public_run
from app import lco_discovery
from test_lco import raw_frame


class LcoRecentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "index.json"

    def archive(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf")  #tests run background work explicitly
        archive._enqueue = lambda *args, **kwargs: None
        archive._count_sequences = lambda *args, **kwargs: False
        archive._schedule_history = lambda *args, **kwargs: None
        archive._browse_history = lambda *args, **kwargs: False
        archive._browse_archive = lambda *args, **kwargs: False
        archive.samples = {prefix: time.time() for prefix in __import__("app.lco_recent", fromlist=["RECENT_PREFIXES"]).RECENT_PREFIXES}
        return archive

    def populated_archive(self):
        archive = self.archive()
        archive._load()
        frames = [frame_record(raw_frame(i + 1), query("HAT-P-32")) for i in range(5)]
        run = group_runs(frames)[0]
        search = query(run["target"], run["night"], run["night"], camera=run["camera"],
                       filter=run["filter"], site=run["site"], telescope_id=frames[0]["telescope_id"])
        archive.sequences = {"fixture": {"query": search, "checked": time.time(), "runs": [
            {**run, "id": f"{i:064x}", "frames": 5 + i} for i in range(40)]}}
        return archive

    def test_encoded_listing_is_the_same_listing_as_json_text(self):
        from fastapi.encoders import jsonable_encoder
        archive = self.populated_archive()
        for filters in ({}, {"view": "sessions", "limit": 50000, "minimum_frames": 20}, {"ids": [f"{3:064x}", f"{9:064x}"]}):
            with patch("app.lco_recent.time.time", return_value=1_800_000_000):
                plain, text = archive.listing(**filters, cached_only=True), archive.listing(**filters, cached_only=True, encoded=True)
            self.assertIsInstance(text, str)
            #what the framework would send
            self.assertEqual(json.loads(text), jsonable_encoder(plain))
        #listing comes from index rows
        before = json.dumps(archive.sequences, sort_keys=True)
        archive.listing(view="sessions", limit=50000, cached_only=True, encoded=True)
        self.assertEqual(json.dumps(archive.sequences, sort_keys=True), before)

    def test_filtered_pages_keep_full_counts_and_requested_history_ids(self):
        archive = self.populated_archive()
        full = archive.listing()["runs"]
        page = archive.listing(limit=12, status="confirmed", minimum_frames=20, search="hat p32")
        expected = [run for run in full if run["frames"] >= 20]
        self.assertEqual(page["runs"], expected[:12])
        self.assertEqual(page["matching_datasets"], len(expected))
        self.assertEqual(page["matching_hosts"], 1)
        self.assertEqual(page["targets"], [])
        sessions = archive.listing(view="sessions", limit=1, status="confirmed", minimum_frames=20, search="hat p32")
        self.assertEqual(sessions["runs"], expected)
        self.assertEqual(sessions["targets"], [])
        self.assertEqual(archive.listing(limit=36, minimum_frames=20)["runs"], expected)
        self.assertEqual(archive.listing(limit=12, status="candidate")["matching_datasets"], 0)
        bounded = [run for run in full if 25 <= run["frames"] <= 30]
        page = archive.listing(limit=2, minimum_frames=25, maximum_frames=30)
        self.assertEqual(page["runs"], bounded[:2])
        self.assertEqual(page["matching_datasets"], 6)
        self.assertEqual(archive.listing(limit=1, view="sessions", minimum_frames=25, maximum_frames=30)["runs"], bounded)
        self.assertEqual(archive.listing(limit=1, minimum_frames=25, maximum_frames=24)["matching_datasets"], 0)
        ids = [full[1]["id"], full[35]["id"]]
        checked = archive.listing(ids=ids)
        self.assertEqual([run["id"] for run in checked["runs"]], ids)
        self.assertEqual(checked["targets"], [])
        for invalid in [{"limit": 0}, {"limit": 50001}, {"status": "invalid"}, {"ids": ["bad"]}, {"minimum_frames": 4}]:
            with self.assertRaises(ValueError):
                archive.listing(**invalid)

    def test_reused_validation_expires_on_sequence_and_catalog_changes(self):
        archive = self.populated_archive()
        with patch("app.lco_recent.public_run", wraps=public_run) as validate:
            first = archive.listing(limit=12)
            self.assertEqual(validate.call_count, 40)
            first["runs"][0]["frames"] = 9999
            second = archive.listing(limit=12)
            self.assertNotEqual(second["runs"][0]["frames"], 9999)
            self.assertEqual(validate.call_count, 40)
            data, hosts, aliases = catalog()
            with patch("app.lco_recent.catalog", return_value=(dict(data), hosts, aliases)):
                archive.listing(limit=12)
            self.assertEqual(validate.call_count, 80)
            state = archive.sequences["fixture"]
            state.update(runs=[{**state["runs"][0], "incomplete": True}], checked=time.time())
            self.assertEqual(archive.listing(limit=12)["runs"], [])
            state.update(runs=None, checked=0, retry_after=float("inf"))
            self.assertEqual(archive.listing(limit=12)["runs"], [])

    def test_restore_reuses_target_labels_without_skipping_any_run_checks(self):
        original = self.populated_archive()
        item = original.sequences["fixture"]
        runs = item["runs"]
        runs[0]["frames"] = 4
        runs[1]["incomplete"] = True
        runs[2]["camera"] = "other"
        runs[3]["filter"] = "R"
        runs[4]["night"] = "2024-01-01"
        runs[5]["target"] = "not in the catalog"
        runs[6]["calibrated"] = False
        expected = [value for run in runs if (value := public_run(run, item["query"], item["checked"])) is not None]
        self.assertEqual(len(expected), 33)
        original._save()
        restored = self.archive()
        with patch("app.lco_recent.archive_target", wraps=archive_target) as identify:
            restored._load()
            identify.assert_called_once_with(runs[0]["target"])
        saved = next(iter(restored.sequences.values()))
        self.assertEqual(saved["runs"], expected)
        self.assertIsNot(saved["query"], saved["runs"][0]["query"])
        data, _, aliases = catalog()
        with patch("app.lco_recent.catalog", return_value=(dict(data), {}, aliases)):
            self.assertEqual(restored.listing(cached_only=True)["runs"], [])
        self.assertEqual(len(restored.listing(cached_only=True)["runs"]), 33)

    def test_index_larger_than_16_mib_preserves_progress_and_allowance_after_restart(self):
        archive = self.archive()
        archive._load()
        key = next(iter(catalog()[1]))
        archive.entries[key] = {"checked": time.time(), "offset": 0, "record": None, "complete": True}
        archive.requests = [time.time()] * 25
        archive._save()
        saved = json.loads(self.path.read_text())
        saved["padding"] = " " * (16 * 1024 * 1024)
        self.path.write_text(json.dumps(saved))
        self.assertGreater(self.path.stat().st_size, 16 * 1024 * 1024)
        reloaded = self.archive()
        result = reloaded.listing()
        self.assertEqual(result["checked_hosts"], 1)
        self.assertEqual(result["complete_hosts"], 1)
        self.assertEqual(reloaded.entries, archive.entries)
        self.assertEqual(reloaded.requests, archive.requests)
        reloaded._save()
        self.assertEqual(json.loads(self.path.read_text())["entries"], archive.entries)

    def test_unreadable_checkpoint_is_preserved_and_can_be_repaired_without_restart(self):
        for contents in ('{"version":1,"entries":', '{"version":99,"entries":{}}'):
            with self.subTest(contents=contents):
                self.path.write_text(contents)
                archive = self.archive()
                with self.assertRaisesRegex(ValueError, "progress has been preserved"):
                    archive.listing()
                self.assertIsNone(archive.thread)
                archive._save()
                self.assertEqual(self.path.read_text(), contents)
                with self.assertRaisesRegex(ValueError, "progress has been preserved"):
                    archive._reserve()
                self.assertEqual(self.path.read_text(), contents)
                self.path.write_text(json.dumps({"version":1,"entries":{}}))
                self.assertEqual(archive.listing()["checked_hosts"], 0)
                self.assertIsNone(archive.load_error)

    def test_memory_failure_loading_index_cannot_overwrite_checkpoint(self):
        original = '{"version":1,"entries":{}}'
        self.path.write_text(original)
        archive = self.archive()
        with patch("app.lco_recent.json.load", side_effect=MemoryError), self.assertLogs("app.lco_recent", level="WARNING"):
            with self.assertRaisesRegex(ValueError, "progress has been preserved"):
                archive.listing()
        archive._save()
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(archive.listing()["checked_hosts"], 0)

    def test_catalog_includes_candidates_but_excludes_rejected_dispositions(self):
        confirmed = [{"hostname": "WASP-47", "pl_name": "WASP-47 b", "tic_id": "TIC 100", "tran_flag": 1}]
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
        rows = [{"hostname": name, "pl_name": name + " b", "tic_id": "TIC 100", "tran_flag": 1} for name in ["WASP-47", "WASP-48"]]
        hosts = build_catalog(rows, [{"toi": "1.01", "toipfx": 1, "tid": 100, "tfopwg_disp": "PC"}])
        self.assertEqual(len(hosts), 3)

    def test_exact_candidate_in_confirmed_system_keeps_its_own_disposition(self):
        confirmed = [{"hostname": "WASP-47", "pl_name": "WASP-47 b", "tic_id": "TIC 100", "tran_flag": 1}]
        tois = [{"toi": f"1.{suffix}", "toipfx": 1, "tid": 100, "tfopwg_disp": status}
                for suffix, status in [("01", "KP"), ("02", "PC"), ("03", "APC"), ("04", "FP")]]
        hosts = {host_key(entry["name"]): entry for entry in build_catalog(confirmed, tois)}
        aliases = {host_key(alias): key for key, entry in hosts.items() for alias in entry["aliases"]}
        with patch("app.lco_host_catalog.catalog", return_value=({}, hosts, aliases)):
            for label in ("TOI-1.02", "toi_1.03", "TIC 100 (TOI 1.02)", "TOI 1.02 (TIC 100)"):
                self.assertEqual(archive_target(label), {"host": "WASP-47", "status": "candidate"}, label)
            for label in ("TOI-1.01", "WASP-47 b", "WASP47b"):
                self.assertEqual(archive_target(label)["status"], "confirmed", label)
            for label in ("TOI-1", "WASP-47", "TIC 100", "TOI-1.04", "TOI-1.99", "TIC 100.02"):
                self.assertEqual(archive_target(label), {"host": "WASP-47"}, label)
            self.assertEqual(archive_target("TIC 999 (TOI 1.02)"), {})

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

    def test_confirmed_hosts_require_at_least_one_transiting_planet(self):
        rows = [
            {"hostname": "HD 18143", "pl_name": "HD 18143 b", "tran_flag": 0},
            {"hostname": "HD 18143", "pl_name": "HD 18143 c", "tran_flag": 0},
            {"hostname": "WASP-47", "pl_name": "WASP-47 c", "tran_flag": 0},
            {"hostname": "WASP-47", "pl_name": "WASP-47 b", "tran_flag": 1},
        ]
        self.assertEqual([host["name"] for host in build_catalog(rows, [])], ["WASP-47"])
        with self.assertRaisesRegex(ValueError, "transit classification"):
            build_catalog([{"hostname": "WASP-47", "pl_name": "WASP-47 b"}], [])

    def test_legacy_catalog_cannot_restore_non_transiting_hosts(self):
        saved = {"version": 1, "retrieved": "2099-01-01", "hosts": [
            {"name": "HD 18143", "status": "confirmed", "aliases": ["HD 18143"]}]}
        self.path.write_text(json.dumps(saved))
        catalog.cache_clear()
        self.addCleanup(catalog.cache_clear)
        with patch("app.lco_host_catalog.catalog_path", return_value=self.path):
            self.assertIsNone(archive_host("HD 18143"))
            self.assertIsNotNone(archive_host("WASP-47"))

    def test_old_index_drops_non_transiting_hosts_and_pending_sequences(self):
        search = query("HD 18143", "2026-09-10", "2026-09-10", camera="sq33", filter="ip", site="tfn", telescope_id="0m4b")
        self.path.write_text(json.dumps({"version": 1, "entries": {
            host_key("HD 18143"): {"checked": time.time(), "offset": 0, "record": {
                "target": "HD 18143", "query": search}, "complete": True}},
            "sequences": {"old": {"query": search, "checked": 0, "runs": None}}}))
        archive = self.archive()
        result = archive.listing()
        self.assertEqual(result["targets"], [])
        self.assertEqual(result["runs"], [])
        self.assertEqual(result["pending_sequences"], 0)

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
            self.assertEqual(params["target_name_iexact"], "WASP-47")
            self.assertNotIn("target_name_exact", params)
            self.assertNotIn("target_name", params)
            self.assertEqual(params["public"], "true")
            self.assertEqual(params["limit"], 1)
            self.assertEqual(json.loads(self.path.read_text())["used"], 1)
            return {"results": [raw_frame(target_name="WASP-47", observation_date="2018-09-03T05:00:00Z")]}
        with patch("app.lco_recent.api_json", side_effect=lookup):
            result = archive._lookup(key)
        self.assertEqual(result[1]["record"]["observed_at"], "2018-09-03T05:00:00+00:00")
        self.assertEqual(self.archive().listing()["request_budget_remaining"], DAILY_REQUESTS - 1)

    def test_index_changes_write_at_most_once_a_minute_and_on_close(self):
        archive = self.archive()
        archive._load()
        with patch("app.lco_recent.SAVE_SECONDS", .5), patch.object(archive, "_save", wraps=archive._save) as save:
            for _ in range(3):
                with archive.lock:
                    archive._changed()
            self.assertEqual(save.call_count, 1)
            time.sleep(.8)
            self.assertEqual(save.call_count, 2)
            archive.requests = [time.time()] * 3
            with archive.lock:
                archive._changed()
            self.assertEqual(save.call_count, 2)
            archive.close()
            self.assertEqual(save.call_count, 3)
        self.assertEqual(len(json.loads(self.path.read_text())["request_times"]), 3)
        self.assertIsNone(archive.flush_timer)

    def test_repeated_search_does_not_overwrite_a_newer_shared_index(self):
        first, second = (frame_record(raw_frame(i), query("HAT-P-32")) for i in (1, 2))
        writer = RecentTargets(self.path)
        writer.observe([first])
        reader = RecentTargets(self.path)
        reader._load()
        writer.observe([second])
        writer.close()
        latest = self.path.read_bytes()
        with patch.object(reader, "_save", wraps=reader._save) as save:
            reader.observe([first, first])
            self.assertIsNone(reader.flush_timer)
            reader.close()
            save.assert_not_called()
        self.assertEqual(self.path.read_bytes(), latest)
        restored = RecentTargets(self.path)
        restored._load()
        self.assertEqual(next(iter(restored.sequences.values()))["latest"], second["observed_at"])

    def test_older_frames_still_save_new_sequences_and_history(self):
        archive = RecentTargets(self.path)
        latest = frame_record(raw_frame(3), query("HAT-P-32"))
        earlier = frame_record(raw_frame(2, instrument_id="kb93"), query("HAT-P-32"))
        with patch("app.lco_recent.SAVE_SECONDS", 0), patch.object(archive, "_save", wraps=archive._save) as save:
            archive.observe([latest])
            archive.observe([earlier])
            self.assertEqual(len(json.loads(self.path.read_text())["sequences"]), 2)
            archive.histories.clear()
            archive.observe([earlier])
            archive.observe([earlier, latest])
            self.assertEqual(save.call_count, 3)
            self.assertEqual(len(json.loads(self.path.read_text())["histories"]), 1)

    def test_unchanged_search_retries_failed_checkpoint(self):
        archive = RecentTargets(self.path)
        frame = frame_record(raw_frame(), query("HAT-P-32"))
        with patch.object(archive, "_save", side_effect=OSError("disk busy")):
            with self.assertRaises(OSError):
                archive.observe([frame])
        self.assertTrue(archive.dirty)
        archive.observe([frame])
        self.assertFalse(archive.dirty)
        self.assertEqual(len(json.loads(self.path.read_text())["sequences"]), 1)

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

    def test_two_slow_hosts_do_not_stop_other_successful_archive_checks(self):
        archive = self.archive()
        archive.listing()
        archive._browse_archive = RecentTargets._browse_archive.__get__(archive)
        data, hosts, aliases = catalog()
        small = (data, {key: hosts[key] for key in map(host_key, ('WASP-47', 'HAT-P-32', 'GJ 436'))}, aliases)
        lookups = []

        def lookup(**kwargs):
            name = kwargs['params'].get('target_name_iexact')
            if name:
                lookups.append(name)
                if len(lookups) <= 2:
                    raise ValueError('Slow host lookup')
                archive.stop.set()
                return {'results': [raw_frame(target_name=name)]}
            return {'results': [], 'next': None}  #other archive checks still work

        with patch('app.lco_recent.catalog', return_value=small), patch('app.lco_recent.refresh_catalog'), \
             patch('app.lco_recent.api_json', side_effect=lookup), patch.object(archive.stop, 'wait', return_value=False):
            archive._update()
        self.assertEqual(len(lookups), 3)
        self.assertIsNone(archive.error)
        self.assertEqual(len(archive.entries), 1)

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

    def test_dataset_index_counts_all_pages_and_excludes_short_runs(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf")
        archive._load()
        archive.observe([frame_record(raw_frame(), query("HAT-P-32"))])
        key = next(iter(archive.sequences))
        rows = [raw_frame(i + 1, observation_date="2020-11-14T05:10:00Z") for i in range(233)]
        short = [raw_frame(900 + i, observation_date="2020-11-14T04:00:00Z", request_id=124, exposure_time=30) for i in range(3)]
        #night wide query tests per request filtering
        search = dict(archive.sequences[key]["query"]); search.pop("request_id", None)
        archive.sequences = {__import__("app.lco_recent", fromlist=["sequence_key"]).sequence_key(search):
                             {"query": search, "checked": 0, "retry_after": 0, "runs": None, "excluded": 0}}
        key = next(iter(archive.sequences))
        def response(**kwargs):
            params = kwargs["params"]
            self.assertEqual(params["INSTRUME"], "kb92")
            offset = params["offset"]
            return {"results": (rows + short)[offset:offset + 100], "next": None, "count": 100}
        with patch("app.lco_recent.api_json", side_effect=response) as api:
            self.assertTrue(archive._check_sequence(key))
        listing = archive.listing()
        self.assertEqual(api.call_count, 3)
        self.assertEqual(listing["runs"][0]["frames"], 233)
        self.assertEqual(len(listing["runs"]), 1)
        self.assertEqual(listing["excluded_sequences"], 1)
        self.assertEqual(listing["ready_hosts"], 1)
        self.assertEqual(listing["runs"][0]["query"], search)
        self.assertNotIn("filename", json.dumps(listing))
        self.assertNotIn("X-Amz", json.dumps(listing))
        self.assertEqual(archive.used, 3)
        archive.close()  #restart writes pending index
        reloaded = RecentTargets(self.path); reloaded.next_refresh = float("inf")
        self.assertEqual(reloaded.listing()["runs"], listing["runs"])

    def test_partial_counts_never_become_importable_or_excluded_as_short(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf")
        archive._load()
        archive.observe([frame_record(raw_frame(), query("HAT-P-32"))])
        key = next(iter(archive.sequences))
        with patch.object(archive.client, "listing", return_value={
            "runs": [{"frames": 100, "incomplete": True, "import_error": "Full sequence not loaded."}],
            "truncated": True}):
            archive._check_sequence(key)
        result = archive.listing()
        self.assertEqual(result["runs"], [])
        self.assertEqual(result["pending_sequences"], 1)
        self.assertEqual(result["excluded_sequences"], 0)

    def test_dataset_checks_share_budget_and_keep_good_counts_during_outage(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf")
        archive._load()
        archive.observe([frame_record(raw_frame(), query("HAT-P-32"))])
        key = next(iter(archive.sequences))
        rows = [raw_frame(i) for i in range(1, 8)]
        with patch("app.lco_recent.api_json", return_value={"results": rows, "next": None}):
            self.assertTrue(archive._check_sequence(key))
        before = archive.listing()["runs"]
        archive.client.cache.clear()
        with patch("app.lco_recent.api_json", side_effect=ValueError("offline")):
            self.assertFalse(archive._check_sequence(key))
        self.assertEqual(archive.listing()["runs"], before)
        archive.requests = [time.time()] * DAILY_REQUESTS
        archive.client.cache.clear()
        with patch("app.lco_recent.api_json") as api:
            self.assertFalse(archive._check_sequence(key))
            api.assert_not_called()

    def test_new_frames_invalidate_old_counts_until_the_full_query_catches_up(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf")
        archive._load()
        archive.observe([frame_record(raw_frame(1), query("HAT-P-32"))])
        key = next(iter(archive.sequences))
        rows = [raw_frame(i) for i in range(1, 8)]
        with patch("app.lco_recent.api_json", return_value={"results": rows, "next": None}):
            archive._check_sequence(key)
        self.assertEqual(archive.listing()["runs"][0]["frames"], 7)
        archive.observe([frame_record(raw_frame(8), query("HAT-P-32"))])
        self.assertIsNone(archive.sequences[key]["runs"])
        with patch("app.lco_recent.api_json", return_value={"results": rows, "next": None}):
            archive._check_sequence(key)
        self.assertEqual(archive.listing()["runs"], [])
        with patch("app.lco_recent.api_json", return_value={"results": rows + [raw_frame(8)], "next": None}):
            archive._check_sequence(key)
        self.assertEqual(archive.listing()["runs"][0]["frames"], 8)

    def test_older_nights_are_indexed_and_short_latest_runs_do_not_hide_them(self):
        archive = RecentTargets(self.path)
        archive.next_refresh = float("inf"); archive._load()
        archive.observe([frame_record(raw_frame(), query("HAT-P-32"))])
        recent = raw_frame(1, observation_date="2026-01-02T05:01:00Z", observation_day="2026-01-01")
        older = [raw_frame(i + 10, observation_date="2020-11-14T05:10:00Z") for i in range(7)]
        with patch("app.lco_recent.api_json", return_value={"results": [recent] + older, "next": None}):
            archive._browse_history()
        archive.thread = object()
        listing = archive.listing()
        self.assertEqual(listing["runs"][0]["night"], "2020-11-13")
        self.assertEqual(listing["runs"][0]["frames"], 7)
        self.assertEqual(listing["excluded_sequences"], 1)
        self.assertTrue(next(iter(archive.histories.values()))["done"])
        self.assertNotIn("filename", json.dumps(listing))

    def test_single_exposure_requests_form_one_complete_night_without_changing_legacy_queries(self):
        from app.lco import Archive
        rows = [raw_frame(i, request_id=1000 + i) for i in range(1, 62)]
        #stamps valid beyond minute 59
        for i, row in enumerate(rows):
            row["observation_date"] = f"2020-11-14T05:{i % 60:02}:00Z"
        search = query("HAT-P-32", "2020-11-13", "2020-11-13",
                       camera="kb92", filter="V", site="elp", telescope_id="0m4a", grouping="night")
        with patch("app.lco.api_json", return_value={"results": rows, "next": None}):
            archive = Archive(remember=False)
            result = archive.listing(**search)
            self.assertEqual(len(result["runs"]), 1)
            self.assertEqual(result["runs"][0]["frames"], 61)
            self.assertEqual(len(result["runs"][0]["request_ids"]), 61)
            self.assertEqual(result["runs"][0]["dataset_scope"], "night")
            selected = archive.select(result["runs"][0]["id"], search)
            self.assertEqual(len(selected["files"]), 61)
            self.assertEqual(selected["files"][0]["request"], 1001)
        from app.models import ReductionRequest
        request = ReductionRequest(job_id="12345678-1234-1234-1234-123456789abc", archive_path="input.zip",
                                   inspect_only=True, lco_run=result["runs"][0]["id"], lco_query=search)
        self.assertEqual(request.lco_query["grouping"], "night")

    def test_listing_returns_immediately_and_coalesces_concurrent_refreshes(self):
        archive = self.archive()
        with patch("app.lco_recent.Thread") as thread:
            first = archive.listing(refresh=True)
            second = archive.listing(refresh=True)
            self.assertTrue(first["refreshing"])
            self.assertTrue(second["refreshing"])
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()

    def test_combined_tic_toi_labels_require_matching_nasa_identities(self):
        confirmed = [{"hostname": "WASP-47", "pl_name": "WASP-47 b", "tic_id": "TIC 100", "tran_flag": 1}]
        tois = [{"toi": "1.01", "toipfx": 1, "tid": 100, "tfopwg_disp": "KP"},
                {"toi": "2.01", "toipfx": 2, "tid": 200, "tfopwg_disp": "PC"}]
        hosts = {host_key(entry["name"]): entry for entry in build_catalog(confirmed, tois)}
        aliases = {host_key(alias): key for key, entry in hosts.items() for alias in entry["aliases"]}
        with patch("app.lco_host_catalog.catalog", return_value=({}, hosts, aliases)), \
             patch("app.lco_recent.catalog", return_value=({}, hosts, aliases)):
            for label in ("TIC 100.01 (TOI 1.01)", "toi-1.01 (tic-100)", "TIC100.01"):
                self.assertEqual(archive_host(label), host_key("WASP-47"))
                record = target_record(raw_frame(target_name=label))
                self.assertEqual(record["target"], "WASP-47")
                self.assertEqual(record["query"]["target"], label)
            for label in ("TIC 100.01 (TOI 2.01)", "TIC 999.01 (TOI 1.01)",
                          "unrelated TOI 1.01 field", "TIC 100 (TOI 1.01) extra"):
                self.assertIsNone(archive_host(label), label)
            self.assertEqual(target_record(raw_frame(target_name="TIC 200.01 (TOI 2.01)"))["status"], "candidate")

    def test_one_host_keeps_the_histories_of_distinct_source_labels(self):
        archive = RecentTargets(self.path); archive.next_refresh = float("inf"); archive._load()
        for name in ("HAT-P-32", "HATP32"):
            archive.observe([frame_record(raw_frame(target_name=name), query(name))])
        self.assertEqual({item["target"] for item in archive.histories.values()}, {"HAT-P-32", "HATP32"})
        self.assertEqual({item["host"] for item in archive.histories.values()}, {host_key("HAT-P-32")})
        archive.close()  #restart writes pending index
        reloaded = RecentTargets(self.path); reloaded._load()
        self.assertEqual(reloaded.histories, archive.histories)

    def test_history_finds_candidate_suffixed_object_names_after_host_normalization(self):
        archive = RecentTargets(self.path); archive.next_refresh = float("inf"); archive._load()
        rows = [raw_frame(i, target_name="TOI-7094.01") for i in range(1, 8)]
        archive.observe([frame_record(rows[0], query("TOI-7094"))])
        with patch("app.lco_recent.api_json", return_value={"results": rows, "next": None}) as api:
            archive._browse_history()
        self.assertEqual(api.call_args.kwargs["params"]["OBJECT"], "TOI-7094")
        archive.thread = object()
        result = archive.listing()
        self.assertEqual(result["runs"][0]["host"], "TOI-7094")
        self.assertEqual(result["runs"][0]["frames"], 7)

    def test_time_windows_visit_older_years_and_resume_across_restarts(self):
        archive = RecentTargets(self.path); archive.next_refresh = float("inf"); archive._load()
        with patch("app.lco_recent.RECENT_PREFIXES", ("HAT",)), \
             patch("app.lco_recent.api_json", return_value={"results": [], "next": None}) as api:
            archive._browse_archive(limit=2)
            self.assertEqual([call.kwargs["params"]["start"][:4] for call in api.call_args_list],
                             [str(datetime.now(timezone.utc).year), str(datetime.now(timezone.utc).year - 1)])
            self.assertEqual(archive.used, 2)
            archive.close()  #restart writes pending index
            reloaded = RecentTargets(self.path); reloaded.next_refresh = float("inf"); reloaded._load()
            self.assertEqual(reloaded.discovery, archive.discovery)
            reloaded._browse_archive(limit=1)
            self.assertEqual(api.call_args.kwargs["params"]["start"][:4], str(datetime.now(timezone.utc).year - 2))
            self.assertEqual(reloaded.used, 3)

    def test_busy_discovery_windows_subdivide_and_page_without_using_estimated_totals(self):
        archive = RecentTargets(self.path); archive.next_refresh = float("inf"); archive._load()
        item = {"prefix": "HAT", "start": "2020-11-13", "end": "2020-11-15", "depth": 6,
                "offset": 0, "checked": 0, "retry_after": 0, "done": False}
        archive.discovery = {lco_discovery.window_key(item): item}
        rows = [raw_frame(i) for i in range(1, 101)]
        with patch("app.lco_recent.lco_discovery.windows", return_value=[]), \
             patch("app.lco_recent.api_json", return_value={"results": rows, "count": 1, "next": None}) as api:
            archive._browse_archive(limit=1)
            self.assertEqual(item["start"] + "T00:00:00Z", api.call_args.kwargs["params"]["start"])
        current = archive.discovery[lco_discovery.window_key(item)]
        self.assertEqual(current["offset"], 100)
        self.assertFalse(current["done"])
        self.assertTrue(archive.sequences)
        updated, children = lco_discovery.advance({**item, "end": "2021-01-01", "depth": 0}, 100, True, time.time())
        self.assertTrue(updated["done"])
        self.assertEqual(len(children), 2)
        self.assertEqual(children[0]["start"], children[1]["end"])
        self.assertEqual(children[0]["end"], "2021-01-01")
        self.assertTrue(all(lco_discovery.valid_window(child, ("HAT",)) for child in children))

    def test_discovery_failure_keeps_cursor_and_budget_is_shared(self):
        archive = RecentTargets(self.path); archive.next_refresh = float("inf"); archive._load()
        with patch("app.lco_recent.RECENT_PREFIXES", ("HAT",)), \
             patch("app.lco_recent.api_json", side_effect=ValueError("offline")):
            archive._browse_archive(limit=1)
        first = next(iter(archive.discovery.values()))
        self.assertEqual(first["offset"], 0)
        self.assertFalse(first["done"])
        self.assertGreater(first["retry_after"], time.time())
        archive.requests = [time.time()] * DAILY_REQUESTS
        with patch("app.lco_recent.api_json") as api:
            self.assertFalse(archive._browse_archive())
            api.assert_not_called()

    def test_authenticated_allowance_persists_usage_above_the_anonymous_limit(self):
        archive = RecentTargets(self.path); archive._load()
        archive.requests = [time.time()] * 850
        archive._save()
        with patch.dict(os.environ, {'EXOPLANET_WORLD_LCO_API_TOKEN': 'private-test-token'}):
            reloaded = RecentTargets(self.path); reloaded.thread = object()
            result = reloaded.listing()
            self.assertEqual(result['request_budget_daily'], 30_000)
            self.assertEqual(result['request_budget_remaining'], 30_000 - 850)
            self.assertTrue(result['credential_configured'])
            self.assertNotIn('private-test-token', json.dumps(result))
        #removing credentials keeps rolling allowance
        self.assertEqual(reloaded._budget(), 0)
        self.assertEqual(len(reloaded.requests), 850)

    def test_recent_metadata_page_publishes_complete_counts_without_another_archive_call(self):
        archive = RecentTargets(self.path); archive.next_refresh = float('inf'); archive._load()
        rows = [raw_frame(i) for i in range(1, 8)]
        with patch('app.lco_recent.RECENT_PREFIXES', ('HAT',)), \
             patch('app.lco_recent.api_json', return_value={'results': rows, 'next': None}) as api:
            archive._explore_recent()
            self.assertFalse(archive._count_sequences())
        archive.thread = object()
        self.assertEqual(api.call_count, 1)
        self.assertEqual(archive.listing()['runs'][0]['frames'], 7)

    def test_harvest_keeps_page_and_date_boundaries_pending_and_filters_private_frames(self):
        archive = RecentTargets(self.path); archive._load(); archive.thread = object()
        rows = [raw_frame(i) for i in range(1, 8)]
        private = [raw_frame(100 + i, observation_date='2020-11-14T05:09:00Z',
                             public_date='2099-01-01T00:00:00Z') for i in range(7)]
        for options in ({'more': True}, {'offset': 100},
                        {'window': {'start': '2020-11-14T00:00:00Z', 'end': '2020-11-15T00:00:00Z'}}):
            archive._harvest(rows + private, **options)
            self.assertEqual(archive.listing()['runs'], [])
            self.assertEqual(archive.listing()['excluded_sequences'], 0)
        archive._harvest(rows + private, window={'start': '2020-01-01T00:00:00Z', 'end': '2021-01-01T00:00:00Z'})
        result = archive.listing()
        self.assertEqual(result['runs'][0]['frames'], 7)
        self.assertNotIn('filename', json.dumps(result))
        self.assertNotIn('X-Amz', json.dumps(result))


if __name__ == "__main__":
    unittest.main()
