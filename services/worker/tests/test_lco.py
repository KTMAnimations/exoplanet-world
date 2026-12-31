import io
import json
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import shutil
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from astropy.io import fits
import numpy as np
import requests

from app.calibration import CalibrationSession, calibrate_reference, read_image
from app.executions import ReductionCancelled
from app.inspector import prepare_observation
from app.lco_inputs import native_lco_inputs
from app.lco import target_key, Archive, MANIFEST, frame_record, group_runs, import_archive, query, safe_download, validate_image, validated_header
from app.lco_resources import check_import_space
from app.models import ReductionRequest, ReductionSelection
from app.observation_settings import settings_from_header


def raw_frame(index=1, **changes):
    return {"id": index, "filename": f"elp0m411-kb92-20201113-{index:04}-e91.fits.fz", "observation_date": f"2020-11-14T05:{index:02}:00Z",
            "public_date": "2020-11-15T00:00:00Z", "observation_day": "2020-11-13", "target_name": "HAT-P-32b",
            "reduction_level": 91, "configuration_type": "EXPOSE", "site_id": "elp", "telescope_id": "0m4a", "instrument_id": "kb92",
            "primary_optical_element": "V", "exposure_time": 20., "request_id": 123, "proposal_id": "education",
            "url": f"https://archive-lco-global.s3.us-west-2.amazonaws.com/elp/kb92/20201113/processed/elp0m411-kb92-20201113-{index:04}-e91.fits.fz?X-Amz-Signature=public-expiring-signature", **changes}


def image_data(frame, bad=True, **changes):
    header = fits.Header({"ORIGIN": "LCOGT", "RLEVEL": 91, "OBJECT": frame["target"], "SITEID": frame["site"], "TELID": frame["telescope_id"],
        "TELESCOP": "0m4-11", "INSTRUME": frame["camera"], "EXPTIME": frame["exposure"], "FILTER": frame["filter"], "DATE-OBS": frame["observed_at"],
        "L1IDBIAS": "master-bias.fits", "L1IDDARK": "master-dark.fits", "L1IDFLAT": "master-flat.fits", "PIPEVER": "1.0",
        "LATITUDE": 30.68, "LONGITUD": -104.01, "HEIGHT": 2030., "CCDSUM": "1 1", **changes})
    mask = np.zeros((12, 14), dtype=np.uint8)
    if bad:
        mask[2, 3] = 1
    output = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(np.arange(168, dtype=np.float32).reshape(12, 14), header, name="SCI"),
                  fits.CompImageHDU(mask, name="BPM"), fits.CompImageHDU(np.ones((12, 14), dtype=np.float32), name="ERR")]).writeto(output)
    return output.getvalue()


class LcoCapacityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raw = [raw_frame(i) for i in range(1, 7)]
        self.archive = Archive(api=lambda **_: {"results": self.raw}, remember=False)
        self.search = query("HAT-P-32", "2020-11-13", "2020-11-13", camera="kb92", filter="V",
                            site="elp", telescope_id="0m4a", grouping="night")
        listing = self.archive.listing(**self.search)
        self.run = self.archive.select(listing["runs"][0]["id"], self.search)
        self.body = image_data(self.run["files"][0]).ljust(32768, b"\0")
        self.headers = {"Content-Length": "32768", "Content-Range": "bytes 0-32767/13314240"}
        self.response = MagicMock(status_code=206, history=[], headers=self.headers)
        self.response.__enter__.return_value = self.response
        self.response.iter_content.return_value = [self.body]
        self.get = self.enterContext(patch("app.lco.requests.Session.get", return_value=self.response))
        self.enterContext(patch("app.storage.shutil.disk_usage")).return_value.free = 2 * 1024**3
        self.enterContext(patch.dict("os.environ", {"EXOPLANET_WORLD_MIN_FREE_BYTES": str(1024**3)}))

    def test_first_image_uses_fresh_links_without_overlapping_probes_or_consuming_links(self):
        from app.lco import PROBE_LOCK
        from app.storage import StorageFullError
        with PROBE_LOCK, self.assertRaises(StorageFullError):
            self.archive.first_image(self.run, self.root, 0)
        changed = {**self.run, "files": self.run["files"][1:]}
        self.assertIsNone(self.archive.first_image(changed, self.root, 0))
        with patch("app.storage.shutil.disk_usage") as usage:
            usage.return_value.free = 20 * 1024**3
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        with patch("app.lco.time.monotonic", return_value=10**12):
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        self.get.assert_not_called()
        self.assertEqual(self.archive.first_image(self.run, self.root, 0), (13314240, 14, 12))
        self.get.assert_called_once_with(self.raw[0]["url"], headers={"Range": "bytes=0-32767", "Accept-Encoding": "identity"},
                                         stream=True, timeout=(2, 2), allow_redirects=False)
        self.assertEqual(len(self.archive.take_verified_links(self.run)), 6)
        self.assertIsNone(self.archive.take_verified_links(self.run))
        self.assertEqual(self.archive.first_image(self.run, self.root, 0), (13314240, 14, 12))
        self.get.assert_called_once()
        self.assertNotIn("X-Amz", json.dumps(self.run))

    def test_stale_unmeasured_batch_refreshes_only_under_pressure(self):
        fresh = self.raw[0]["url"].split("?")[0] + "?renewed"
        self.raw[0] = {**self.raw[0], "url": fresh}
        with patch("app.lco.time") as clock, patch.object(self.archive, "listing", wraps=self.archive.listing) as listing:
            clock.monotonic.return_value = time.monotonic() + 60
            with patch("app.storage.shutil.disk_usage") as usage:
                usage.return_value.free = 20 * 1024**3
                self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
                listing.assert_not_called()
                self.get.assert_not_called()
            self.assertEqual(self.archive.first_image(self.run, self.root, 0), (13314240, 14, 12))
            listing.assert_called_once()
            self.assertEqual(self.get.call_args.args[0], fresh)
            self.assertEqual(self.archive.take_verified_links(self.run)[1]["url"], fresh)
            self.assertIsNone(self.archive.take_verified_links(self.run))

    def test_refresh_cannot_measure_a_changed_sequence(self):
        self.raw.pop()
        with patch("app.lco.time") as clock:
            clock.monotonic.return_value = time.monotonic() + 60
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
            self.get.assert_not_called()
            self.assertIsNone(self.archive.take_verified_links(self.run))

    def test_handoff_during_probe_preserves_only_the_size(self):
        def handoff(_):
            self.assertEqual(len(self.archive.take_verified_links(self.run)), 6)
            return [self.body]

        self.response.iter_content.side_effect = handoff
        for _ in range(2):
            self.assertEqual(self.archive.first_image(self.run, self.root, 0), (13314240, 14, 12))
            self.assertIsNone(self.archive.take_verified_links(self.run))
        self.get.assert_called_once()

    def test_unknown_range_or_conflicting_science_header_falls_back(self):
        for status, extra in ((200, {}), (302, {}), (403, {}), (206, {"Content-Length": "7"}),
                              (206, {"Content-Range": "bytes 1-32768/13314240"}),
                              (206, {"Content-Range": "bytes 0-32767/13314241"}),
                              (206, {"Content-Range": "bytes 0-32767/*"}),
                              (206, {"Content-Encoding": "gzip"}), (206, {"Transfer-Encoding": "chunked"})):
            self.response.status_code = status
            self.response.headers = {**self.headers, **extra}
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        self.response.iter_content.assert_not_called()
        self.response.headers = self.headers
        stream = io.BytesIO(self.body)
        primary, image = fits.Header.fromfile(stream), fits.Header.fromfile(stream)
        for key, value in (("INSTRUME", "other"), ("EXTNAME", "BPM"), ("ZNAXIS1", 0), ("ZNAXIS2", 5000000),
                           ("ZTILE2", 8), ("PCOUNT", 13314240), ("RLEVEL", 0), ("EXPTIME", 2.)):
            modified = image.copy()
            modified[key] = value
            raw = (primary.tostring() + modified.tostring()).encode().ljust(32768, b"\0")
            self.response.iter_content.return_value = [raw]
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        image.append(("ZNAXIS1", 15))
        duplicate = (primary.tostring() + image.tostring()).encode().ljust(32768, b"\0")
        for body in (self.body[:-1], self.body + b"x", duplicate, b"<html>".ljust(32768)):
            self.response.iter_content.return_value = [body]
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        self.get.side_effect = requests.Timeout()
        self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        self.assertEqual(len(self.archive.take_verified_links(self.run)), 6)

    def test_capacity_refusal_precedes_job_creation_and_retry_can_proceed(self):
        self.check_capacity_refusal()

    def test_capacity_refusal_while_another_sequence_downloads(self):
        from app.lco import IMPORT_LOCK
        with IMPORT_LOCK:
            self.check_capacity_refusal()

    def test_capacity_retry_stays_blocked_after_link_expiry(self):
        self.check_capacity_refusal(retry=True)

    def test_busy_probe_defers_creation_until_a_measured_retry(self):
        self.check_capacity_refusal(busy=True)

    def test_queued_import_holds_space_before_first_frame(self):
        from fastapi.testclient import TestClient
        from app.lco_resources import import_budget, import_written, pending_import_bytes
        with patch.dict("os.environ", {"EXOPLANET_WORLD_WORKER_TOKEN": "test-capacity",
                                       "EXOPLANET_WORLD_WORK_ROOT": str(self.root / "work"),
                                       "EXOPLANET_WORLD_DATA_ROOT": str(self.root / "data")}):
            from app import main
            pending, running = Future(), Future()
            with patch.object(main, "store", main.JobStore()), patch.object(main, "cleanup_storage"), \
                    patch.object(main, "lco", self.archive), patch("app.storage.shutil.disk_usage") as usage, \
                    patch.object(main.executions, "submit", side_effect=[pending, running]) as submit:
                client = TestClient(main.app)
                parent = main.store.path.parent.resolve()
                usage.return_value.free = int(1.62 * 1024**3)

                def queue(name):
                    return client.post("/jobs", headers={"Authorization": "Bearer test-capacity"},
                                       json={"job_id": name, "archive_path": f"{name}/input.zip", "inspect_only": True,
                                             "lco_run": self.run["id"], "lco_query": self.search})

                self.assertEqual(queue("night-1").status_code, 202)
                refusal = queue("night-2")
                self.assertEqual(refusal.status_code, 503)
                self.assertEqual(refusal.headers.get("X-Archive-Retry"), "capacity")
                self.assertIsNone(main.store.get("night-2"))
                self.assertFalse((parent / "night-2").exists())
                submit.assert_called_once()
                pending.cancel()
                self.assertEqual(pending_import_bytes(parent), 0)
                self.assertEqual(queue("night-2").status_code, 202)
                held = pending_import_bytes(parent)
                self.assertGreater(held, 0)
                with import_budget(parent / "night-2"):
                    self.assertEqual(pending_import_bytes(parent), held)
                    check_import_space(parent / "night-2", 6, 14, 12, downloaded=1, total_bytes=13314240, written_bytes=0)
                    self.assertEqual(pending_import_bytes(parent), held)
                    import_written(parent / "night-2", 13314240)
                    self.assertEqual(pending_import_bytes(parent), held - 13314240)
                running.set_result(None)
                self.assertEqual(pending_import_bytes(parent), 0)
                submit.side_effect = RuntimeError("executor unavailable")
                with self.assertLogs("app.main", level="ERROR"):
                    self.assertEqual(queue("night-3").status_code, 503)
                self.assertEqual(pending_import_bytes(parent), 0)

    def test_estimate_cannot_outlive_or_cross_a_listing(self):
        estimate = (13314240, 14, 12)
        self.assertEqual(self.archive.first_image(self.run, self.root, 0), estimate)
        with patch("app.lco.time") as clock:
            clock.monotonic.return_value = time.monotonic() + 60
            changed = {**self.run, "files": self.run["files"][1:]}
            self.assertIsNone(self.archive.first_image(changed, self.root, 0))
            self.assertEqual(self.archive.first_image(self.run, self.root, 0), estimate)
            clock.monotonic.return_value += 300
            self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        self.get.assert_called_once()
        self.archive.listing(**self.search, refresh=True)
        self.get.side_effect = requests.Timeout()
        self.assertIsNone(self.archive.first_image(self.run, self.root, 0))
        self.assertEqual(self.get.call_count, 2)

    def check_capacity_refusal(self, retry=False, busy=False):
        from fastapi.testclient import TestClient
        with patch.dict("os.environ", {"EXOPLANET_WORLD_WORKER_TOKEN": "test-capacity",
                                       "EXOPLANET_WORLD_WORK_ROOT": str(self.root / "work"),
                                       "EXOPLANET_WORLD_DATA_ROOT": str(self.root / "data")}):
            from app import main
            request = {"job_id": "night-1", "archive_path": "night-1/input.zip", "inspect_only": True,
                       "lco_run": self.run["id"], "lco_query": self.search}
            headers = {"Authorization": "Bearer test-capacity"}
            with patch.object(main, "store", main.JobStore()), patch.object(main, "cleanup_storage"), \
                    patch.object(main, "lco", self.archive), patch.object(main, "submit_job") as submit, \
                    patch("app.storage.shutil.disk_usage") as usage:
                client = TestClient(main.app)
                usage.return_value.free = int(1.55 * 1024**3)
                if busy:
                    from app.lco import PROBE_LOCK
                    with PROBE_LOCK:
                        response = client.post("/jobs", headers=headers, json=request)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers.get("X-Archive-Retry"), "capacity")
                    self.get.assert_not_called()
                    self.assertIsNone(main.store.get("night-1"))
                    self.assertFalse((main.store.path.parent / "night-1").exists())
                    submit.assert_not_called()
                response = client.post("/jobs", headers=headers, json=request)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers.get("X-Archive-Retry"), "capacity")
                if retry:
                    with patch("app.lco.time") as clock:
                        clock.monotonic.return_value = time.monotonic() + 60
                        response = client.post("/jobs", headers=headers, json=request)
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.headers.get("X-Archive-Retry"), "capacity")
                        self.assertIsNone(self.archive.take_verified_links(self.run))
                self.assertIsNone(main.store.get("night-1"))
                self.assertFalse((main.store.path.parent / "night-1").exists())
                submit.assert_not_called()
                usage.return_value.free = 20 * 1024**3
                self.assertTrue(client.post("/jobs", headers=headers, json=request).is_success)
                submit.assert_called_once()
                self.get.assert_called_once()
                self.assertNotIn("X-Amz", (main.store.path.parent / "night-1" / MANIFEST).read_text())


