import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import subprocess
import sys
import os
from threading import Event
import unittest
from unittest.mock import patch
import zipfile

from app.inspector import _safe_extract, prepare_observation, calibration_review
from app.lco_archive import directory_members
from app.calibration import CalibrationSession
from app.preview import calibrated_selection_preview
from app.reference_context import reference_context
from app.lco import Archive, MANIFEST, frame_record, group_runs, import_archive, query
from app.lco_resources import available_memory, check_import_space, download_limit, download_workers, memory_required, overlap_downloads, GIB
from app.models import ReductionSelection, FrameExclusionsRequest, ComparisonDiagnosticsRequest
from test_lco import raw_frame, image_data


class ResourceTests(unittest.TestCase):
    def test_detector_geometry_is_budgeted_before_raw_transfers(self):
        from app.lco_resources import initial_import_bytes
        files = [{"bytes_expected": 15_000_000}] * 112
        base = initial_import_bytes({"files": files})
        self.assertEqual(initial_import_bytes({"provider": "noirlab", "layout": "y4kcam-1x1", "files": files}),
                         base + 4058 * 4064 * 16)
        self.assertEqual(initial_import_bytes({"provider": "eso", "files": [{}]}),
                         initial_import_bytes({"files": [{}]}) + 2048 * 2048 * 16)
        estimates = [{"estsize": 5986}, {"estsize": 4700}, {}, {"estsize": 0}, {"estsize": -1}]
        self.assertEqual(initial_import_bytes({"provider": "eso", "files": estimates}),
                         initial_import_bytes({"files": estimates}) + 2048 * 2048 * 16 + 10_686_000)

    def test_overlapping_downloads_cannot_both_claim_the_same_space(self):
        from app.lco_resources import import_budget, import_written, pending_import_bytes
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"EXOPLANET_WORLD_MIN_FREE_BYTES": str(GIB)}), \
                patch("app.lco_resources.shutil.disk_usage") as usage:
            parent = Path(temp)
            a, b, small = (parent / name for name in ("first", "second", "small"))
            usage.return_value.free = 3 * GIB

            def admit(job, size=GIB, saved=0):
                return check_import_space(job, 1, 32, 32, downloaded=1, total_bytes=size, written_bytes=saved)

            with import_budget(a):
                admit(a)
                self.assertEqual(pending_import_bytes(parent), GIB)
                self.assertEqual(pending_import_bytes(parent / "other"), 0)
                import_written(a, GIB // 4)
                usage.return_value.free -= GIB // 4
                self.assertEqual(pending_import_bytes(parent), 3 * GIB // 4)
                with self.assertRaisesRegex(ValueError, "complete sequence needs"):
                    with import_budget(b):
                        admit(b)
                with self.assertRaisesRegex(ValueError, "complete sequence needs"):
                    with import_budget(b):
                        self.fail("retry should wait before fetching")
                with import_budget(small):
                    admit(small, GIB // 8)
                admit(a, saved=GIB // 4)
                self.assertEqual(pending_import_bytes(parent), 3 * GIB // 4)
            self.assertEqual(pending_import_bytes(parent), 0)
            with import_budget(b):
                admit(b)

    def test_small_download_preserves_working_room_for_large_camera(self):
        from app.lco_resources import import_budget
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"EXOPLANET_WORLD_MIN_FREE_BYTES": str(GIB)}), \
                patch("app.lco_resources.shutil.disk_usage") as usage:
            large, small = Path(temp) / "large", Path(temp) / "small"
            usage.return_value.free = 3 * GIB
            with import_budget(large):
                check_import_space(large, 1, 4096, 4096, downloaded=1, total_bytes=GIB, written_bytes=0)
                with self.assertRaisesRegex(ValueError, "complete sequence needs"):
                    with import_budget(small):
                        check_import_space(small, 1, 32, 32, downloaded=1, total_bytes=GIB // 3, written_bytes=0)
                usage.return_value.free += GIB // 8
                with import_budget(small):
                    check_import_space(small, 1, 32, 32, downloaded=1, total_bytes=GIB // 3, written_bytes=0)

    def test_cancelled_transfer_releases_space_and_stale_estimates_expire(self):
        from app.lco_resources import import_budget, pending_import_bytes
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"EXOPLANET_WORLD_MIN_FREE_BYTES": str(GIB)}), \
                patch("app.lco_resources.shutil.disk_usage") as usage, patch("app.lco_resources.monotonic") as clock:
            root = Path(temp) / "night"
            usage.return_value.free = 4 * GIB
            with self.assertRaises(InterruptedError):
                with import_budget(root):
                    check_import_space(root, 1, 32, 32, downloaded=1, total_bytes=GIB, written_bytes=0)
                    raise InterruptedError()
            self.assertEqual(pending_import_bytes(root.parent), 0)
            clock.return_value = 10
            usage.return_value.free = 2 * GIB
            with self.assertRaisesRegex(ValueError, "complete sequence needs"):
                with import_budget(root):
                    check_import_space(root, 1, 32, 32, downloaded=1, total_bytes=GIB, written_bytes=0)
            clock.return_value += 901
            with import_budget(root):
                check_import_space(root, 1, 32, 32, downloaded=1, total_bytes=GIB // 8, written_bytes=0)

    def test_manifest_estimate_matches_first_frame_check(self):
        from app.lco_resources import initial_import_bytes
        files = [{} for _ in range(274)]
        with patch('app.lco_resources.shutil.disk_usage') as usage:
            usage.return_value.free = 8 * GIB
            measured = check_import_space(Path("/unused"), 274, 2048, 2056,
                                          downloaded=1, total_bytes=6_000_000, written_bytes=0)
        self.assertEqual(initial_import_bytes({"files": files}, (6_000_000, 2048, 2056)), measured["additional_disk_bytes"])
        first = [{"bytes_expected": 100}, {"bytes_expected": 300}, {}, {"bytes_expected": -20}]
        self.assertEqual(initial_import_bytes({"files": first}), 512 * 1024**2 + 4 * 65536 + 400)
        self.assertEqual(initial_import_bytes({"files": []}), 0)

    def test_insufficient_space_precedes_new_job_and_preserves_existing_rows(self):
        from fastapi.testclient import TestClient
        from app.lco_resources import import_budget
        from app.models import JobState
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            "EXOPLANET_WORLD_WORKER_TOKEN": "test-capacity", "EXOPLANET_WORLD_WORK_ROOT": temporary + "/work",
            "EXOPLANET_WORLD_DATA_ROOT": temporary + "/data", "EXOPLANET_WORLD_MIN_FREE_BYTES": str(GIB)}):
            from app import main
            request = {"job_id": "night-1", "archive_path": "night-1/input.zip", "inspect_only": True,
                       "liverpool_run": "e" * 64, "liverpool_query": {"target": "TRAPPIST-1", "night": "2018-08-18", "instrument": "IO:O"}}
            headers = {"Authorization": "Bearer test-capacity"}
            with patch.object(main, "store", main.JobStore()), patch.object(main, "cleanup_storage"), \
                    patch.object(main.liverpool, "select", return_value={"files": [{}] * 274}), \
                    patch.object(main.liverpool, "first_image", return_value=(6_000_000, 2048, 2056)), \
                    patch("app.storage.shutil.disk_usage") as usage, patch.object(main, "submit_job") as submit:
                client = TestClient(main.app)
                for free in (GIB, 2 * GIB):
                    usage.return_value.free = free
                    response = client.post("/jobs", headers=headers, json=request)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers.get("X-Archive-Retry"), "capacity")
                    self.assertIsNone(main.store.get("night-1"))
                    self.assertFalse((main.store.path.parent / "night-1").exists())
                    submit.assert_not_called()
                eso_request = {"job_id": "eso-night", "archive_path": "eso-night/input.zip", "inspect_only": True,
                               "archive_provider": "eso", "archive_run": "e" * 64,
                               "archive_query": {"target": "WASP-163", "night": "2021-07-06", "instrument": "SPECULOOS3"}}
                manifest = {"provider": "eso", "files": [{"estsize": 5000}] * 220}
                with patch.object(main.raw_archives, "select", return_value=manifest):
                    usage.return_value.free = 2 * GIB
                    response = client.post("/jobs", headers=headers, json=eso_request)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers.get("X-Archive-Retry"), "capacity")
                    self.assertIsNone(main.store.get("eso-night"))
                    self.assertFalse((main.store.path.parent / "eso-night").exists())
                    submit.assert_not_called()
                usage.return_value.free = 6 * GIB
                other = main.store.path.parent.resolve() / "other"
                with import_budget(other):
                    check_import_space(other, 1, 32, 32, downloaded=1, total_bytes=3 * GIB, written_bytes=0)
                    response = client.post("/jobs", headers=headers, json=request)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers.get("X-Archive-Retry"), "capacity")
                    self.assertIsNone(main.store.get("night-1"))
                    self.assertFalse((main.store.path.parent / "night-1").exists())
                    submit.assert_not_called()
                self.assertTrue(client.post("/jobs", headers=headers, json=request).is_success)
                submit.assert_called_once()
                self.assertEqual(main.store.get("night-1").state, JobState.QUEUED)
                usage.return_value.free = GIB
                response = client.post("/jobs", headers=headers, json=request)
                self.assertEqual(response.status_code, 507)
                self.assertNotIn("X-Archive-Retry", response.headers)
                self.assertEqual(main.store.get("night-1").state, JobState.QUEUED)
                self.assertTrue(client.post("/jobs", headers=headers, json={
                    "job_id": "file-1", "archive_path": "file-1/input.zip", "inspect_only": True}).status_code == 507)

    def test_download_overlap_requires_an_extra_buffer_budget(self):
        for available, workers, expected in [(None, 4, False), (4*GIB, 4, False),
                (5*GIB-1, 4, False), (5*GIB, 4, True), (3*GIB, 2, True),
                (2*GIB, 2, False), (10*GIB, 1, False), (10*GIB, 5, False)]:
            with self.subTest(available=available, workers=workers), \
                 patch('app.lco_resources.available_memory', return_value=available):
                self.assertEqual(overlap_downloads(workers), expected)

    def test_download_concurrency_has_a_memory_budget_and_unknown_hosts_stay_serial(self):
        for available, expected in [(None, 1), (GIB // 2, 1), (2 * GIB, 2), (20 * GIB, 4)]:
            with patch('app.lco_resources.available_memory', return_value=available):
                self.assertEqual(download_workers(), expected)

    def test_cgroup_headroom_can_be_smaller_than_host_available_memory(self):
        values = {"/proc/meminfo": "MemAvailable: 8388608 kB\n", "/proc/self/cgroup": "0::/worker\n",
                  "/sys/fs/cgroup/worker/memory.max": str(2 * GIB),
                  "/sys/fs/cgroup/worker/memory.current": str(3 * GIB // 2),
                  "/sys/fs/cgroup/memory.max": "max"}
        def read(path, *args, **kwargs):
            if str(path) not in values:
                raise FileNotFoundError(path)
            return values[str(path)]
        with patch.object(Path, "read_text", autospec=True, side_effect=read):
            self.assertEqual(available_memory(), GIB // 2)
            self.assertEqual(download_limit(), GIB // 8)

    def test_dimensions_and_real_byte_sizes_control_admission_not_frame_count(self):
        disk = shutil._ntuple_diskusage(2 * GIB, 0, 2 * GIB)
        with patch("app.lco_resources.shutil.disk_usage", return_value=disk), patch.dict("os.environ", {"EXOPLANET_WORLD_MIN_FREE_BYTES": str(GIB)}):
            small = check_import_space(Path("/unused"), 662, 32, 32, downloaded=1, total_bytes=10000, written_bytes=0)
            self.assertEqual(small["frames"], 662)
            with self.assertRaisesRegex(ValueError, "complete sequence needs"):
                check_import_space(Path("/unused"), 662, 4096, 4096, downloaded=1, total_bytes=10_000_000, written_bytes=0)

    def test_larger_later_files_recalculate_the_remaining_storage_budget(self):
        with patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(2 * GIB, 0, 2 * GIB)), \
             patch.dict("os.environ", {"EXOPLANET_WORLD_MIN_FREE_BYTES": str(GIB)}):
            check_import_space(Path("/unused"), 10, 32, 32, downloaded=1, total_bytes=1024**2, written_bytes=0)
            with self.assertRaises(ValueError):
                check_import_space(Path("/unused"), 10, 32, 32, downloaded=2, total_bytes=512 * 1024**2, written_bytes=1024**2)

    def test_memory_estimate_grows_with_the_photometry_grid_and_never_blocks(self):
        #estimate returned for telemetry not admission
        with patch("app.lco_resources.available_memory", return_value=GIB):
            small = memory_required(662, 128, 128)
            large = memory_required(9000, 128, 128)
            self.assertGreater(large, small)


class NativeLcoTests(unittest.TestCase):
    def setUp(self):
        serial = patch('app.lco_resources.download_workers', return_value=1)
        serial.start(); self.addCleanup(serial.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.search = query("HAT-P-32", "2020-11-13", "2020-11-13", "123", camera="kb92", filter="V", site="elp", telescope_id="0m4a")

    def source(self, count):
        self.rows = [raw_frame(index + 1, observation_date="2020-11-14T05:00:00Z") for index in range(count)]
        self.frames = [frame_record(row, self.search) for row in self.rows]
        self.manifest = {**group_runs(self.frames)[0], "query": self.search}
        (self.root / MANIFEST).write_text(json.dumps(self.manifest))
        self.payload = image_data(self.frames[0])

    def publish(self, *, clock=None):
        active, peak, downloads = 0, 0, 0
        payload = self.payload
        class Response:
            status_code = 200
            headers = {"Content-Length": str(len(payload))}
            def __enter__(self):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                return self
            def __exit__(self, *args):
                nonlocal active
                active -= 1
            def raise_for_status(self):
                pass
            def iter_content(self, size):
                yield payload
        class Session:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def get(self, *args, **kwargs):
                nonlocal downloads
                downloads += 1
                if clock is not None:
                    clock[0] += 1
                return Response()
        def api(*args, params=None, **kwargs):
            offset, limit = params["offset"], params["limit"]
            return {"results": self.rows[offset:offset + limit], "next": None}
        with patch("app.lco.api_json", side_effect=api), patch("app.lco.requests.Session", Session), \
             patch("app.lco_resources.available_memory", return_value=20 * GIB), \
             patch("app.lco_resources.shutil.disk_usage", return_value=shutil._ntuple_diskusage(20 * GIB, 0, 20 * GIB)):
            import_archive(self.root, lambda *_: None, Event())
        return downloads, peak

    def test_3212_frame_import_finishes_after_simulated_53_minutes_and_opens_review(self):
        self.source(3212)
        clock = [0.]
        with patch('app.lco.time.monotonic', side_effect=lambda: clock[0]):
            self.assertEqual(self.publish(clock=clock), (3212, 1))
        self.assertGreater(clock[0], 1200)
        dataset = self.root / 'dataset'
        metadata = prepare_observation(archive=dataset / 'lco-provenance.json', dataset=dataset,
            output=self.root / 'output', observer_code='TEST', build_initialization=False)
        self.assertEqual(metadata.frame_count, 3212)
        self.assertEqual(len(json.loads((self.root / 'observation-review.json').read_text())['frames']), 3212)
        self.assertFalse(list(self.root.glob('.lco-downloading-*')))
        self.assertFalse(list(self.root.glob('.lco-checksums-*')))

    def test_662_frames_import_and_stage_as_one_reduction_without_legacy_zip_caps(self):
        self.source(662)
        with patch.dict("os.environ", {"EXOPLANET_WORLD_MAX_ARCHIVE_FILES": "2", "EXOPLANET_WORLD_MAX_UPLOAD_BYTES": "128", "EXOPLANET_WORLD_MAX_UNPACKED_BYTES": "128"}):
            self.assertEqual(self.publish(), (662, 1), "Downloads must not accumulate concurrent image buffers")
            dataset = self.root / "dataset"
            archive = dataset / "lco-provenance.json"
            before = hashlib.sha256(archive.read_bytes()).hexdigest()
            metadata = prepare_observation(archive=archive, dataset=dataset, output=self.root / "output",
                                           observer_code="TEST", build_initialization=False)
            self.assertEqual(metadata.frame_count, 662)
            first = dataset / "science" / self.rows[0]["filename"]
            modified = first.stat().st_mtime_ns
            selection = ReductionSelection(reference_frame="science/" + self.rows[0]["filename"],
                target=(5, 5), comparisons=[(10, 8)], planet_name="HAT-P-32 b", pixel_binning="1x1", filter_name="V",
                latitude=30.68, longitude=-104.01, elevation=2030)
            metadata = prepare_observation(archive=archive, dataset=dataset, output=self.root / "output",
                                           observer_code="TEST", selection=selection)
            self.assertEqual(metadata.frame_count, 662)
            self.assertEqual(len(list((self.root / "science-input").glob("*.fits"))), 662)
            from app.storage import tree_size
            self.assertLess(tree_size(self.root / "science-input"), 662 * 32768)
            self.assertLess(tree_size(self.root / "preview-calibration"), 662 * 4096)
            self.assertFalse(list((self.root / "preview-calibration").rglob("*.fits")))
            self.assertFalse((self.root / "lco.zip").exists())
            initialization = json.loads(Path(metadata.initialization_path).read_text())
            self.assertEqual(initialization["user_info"]["Directory with FITS files"], str(self.root / "science-input"))
            self.assertEqual(first.stat().st_mtime_ns, modified, "Existing originals must be reused")
            self.assertEqual(first.read_bytes(), self.payload)
            self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), before)
            exclusions = ["science/" + row["filename"] for row in self.rows[1:]]
            self.assertEqual(len(FrameExclusionsRequest(revision="a" * 64, excluded_frames=exclusions).excluded_frames), 661)
            self.assertEqual(len(ComparisonDiagnosticsRequest(reference_file=selection.reference_frame, revision="a" * 64,
                target=(5, 5), comparisons=[(10, 8)], excluded_frames=exclusions).excluded_frames), 661)
            self.assertEqual(len(ReductionSelection(**{**selection.model_dump(), "excluded_frames": exclusions}).excluded_frames), 661)
            uploaded = self.root / "user.zip"
            with zipfile.ZipFile(uploaded, "w") as bundle:
                for file in dataset.rglob("*"):
                    if file.is_file(): bundle.write(file, file.relative_to(dataset).as_posix())
            with self.assertRaisesRegex(ValueError, "ZIP must contain"):
                _safe_extract(uploaded, self.root / "other-dataset")

    def test_scoped_lookup_continues_past_1000_frames_and_requires_the_final_page(self):
        self.source(1105)
        def api(*args, params=None, **kwargs):
            return {"results": self.rows[params["offset"]:params["offset"] + params["limit"]], "next": None}
        with patch("app.lco.api_json", side_effect=api) as requests:
            listing = Archive().listing(**self.search)
        self.assertFalse(listing["truncated"])
        self.assertEqual(listing["runs"][0]["frames"], 1105)
        self.assertIsNone(listing["runs"][0]["import_error"])
        self.assertEqual(requests.call_count, 12)
        with patch("app.lco.MAX_SEQUENCE_PAGES", 1), patch("app.lco.api_json", side_effect=api), \
             patch("app.lco.requests.Session") as session, patch("app.lco.download_image") as download:
            with self.assertRaisesRegex(ValueError, "complete LCO sequence"):
                import_archive(self.root, lambda *_: None, Event())
        session.assert_called_once()  #metadata pool closes before images
        session.return_value.__exit__.assert_called_once()
        download.assert_not_called()

    def test_native_inspection_opens_review_before_pixel_checks_and_reports_counts(self):
        self.source(6)
        self.publish()
        dataset = self.root / "dataset"
        updates = []
        with patch("app.inspector.frame_warning", side_effect=AssertionError("Decoded a whole science frame during inspection")), \
             patch("app.inspector._science_files", side_effect=AssertionError("Rescanned native science headers")), \
             patch("app.calibration._kind", side_effect=AssertionError("Rescanned all files for every preview")):
            metadata = prepare_observation(archive=dataset / "lco-provenance.json", dataset=dataset, output=self.root / "output",
                observer_code="TEST", build_initialization=False, inspection_progress=lambda *update: updates.append(update))
            review = json.loads((self.root / "observation-review.json").read_text())
            self.assertEqual(metadata.frame_count, 6)
            self.assertEqual(CalibrationSession(dataset).files, [])
            self.assertEqual(calibration_review(dataset, review["frames"])["counts"], {"darks": 0, "flats": 0, "biases": 0})
            #calibrated seek reads chosen original
            self.assertEqual(calibrated_selection_preview(dataset, reference_context(dataset))["width"], 14)
        fractions = [update[0] for update in updates]
        self.assertEqual(fractions, sorted(fractions))
        self.assertTrue(any("Verifying imported FITS 6 of 6" in message for _, message in updates))
        self.assertTrue(any("Reading FITS headers 6 of 6" in message for _, message in updates))
        self.assertTrue(all(frame["warning"] is None for frame in review["frames"]))

    def test_pending_native_preview_works_over_http_and_uploaded_frames_keep_preparation_guard(self):
        self.source(6)
        self.publish()
        dataset = self.root / "dataset"
        prepare_observation(archive=dataset / "lco-provenance.json", dataset=dataset, output=self.root / "output",
                            observer_code="TEST", build_initialization=False)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            identifier = "0dbfe5a1-b512-44e4-a87f-189e57494153"
            shutil.copytree(self.root, work / identifier)
            script = '''import sys
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import main
from app.models import ReductionStatus, JobState
identifier = sys.argv[1]
main.store.create(ReductionStatus(job_id=identifier, state=JobState.READY, progress=18, message="Data identified"))
client = TestClient(main.app)
pending = {"state":"preparing", "completed":0, "total":6, "frames":{}}
with patch.object(main.frame_preparation, "status", return_value=pending):
    response = client.get(f"/jobs/{identifier}/frames/5?view=calibrated", headers={"Authorization":"Bearer fixture"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["preview_view"] == "calibrated" and data["calibration"]["on_demand"]
    assert data["calibration"]["masked_bad_pixels"] == 1
    marker = main.store.path.parent / identifier / "lco-source.json"
    marker.rename(marker.with_suffix(".disabled"))
    response = client.get(f"/jobs/{identifier}/frames/5?view=calibrated", headers={"Authorization":"Bearer fixture"})
    assert response.status_code == 409, response.text
print("native preview ready; ordinary upload preparation guard preserved")
'''
            worker = str(Path(__file__).resolve().parents[1])
            result = subprocess.run([sys.executable, "-c", script, identifier], text=True, capture_output=True, timeout=30,
                env={**os.environ, "PYTHONPATH": worker, "EXOPLANET_WORLD_WORK_ROOT": str(work),
                     "EXOPLANET_WORLD_DATA_ROOT": str(work / "data"), "EXOPLANET_WORLD_WORKER_TOKEN": "fixture"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("ordinary upload preparation guard preserved", result.stdout)

    def legacy_archive(self):
        dataset = self.root / "dataset"
        archive = self.root / "lco.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
            for file in dataset.rglob("*"):
                if file.is_file(): bundle.write(file, file.relative_to(dataset).as_posix())
        return archive

    def test_legacy_zip_is_reused_and_keeps_integrity_and_membership_checks(self):
        self.source(6)
        self.publish()
        archive = self.legacy_archive()
        dataset = self.root / "dataset"
        _safe_extract(archive, dataset)
        before = archive.read_bytes()
        with patch("app.lco.api_json") as api:
            import_archive(self.root, lambda *_: None, Event())
        api.assert_not_called()
        self.assertEqual(before, archive.read_bytes())
        with zipfile.ZipFile(archive, "a") as bundle:
            bundle.writestr("unexpected.fits", b"extra")
        with self.assertRaisesRegex(ValueError, "differs from the selected sequence"):
            _safe_extract(archive, dataset)
        self.assertFalse((dataset / "unexpected.fits").exists())

    def test_browser_verified_frames_skip_the_second_hash_and_a_wrong_one_still_fails(self):
        from app import file_integrity
        self.source(6)
        self.publish()
        dataset = self.root / "dataset"
        archive = dataset / "lco-provenance.json"
        provenance = json.loads(archive.read_text())["files"]
        frames = {str(dataset / item["path"]): [item["bytes"], item["sha256"]] for item in provenance}
        self.addCleanup(file_integrity.remember_browser_frames, {})
        file_integrity.remember_browser_frames(frames)
        with patch("app.file_integrity_receipts.sys.platform", "emscripten"), \
                patch.object(file_integrity.hashlib, "file_digest", side_effect=AssertionError("reread a verified frame")):
            self.assertTrue(directory_members(archive, dataset))
        #unregistered digest never passes a frame
        first = provenance[0]
        file_integrity.remember_browser_frames({**frames, str(dataset / first["path"]): [first["bytes"], "0" * 64]})
        with patch("app.file_integrity_receipts.sys.platform", "emscripten"):
            with self.assertRaisesRegex(ValueError, "integrity check"):
                directory_members(archive, dataset)

    def test_native_directory_rejects_extra_missing_changed_or_symlinked_originals(self):
        self.source(6)
        self.publish()
        dataset = self.root / "dataset"
        archive = dataset / "lco-provenance.json"
        self.assertTrue(directory_members(archive, dataset))
        first = dataset / "science" / self.rows[0]["filename"]
        original = first.read_bytes()
        first.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, "integrity check"):
            directory_members(archive, dataset)
        self.assertNotEqual(first.read_bytes(), original, "Never overwrite a changed original")
        first.write_bytes(original)
        extra = dataset / "unexpected.fits"
        extra.write_bytes(b"extra")
        with self.assertRaisesRegex(ValueError, "differs from the selected sequence"):
            directory_members(archive, dataset)
        extra.unlink()
        first.unlink()
        with self.assertRaisesRegex(ValueError, "Invalid LCO provenance"):
            directory_members(archive, dataset)
        outside = self.root / "outside.fits"
        outside.write_bytes(original)
        first.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "original LCO frame changed"):
            directory_members(archive, dataset)
