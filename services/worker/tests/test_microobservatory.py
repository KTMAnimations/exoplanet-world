import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import numpy as np
import requests
from astropy.io import fits
from astropy.time import Time

from app.executions import ReductionCancelled
from app.microobservatory import Archive, DIRECTORY, FILE_ROOT, MANIFEST, Image, group_runs, import_archive, parse_directory, read_response, safe_file
from app.models import JobState, ReductionRequest, ReductionStatus
from app.store import JobStore


def image(name="WASP-52-one", stamp="2026-10-18T06:00:00+00:00", **changes):
    return replace(Image(FILE_ROOT + name + ".FITS", stamp, "Main", 60, "Clear", "WASP-52", "Cecilia", "AZ", "2026-10-17", False), **changes)


def row(name, stamp="18-Oct-2026 06:00:00", exposure="60", camera="Main", telescope="Cecilia", site="AZ", filter="Clear", target="WASP-52"):
    cells = [name, stamp, "JS9", f'<a href="{FILE_ROOT}{name}.FITS">FITS</a>', camera, exposure, filter, target, telescope, site, "guest", "166", "details", "clear"]
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def directory(*rows):
    return '<html><tbody id="data_view_body">' + "".join(rows) + "</tbody></html>"


def fits_data(item):
    output = io.BytesIO()
    fits.writeto(output, np.arange(100, dtype=np.int16).reshape(10, 10), fits.Header({
        "OBJECT": "Dark-C-" if item.dark else item.target, "TELESCOP": item.telescope,
        "INSTRUME": item.camera, "EXPTIME": item.exposure, "FILTER": item.filter,
        "DATE-OBS": item.observed_at, "XBINNING": 2, "YBINNING": 2,
    }))
    return output.getvalue()


def response(data, status=200):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status_code = status
    result.iter_content.return_value = [data]
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError("archive unavailable")
    return result


