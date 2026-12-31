import base64
import io
import json
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
import astropy.units as u

from app.calibration import calibrate_reference, calibration_inventory, CalibrationSession
from app.astrometry import detected_sources_preview, PlateSolver, project_chart, solver_log, solve_hints
from app.reference_context import reference_context as frame_review
from app.preview import calibrated_selection_preview, reference_chart, reference_position, _image_preview


class OverviewPreviewTests(unittest.TestCase):
    def test_overview_keeps_stars_between_sample_positions_and_partial_edges(self):
        data = np.full((5, 7), 100.)
        data[1, 1] = 500.  #old preview missed this star
        data[4, 6] = 900.
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "image.fits"
            fits.writeto(file, data)
            original = file.read_bytes()
            full = _image_preview(file)
            preview = _image_preview(file, max_size=4)
            pixels = np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f4").reshape(3, 4)
            self.assertEqual(pixels[0, 0], 200.)
            self.assertEqual(pixels[-1, -1], 900.)
            self.assertEqual((preview["width"], preview["height"], preview["sample_stride"]), (4, 3, 2))
            for key in ["minimum", "maximum", "histogram", "auto_limits", "mean"]:
                self.assertEqual(preview[key], full[key])
            self.assertEqual(file.read_bytes(), original)

    def test_overview_ignores_masked_pixels_without_inventing_values_for_empty_blocks(self):
        data = np.array([[np.nan, 2., np.nan, np.inf], [4., 6., np.nan, np.nan], [7., 9., 11., 13.]])
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "image.fits"
            fits.writeto(file, data)
            preview = _image_preview(file, max_size=2)
            pixels = np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f4").reshape(2, 2)
            np.testing.assert_array_equal(pixels, [[4., np.nan], [8., 12.]])

    def test_compact_transport_is_half_size_with_unchanged_full_pixels_and_limits(self):
        data = np.random.default_rng(21).normal(300, 80, (40, 40))
        data[10, 10] = np.nan
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "image.fits"
            fits.writeto(file, data)
            full, preview = _image_preview(file), _image_preview(file, max_size=40)
            self.assertEqual(preview["pixels"]["dtype"], "float32-le")
            self.assertEqual(full["pixels"]["dtype"], "float64-le")
            self.assertEqual(len(base64.b64decode(preview["pixels"]["data"])) * 2,
                             len(base64.b64decode(full["pixels"]["data"])))
            compact = np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f4").reshape(data.shape)
            original = np.frombuffer(base64.b64decode(full["pixels"]["data"]), dtype="<f8").reshape(data.shape)
            np.testing.assert_array_equal(original, data)
            np.testing.assert_allclose(compact, data, rtol=1e-7)
            self.assertEqual(full["auto_limits"], preview["auto_limits"])