class LcoTests(unittest.TestCase):
    def setUp(self):
        #serial fallback covered here
        serial = patch('app.lco_resources.download_workers', return_value=1)
        serial.start(); self.addCleanup(serial.stop)
        aliases = patch("app.lco.provider_target_aliases", return_value=[])
        self.aliases = aliases.start(); self.addCleanup(aliases.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.search = query("HAT-P-32 b")
        self.raw = [raw_frame(index) for index in range(1, 7)]
        self.frames = [frame_record(raw, self.search) for raw in self.raw]
        self.run = {**group_runs(self.frames)[0], "query": self.search}

    def test_search_validation_and_exact_target_matching(self):
        self.assertEqual(self.search["target"], "HAT-P-32")
        for target in ["", "../secret", "x", "https://example.test", "A" * 90]:
            with self.assertRaises(ValueError): query(target)
        for start, end in [("2026-02-30", ""), ("2026-10-20", "2026-10-10")]:
            with self.assertRaises(ValueError): query("HAT-P-32", start, end)
        self.assertIsNone(frame_record(raw_frame(target_name="HAT-P-320"), self.search))
        self.assertIsNone(frame_record(raw_frame(public_date="2099-01-01T00:00:00Z"), self.search))
        self.assertIsNone(frame_record(raw_frame(reduction_level=0), self.search))
        self.assertIsNone(frame_record(raw_frame(configuration_type="SPECTRUM"), self.search))

    def test_lco_download_waits_only_for_another_lco_download(self):
        started, release, waiting, cancel = Event(), Event(), Event(), Event()
        other = self.root / "second"
        other.mkdir()
        for folder in (self.root, other):
            (folder / MANIFEST).write_text(json.dumps(self.run))
        def held(*_):
            started.set()
            self.assertTrue(release.wait(5))
        with patch("app.lco._import_archive", side_effect=held) as download, ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(import_archive, self.root, self.fail, Event())
            try:
                self.assertTrue(started.wait(1))
                second = pool.submit(import_archive, other, lambda *_: waiting.set(), cancel)
                for provider in ("liverpool", "microobservatory", "eso", "noirlab", "upload", "published"):
                    root = self.root / provider
                    root.mkdir()
                    if provider == "published":
                        (root / MANIFEST).write_text(json.dumps(self.run))
                        (root / "dataset").mkdir()
                        (root / "dataset/lco-provenance.json").write_text("{}")
                    elif provider != "upload":
                        (root / f"{provider}-source.json").write_text("{}")
                    self.assertIsNone(pool.submit(import_archive, root, self.fail, Event()).result(timeout=1))
                self.assertTrue(waiting.wait(1))
                cancel.set()
                with self.assertRaises(ReductionCancelled):
                    second.result(timeout=1)
                download.assert_called_once()
            finally:
                release.set()
            first.result(timeout=1)
            import_archive(other, self.fail, Event())
            self.assertEqual(download.call_count, 2)

    def test_direct_results_keep_catalog_dispositions_on_cached_and_refined_searches(self):
        for target, expected in [("TOI-7094.01", "candidate"), ("TOI-2025.01", "confirmed"), ("TOI-999999.01", None)]:
            rows = [raw_frame(i, target_name=target) for i in range(1, 7)]
            archive = Archive(remember=False)
            with patch("app.lco.api_json", return_value={"results": rows, "next": None}) as api:
                first = archive.listing(target)
                cached = archive.listing(target)
                refined = archive.listing(target, "2020-11-13", "2020-11-13", "123")
            self.assertEqual(api.call_count, 2, "Disposition lookup must not add network requests")
            for listing in (first, cached, refined):
                self.assertEqual(listing["runs"][0].get("status"), expected, target)
                self.assertNotIn("files", listing["runs"][0])

    def test_name_alias_fallback_pins_the_provider_query_for_import(self):
        self.aliases.return_value = ["WASP-11"]
        frames = [raw_frame(i, target_name="WASP-11") for i in range(1, 7)]
        with patch("app.lco.api_json", side_effect=[{"results": [], "next": None}, {"results": frames, "next": None}]):
            archive = Archive()
            listing = archive.listing("HATP-10")
        self.assertEqual(len(listing["runs"]), 1)
        self.assertEqual(listing["runs"][0]["target"], "WASP-11")
        selected = archive.select(listing["runs"][0]["id"], {"target": "HATP-10", "start": "", "end": ""})
        self.assertEqual(selected["query"]["target"], "WASP-11")
        self.assertNotIn("_query", listing["runs"][0])
        self.assertNotEqual(target_key("WASP-11 B"), target_key("WASP-11"))

    def test_exposure_jitter_is_one_sequence_but_filters_requests_and_cameras_are_separate(self):
        frames = [frame_record(raw_frame(i, exposure_time=19.957 if i % 2 else 20.018), self.search) for i in range(1, 7)]
        runs = group_runs(frames)
        self.assertEqual((len(runs), runs[0]["exposure"], runs[0]["frames"]), (1, 20, 6))
        for change in [{"primary_optical_element": "rp"}, {"request_id": 124}, {"instrument_id": "sq31"}, {"site_id": "cpt"}, {"exposure_time": 40}]:
            self.assertEqual(len(group_runs([*frames, frame_record(raw_frame(7, **change), self.search)])), 2)

    def test_date_filters_keep_the_complete_observing_night_across_utc_midnight(self):
        search = query("HAT-P-32", "2020-11-13", "2020-11-13")
        self.assertIsNotNone(frame_record(raw_frame(observation_date="2020-11-13T23:59:00Z"), search))
        self.assertIsNotNone(frame_record(raw_frame(observation_date="2020-11-14T05:00:00Z"), search))
        self.assertIsNone(frame_record(raw_frame(observation_day="2020-11-14"), search))

    def test_storage_limits_stop_the_import_without_publishing_partial_data(self):
        session = self.import_run()
        with patch("app.lco.api_json", return_value={"results": self.raw}), patch("app.lco.requests.Session", return_value=session), \
             patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(20*1024**3, 0, 0)):
            with self.assertRaises(OSError): import_archive(self.root, lambda *_: None, Event())
        self.assertFalse((self.root / "lco.zip").exists())
        self.assertFalse((self.root / ".lco-downloading").exists())

    def test_imported_file_receipts_avoid_rereading_bytes_but_reject_changed_originals(self):
        from app.lco_archive import directory_members
        from app.file_integrity_receipts import VerifiedInputs
        session = self.import_run()
        with patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.requests.Session', return_value=session), \
             patch('app.lco_resources.shutil.disk_usage', return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, Event())
        dataset = self.root / 'dataset'
        receipts = VerifiedInputs(self.root)
        self.assertEqual(len(receipts.entries), len(self.raw))
        self.assertEqual(receipts.path.stat().st_mode & 0o777, 0o600)
        with patch('app.file_integrity_receipts.file_sha256', side_effect=AssertionError('Unchanged bytes were read again')):
            self.assertTrue(directory_members(dataset / 'lco-provenance.json', dataset))
        image = dataset / 'science' / self.raw[0]['filename']
        before = image.stat()
        changed = bytearray(image.read_bytes())
        changed[-1] ^= 1
        image.write_bytes(changed)
        import os
        os.utime(image, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, 'failed its integrity check'):
            directory_members(dataset / 'lco-provenance.json', dataset)

    def test_estimated_count_and_null_next_cannot_truncate_a_full_page(self):
        archive = Archive()
        with patch("app.lco.PAGE_SIZE", 3), patch("app.lco.api_json", side_effect=[{"results": self.raw[:3], "count": 1, "next": None},
                                                                                  {"results": self.raw[3:], "next": None}, {"results": [], "next": None}]) as api:
            listing = archive.listing("HAT-P-32")
            self.assertEqual(listing["runs"][0]["frames"], 6)
            self.assertEqual(api.call_count, 3)
            self.assertNotIn("files", listing["runs"][0])
            self.assertNotIn("X-Amz", json.dumps(listing))
            selected = archive.select(listing["runs"][0]["id"], self.search)
            self.assertEqual(len(selected["files"]), 6)
            self.assertEqual(api.call_count, 3)

    def test_scan_limit_never_marks_an_incomplete_night_importable(self):
        with patch("app.lco.MAX_PAGES", 1), patch("app.lco.api_json", return_value={"results": self.raw, "next": "next-page"}):
            archive = Archive()
            listing = archive.listing("HAT-P-32")
            self.assertTrue(listing["truncated"])
            self.assertTrue(listing["runs"][0]["import_error"])
            with self.assertRaisesRegex(ValueError, "sequence"):
                archive.select(listing["runs"][0]["id"], self.search)
            with self.assertRaisesRegex(ValueError, "complete sequence.*Retry"):
                archive.select("f" * 64, self.search)

    def test_browsing_one_page_does_not_wait_for_the_rest_of_the_archive(self):
        archive = Archive()
        with patch("app.lco.PAGE_SIZE", 3), patch("app.lco.api_json", return_value={"results": self.raw[:3], "next": None}) as api:
            listing = archive.listing("HAT-P-32", page="0")
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.kwargs["params"]["ordering"], "-observation_date")
        self.assertEqual(listing["next_query"]["page"], "1")
        self.assertNotIn("previous_query", listing)
        self.assertTrue(listing["runs"][0]["incomplete"])
        self.assertNotIn("page", listing["runs"][0]["refine_query"])
        with patch("app.lco.PAGE_SIZE", 3), patch("app.lco.api_json", return_value={"results": self.raw[3:5], "next": None}) as api:
            tail = archive.listing("HAT-P-32", page="1")
        self.assertEqual(api.call_args.kwargs["params"]["offset"], 3)
        self.assertNotIn("next_query", tail)
        self.assertEqual(tail["previous_query"]["page"], "0")
        self.assertTrue(tail["runs"][0]["incomplete"], "A page can start halfway through an observing night")
        with self.assertRaisesRegex(ValueError, "sequence"):
            archive.select(tail["runs"][0]["id"], tail["query"])

    def test_incomplete_result_refines_to_its_full_request_and_keeps_queries_separate(self):
        archive = Archive()
        with patch("app.lco.MAX_PAGES", 1), patch("app.lco.api_json", return_value={"results": self.raw[:3], "next": "more"}):
            partial = archive.listing("HAT-P-32")["runs"][0]
        refined = partial["refine_query"]
        self.assertEqual(refined, {"target": "HAT-P-32", "start": "2020-11-13", "end": "2020-11-13", "request_id": "123",
                                   "camera": "kb92", "filter": "V", "site": "elp", "telescope_id": "0m4a"})
        #partial results under five frames complete
        self.assertEqual(partial["frames"], 3)
        with patch("app.lco.api_json", return_value={"results": [*self.raw, raw_frame(7, request_id=999)], "next": None}) as api:
            complete = archive.listing(**refined)
        params = api.call_args.kwargs["params"]
        self.assertEqual(params["REQNUM"], "123")
        self.assertEqual((params["INSTRUME"], params["FILTER"], params["SITEID"], params["TELID"]), ("kb92", "V", "elp", "0m4a"))
        self.assertEqual((params["start"], params["end"]), ("2020-11-12", "2020-11-15"))
        run = complete["runs"][0]
        self.assertEqual(run["frames"], 6)
        self.assertIsNone(run["import_error"])
        self.assertNotIn("refine_query", run)
        self.assertNotEqual(run["id"], partial["id"])
        self.assertEqual(archive.select(run["id"], refined)["query"], refined)
        self.assertTrue(archive.listing("HAT-P-32")["runs"][0]["import_error"])
        request = ReductionRequest(job_id="test-job", archive_path="input.zip", inspect_only=True,
                                   lco_run=run["id"], lco_query=refined)
        self.assertEqual(request.lco_query, refined)

    def test_request_refinement_remains_blocked_if_still_incomplete(self):
        archive = Archive()
        scoped = query("HAT-P-32", "2020-11-13", "2020-11-13", "123", camera="kb92", filter="V", site="elp", telescope_id="0m4a")
        with patch("app.lco.MAX_SEQUENCE_PAGES", 1), patch("app.lco.api_json", return_value={"results": self.raw, "next": "more"}):
            result = archive.listing(**scoped)["runs"][0]
        self.assertNotIn("refine_query", result, "Do not offer an identical cached search repeatedly")
        self.assertTrue(result["import_error"])
        with self.assertRaises(ValueError):
            archive.select(result["id"], scoped)

    def test_request_ids_are_validated_and_unrelated_requests_cannot_leak_in(self):
        for request_id in ["0", "-1", "1&limit=9999", "1" * 16, 123, None]:
            with self.subTest(request_id=request_id), self.assertRaises(ValueError):
                query("HAT-P-32", request_id=request_id)
        scoped = query("HAT-P-32", request_id="123")
        self.assertIsNone(frame_record(raw_frame(request_id=999), scoped))
        self.assertIsNotNone(frame_record(raw_frame(), scoped))

    def test_multicamera_request_refines_each_stream_without_repeating_the_same_search(self):
        archive = Archive()
        scoped = query("WASP-39", "2024-06-06", "2024-06-06", "3558267")
        cameras = {"ep03": "i_narrow", "ep04": "g_narrow", "ep02": "Na_D", "ep05": "z_narrow"}
        rows = [raw_frame(index + 1, target_name="WASP-39", observation_day="2024-06-06", request_id=3558267,
                          observation_date=f"2024-06-07T09:{index:02}:00Z", public_date="2025-06-07T00:00:00Z",
                          filename=f"ogg2m001-{camera}-20240606-{index+1:04}-e91.fits.fz",
                          site_id="ogg", telescope_id="2m0a", instrument_id=camera, primary_optical_element=filter_name)
                for index, (camera, filter_name) in enumerate(list(cameras.items()) * 6)]
        with patch("app.lco.MAX_PAGES", 1), patch("app.lco.api_json", return_value={"results": rows, "next": "more"}):
            partial = archive.listing(**scoped)
        self.assertEqual(len(partial["runs"]), 4)
        for run in partial["runs"]:
            refined = run["refine_query"]
            self.assertEqual(refined["camera"], run["camera"])
            self.assertEqual(refined["filter"], cameras[run["camera"]])
            self.assertEqual((refined["site"], refined["telescope_id"]), ("ogg", "2m0a"))
            self.assertNotEqual(refined, scoped)
            #enforce scope locally for other streams
            with patch("app.lco.api_json", return_value={"results": rows, "next": None}) as api:
                complete = archive.listing(**refined)
            self.assertEqual(api.call_args.kwargs["params"]["INSTRUME"], run["camera"])
            self.assertEqual(len(complete["runs"]), 1)
            self.assertEqual(complete["runs"][0]["frames"], 6)
            self.assertIsNone(complete["runs"][0]["import_error"])
            self.assertEqual(archive.select(complete["runs"][0]["id"], refined)["query"], refined)

    def test_instrument_scope_is_validated_and_must_match_every_frame(self):
        scope = dict(camera="kb92", filter="V", site="elp", telescope_id="0m4a")
        for key in scope:
            for value in [None, 123, "../private", "x&limit=9999", "a" * 41]:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    query("HAT-P-32", **{**scope, key: value})
        scoped = query("HAT-P-32", **scope)
        for change in [{"instrument_id": "ep03"}, {"primary_optical_element": "rp"}, {"site_id": "ogg"}, {"telescope_id": "2m0a"}]:
            self.assertIsNone(frame_record(raw_frame(**change), scoped))
        self.assertIsNotNone(frame_record(raw_frame(), scoped))

    def test_complete_sequence_ignores_the_uploaded_zip_frame_cap(self):
        archive = Archive()
        scoped = query("HAT-P-32", "2020-11-13", "2020-11-13", "123", camera="kb92", filter="V", site="elp", telescope_id="0m4a")
        with patch.dict("os.environ", {"EXOPLANET_WORLD_MAX_ARCHIVE_FILES": "6"}), patch("app.lco.api_json", return_value={"results": self.raw}):
            result = archive.listing(**scoped)["runs"][0]
            self.assertIsNone(result["import_error"])
            self.assertNotIn("refine_query", result)
            self.assertEqual(len(archive.select(result["id"], scoped)["files"]), 6)

    def test_only_public_lco_storage_urls_and_matching_banzai_headers_are_accepted(self):
        frame = self.frames[0]
        self.assertTrue(safe_download(self.raw[0]["url"], frame["filename"]))
        for url in [self.raw[0]["url"].replace("https:", "http:"), self.raw[0]["url"].replace("amazonaws.com/", "amazonaws.com.evil/"),
                    "https://127.0.0.1/" + frame["filename"], self.raw[0]["url"].replace("/elp/", "/../")]:
            self.assertFalse(safe_download(url, frame["filename"]))
        self.assertEqual(validate_image(image_data(frame), frame), (14, 12))
        for change in [{"OBJECT": "WASP-52"}, {"RLEVEL": 0}, {"SITEID": "cpt"}, {"EXPTIME": 90}, {"L1IDFLAT": "UNKNOWN"}]:
            with self.assertRaises(ValueError): validate_image(image_data(frame, **change), frame)

    def test_banzai_pixels_and_calibration_are_preserved_and_only_masked_pixels_change(self):
        dataset = self.root / "dataset"
        dataset.mkdir()
        path = dataset / self.raw[0]["filename"]
        original = image_data(self.frames[0])
        path.write_bytes(original)
        reference = {"reference_file": path.name, "revision": "one"}
        prepared, report = CalibrationSession(dataset).prepare(reference)
        data, header = read_image(prepared, calibrated=True)
        self.assertEqual(report["applied"], [])
        self.assertEqual(report["existing_steps"], ["bias", "dark", "flat"])
        self.assertEqual(report["masked_bad_pixels"], 1)
        self.assertTrue(np.isnan(data[2, 3]))
        expected = np.arange(168, dtype=np.float32).reshape(12, 14)
        self.assertTrue(np.array_equal(data[np.isfinite(data)], expected[np.isfinite(data)]))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(header["L1IDFLAT"], "master-flat.fits")
        self.assertEqual(calibrate_reference(dataset, reference)[0], prepared)

    def import_run(self, **patches):
        (self.root / MANIFEST).write_text(json.dumps(self.run))
        self.downloads = {raw["url"]: image_data(frame_record(raw, self.search)) for raw in self.raw}
        session = MagicMock()
        session.__enter__.return_value = session
        def get(url, **kwargs):
            raw = next(raw for raw in self.raw if raw["url"] == url)
            response = MagicMock()
            response.__enter__.return_value = response
            response.status_code = 200
            response.headers = {}
            response.iter_content.return_value = [self.downloads[url]]
            return response
        session.get.side_effect = get
        return session

    def test_live_scoped_lookup_hands_off_one_complete_sequence_without_repeating_pages(self):
        search = query("HAT-P-32", "2020-11-13", "2020-11-13", camera="kb92", filter="V",
                       site="elp", telescope_id="0m4a", grouping="night")
        calls = []

        def page(params):
            calls.append(params["offset"])
            return {"results": self.raw[params["offset"]:params["offset"] + 3]}

        archive = Archive(api=page, remember=False, page_size=3)
        listing = archive.listing(**search)
        self.run = archive.select(listing["runs"][0]["id"], search)
        self.assertEqual(calls, [0, 3, 6])  #full last page needs terminator
        self.assertNotIn("X-Amz", json.dumps([listing, self.run]))
        session = self.import_run()
        with patch("app.lco.archive", archive), patch("app.lco.api_json", side_effect=AssertionError("duplicate scan")), \
                patch("app.lco.requests.Session", return_value=session), \
                patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, Event())
        self.assertEqual(len(list((self.root / "dataset/science").iterdir())), 6)
        self.assertIsNone(archive.take_verified_links(self.run))
        self.assertNotIn("X-Amz", (self.root / "dataset/lco-provenance.json").read_text())

    def test_scoped_handoff_rejects_old_changed_unscoped_or_ambiguous_pages(self):
        search = query("HAT-P-32", "2020-11-13", "2020-11-13", "123", camera="kb92", filter="V",
                       site="elp", telescope_id="0m4a")

        def lookup(params, raw):
            archive = Archive(api=lambda **_: {"results": raw}, remember=False)
            listing = archive.listing(**params)
            manifest = archive.select(listing["runs"][0]["id"], params)
            return archive, manifest

        archive, manifest = lookup(search, self.raw)
        manifest["files"] = manifest["files"][:-1]
        self.assertIsNone(archive.take_verified_links(manifest))
        with patch("app.lco.time.monotonic", return_value=10):
            archive, manifest = lookup(search, self.raw)
        with patch("app.lco.time.monotonic", return_value=30):
            self.assertIsNone(archive.take_verified_links(manifest))
        for params, raw in [(self.search, self.raw), (search, self.raw + [self.raw[-1]]),
                            (search, [dict(self.raw[0], url=""), *self.raw[1:]])]:
            archive, manifest = lookup(params, raw)
            self.assertIsNone(archive.take_verified_links(manifest))

    def test_import_refreshes_metadata_in_bulk_and_publishes_a_complete_original_archive(self):
        session = self.import_run()
        with patch("app.lco.api_json", return_value={"results": self.raw}), patch("app.lco.requests.Session", return_value=session), \
             patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, Event())
        dataset = self.root / "dataset"
        self.assertEqual(len(list((dataset / "science").iterdir())), 6)
        self.assertEqual((dataset / "science" / self.raw[0]["filename"]).read_bytes(), self.downloads[self.raw[0]["url"]])
        self.assertNotIn("X-Amz", (dataset / "lco-provenance.json").read_text())
        self.assertFalse((self.root / "lco.zip").exists())
        self.assertFalse((self.root / ".lco-downloading").exists())

    def test_inspection_reuses_verified_headers_only_for_unchanged_files(self):
        from app.inspector import _image_header
        self.raw = [raw_frame(index) for index in range(1, 22)]
        self.run = {**group_runs([frame_record(row, self.search) for row in self.raw])[0], "query": self.search}
        session = self.import_run()
        with patch("app.lco.api_json", return_value={"results": self.raw}), \
             patch("app.lco.requests.Session", return_value=session):
            headers = import_archive(self.root, lambda *_: None, Event())
        dataset = self.root / "dataset"
        args = dict(archive=dataset / "lco-provenance.json", dataset=dataset, output=self.root / "output",
                    observer_code="TEST", build_initialization=False)
        expected = prepare_observation(**args)
        review = self.root / "observation-review.json"
        original = review.read_bytes()
        updates = []
        with patch("app.inspector._image_header", wraps=_image_header) as read, \
             patch("app.inspector.monotonic", return_value=1.):
            self.assertEqual(prepare_observation(**args, lco_headers=headers,
                                                 inspection_progress=lambda _, msg: updates.append(msg)), expected)
            self.assertEqual(updates, ["Verifying imported FITS 0 of 21", "Verifying imported FITS 21 of 21",
                                       "Checking calibration frames", "Reading FITS headers 0 of 21",
                                       "Reading FITS headers 21 of 21"])
            read.assert_not_called()
            self.assertEqual(review.read_bytes(), original)
            image = dataset / "science" / self.raw[0]["filename"]
            replacement = self.root / "replacement"
            data = image.read_bytes()
            replacement.write_bytes(data)
            replacement.replace(image)
            self.assertEqual(prepare_observation(**args, lco_headers=headers), expected)
            read.assert_called_once_with(image)
            image.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "integrity check"):
                prepare_observation(**args, lco_headers=headers)

    def test_progressing_import_is_not_cut_off_after_twenty_minutes(self):
        session = self.import_run()
        clock = [0.]
        def validate(data, frame):
            header = validated_header(data, frame)
            clock[0] += 300  #import time passes twenty minutes
            return header
        with patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.requests.Session', return_value=session), \
             patch('app.lco.time.monotonic', side_effect=lambda: clock[0]), \
             patch('app.lco.validated_header', side_effect=validate), \
             patch('app.lco_resources.shutil.disk_usage', return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, Event())
        self.assertTrue((self.root / 'dataset/lco-provenance.json').is_file())
        self.assertEqual(session.get.call_count, 6)

    def test_changed_or_unavailable_frames_never_publish_a_partial_import(self):
        session = self.import_run()
        with patch("app.lco.api_json", return_value={"results": self.raw[:-1]}), patch("app.lco.requests.Session", return_value=session):
            with self.assertRaisesRegex(ValueError, "changed or is no longer public"):
                import_archive(self.root, lambda *_: None, Event())
        session.get.assert_not_called()
        self.assertFalse((self.root / "lco.zip").exists())

        cancel = Event(); cancel.set()
        with self.assertRaises(ReductionCancelled): import_archive(self.root, lambda *_: None, cancel)
        self.assertFalse((self.root / "lco.zip").exists())

    def test_night_import_refreshes_all_component_requests_and_preserves_original_files(self):
        self.raw = [raw_frame(i, request_id=1000 + i) for i in range(1, 7)]
        self.search = query("HAT-P-32", "2020-11-13", "2020-11-13", grouping="night")
        self.frames = [frame_record(raw, self.search) for raw in self.raw]
        self.run = {**group_runs(self.frames, combine_requests=True)[0], "query": self.search}
        session = self.import_run()
        def listing(**kwargs):
            self.assertNotIn("REQNUM", kwargs["params"])
            return {"results": self.raw, "next": None}
        with patch("app.lco.api_json", side_effect=listing), patch("app.lco.requests.Session", return_value=session), \
             patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, Event())
        provenance = json.loads((self.root / "dataset/lco-provenance.json").read_text())
        self.assertEqual(len(provenance["files"]), 6)
        self.assertEqual(provenance["request_ids"], [str(1000 + i) for i in range(1, 7)])
        self.assertEqual({frame["request"] for frame in provenance["files"]}, {1000 + i for i in range(1, 7)})
        for raw in self.raw:
            self.assertEqual((self.root / "dataset/science" / raw["filename"]).read_bytes(), self.downloads[raw["url"]])

    def test_interrupted_download_cleans_only_unpublished_import_scratch(self):
        session = self.import_run()
        stale = self.root / ".lco-downloading-abcdefgh"
        stale.mkdir(); (stale / "partial.fits.fz").write_bytes(b"partial")
        protected = self.root / ".lco-downloading-originals"
        protected.mkdir(); (protected / "keep").write_bytes(b"keep")
        get = session.get.side_effect
        calls = 0
        def fail(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls >= 2:
                raise requests.Timeout("fixture")
            return get(*args, **kwargs)
        session.get.side_effect = fail
        with patch("app.lco.api_json", return_value={"results": self.raw}), patch("app.lco.requests.Session", return_value=session):
            with self.assertRaisesRegex(ValueError, "Could not download an LCO image"):
                import_archive(self.root, lambda *_: None, Event())
        self.assertFalse((self.root / "dataset").exists())
        self.assertFalse(stale.exists())
        cached = self.root / ('.lco-downloading-' + self.run['id'])
        first = cached / 'science' / self.raw[0]['filename']
        self.assertEqual(first.read_bytes(), self.downloads[self.raw[0]['url']])
        self.assertEqual(set(p.name for p in self.root.glob(".lco-downloading-*")), {protected.name, cached.name})
        self.assertTrue((self.root / MANIFEST).is_file())

        session.get.reset_mock()
        session.get.side_effect = get
        with patch('app.lco.api_json', return_value={'results': self.raw[:-1]}), \
             patch('app.lco.requests.Session', return_value=session):
            with self.assertRaisesRegex(ValueError, 'changed or is no longer public'):
                import_archive(self.root, lambda *_: None, Event())
        session.get.assert_not_called()
        self.assertFalse((self.root / 'dataset').exists())
        with patch('app.lco.api_json', return_value={'results': self.raw}) as api, \
             patch('app.lco.requests.Session', return_value=session), \
             patch('app.lco_resources.shutil.disk_usage', return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)), \
             patch('app.lco_resources.check_import_space', wraps=check_import_space) as space:
            import_archive(self.root, lambda *_: None, Event())
        self.assertEqual(api.call_count, 1, 'A resumed import must recheck the public sequence')
        self.assertEqual(session.get.call_count, 5, 'Keep the first verified FITS across attempts')
        self.assertNotIn(self.raw[0]['url'], [call.args[0] for call in session.get.call_args_list])
        self.assertEqual(space.call_args_list[0].kwargs['written_bytes'], len(self.downloads[self.raw[0]['url']]))
        self.assertFalse(cached.exists())

    def test_corrupted_cached_frame_is_downloaded_again_before_publish(self):
        session = self.import_run()
        cancel = Event()
        def stop(progress, message):
            if message == 'Downloading LCO FITS 1 of 6':  #one completed validated original
                cancel.set()
        with patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.requests.Session', return_value=session):
            with self.assertRaises(ReductionCancelled):
                import_archive(self.root, stop, cancel)
        cached = self.root / ('.lco-downloading-' + self.run['id']) / 'science' / self.raw[0]['filename']
        data = bytearray(cached.read_bytes())
        data[-1] ^= 1  #stored checksum must catch this
        cached.write_bytes(data)
        session.get.reset_mock()
        with patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.requests.Session', return_value=session), \
             patch('app.lco_resources.shutil.disk_usage', return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, Event())
        self.assertEqual(session.get.call_count, 6)
        self.assertEqual((self.root / 'dataset/science' / self.raw[0]['filename']).read_bytes(), self.downloads[self.raw[0]['url']])

    def test_trickling_frame_still_has_a_per_file_deadline(self):
        session = self.import_run()
        get = session.get.side_effect
        clock = [0.]
        def slow(url, **kwargs):
            response = get(url, **kwargs)
            def chunks(*args):
                clock[0] += 121
                yield self.downloads[url]
            response.iter_content.side_effect = chunks
            return response
        session.get.side_effect = slow
        cancel = Event()
        with patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.requests.Session', return_value=session), \
             patch('app.lco.time.monotonic', side_effect=lambda: clock[0]), patch.object(cancel, 'wait', return_value=False):
            with self.assertRaisesRegex(ValueError, 'Could not download an LCO image'):
                import_archive(self.root, lambda *_: None, cancel)
        self.assertEqual(session.get.call_count, 3)
        self.assertFalse((self.root / 'dataset').exists())

    def test_saved_download_symlinks_cannot_write_outside_the_job(self):
        session = self.import_run()
        with tempfile.TemporaryDirectory() as outside:
            marker = Path(outside) / 'keep'
            marker.write_bytes(b'preserved')
            cache = self.root / ('.lco-downloading-' + self.run['id'])
            cache.mkdir()
            (cache / 'science').symlink_to(outside, target_is_directory=True)
            with patch('app.lco.api_json'), patch('app.lco.requests.Session', return_value=session):
                with self.assertRaisesRegex(ValueError, 'Invalid saved LCO download'):
                    import_archive(self.root, lambda *_: None, Event())
            self.assertEqual(marker.read_bytes(), b'preserved')
            session.get.assert_not_called()

    def test_transient_download_failure_reuses_prior_files_and_completes_the_night(self):
        session = self.import_run()
        get = session.get.side_effect
        calls = []
        def transient(url, **kwargs):
            calls.append(url)
            if len(calls) == 2:
                raise requests.Timeout("transient fixture")
            return get(url, **kwargs)
        session.get.side_effect = transient
        cancel = Event()
        with patch("app.lco.api_json", return_value={"results": self.raw}), patch("app.lco.requests.Session", return_value=session), \
             patch.object(cancel, "wait", return_value=False), \
             patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(20*1024**3, 0, 20*1024**3)):
            import_archive(self.root, lambda *_: None, cancel)
        self.assertEqual(len(calls), 7)
        self.assertEqual(calls.count(self.raw[0]["url"]), 1)
        self.assertEqual(calls[1], calls[2])
        self.assertEqual(len(list((self.root / "dataset/science").iterdir())), 6)

    def test_historical_qhy_short_exposures_do_not_silently_use_bad_metadata(self):
        for camera, site, telescope in (("sq30", "ogg", "0m4c"), ("sq45", "cpt", "0m4b"),
                                        ("sq38", "coj", "0m4b")):
            frame = frame_record(raw_frame(instrument_id=camera, site_id=site, telescope_id=telescope, exposure_time=.1), self.search)
            with self.subTest(camera=camera), self.assertRaisesRegex(ValueError, "known timing/exposure metadata"):
                validate_image(image_data(frame, REQTIME=.05), frame)
        normal = {**frame, "exposure": 45.}
        self.assertEqual(validate_image(image_data(normal, REQTIME=45.), normal), (14,12))

    def test_fpacked_files_are_inspected_with_lco_coordinates_and_explicit_filter_mapping(self):
        source = self.root / "input.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("science/frame.fits.fz", image_data(self.frames[0], FILTER="rp"))
            archive.writestr("lco-skyflat.fits.fz", image_data(self.frames[0], FILTER="rp", OBSTYPE="SKYFLAT"))
        metadata = prepare_observation(archive=source, dataset=self.root / "dataset", output=self.root / "output", observer_code="TEST", build_initialization=False)
        self.assertEqual(metadata.frame_count, 1)
        self.assertEqual(metadata.telescope, "LCO ELP 0m4a")
        review = json.loads((self.root / "observation-review.json").read_text())
        self.assertEqual(review["settings"]["planet_name"], "HAT-P-32 b")
        self.assertEqual(review["settings"]["filter_name"], "Sloan r")
        self.assertEqual(review["settings"]["longitude"], -104.01)

    def test_diffuser_filter_identity_survives_search_and_grouping(self):
        from app.lco_filters import filter_profile
        raw = raw_frame(primary_optical_element="gp*diffuser", site_id="ogg", telescope_id="2m0a", instrument_id="ep04")
        frame = frame_record(raw, self.search)
        self.assertIsNotNone(frame)
        self.assertEqual(frame["filter"], "gp*diffuser")
        scoped = query("HAT-P-32", filter="gp*diffuser")
        self.assertEqual(scoped["filter"], frame["filter"])
        self.assertEqual(filter_profile({"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": "ep04", "FILTER": frame["filter"]})["name"], "Sloan g")

    def test_lco_jobs_require_one_reviewed_source_and_a_valid_search(self):
        good = dict(job_id="test-job", archive_path="input.zip", inspect_only=True, lco_run="a"*64, lco_query=self.search)
        self.assertEqual(ReductionRequest(**good).lco_query["target"], "HAT-P-32")
        for change in [{"inspect_only": False}, {"microobservatory_run": "b"*64}, {"lco_query": {"target": "x"}}, {"lco_run": None}]:
            with self.assertRaises(ValueError): ReductionRequest(**{**good, **change})

    def test_reduction_staging_uses_masked_science_once_and_keeps_lco_provenance(self):
        source = self.root / "input.zip"
        original_bytes = image_data(self.frames[0], PROPID="education", REQNUM=123)
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("science/frame.fits.fz", original_bytes)
        selection = ReductionSelection(reference_frame="science/frame.fits.fz", target=(5, 5), comparisons=[(10, 8)],
            planet_name="HAT-P-32 b", pixel_binning="1x1", filter_name="V", latitude=30.68, longitude=-104.01, elevation=2030)
        metadata = prepare_observation(archive=source, dataset=self.root / "dataset", output=self.root / "output",
            observer_code="TEST", build_initialization=True, selection=selection)
        initialization = json.loads(Path(metadata.initialization_path).read_text())
        info = initialization["user_info"]
        self.assertIsNone(info["Directory of Flats"])
        self.assertIsNone(info["Directory of Darks"])
        self.assertIn("Public LCO archival data", info["Observing Notes"])
        staged = list(Path(info["Directory with FITS files"]).glob("*.fits"))
        self.assertEqual(len(staged), 1)
        with self.assertRaises(IndexError):
            fits.getdata(staged[0])  #missing child adapter fails closed
        with native_lco_inputs(self.root):
            data = fits.getdata(staged[0])
        self.assertTrue(np.isnan(data[2, 3]))
        self.assertEqual(data[3, 4], 46.)
        original = self.root / "dataset" / "science" / "frame.fits.fz"
        self.assertEqual(original.read_bytes(), original_bytes)


if __name__ == "__main__":
    unittest.main()