class DirectoryTests(unittest.TestCase):
    def test_local_midnight_and_utc_midnight_stay_in_the_observing_night(self):
        parsed = parse_directory(directory(row("a", "17-Oct-2026 23:50:00"), row("b", "18-Oct-2026 08:00:00"), row("Dark-C-c", "18-Oct-2026 13:30:00", filter="Opaque", target="Calibration")))
        runs = group_runs(parsed)
        self.assertEqual(len(runs), 1)
        self.assertEqual((runs[0]["night"], runs[0]["frames"], runs[0]["darks"]), ("2026-10-17", 2, 1))
        self.assertEqual(runs[0]["start"], "2026-10-17T23:50:00+00:00")

    def test_only_matching_night_instrument_site_and_exposure_darks_are_selected(self):
        science = image()
        dark = image("Dark-C-one", dark=True, target="Calibration", filter="Opaque")
        runs = group_runs([science, dark, replace(dark, url=FILE_ROOT+"bad.FITS", exposure=30),
                           replace(dark, url=FILE_ROOT+"other.FITS", night="2026-10-16"),
                           replace(dark, url=FILE_ROOT+"camera.FITS", camera="Finder"),
                           replace(dark, url=FILE_ROOT+"scope.FITS", telescope="Donald")])
        self.assertEqual(runs[0]["darks"], 1)
        self.assertEqual(runs[0]["files"][-1]["url"], dark.url)

    def test_separate_filters_and_exposures_never_merge_and_missing_darks_are_explicit(self):
        runs = group_runs([image(), image("second", filter="V"), image("third", exposure=30)])
        self.assertEqual(len(runs), 3)
        self.assertTrue(all(run["darks"] == 0 for run in runs))
        self.assertEqual(len({run["id"] for run in runs}), 3)
        self.assertNotEqual(group_runs([image(), image("new")])[0]["id"], runs[0]["id"])

    def test_changed_directory_and_duplicate_links_fail_clearly(self):
        for html in ["<html>Maintenance</html>", directory(row("a"), row("a")), directory("<tr><td>a</td></tr>")]:
            with self.assertRaises(ValueError):
                parse_directory(html)
        self.assertEqual(parse_directory(directory()), [])

    def test_links_cannot_point_to_other_hosts_redirect_endpoints_or_paths(self):
        for url in ["http://mo-www.cfa.harvard.edu/ImageDirectory/a.FITS", FILE_ROOT+"../a.FITS", FILE_ROOT+"a.FITS?redirect=1", FILE_ROOT+"a.FITS#x", FILE_ROOT+"a%2f.FITS", "https://mo-www.cfa.harvard.edu.evil/ImageDirectory/a.FITS"]:
            self.assertFalse(safe_file(url))
        self.assertTrue(safe_file(FILE_ROOT+"Dark-C-261018133359.FITS"))

    def test_cache_is_bounded_and_manifest_selection_is_server_owned(self):
        archive = Archive()
        with patch("app.microobservatory.requests.get", return_value=response(directory(row("a")).encode())) as get:
            listing = archive.listing()
            self.assertNotIn("files", listing["runs"][0])
            selected = archive.select(listing["runs"][0]["id"])
            self.assertEqual(selected["files"][0]["url"], FILE_ROOT+"a.FITS")
            self.assertEqual(get.call_count, 1)
            self.assertEqual(get.call_args.args[0], DIRECTORY)
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            with self.assertRaisesRegex(ValueError, "changed or expired"):
                archive.select("0"*64)

    def test_directory_outage_is_explicit_and_a_later_success_recovers_normally(self):
        archive = Archive()
        with patch("app.microobservatory.requests.get", side_effect=[response(b"not found", 404), response(directory(row("a")).encode())]):
            with self.assertRaisesRegex(ValueError, "unavailable at its source"):
                archive.listing()
            self.assertIsNone(archive.fetched_at)
            self.assertEqual(len(archive.listing()["runs"]), 1)

    def test_source_outage_endpoint_returns_availability_json_and_retains_authentication(self):
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": root, "EXORELAY_WORKER_TOKEN": "archive-test-token"}):
            from app import main
            with patch.object(main.microobservatory, "listing", side_effect=ValueError("The source directory is unavailable.")):
                client = TestClient(main.app)
                self.assertEqual(client.get("/microobservatory").status_code, 401)
                result = client.get("/microobservatory", headers={"Authorization": "Bearer archive-test-token"})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.headers["content-type"], "application/json")
                self.assertFalse(result.json()["available"])
                self.assertIsNone(result.json()["fetched_at"])
                self.assertEqual(result.json()["runs"], [])