@unittest.skipUnless(importlib.util.find_spec("ccdproc"), "CCDProc is not installed in this local Python; worker CI installs the pinned dependency.")
class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dataset = Path(self.temp.name) / "dataset"
        self.dataset.mkdir()
        self.header = fits.Header({"OBJECT": "test", "EXPTIME": 30., "TELESCOP": "Test", "FILTER": "V", "CCD-TEMP": -10.})
        self.bias = np.array([[100, 120], [130, 110.]])
        self.dark_rate = np.array([[2, 3], [4, 5.]])
        self.flat = np.array([[0.8, 1.2], [0.9, 1.1]])
        self.signal = np.array([[16000, 50000], [12000, 48000.]])
        self.write("science.fits", self.signal * self.flat + self.bias + 30 * self.dark_rate)
        for index in range(3):
            self.write(f"biases/b{index}.fits", self.bias + (index - 1), exposure=0.)
            self.write(f"darks/d{index}.fits", self.bias + 300 * self.dark_rate, exposure=300.)
            self.write(f"flats/f{index}.fits", 30000 * self.flat + self.bias + 2 * self.dark_rate, exposure=2.)
        self.originals = {p: p.read_bytes() for p in self.dataset.rglob("*.fits")}

    def write(self, name, data, exposure=None, **values):
        path = self.dataset / name
        path.parent.mkdir(parents=True, exist_ok=True)
        header = self.header.copy()
        if exposure is not None: header["EXPTIME"] = exposure
        for key, value in values.items(): header[key] = value
        fits.writeto(path, data, header, overwrite=True)
        return path

    def tearDown(self): self.temp.cleanup()

    def test_bias_then_300s_dark_scaled_to_30s_then_flat_recovers_signal(self):
        image, report = calibrate_reference(self.dataset)
        np.testing.assert_allclose(fits.getdata(image), self.signal, rtol=1e-12)
        np.testing.assert_allclose(fits.getdata(image.parent / "master-bias.fits"), self.bias)
        np.testing.assert_allclose(fits.getdata(image.parent / "master-dark-1s.fits"), self.dark_rate)
        np.testing.assert_allclose(fits.getdata(image.parent / "master-flat-normalized.fits"), self.flat)
        self.assertEqual(report["applied"], ["bias", "dark", "flat"])
        self.assertTrue(report["full_calibration"])
        self.assertTrue(report["display_only"])
        self.assertEqual(image, calibrate_reference(self.dataset)[0])
        for path, before in self.originals.items(): self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.dataset / "masterbias.fits").exists())

    def test_preview_has_same_geometry_and_original_pixel_origin(self):
        #skip exotic cache downloads in unit test
        with patch("app.preview._image_statistics", return_value={"constant": False, "minimum": 12000., "maximum": 50000., "warning": None}):
            preview = calibrated_selection_preview(self.dataset)
        pixels = np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f8").reshape(2, 2)
        np.testing.assert_allclose(pixels, self.signal)
        self.assertEqual(preview["file"], "science.fits")
        self.assertEqual(preview["width"], 2)
        self.assertEqual(preview["frame_review_revision"], frame_review(self.dataset)["revision"])

    def test_tek_window_masks_exactly_zero_response_after_bias_subtraction(self):
        for path in (self.dataset / "darks").glob("*"):
            path.unlink()
        self.header["NLLAYOUT"] = "ct09m-window21"
        self.write("science.fits", np.full((2, 2), 800, dtype=np.uint16), NLROLE="science")
        offsets = [591, 593, 593, 590, 594, 593, 588]
        flats = [592, 605, 592, 590, 590, 589, 584]
        self.assertEqual(sum(offsets), sum(flats))
        for i, (bias, flat) in enumerate(zip(offsets, flats)):
            self.write(f"biases/b{i}.fits", np.full((2, 2), bias, dtype=np.uint16), exposure=0., NLROLE="bias")
            data = np.array([[flat, flat + int(i == 0)], [10000, 12000]], dtype=np.uint16)
            self.write(f"flats/f{i}.fits", data, exposure=2., NLROLE="flat")
        image, report = calibrate_reference(self.dataset)
        self.assertEqual(report["tek_flat_version"], 1)
        for path in (image, image.parent / "master-flat-normalized.fits"):
            pixels = fits.getdata(path)
            self.assertTrue(np.isnan(pixels[0, 0]))
            self.assertTrue(np.isfinite(pixels.ravel()[1:]).all())

    def test_no_bias_same_exposure_dark_removes_bias_once(self):
        for path in (self.dataset / "biases").glob("*"): path.unlink()
        for path in (self.dataset / "flats").glob("*"): path.unlink()
        for path in (self.dataset / "darks").glob("*"): path.unlink()
        self.write("darks/matching.fits", self.bias + 30 * self.dark_rate)
        image, report = calibrate_reference(self.dataset)
        np.testing.assert_allclose(fits.getdata(image), self.signal * self.flat)
        self.assertEqual(report["applied"], ["dark"])
        self.assertFalse(report["full_calibration"])

    def test_dark_scaling_without_bias_is_not_silently_allowed(self):
        for directory in ("biases", "flats"):
            for path in (self.dataset / directory).glob("*"): path.unlink()
        with self.assertRaisesRegex(ValueError, "safely applied"): calibrate_reference(self.dataset)

    def test_incompatible_detector_filter_temperature_or_shape_is_not_used(self):
        self.write("darks/wrong_detector.fits", self.bias, TELESCOP="Other")
        self.write("darks/warm.fits", self.bias, **{"CCD-TEMP": 10})
        self.write("flats/wrong_filter.fits", self.flat, FILTER="R")
        self.write("flats/wrong_shape.fits", np.ones((3, 3)))
        inventory = calibration_inventory(self.dataset)
        self.assertEqual(inventory["counts"], {"bias": 3, "dark": 3, "flat": 3})
        self.assertEqual(len(inventory["skipped"]), 4)

    def test_bad_flat_pixels_are_masked_not_interpolated_or_clamped(self):
        for path in (self.dataset / "flats").glob("*"): path.unlink()
        flat = self.flat.copy(); flat[0, 0] = 0
        self.write("flats/f.fits", 30000 * flat + self.bias + 2 * self.dark_rate, exposure=2.)
        image, _ = calibrate_reference(self.dataset)
        self.assertTrue(np.isnan(fits.getdata(image)[0, 0]))
        self.assertTrue(np.isfinite(fits.getdata(image)[1, 1]))

    def test_no_calibrations_is_an_optional_preview_error(self):
        for directory in ("biases", "darks", "flats"):
            for path in (self.dataset / directory).glob("*"): path.unlink()
        self.assertFalse(calibration_inventory(self.dataset)["available"])
        with self.assertRaisesRegex(ValueError, "raw preview is still usable"): calibrate_reference(self.dataset)

    def test_supplied_master_bias_is_used_without_rebuilding_or_subtracting_twice(self):
        for path in (self.dataset / "biases").glob("*"): path.unlink()
        self.write("masterbias.fits", self.bias, exposure=0.)
        image, _ = calibrate_reference(self.dataset)
        np.testing.assert_allclose(fits.getdata(image), self.signal)

    def test_reduction_staging_uses_preview_calibration_and_midpoint_once(self):
        import zipfile
        from app.inspector import prepare_observation
        from app.models import ReductionSelection
        self.write("science.fits", self.signal * self.flat + self.bias + 30 * self.dark_rate,
                   **{"DATE-OBS": "2021-06-12T00:00:00"})
        root = Path(self.temp.name)
        archive = root / "input.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for file in self.dataset.rglob("*.fits"):
                bundle.write(file, file.relative_to(self.dataset).as_posix())
        prepare_observation(archive=archive, dataset=self.dataset, output=root / "output",
                            observer_code="TEST", build_initialization=False)
        preview, _ = calibrate_reference(self.dataset)
        selection = ReductionSelection(reference_frame="science.fits", target=(0, 0), comparisons=[(1, 1)],
            planet_name="WASP-12 b", pixel_binning="1x1", filter_name="V", latitude=30, longitude=-110, elevation=1000)
        metadata = prepare_observation(archive=archive, dataset=self.dataset, output=root / "output",
                                       observer_code="TEST", selection=selection)
        staged = root / "science-input/000000.fits"
        np.testing.assert_allclose(fits.getdata(staged), self.signal, rtol=1e-12)
        np.testing.assert_array_equal(fits.getdata(staged), fits.getdata(preview))
        header = fits.getheader(staged)
        self.assertEqual(header["UT-OBS"], "2021-06-12T00:00:15.000000000")
        self.assertTrue(all(header[key] for key in ("BIASSUB", "DARKSUB", "FLATCOR")))
        inits = json.loads(Path(metadata.initialization_path).read_text())["user_info"]
        self.assertTrue(all(inits[f"Directory of {kind}"] is None for kind in ("Darks", "Flats", "Biases")))
        for path, before in self.originals.items():
            if path.name != "science.fits":
                self.assertEqual(path.read_bytes(), before)

    def test_closest_temperature_is_selected_per_science_frame_and_flat(self):
        #flat dark current uses flat temperature
        for directory in ("darks", "flats"):
            for path in (self.dataset / directory).glob("*"):
                path.unlink()
        cold_rate = self.dark_rate
        warm_rate = self.dark_rate * 3
        self.write("darks/cold.fits", self.bias + 300 * cold_rate, exposure=300., **{"CCD-TEMP": -10})
        self.write("darks/warm.fits", self.bias + 300 * warm_rate, exposure=300., **{"CCD-TEMP": -5})
        self.write("flats/flat.fits", 30000 * self.flat + self.bias + 2 * warm_rate, exposure=2., **{"CCD-TEMP": -5})
        session = CalibrationSession(self.dataset)
        cold, _, _, _ = session.calibrate({"reference_file": "science.fits", "revision": "test"})
        np.testing.assert_allclose(cold, self.signal, rtol=1e-12)
        self.write("warm.fits", self.signal * self.flat + self.bias + 30 * warm_rate, **{"CCD-TEMP": -5})
        warm, _, report, _ = session.calibrate({"reference_file": "warm.fits", "revision": "test"})
        np.testing.assert_allclose(warm, self.signal, rtol=1e-12)
        self.assertEqual(report["frames"]["dark"][0]["file"], "darks/warm.fits")

    def test_exposure_compatibility_is_checked_before_dark_temperature(self):
        for directory in ("biases", "darks", "flats"):
            for path in (self.dataset / directory).glob("*"):
                path.unlink()
        self.write("darks/closest_but_wrong_exposure.fits", self.bias + 300 * self.dark_rate, exposure=300.)
        self.write("darks/matching.fits", self.bias + 30 * self.dark_rate, **{"CCD-TEMP": -9})
        image, report = calibrate_reference(self.dataset)
        np.testing.assert_allclose(fits.getdata(image), self.signal * self.flat)
        self.assertEqual(report["frames"]["dark"][0]["file"], "darks/matching.fits")

    def test_already_calibrated_science_is_not_calibrated_twice(self):
        self.write("science.fits", self.signal, BIASSUB=True, DARKSUB=True, FLATCOR=True)
        pixels, _, report, _ = CalibrationSession(self.dataset).calibrate({"reference_file": "science.fits", "revision": "test"})
        np.testing.assert_array_equal(pixels, self.signal)
        self.assertEqual(report["applied"], [])
        self.assertTrue(report["existing_calibration"])


class PlateSolveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dataset = Path(self.temp.name) / "dataset"; self.dataset.mkdir()
        fits.writeto(self.dataset / "secret-observer-name.fits", np.arange(100).reshape(10, 10),
                     fits.Header({"OBJECT": "test", "OBSERVER": "private", "LATITUDE": 30}))
        self.solver = PlateSolver()
        self.position_patch = patch("app.preview.reference_position", return_value={})
        self.position_patch.start()
        self.planet = "WASP-12 b"
        self.wcs = WCS(naxis=2)
        self.wcs.wcs.crpix = [5, 6]; self.wcs.wcs.cdelt = [-0.01, 0.01]
        self.wcs.wcs.crval = [15, 20]; self.wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]

    def tearDown(self):
        self.solver.shutdown(wait=True)
        self.position_patch.stop()
        self.temp.cleanup()

    def test_cached_success_without_markers_refreshes_without_resolving(self):
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        self.solver._write(path, {"state": "succeeded", "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "width": 10, "height": 10, "markers": [], "job_id": 123})
        with patch("app.preview.reference_chart", return_value={"ra": "01:00:00", "dec": "20:00:00"}), patch("app.astrometry.requests.Session") as nova:
            pending = self.solver.status(self.dataset, planet_name=self.planet)
            self.assertEqual(pending["catalog_state"], "pending")
            self.assertEqual(pending["chart_orientation"], "-1.000,0.000,0.000,1.000")
            self.solver.shutdown(wait=True)
            result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["job_id"], 123)
        self.assertEqual(result["markers"][0]["kind"], "catalog-target")
        np.testing.assert_allclose(result["markers"][0]["pixel"], [4, 5], atol=1e-6)
        nova.assert_not_called()
        self.assertEqual(json.loads(path.read_text())["chart_projection_version"], 4)

    def test_candidate_retry_repairs_legacy_host_and_reuses_the_saved_solution(self):
        candidate = "TOI-7094.01"
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        original = path.with_suffix(".fits").read_bytes()
        self.solver._write(path, {"state": "succeeded", "solver": "astap", "planet_name": candidate,
            "catalog_host": candidate, "catalog_state": "unavailable", "catalog_attempts": 3,
            "chart_projection_version": 3, "wcs_sha256": "unchanged",
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "width": 10, "height": 10, "markers": []})
        with patch("app.preview.reference_position", return_value={"ra": 15., "dec": 20.}), \
                patch("app.preview.reference_chart", return_value={"ra": 15., "dec": 20., "photometry": []}) as chart, \
                patch.object(self.solver.executor, "submit") as solve, \
                patch.object(self.solver.catalog_executor, "submit") as submit:
            pending = self.solver.retry_catalog(self.dataset, review, planet_name=candidate)
            self.assertEqual(pending["catalog_host"], "TOI-7094")
            self.assertEqual(pending["catalog_attempts"], 1)
            self.solver._refresh_catalog(*submit.call_args.args[1:])
            chart.assert_called_once_with(self.dataset, "TOI-7094", planet_name=candidate)
            solve.assert_not_called()
        ready = self.solver.status(self.dataset, planet_name=candidate, refresh_catalog=False)
        self.assertEqual(ready["state"], "succeeded")
        self.assertEqual(ready["catalog_state"], "ready")
        self.assertEqual(ready["solver"], "astap")
        self.assertEqual(ready["markers"][0]["kind"], "catalog-target")
        np.testing.assert_allclose(ready["markers"][0]["pixel"], [4, 5], atol=1e-6)
        self.assertEqual(path.with_suffix(".fits").read_bytes(), original)

    def test_slow_catalog_never_blocks_status_and_restores_saved_wcs(self):
        from threading import Event
        import time
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        original = path.with_suffix(".fits").read_bytes()
        self.solver._write(path, {"state": "succeeded", "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "width": 10, "height": 10, "markers": [], "wcs_sha256": "same", "job_id": 123})
        began, release = Event(), Event()
        def slow(*args, **kwargs):
            began.set()
            if not release.wait(2):
                raise AssertionError("Test lookup timed out")
            return {"ra": 15., "dec": 20., "photometry": [{"ra": 15.01, "dec": 20., "label": "123"}]}
        try:
            with patch("app.preview.reference_position", return_value={"ra": 15., "dec": 20.}), \
                    patch("app.preview.reference_chart", side_effect=slow), patch("app.astrometry.requests.Session") as nova:
                started = time.monotonic()
                pending = self.solver.status(self.dataset, planet_name=self.planet)
                self.assertLess(time.monotonic()-started, .5)
                self.assertEqual(pending["catalog_state"], "pending")
                self.assertTrue(began.wait(1))
                for _ in range(3):
                    visible = self.solver.status(self.dataset, planet_name=self.planet)
                    self.assertEqual(visible["state"], "succeeded")
                    self.assertEqual(visible["catalog_state"], "pending")
                    self.assertEqual(len(visible["markers"]), 1)
                    np.testing.assert_allclose(visible["markers"][0]["pixel"], [4, 5], atol=1e-6)
                release.set()
                self.solver.shutdown(wait=True)
                ready = self.solver.status(self.dataset, planet_name=self.planet)
                self.assertEqual(ready["catalog_state"], "ready")
                self.assertEqual(len(ready["markers"]), 2)
                nova.assert_not_called()
            self.assertEqual(path.with_suffix(".fits").read_bytes(), original)
        finally:
            release.set()

    def test_completion_projects_only_verified_target_coordinates_without_network_work(self):
        from threading import Event
        output = io.BytesIO()
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(output)
        for label, position, expected in [("known", {"ra": 15., "dec": 20.}, 1),
                                          ("outside", {"ra": 16., "dec": 20.}, 0), ("hint-only", None, 0)]:
            with self.subTest(label=label):
                path = self.dataset.parent / f"{label}.json"
                payload = {"planet_name": self.planet, "width": 10, "height": 10,
                           "solve_settings": {"center_ra": 15., "center_dec": 20.}}
                if position:
                    payload["target_position"] = position
                def update(**changes):
                    payload.update(changes)
                    self.solver._write(path, payload)
                with patch.object(self.solver.catalog_executor, "submit"), \
                        patch("app.preview.reference_position") as lookup, patch("app.preview.reference_chart") as comparisons:
                    self.solver._completed(path, payload, output.getvalue(), Event(), update)
                    lookup.assert_not_called()
                    comparisons.assert_not_called()
                result = json.loads(path.read_text())
                self.assertEqual(result["state"], "succeeded")
                self.assertEqual(result["catalog_state"], "pending")
                self.assertEqual(len(result["markers"]), expected)
                self.assertEqual(path.with_suffix(".fits").read_bytes(), output.getvalue())

    def test_comparison_failures_preserve_the_independent_target(self):
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        self.solver._write(path, {"state": "succeeded", "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "width": 10, "height": 10, "markers": [], "wcs_sha256": "same"})
        for error in [False, True]:
            with patch("app.preview.reference_position", return_value={"ra": 15., "dec": 20.}), \
                    patch("app.preview.reference_chart", side_effect=OSError("Service unavailable") if error else None, return_value={}), \
                    patch.object(self.solver.catalog_executor, "submit") as submit:
                self.solver.retry_catalog(self.dataset, review, planet_name=self.planet)
                self.solver._refresh_catalog(*submit.call_args.args[1:])
            result = self.solver.status(self.dataset, planet_name=self.planet, refresh_catalog=False)
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["catalog_state"], "partial")
            self.assertEqual(len(result["markers"]), 1)
            self.assertEqual(result["markers"][0]["kind"], "catalog-target")

    def test_changing_planets_clears_the_previous_target_position(self):
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        self.solver._write(path, {"state": "succeeded", "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "width": 10, "height": 10, "target_position": {"ra": 15., "dec": 20.},
            "markers": [{"kind": "catalog-target", "pixel": [4, 5]}], "wcs_sha256": "same"})
        with patch.object(self.solver.catalog_executor, "submit"):
            result = self.solver.status(self.dataset, planet_name="K2-31 b")
        self.assertEqual(result["planet_name"], "K2-31 b")
        self.assertEqual(result["markers"], [])
        self.assertNotIn("target_position", result)

    def test_catalog_retries_are_bounded_and_manual_retry_does_not_resolve(self):
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        self.solver._write(path, {"state": "succeeded", "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "width": 10, "height": 10, "markers": [], "catalog_attempts": 3,
            "catalog_state": "pending", "chart_projection_version": 3})
        with patch.object(self.solver.catalog_executor, "submit") as submit:
            self.assertEqual(self.solver.status(self.dataset, planet_name=self.planet)["catalog_state"], "unavailable")
            submit.assert_not_called()
            pending = self.solver.retry_catalog(self.dataset, review, planet_name=self.planet)
            self.assertEqual(pending["catalog_attempts"], 1)
            self.assertEqual(submit.call_args.args[0], self.solver._refresh_catalog)
            with patch("app.preview.reference_chart", return_value={}):
                self.solver._refresh_catalog(*submit.call_args.args[1:])
            failed = self.solver.status(self.dataset, planet_name=self.planet)
            self.assertEqual(failed["state"], "succeeded")
            self.assertEqual(failed["catalog_state"], "unavailable")
            self.assertGreater(failed["catalog_retry_at"], 0)

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "fixture-key"})
    def test_explicit_fresh_solve_bypasses_success_and_old_submission(self):
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        self.solver._write(path, {"state": "succeeded", "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "calibrated": False, "solver": "astap", "markers": [{"kind": "catalog-target", "pixel": [4,5]}]})
        with patch.object(self.solver.executor, "submit") as submit:
            fresh = self.solver.start(self.dataset, calibrated=False, planet_name=self.planet, solver="astrometry.net", force=True)
            self.assertEqual(fresh["state"], "queued")
            self.assertEqual(fresh["solver"], "astrometry.net")
            self.assertEqual(fresh["markers"], [])
            self.assertEqual(submit.call_count, 1)
            self.solver.cancel_all(self.dataset)
            saved = json.loads(path.read_text()); saved.update(submission_id=123, error_stage="submission_status")
            self.solver._write(path, saved)
            again = self.solver.start(self.dataset, calibrated=False, planet_name=self.planet, solver="astrometry.net", force=True)
            self.assertNotIn("submission_id", again)
            self.assertNotIn("Reconnecting", again["message"])
            self.solver.cancel_all(self.dataset)

    def test_numeric_catalog_ra_is_degrees_and_sexagesimal_ra_is_hours(self):
        chart = {"ra": 15.0, "dec": 20.0, "photometry": [{"ra": 15.0, "dec": 20.0, "label": "130"}]}
        markers = project_chart(self.wcs, chart, 10, 10)
        self.assertEqual(len(markers), 2)
        for marker in markers:
            np.testing.assert_allclose(marker["pixel"], [4, 5], atol=1e-6)
            self.assertEqual(marker["ra"], 15)

    def test_wcs_catalog_uses_zero_based_fits_coordinates_and_filters_off_frame(self):
        chart = {"ra": "01:00:00", "dec": "20:00:00", "photometry": [{"ra": "01:00:00", "dec": "20:00:00", "label": "130"}, {"ra": "12:00:00", "dec": "-80:00:00", "label": "outside"}]}
        markers = project_chart(self.wcs, chart, 10, 10)
        self.assertEqual([m["label"] for m in markers], ["Target", "130"])
        np.testing.assert_allclose(markers[0]["pixel"], [4, 5], atol=1e-10)

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_submit_is_async_deduplicated_and_does_not_export_personal_headers(self):
        with patch.object(self.solver.executor, "submit") as submit:
            started = self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
            self.assertEqual(started["state"], "queued")
            self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
            self.assertEqual(submit.call_count, 1)
            _, _, payload, content, _, _ = submit.call_args.args
            with fits.open(io.BytesIO(content)) as hdul:
                self.assertNotIn("OBSERVER", hdul[0].header)
                self.assertNotIn("LATITUDE", hdul[0].header)
                self.assertNotIn("OBJECT", hdul[0].header)
                np.testing.assert_array_equal(hdul[0].data, np.arange(100).reshape(10, 10))
            self.assertNotIn("test-private-key", json.dumps(payload))
            self.assertEqual(payload["catalog_host"], "WASP-12")
            stopped = self.solver.cancel(self.dataset, planet_name=self.planet)
            self.assertEqual(stopped["state"], "cancelled")

    def test_successful_solves_are_retained_independently_for_each_frame(self):
        fits.writeto(self.dataset / "z.fits", np.ones((10, 10)))
        earlier = frame_review(self.dataset, "secret-observer-name.fits")
        later = frame_review(self.dataset, "z.fits")
        for review, label in [(earlier, "first"), (later, "second")]:
            self.solver._write(self.solver._path(self.dataset, review), {
                "state": "succeeded", "frame_review_revision": review["revision"],
                "reference_file": review["reference_file"], "planet_name": self.planet,
                "markers": [{"label": label, "pixel": [4, 5]}], "solver_log": label})
        restarted = PlateSolver()
        try:
            for review, label in [(earlier, "first"), (later, "second"), (earlier, "first")]:
                result = restarted.status(self.dataset, review, planet_name=self.planet)
                self.assertEqual(result["state"], "succeeded")
                self.assertEqual(result["markers"][0]["label"], label)
                self.assertEqual(result["solver_log"], label)
        finally:
            restarted.shutdown(wait=True)

    def test_legacy_solution_and_wcs_are_preserved(self):
        review = frame_review(self.dataset)
        payload = {"state": "succeeded", "frame_review_revision": review["revision"],
                   "reference_file": review["reference_file"], "planet_name": self.planet}
        (self.dataset.parent / "plate-solve.json").write_text(json.dumps(payload))
        (self.dataset.parent / "reference-wcs.fits").write_bytes(b"legacy-wcs")
        self.assertEqual(self.solver.status(self.dataset, planet_name=self.planet)["state"], "succeeded")
        self.assertEqual(self.solver._path(self.dataset).with_suffix(".fits").read_bytes(), b"legacy-wcs")

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_cancel_all_stops_solves_for_every_frame(self):
        fits.writeto(self.dataset / "z.fits", np.ones((10, 10)))
        reviews = [frame_review(self.dataset, name) for name in ["secret-observer-name.fits", "z.fits"]]
        with patch.object(self.solver.executor, "submit"):
            for review in reviews:
                self.solver.start(self.dataset, calibrated=False, reference=review, planet_name=self.planet)
        self.assertEqual(len(self.solver.tasks), 1)
        self.assertTrue(self.solver.status(self.dataset, reviews[0], planet_name=self.planet)["superseded"])
        self.solver.cancel_all(self.dataset)
        self.assertTrue(all(event.is_set() for event in self.solver.tasks.values()))
        for review in reviews:
            self.assertEqual(self.solver.status(self.dataset, review, planet_name=self.planet)["state"], "cancelled")

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_changed_preview_replaces_active_solve_without_force(self):
        review = frame_review(self.dataset)
        path = self.solver._path(self.dataset, review)
        with patch.object(self.solver.executor, "submit") as submit, patch("app.astrometry.calibrate_reference", return_value=(self.dataset / review["reference_file"], {})):
            self.solver.start(self.dataset, calibrated=False, reference=review, planet_name=self.planet)
            previous = self.solver.tasks[path]
            result = self.solver.start(self.dataset, calibrated=True, reference=review, planet_name=self.planet)
            self.assertTrue(previous.is_set())
            self.assertIsNot(self.solver.tasks[path], previous)
            self.assertTrue(result["calibrated"])
            self.assertEqual(submit.call_count, 2)

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_opening_cached_frame_stops_old_solve_without_submitting_another(self):
        fits.writeto(self.dataset / "z.fits", np.ones((10, 10)))
        old = frame_review(self.dataset, "secret-observer-name.fits")
        cached = frame_review(self.dataset, "z.fits")
        with patch.object(self.solver.executor, "submit") as submit:
            self.solver.start(self.dataset, calibrated=False, reference=old, planet_name=self.planet)
            event = self.solver.tasks[self.solver._path(self.dataset, old)]
            self.solver._write(self.solver._path(self.dataset, cached), {"state": "succeeded", "planet_name": self.planet,
                "reference_file": cached["reference_file"], "frame_review_revision": cached["revision"], "calibrated": False,
                "solver": "astrometry.net"})
            result = self.solver.start(self.dataset, calibrated=False, reference=cached, planet_name=self.planet)
            self.assertEqual(result["state"], "succeeded")
            self.assertTrue(event.is_set())
            self.assertEqual(submit.call_count, 1)

    def test_restart_and_changed_review_do_not_reuse_stale_solves(self):
        review = frame_review(self.dataset)
        self.solver._write(self.solver._path(self.dataset), {"state": "solving", "frame_review_revision": review["revision"], "reference_file": review["reference_file"], "planet_name": self.planet})
        self.assertEqual(self.solver.status(self.dataset, planet_name=self.planet)["state"], "failed")
        self.write_other = self.dataset / "z.fits"
        fits.writeto(self.write_other, np.zeros((10, 10)))
        self.assertEqual(self.solver.status(self.dataset, planet_name=self.planet)["state"], "idle")

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_a_stale_reference_cannot_cancel_a_newer_reference_solve(self):
        fits.writeto(self.dataset / "z.fits", np.ones((10, 10)))
        earlier = frame_review(self.dataset, "secret-observer-name.fits")
        later = frame_review(self.dataset, "z.fits")
        with patch.object(self.solver.executor, "submit"):
            self.solver.start(self.dataset, calibrated=False, reference=later, planet_name=self.planet)
            current_event = self.solver.tasks[self.solver._path(self.dataset, later)]
            response = self.solver.cancel(self.dataset, earlier, planet_name=self.planet)
        self.assertEqual(response["state"], "idle")
        self.assertFalse(current_event.is_set())
        self.solver.cancel_all(self.dataset)
        self.assertTrue(current_event.is_set())

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_network_errors_do_not_expose_credentials(self):
        with patch("app.astrometry.requests.Session", side_effect=ValueError("test-private-key")):
            self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
            self.solver.shutdown(wait=True)
        state = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(state["state"], "failed")
        self.assertNotIn("test-private-key", json.dumps(state))

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_status_timeout_preserves_uploaded_submission_and_reports_unknown_outcome(self):
        import requests
        def response(payload):
            result = MagicMock(); result.json.return_value = payload; return result
        client = MagicMock(); client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "fixture-session"}), response({"subid": 123})]
        client.get.side_effect = requests.ConnectTimeout("test-private-key")
        with patch.object(self.solver.executor, "submit") as submit:
            self.solver.start(self.dataset, calibrated=False, planet_name=self.planet, solver="astrometry.net")
        event = submit.call_args.args[-1]
        with patch("app.astrometry.requests.Session", return_value=client), patch("app.preview.reference_chart", return_value={}), patch.object(event, "wait", return_value=False):
            self.solver._solve(*submit.call_args.args[1:])
        result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["submission_id"], 123)
        self.assertEqual(result["error_stage"], "submission_status")
        self.assertIn("Image uploaded", result["message"])
        self.assertIn("may still be running", result["message"])
        self.assertNotIn("test-private-key", json.dumps(result))
        self.solver._write(self.solver._path(self.dataset), {**result,
            "message": "Could not reach astrometry.net. Try again; manual selection still works."})
        self.assertIn("Image uploaded", self.solver.status(self.dataset, planet_name=self.planet)["message"])

    def test_stale_timeout_reconnects_without_login_upload_or_new_solve(self):
        review = frame_review(self.dataset); path = self.solver._path(self.dataset, review)
        self.solver._write(path, {"state": "failed", "error_stage": "submission_status",
            "submission_id": 123, "job_id": 456, "planet_name": self.planet,
            "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "solve_settings": {"scale_units": "arcsecperpix", "scale_est": 5.21}, "width": 10, "height": 10})
        with patch.object(self.solver.executor, "submit") as submit:
            result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "solving")
        client = MagicMock(); client.__enter__.return_value = client
        def response(payload):
            result = MagicMock(); result.json.return_value = payload; return result
        client.get.side_effect = [response({"jobs": [456], "processing_finished": "done"}), response({"status": "failure"})]
        with patch("app.astrometry.requests.Session", return_value=client), patch("app.astrometry.solver_log", return_value="Field did not solve"), patch("app.astrometry.detected_sources_preview", return_value=None):
            self.solver._solve(*submit.call_args.args[1:])
        client.post.assert_not_called()
        result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["message"], "No matching star field found. Try the calibrated preview or choose stars manually.", repr(result))
        self.assertEqual(result["submission_id"], 123)
        self.assertIsNone(result["error_stage"])

    def test_guides_for_the_old_planet_are_never_returned_for_a_corrected_planet(self):
        review = frame_review(self.dataset)
        self.solver._write(self.solver._path(self.dataset), {"state": "succeeded", "planet_name": "WASP-10 b",
            "frame_review_revision": review["revision"], "reference_file": review["reference_file"],
            "markers": [{"label": "Target", "pixel": [4, 5]}]})
        result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["catalog_host"], "WASP-12")
        self.assertNotIn("markers", result)

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_changed_planet_keeps_inflight_image_solve(self):
        with patch.object(self.solver.executor, "submit") as submit:
            self.solver.start(self.dataset, calibrated=False, planet_name="WASP-10 b")
            event = self.solver.tasks[self.solver._path(self.dataset)]
            corrected = self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
        self.assertEqual(submit.call_count, 1)
        self.assertFalse(event.is_set())
        self.assertEqual(corrected["catalog_host"], "WASP-12")
        self.solver.cancel_all(self.dataset)

    def test_changed_planet_reprojects_saved_wcs_without_solving_again(self):
        review = frame_review(self.dataset); path = self.solver._path(self.dataset, review)
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(path.with_suffix(".fits"))
        original = path.with_suffix(".fits").read_bytes()
        self.solver._write(path, {"state": "succeeded", "planet_name": "WASP-10 b", "solver": "astrometry.net",
            "frame_review_revision": review["revision"], "reference_file": review["reference_file"],
            "width": 10, "height": 10, "markers": [{"kind": "catalog-target", "pixel": [1, 2]}]})
        with patch.object(self.solver.catalog_executor, "submit") as submit:
            result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["markers"], [])
        self.assertEqual(submit.call_args.args[0], self.solver._refresh_catalog)
        self.assertEqual(submit.call_args.args[2]["planet_name"], self.planet)
        self.assertEqual(path.with_suffix(".fits").read_bytes(), original)

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_failure_refreshes_recent_log_and_reports_cpu_limit(self):
        def response(payload):
            result = MagicMock()
            result.json.return_value = payload
            return result
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "fixture-session"}), response({"subid": 1})]
        client.get.side_effect = [response({"jobs": [2]}), response({"status": "solving"}),
                                 response({"jobs": [2], "processing_finished": "finished"}),
                                 response({"status": "failure"})]
        with patch.object(self.solver.executor, "submit") as submit:
            self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
        event = submit.call_args.args[-1]
        with patch("app.astrometry.detected_sources_preview", return_value="data:image/png;base64,fixture"), patch("app.astrometry.requests.Session", return_value=client), \
                patch("app.astrometry.solver_log", side_effect=["Matching stars", "CPU time limit reached!"]) as logs, \
                patch("app.preview.reference_chart", return_value={}), \
                patch.object(event, "wait", return_value=False), \
                patch("app.astrometry.time.monotonic", return_value=100):
            self.solver._solve(*submit.call_args.args[1:])
        self.assertEqual(logs.call_count, 2)
        result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "failed")
        self.assertIn("CPU time limit", result["message"])
        self.assertEqual(result["solver_log"], "CPU time limit reached!")
        self.assertEqual(result["detected_sources_image"], "data:image/png;base64,fixture")
        self.assertEqual(result["detected_sources_job_id"], 2)

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_bad_hints_retry_same_pixels_without_scale_then_without_position(self):
        def response(payload):
            result = MagicMock(); result.json.return_value = payload; return result
        client = MagicMock(); client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "fixture-session"}),
                                  response({"subid": 1}), response({"subid": 3}), response({"subid": 5})]
        wcs_bytes = io.BytesIO(); fits.PrimaryHDU(header=self.wcs.to_header()).writeto(wcs_bytes)
        wcs_response = MagicMock(); wcs_response.content = wcs_bytes.getvalue()
        client.get.side_effect = [response({"jobs": [2], "processing_finished": "done"}), response({"status": "failure"}),
                                 response({"jobs": [4], "processing_finished": "done"}), response({"status": "failure"}),
                                 response({"jobs": [6], "processing_finished": "done"}), response({"status": "success"}), wcs_response]
        hints = {"scale_units": "arcsecperpix", "scale_est": 5.21, "scale_type": "ev", "scale_err": 25,
                 "center_ra": 15., "center_dec": 20., "radius": 2.}
        with patch.object(self.solver.executor, "submit") as submit, patch("app.astrometry.solve_hints", return_value=hints):
            self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
        with patch("app.astrometry.detected_sources_preview", return_value=None), patch("app.astrometry.requests.Session", return_value=client), patch("app.astrometry.solver_log", return_value="No match"), \
                patch("app.preview.reference_chart", return_value={}):
            self.solver._solve(*submit.call_args.args[1:])
        uploads = client.post.call_args_list[1:]
        settings = [json.loads(call.kwargs["data"]["request-json"]) for call in uploads]
        self.assertEqual(settings[0]["scale_est"], 5.21)
        self.assertNotIn("scale_units", settings[1]); self.assertEqual(settings[1]["center_ra"], 15.)
        self.assertNotIn("scale_units", settings[2]); self.assertNotIn("center_ra", settings[2])
        self.assertEqual(len({call.kwargs["files"]["file"][1] for call in uploads}), 1)
        result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "succeeded"); self.assertEqual(len(result["attempts"]), 2)
        self.assertNotIn("fixture-session", json.dumps(result))

    @patch.dict("os.environ", {"ASTROMETRY_API_KEY": "test-private-key"})
    def test_completed_solve_maps_the_chosen_host_not_the_fits_header(self):
        wcs_bytes = io.BytesIO()
        fits.PrimaryHDU(header=self.wcs.to_header()).writeto(wcs_bytes)
        def response(payload=None, content=b""):
            result = MagicMock()
            result.json.return_value = payload
            result.content = content
            return result
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "fixture-session"}), response({"subid": 1})]
        client.get.side_effect = [response({"jobs": [2]}), response({"status": "success"}), response(content=wcs_bytes.getvalue())]
        with patch.object(self.solver.executor, "submit") as submit:
            self.solver.start(self.dataset, calibrated=False, planet_name=self.planet)
        chart = {"ra": "01:00:00", "dec": "20:00:00"}
        with patch("app.astrometry.detected_sources_preview", return_value="data:image/png;base64,fixture"), patch("app.astrometry.solver_log", return_value=None), patch("app.astrometry.requests.Session", return_value=client), patch("app.preview.reference_position", return_value={"ra": 15., "dec": 20.}), patch("app.preview.reference_chart", return_value=chart) as lookup:
            self.solver._solve(*submit.call_args.args[1:])
            self.solver.shutdown(wait=True)
        lookup.assert_called_once_with(self.dataset, "WASP-12", planet_name=self.planet)
        upload_settings = json.loads(client.post.call_args.kwargs["data"]["request-json"])
        self.assertAlmostEqual(upload_settings["center_ra"], 15.)
        self.assertAlmostEqual(upload_settings["center_dec"], 20.)
        self.assertGreaterEqual(upload_settings["radius"], 2.)
        result = self.solver.status(self.dataset, planet_name=self.planet)
        self.assertEqual(result["state"], "succeeded")
        np.testing.assert_allclose(result["markers"][0]["pixel"], [4, 5], atol=1e-10)