class RepeatedHourTests(unittest.TestCase):
    def test_file_name_time_wins_over_the_listing_during_the_repeated_daylight_saving_hour(self):
        # On 2026-11-01 the directory listed 06:00-07:00 UT frames an hour late; names and headers kept the true UT.
        parsed = parse_directory(directory(row("WASP-52261101055716", "01-Nov-2026 05:57:16"), row("WASP-52261101060016", "01-Nov-2026 07:00:16"),
                                           row("Dark-C-261101121815", "01-Nov-2026 12:18:15", filter="Opaque", target="Calibration"), row("a", "01-Nov-2026 07:03:00")))
        self.assertEqual([item.observed_at for item in parsed], ["2026-11-01T05:57:16+00:00", "2026-11-01T06:00:16+00:00", "2026-11-01T12:18:15+00:00", "2026-11-01T07:03:00+00:00"])
        self.assertEqual({item.night for item in parsed}, {"2026-10-31"})
        # A name stamp far from the listed time is not trusted over the listing.
        self.assertEqual(parse_directory(directory(row("X-260101000000", "01-Nov-2026 07:03:00")))[0].observed_at, "2026-11-01T07:03:00+00:00")


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.science = image()
        self.dark = image("Dark-C-one", dark=True, target="Calibration", filter="Opaque")
        self.run = group_runs([self.science, self.dark])[0]
        (self.root / MANIFEST).write_text(json.dumps(self.run))
        self.session = MagicMock()
        self.session.__enter__.return_value = self.session
        self.session.get.side_effect = lambda url, **kwargs: response(fits_data(self.science if url == self.science.url else self.dark))
        self.patch = patch("app.microobservatory.requests.Session", return_value=self.session)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.disk = patch("app.microobservatory.shutil.disk_usage", return_value=MagicMock(free=10*1024**3))
        self.disk.start()
        self.addCleanup(self.disk.stop)

    def test_original_bytes_hashes_and_darks_reach_the_existing_inspection_pipeline(self):
        import_archive(self.root, lambda *_: None, Event())
        with zipfile.ZipFile(self.root/"microobservatory.zip") as bundle:
            self.assertEqual(bundle.read("science/WASP-52-one.FITS"), fits_data(self.science))
            provenance = json.loads(bundle.read("microobservatory-provenance.json"))
            self.assertEqual(provenance["files"][0]["sha256"], hashlib.sha256(fits_data(self.science)).hexdigest())
            from app.inspector import prepare_observation
            metadata = prepare_observation(archive=self.root/"microobservatory.zip", dataset=self.root/"dataset", output=self.root/"output", observer_code="TEST", build_initialization=False)
            self.assertEqual(metadata.frame_count, 1)
            review = json.loads((self.root/"observation-review.json").read_text())
            self.assertEqual(review["calibrations"]["darks"], True)
        import_archive(self.root, lambda *_: None, Event())
        self.assertEqual(self.session.get.call_count, 2)

    def test_manifest_saved_with_the_listing_late_hour_imports_against_the_header_time(self):
        science = image("WASP-52261101060016", "2026-11-01T06:00:16+00:00")
        run = group_runs([science, self.dark])[0]
        run["files"] = [{**item, "observed_at": "2026-11-01T07:00:16+00:00"} if item["url"] == science.url else item for item in run["files"]]
        (self.root / MANIFEST).write_text(json.dumps(run))
        self.session.get.side_effect = lambda url, **kwargs: response(fits_data(science if url == science.url else self.dark))
        import_archive(self.root, lambda *_: None, Event())
        with zipfile.ZipFile(self.root/"microobservatory.zip") as bundle:
            self.assertEqual(bundle.read("science/WASP-52261101060016.FITS"), fits_data(science))

    def test_adjacent_filename_second_keeps_the_original_fractional_fits_timestamp(self):
        # Real WASP-10 exposure: the name ended 261112050315, while UT-OBS
        # was 2026-11-12T05:03:16.001-0000. The old 1 s check missed by 1 ms.
        science = image("WASP-10261112050315", "2026-11-12T05:03:15+00:00", target="WASP-10")
        with fits.open(io.BytesIO(fits_data(science))) as hdus:
            hdus[0].header["UT-OBS"] = "2026-11-12T05:03:16.001-0000"
            hdus[0].header["DATE-OBS"] = "2026-11-11T22:03:16.001-0700"
            output = io.BytesIO()
            hdus.writeto(output)
            original = output.getvalue()
        (self.root / MANIFEST).write_text(json.dumps(group_runs([science, self.dark])[0]))
        self.session.get.side_effect = lambda url, **kwargs: response(original if url == science.url else fits_data(self.dark))
        import_archive(self.root, lambda *_: None, Event())
        with zipfile.ZipFile(self.root / "microobservatory.zip") as bundle:
            saved = bundle.read("science/WASP-10261112050315.FITS")
            self.assertEqual(saved, original)
            self.assertEqual(fits.getheader(io.BytesIO(saved))["UT-OBS"], "2026-11-12T05:03:16.001-0000")
            provenance = json.loads(bundle.read("microobservatory-provenance.json"))
            self.assertEqual(provenance["files"][0]["sha256"], hashlib.sha256(original).hexdigest())
            from app.inspector import prepare_observation
            metadata = prepare_observation(archive=self.root/"microobservatory.zip", dataset=self.root/"dataset", output=self.root/"output", observer_code="TEST", build_initialization=False)
            self.assertEqual(metadata.frame_count, 1)
            review = json.loads((self.root / "observation-review.json").read_text())
            self.assertAlmostEqual(review["frames"][0]["jd"], Time("2026-11-12T05:03:46.001", scale="utc").jd, places=9)

    def test_larger_timestamp_mismatches_still_reject_the_entire_import(self):
        for offset in ["2026-10-18T06:00:02.001+00:00", "2026-10-18T05:59:57.999+00:00", "2026-10-18T07:00:00+00:00"]:
            with self.subTest(timestamp=offset):
                self.session.get.side_effect = lambda url, **kwargs: response(fits_data(replace(self.science, observed_at=offset)))
                with self.assertRaisesRegex(ValueError, "WASP-52-one.FITS.*two seconds"):
                    import_archive(self.root, lambda *_: None, Event())
                self.assertFalse((self.root / "microobservatory.zip").exists())
                self.assertFalse((self.root / ".microobservatory-downloading").exists())

    def test_failed_file_does_not_publish_partial_zip_and_retry_keeps_the_snapshot(self):
        self.session.get.side_effect = requests.Timeout("offline")
        with self.assertRaisesRegex(ValueError, "no frames were skipped"):
            import_archive(self.root, lambda *_: None, Event())
        self.assertFalse((self.root/"microobservatory.zip").exists())
        self.assertFalse((self.root/".microobservatory-downloading").exists())
        self.assertTrue((self.root/MANIFEST).exists())
        self.assertEqual(self.session.get.call_count, 2)

    def test_late_http_outage_recovers_without_omitting_or_replacing_prior_frames(self):
        self.session.get.side_effect=[response(fits_data(self.science)),response(b'unavailable',503),response(fits_data(self.dark))]
        import_archive(self.root,lambda *_:None,Event())
        self.assertEqual(self.session.get.call_count,3)
        with zipfile.ZipFile(self.root/'microobservatory.zip') as bundle:
            self.assertEqual(bundle.read('science/WASP-52-one.FITS'),fits_data(self.science))
            self.assertEqual(bundle.read('darks/Dark-C-one.FITS'),fits_data(self.dark))

    def test_html_redirects_wrong_headers_and_oversized_files_are_rejected(self):
        for reply in [response(b"<html>error</html>"), response(b"redirect", 302),
                      response(fits_data(replace(self.science, telescope="Other"))),
                      response(fits_data(replace(self.science, observed_at="2026-10-17T06:00:00+00:00")))]:
            self.session.get.side_effect = None
            self.session.get.return_value = reply
            with self.assertRaises(ValueError):
                import_archive(self.root, lambda *_: None, Event())
            self.assertFalse((self.root/"microobservatory.zip").exists())
        with self.assertRaises(ValueError):
            read_response(response(b"1234"), 3)

    def test_cancel_and_low_disk_space_leave_no_partial_archive(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(ReductionCancelled):
            import_archive(self.root, lambda *_: None, cancelled)
        with patch("app.microobservatory.shutil.disk_usage", return_value=MagicMock(free=100)):
            with self.assertRaisesRegex(ValueError, "free storage"):
                import_archive(self.root, lambda *_: None, Event())
        self.session.get.assert_not_called()
        self.assertFalse((self.root/".microobservatory-downloading").exists())


class ImportLifecycleTests(unittest.TestCase):
    def test_import_is_persisted_before_queueing_and_retries_use_the_same_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": tmp}):
            from app import main
            store = JobStore()
            run = group_runs([image()])[0]
            request = ReductionRequest(job_id="import-lifecycle", archive_path="import-lifecycle/input.zip", inspect_only=True, microobservatory_run=run["id"])
            root = Path(tmp)/request.job_id
            def select_run(_):
                self.assertFalse(main.job_lock.locked(), "Archive network I/O must not block job controls")
                return run
            with patch.object(main, "store", store), patch.object(main.microobservatory, "select", side_effect=select_run) as select, patch.object(main.executions, "submit") as submit, patch.object(main.executions, "count", return_value=0), patch.object(main.executions, "active", return_value=False):
                main.create_job(request, None)
                self.assertEqual(json.loads((root/MANIFEST).read_text())["id"], run["id"])
                self.assertIs(submit.call_args.kwargs["executor"], main.import_executor)
                store.update(request.job_id, state=JobState.FAILED)
                main.create_job(ReductionRequest(job_id=request.job_id, archive_path=request.archive_path, inspect_only=True), None)
                self.assertEqual(select.call_count, 1)
                self.assertEqual(submit.call_count, 2)
                self.assertEqual(store.get(request.job_id).state, JobState.QUEUED)
                self.assertIs(submit.call_args.kwargs["executor"], main.import_executor)

    def test_a_retry_supplies_the_selection_an_import_never_received(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": tmp}):
            from app import main
            store = JobStore()
            run = group_runs([image()])[0]
            plain = ReductionRequest(job_id="import-unstarted", archive_path="import-unstarted/input.zip", inspect_only=True)
            chosen = ReductionRequest(job_id=plain.job_id, archive_path=plain.archive_path, inspect_only=True, microobservatory_run=run["id"])
            root = Path(tmp)/plain.job_id
            with patch.object(main, "store", store), patch.object(main.microobservatory, "select", return_value=run) as select, \
                    patch.object(main.executions, "submit") as submit, patch.object(main.executions, "count", return_value=0), \
                    patch.object(main.executions, "active", return_value=False), patch.object(main, "require_capacity"):
                main.create_job(plain, None)  # The web retried a refused import without naming its night.
                self.assertFalse((root/MANIFEST).exists())
                # While that attempt is still queued the job is left alone.
                main.create_job(chosen, None)
                self.assertFalse((root/MANIFEST).exists())
                self.assertEqual((select.call_count, submit.call_count), (0, 1))
                store.update(plain.job_id, state=JobState.FAILED, error="The observation archive does not exist.")
                with patch.object(main.executions, "count", return_value=5), self.assertRaises(main.HTTPException) as full:
                    main.create_job(chosen, None)
                self.assertEqual(full.exception.status_code, 409)
                self.assertFalse((root/MANIFEST).exists())
                queued = main.create_job(chosen, None)
                self.assertEqual(json.loads((root/MANIFEST).read_text())["id"], run["id"])
                self.assertEqual(queued.state, JobState.QUEUED)
                self.assertIsNone(store.get(plain.job_id).error)
                self.assertIs(submit.call_args.kwargs["executor"], main.import_executor)
                self.assertEqual(submit.call_count, 2)
                # Its selection is now saved: later retries keep that snapshot.
                store.update(plain.job_id, state=JobState.FAILED)
                main.create_job(chosen, None)
                self.assertEqual(select.call_count, 1)

    def test_imported_zip_is_read_from_work_without_writing_to_upload_storage(self):
        from app.runner import inspect_observation
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": tmp, "EXORELAY_DATA_ROOT": "/does-not-exist"}):
            root = Path(tmp)/"import-local"
            root.mkdir()
            (root/MANIFEST).write_text("{}")
            (root/"microobservatory.zip").write_bytes(b"fixture")
            with patch("app.runner.prepare_observation") as inspect:
                inspect_observation(ReductionRequest(job_id="import-local", archive_path="import-local/input.zip", inspect_only=True))
                self.assertEqual(inspect.call_args.kwargs["archive"], (root/"microobservatory.zip").resolve())


if __name__ == "__main__":
    unittest.main()