class SolveHintTests(unittest.TestCase):
    def test_wcs_provides_image_center_and_scale_bounds(self):
        wcs = WCS(naxis=2)
        wcs.wcs.crpix = [50.5, 40.5]
        wcs.wcs.crval = [15., 20.]
        wcs.wcs.cdelt = [-.001, .001]
        wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        hints = solve_hints(wcs.to_header(), 100, 80)
        self.assertAlmostEqual(hints["center_ra"], 15.)
        self.assertAlmostEqual(hints["center_dec"], 20.)
        self.assertAlmostEqual(hints["scale_lower"], 2.7)
        self.assertAlmostEqual(hints["scale_upper"], 4.5)
        self.assertGreaterEqual(hints["radius"], 2.)

    def test_header_pointing_and_alternate_pixel_scale(self):
        hints = solve_hints(fits.Header({"OBJCTRA": "01:00:00", "OBJCTDEC": "+20:00:00", "PIXSCALE": 5.21}), 650, 500)
        self.assertAlmostEqual(hints["center_ra"], 15.)
        self.assertAlmostEqual(hints["center_dec"], 20.)
        self.assertEqual(hints["scale_est"], 5.21)

    def test_invalid_metadata_is_ignored(self):
        hints = solve_hints(fits.Header({"IM_SCALE": "unknown", "PIXSCALE": -1, "SECPIX": 4., "RA": "bad", "DEC": 100}), 100, 100)
        self.assertNotIn("center_ra", hints)
        self.assertEqual(hints["scale_est"], 4.)
        self.assertEqual(solve_hints(fits.Header(), 100, 100), {})

    def test_numeric_ra_is_degrees_and_wide_field_has_room(self):
        hints = solve_hints(fits.Header({"RA": 15., "DEC": 20., "IM_SCALE": 100.}), 2000, 2000)
        self.assertEqual(hints["center_ra"], 15.)
        self.assertGreater(hints["radius"], 40.)


class SolverLogTests(unittest.TestCase):
    def test_log_is_bounded_and_credentials_are_redacted(self):
        client = MagicMock()
        response = client.get.return_value.__enter__.return_value
        response.headers = {"Content-Type": "text/plain"}
        response.iter_content.return_value = [b"session=private-session\n", b"Matching private-key stars\n", b"Trying index 4206\n"]
        log = solver_log(client, 12, ("private-key", "private-session"))
        self.assertIn("Trying index 4206", log)
        self.assertNotIn("private-key", log)
        self.assertNotIn("private-session", log)
        response.iter_content.return_value = [b"line\n" * 100000]
        self.assertLessEqual(len(solver_log(client, 12, ())), 16000)

    def test_long_log_retains_terminal_reason_instead_of_early_progress(self):
        client = MagicMock()
        response = client.get.return_value.__enter__.return_value
        response.headers = {"Content-Type": "text/plain"}
        response.iter_content.return_value = [b"Matching stars\n" * 30000,
                                             b"CPU time limit reached!\nField 1 did not solve.\n"]
        log = solver_log(client, 12, ())
        self.assertIn("CPU time limit reached!", log)
        self.assertTrue(log.endswith("Field 1 did not solve."))
        self.assertLessEqual(len(log), 16000)

    def test_missing_log_does_not_fail_the_solve(self):
        import requests
        client = MagicMock()
        client.get.side_effect = requests.Timeout("private-key")
        self.assertIsNone(solver_log(client, 12, ("private-key",)))

    def test_html_error_page_is_not_displayed(self):
        client = MagicMock()
        client.get.return_value.__enter__.return_value.headers = {"Content-Type": "text/html"}
        self.assertIsNone(solver_log(client, 12, ()))


class ChartLookupTests(unittest.TestCase):
    def test_corrected_host_changes_lookup_and_cache_without_changing_fits(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary) / "dataset"
            dataset.mkdir()
            image = dataset / "reference.fits"
            fits.writeto(image, np.zeros((2, 2)), fits.Header({"OBJECT": "WASP-10 b"}))
            original = image.read_bytes()
            requested = []
            def chart_response(url, timeout):
                host = parse_qs(urlparse(url).query)["star"][0]
                requested.append(host)
                return io.BytesIO(json.dumps({"host": host, "ra": "01:00:00", "dec": "20:00:00"}).encode())
            with patch("app.preview.urllib.request.urlopen", side_effect=chart_response):
                self.assertEqual(reference_chart(dataset, "WASP-12")["host"], "WASP-12")
                reference_chart(dataset, "WASP-12")
                self.assertEqual(reference_chart(dataset, "WASP-10")["host"], "WASP-10")
            self.assertEqual(requested, ["WASP-12", "WASP-10"])
            self.assertEqual(image.read_bytes(), original)


class DetectedSourcesTests(unittest.TestCase):
    def test_png_preview_is_available_without_any_wcs(self):
        client = MagicMock()
        response = client.get.return_value.__enter__.return_value
        response.headers = {"Content-Type": "image/png"}
        content = b"\x89PNG\r\n\x1a\n" + b"diagnostic image"
        response.iter_content.return_value = [content]
        image = detected_sources_preview(client, 2, 1)
        self.assertEqual(base64.b64decode(image.split(",", 1)[1]), content)
        self.assertIn("extraction_image_display/2", client.get.call_args.args[0])

    def test_missing_or_html_preview_does_not_fail_the_solve(self):
        import requests
        client = MagicMock()
        client.get.side_effect = requests.Timeout("private-key")
        self.assertIsNone(detected_sources_preview(client, 2, 1))
        client = MagicMock()
        response = client.get.return_value.__enter__.return_value
        response.headers = {"Content-Type": "text/html"}
        self.assertIsNone(detected_sources_preview(client, 2, 1))

    def test_oversized_or_invalid_png_is_rejected(self):
        client = MagicMock()
        response = client.get.return_value.__enter__.return_value
        response.headers = {"Content-Type": "image/png"}
        for chunks in ([b"not a PNG"], [b"x" * (4 * 1024 * 1024 + 1)]):
            response.iter_content.return_value = chunks
            self.assertIsNone(detected_sources_preview(client, 2, 1))


class ChartFallbackTests(unittest.TestCase):
    def test_unknown_host_uses_exact_planet_catalog_coordinates(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as root:
            dataset = Path(root) / "dataset"; dataset.mkdir()
            requests = []
            def respond(url, timeout):
                requests.append(url)
                if len(requests) == 1:
                    raise HTTPError(url, 400, "Not in VSX", {}, None)
                if "TAP/sync" in url:
                    return io.BytesIO(json.dumps([{"pl_name": "K2-31 b", "ra": 245.4405531, "dec": -23.548273}]).encode())
                return io.BytesIO(json.dumps({"photometry": [], "chartid": "test"}).encode())
            with patch("app.preview.urllib.request.urlopen", side_effect=respond):
                chart = reference_chart(dataset, "K2-31", planet_name="K2-31 b")
                self.assertEqual(reference_chart(dataset, "K2-31", planet_name="K2-31 b"), chart)
            self.assertEqual(len(requests), 4)
            self.assertIn("k231b", parse_qs(urlparse(requests[1]).query)["query"][0])
            params = parse_qs(urlparse(requests[2]).query)
            self.assertNotIn("star", params)
            self.assertEqual(chart["ra"], params["ra"][0])

    def test_aavso_outage_still_returns_nasa_target_and_is_not_cached_as_complete(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as root:
            dataset = Path(root) / "dataset"; dataset.mkdir()
            def respond(url, timeout):
                if "TAP/sync" in url:
                    return io.BytesIO(json.dumps([{"pl_name":"K2-31 b","ra":245.4405531,"dec":-23.548273}]).encode())
                raise HTTPError(url, 503, "Service unavailable", {}, None)
            with patch("app.preview.urllib.request.urlopen", side_effect=respond) as request:
                chart = reference_chart(dataset, "K2-31", planet_name="K2-31 b")
                self.assertEqual(chart["comparison_catalog_state"], "unavailable")
                self.assertEqual(chart["photometry"], [])
                self.assertIsNotNone(chart["ra"])
                self.assertFalse((dataset.parent/"reference-chart.json").exists())
                self.assertEqual(request.call_count, 4)

    def test_missing_exact_planet_does_not_guess_b(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as root, patch("app.preview.urllib.request.urlopen", side_effect=HTTPError("url", 400, "missing", {}, None)) as request:
            self.assertEqual(reference_chart(Path(root), "K2-31"), {})
            self.assertEqual(request.call_count, 1)

    def test_hatp_spelling_recovers_target_and_comparisons_on_the_saved_wcs(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as root:
            dataset = Path(root) / "dataset"; dataset.mkdir()
            requests = []
            def respond(url, timeout):
                params = parse_qs(urlparse(url).query)
                requests.append(params)
                if "star" in params:
                    if params["star"] == ["HATP-32"]:
                        raise HTTPError(url, 400, "Not in VSX", {}, None)
                    self.assertEqual(params["star"], ["HAT-P-32"])
                    return io.BytesIO(json.dumps({"ra":31., "dec":46., "photometry":[{"ra":31.01,"dec":46.,"label":"110"}]}).encode())
                if "TAP/sync" in url:
                    self.assertIn("'hatp32b'", params["query"][0])
                    return io.BytesIO(json.dumps([{"pl_name":"HAT-P-32 b", "ra":31., "dec":46.}]).encode())
                return io.BytesIO(json.dumps({"photometry":[{"ra":31.01,"dec":46.,"label":"110"}]}).encode())
            with patch("app.preview.urllib.request.urlopen", side_effect=respond):
                self.assertEqual(reference_position(dataset, "HATP-32 b"), {"ra":31.,"dec":46.})
                chart = reference_chart(dataset, "HATP-32", planet_name="HATP-32 b")
                self.assertEqual(reference_chart(dataset, "HATP-32", planet_name="HATP-32 b"), chart)
            self.assertEqual(len(requests), 6)
            self.assertEqual(chart["comparison_catalog_state"], "ready")
            saved = json.loads((dataset.parent / "reference-chart.json").read_text())
            self.assertEqual(saved["planet_name"], "HATP-32 b")
            wcs = WCS(naxis=2)
            wcs.wcs.crpix = [50, 40]; wcs.wcs.crval = [31., 46.]
            wcs.wcs.cdelt = [-.01, .01]; wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
            markers = project_chart(wcs, chart, 100, 80)
            self.assertEqual([marker["kind"] for marker in markers], ["catalog-target", "catalog-comparison"])
            np.testing.assert_allclose(markers[0]["pixel"], [49, 39], atol=1e-6)

    def test_no_markers_in_field_is_distinct_from_failed_lookup(self):
        from app.astrometry import chart_projection_message
        self.assertIn("no catalog markers fall inside", chart_projection_message({"ra": "01:00:00", "dec": "20:00:00"}, []))
        self.assertIn("catalog lookup is unavailable", chart_projection_message({}, []))


class NovaErrorMessageTests(unittest.TestCase):
    def test_only_authentication_rejections_blame_the_api_key(self):
        from app.astrometry import _response, PlateSolveError
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"status": "error", "errormessage": "private raw response"}
        with self.assertRaises(PlateSolveError) as error:
            _response(response)
        self.assertNotIn("key", str(error.exception))
        self.assertNotIn("private", str(error.exception))
        with self.assertRaisesRegex(PlateSolveError, "API key was not accepted"):
            _response(response, authentication=True)
        response.json.return_value = []
        with self.assertRaisesRegex(PlateSolveError, "unexpected response"):
            _response(response, authentication=True)


class ProperMotionTests(unittest.TestCase):
    def test_target_moves_from_the_catalog_epoch_to_the_requested_year(self):
        from app.preview import position_at
        chart = {"ra": "23:06:29.37", "dec": "-05:02:29.0", "proper_motion": {"pmra": 901., "pmdec": -492., "epoch": 2000.}}
        moved = position_at(chart, 2015.5)
        coordinate = SkyCoord(moved["ra"], moved["dec"], unit=(u.hourangle, u.deg))
        #nasa lists trappist-1 at gaia epoch
        self.assertLess(coordinate.separation(SkyCoord(346.6263919, -5.0434618, unit=u.deg)).arcsec, 1)
        self.assertEqual(moved["position_epoch"], 2015.5)
        self.assertEqual(position_at(chart, None), chart)
        self.assertEqual(position_at({"ra": 1., "dec": 2.}, 2020.), {"ra": 1., "dec": 2.})
        self.assertEqual(position_at({"ra": 1., "dec": 2., "proper_motion": None}, 2020.)["ra"], 1.)
