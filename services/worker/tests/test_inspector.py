import base64
import gzip
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from pydantic import ValidationError

from app.inspector import prepare_observation, validate_selection, _science_files
from app.models import ReductionSelection


class ObservationSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.dataset = self.root / "dataset"
        self.output = self.root / "output"
        self.archive = self.root / "observation.zip"
        self.originals = {}
        with zipfile.ZipFile(self.archive, "w") as bundle:
            for index in range(3):
                image = self.root / f"{index}.fits"
                header = fits.Header({"OBJECT": "CoRoT-2", "TELESCOP": "Cecilia", "DATE-OBS": f"2019-08-23T04:2{index}:33",
                                      "XBINNING": 2, "YBINNING": 2, "FILTER": "clear", "EXPTIME": 60})
                data = np.arange(12000, dtype=np.float32).reshape(100, 120) + index
                fits.writeto(image, data, header)
                relative = f"nested/{'z' if index == 0 else 'a'}{index}.fits"
                self.originals[relative] = image.read_bytes()
                bundle.writestr(relative, self.originals[relative])
            #calibration frames stay out of science input
            dark = self.root / "dark.fits"
            fits.writeto(dark, np.ones((100, 120), dtype=np.float32), fits.Header({"IMAGETYP": "Dark Frame"}))
            bundle.write(dark, "calibration/dark.fits")

    def tearDown(self):
        self.temporary.cleanup()

    def inspect(self):
        metadata = prepare_observation(archive=self.archive, dataset=self.dataset, output=self.output,
                                       observer_code="TEST", build_initialization=False)
        return metadata, json.loads((self.root / "observation-review.json").read_text())

    def test_gain_groups_only_flag_known_conflicts_without_changing_frame_identity(self):
        from app.reference_context import review_revision
        _, original = self.inspect()
        self.assertNotIn("gain_groups", original)
        self.archive = self.root / "mixed.zip"
        with zipfile.ZipFile(self.archive, "w") as bundle:
            for index, path in enumerate(self.originals):
                image = self.root / f"{index}.fits"
                with fits.open(image, mode="update") as hdus:
                    hdus[0].header["GAIN"] = [1, 1.0, 2.5][index]
                    if index:
                        hdus[0].header["CCDGAIN"] = index
                bundle.write(image, path)
        _, review = self.inspect()
        first, second, third = self.originals
        gain, ccdgain = review["gain_groups"]
        self.assertEqual(gain[first], gain[second])
        self.assertNotEqual(gain[first], gain[third])
        self.assertNotIn(first, ccdgain)
        self.assertNotEqual(ccdgain[second], ccdgain[third])
        self.assertEqual(review_revision(original), review_revision(review))
        with self.assertRaisesRegex(ValueError, "different GAIN"):
            self.run_configuration(self.selection())

    def test_zip_classifies_once_and_rechecks_replaced_headers(self):
        import os
        from app import inspector
        self.add_calibration("nested/header.fits", fits.Header({"OBSTYPE": "flat lamp"}))
        self.add_calibration("nested/master-bias.fits", fits.Header({"IMAGETYP": "dark"}))
        self.add_calibration("darks/other.fits", fits.Header({"FRAME": "flat"}))
        with patch.object(inspector, "_frame_kind", wraps=inspector._frame_kind) as detect:
            metadata, review = self.inspect()
            self.assertEqual(detect.call_count, 7)
        self.assertEqual(metadata.frame_count, len(self.originals))
        self.assertEqual(review["calibrations"], {"biases": True, "flats": True, "darks": True})
        science, calibrations = inspector._zip_files(self.dataset)
        self.assertEqual(science, sorted(self.dataset / path for path in self.originals))
        self.assertEqual(calibrations, inspector._calibration_files(self.dataset))
        header_only = self.dataset / "nested/header.fits"
        stat = header_only.stat()
        with fits.open(header_only, mode="update") as hdus:
            hdus[0].header["OBSTYPE"] = "science"
        os.utime(header_only, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(header_only.stat().st_size, stat.st_size)
        reread, revised = inspector._zip_files(self.dataset)
        self.assertEqual(reread, sorted([*science, header_only]))
        self.assertFalse(revised["flats"])
        self.assertEqual(revised, inspector._calibration_files(self.dataset))

    def test_timing_errors_are_not_reported_as_unreadable_images(self):
        with zipfile.ZipFile(self.archive, "a") as bundle:
            image = self.root / "no-time.fits"
            fits.writeto(image, np.ones((100, 120), dtype=np.float32), fits.Header({"OBJECT": "CoRoT-2"}))
            bundle.write(image, "no-time.fits")
            bundle.writestr("broken.fits", b"not FITS")
        _, review = self.inspect()
        errors = {frame["path"]: frame for frame in review["frames"] if frame["error"]}
        self.assertIn("Exposure timing error", errors["no-time.fits"]["error"])
        self.assertIn("missing an observation timestamp", errors["no-time.fits"]["error"])
        self.assertEqual(errors["no-time.fits"]["width"], 120)
        self.assertEqual(errors["broken.fits"]["error"], "FITS image could not be read.")
        self.assertEqual(errors["broken.fits"]["width"], 0)

    def test_each_zip_scan_reuses_only_its_own_classification_headers(self):
        from app import inspector
        paths = [self.dataset / name for name in (*self.originals, "calibration/dark.fits")]
        with patch.object(inspector, "_image_header", wraps=inspector._image_header) as read:
            _, review = self.inspect()
            self.assertCountEqual([call.args[0] for call in read.call_args_list], paths)
            read.reset_mock()
            calibration = inspector.calibration_review(self.dataset, review["frames"])
            self.assertEqual(calibration["counts"]["darks"], 1)
            self.assertCountEqual([call.args[0] for call in read.call_args_list], paths)

    def test_scan_discards_changed_and_unverifiable_headers(self):
        import os
        from app import inspector
        source = self.root / "0.fits"
        scan = inspector._ScanHeaders()
        original = scan.classify(source)
        copied = scan.read(source)
        copied["OBJECT"] = "New target"
        self.assertEqual(original["OBJECT"], "CoRoT-2")
        self.assertFalse(scan.saved)
        old = source.stat()
        scan.classify(source)
        with fits.open(source, mode="update") as hdus:
            hdus[0].header["FILTER"] = "red"
        os.utime(source, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(source.stat().st_size, old.st_size)
        self.assertEqual(scan.read(source)["FILTER"], "red")
        with patch.object(scan, "version", side_effect=("before", "after")):
            scan.classify(source)
        self.assertFalse(scan.saved)
        with patch.object(scan, "version", return_value=None):
            scan.classify(source)
        self.assertFalse(scan.saved)
        scan.remaining_cards = 1
        scan.classify(source)
        self.assertFalse(scan.saved)

    def selection(self, **changes):
        values = {"reference_frame": "nested/z0.fits", "target": [63, 48], "comparisons": [[20, 35], [93, 70]],
                  "excluded_frames": [], "planet_name": "CoRoT-2 b", "pixel_binning": "2x2", "filter_name": "MObs CV",
                  "latitude": 31.675467, "longitude": -110.951376, "elevation": 1268}
        values.update(changes)
        return ReductionSelection(**values)

    def run_configuration(self, selection):
        metadata = prepare_observation(archive=self.archive, dataset=self.dataset, output=self.output,
                                       observer_code="TEST", selection=selection)
        return metadata, json.loads(Path(metadata.initialization_path).read_text())

    def add_calibration(self, name, header=None, shape=(100, 120)):
        source = self.root / "extra-calibration.fits"
        fits.writeto(source, np.full(shape, 100 if name.startswith("flats/") else 1, dtype=np.float32), header, overwrite=True)
        original = source.read_bytes()
        with zipfile.ZipFile(self.archive, "a") as bundle:
            bundle.writestr(name, original)
        return original

    def test_candidate_parameters_reach_exotic_without_imported_directories_or_catalog_lookup(self):
        from app.planet_parameters import catalog_mode, validate_parameters
        parameters = json.loads((Path(__file__).parent / "fixtures/candidate-parameters.json").read_text())
        sources = {"Orbital Period (days)": {"label": "NASA TESS TOI", "url": "https://exoplanetarchive.ipac.caltech.edu/",
                   "column": "pl_orbper", "retrieved_at": "2026-10-22T00:00:00Z"}}
        with patch("app.planet_parameters.resolve_planet_coordinates") as lookup:
            metadata, initialization = self.run_configuration(self.selection(
                planet_name=parameters["Planet Name"], planetary_parameters=parameters, planetary_parameter_sources=sources))
            lookup.assert_not_called()
        expected = validate_parameters(parameters, parameters["Planet Name"])
        self.assertEqual(initialization["planetary_parameters"], expected)
        self.assertEqual(initialization["exoplanet_world_parameter_source"], "observer")
        self.assertEqual(initialization["exoplanet_world_parameter_sources"]["Orbital Period (days)"]["column"], "pl_orbper")
        self.assertEqual(catalog_mode(metadata.initialization_path), "-ov")
        self.assertIn("Candidate fit parameters supplied by the observer", initialization["user_info"]["Observing Notes"])
        self.assertEqual(initialization["user_info"]["Directory with FITS files"], str(self.root / "science-input"))
        from exotic.inputs import Inputs
        parsed = Inputs(init_opt="y").comp_params(Path(metadata.initialization_path), {})
        self.assertEqual(parsed["pName"], parameters["Planet Name"])
        self.assertEqual(parsed["pPer"], expected["Orbital Period (days)"])
        self.assertEqual(parsed["aRs"], expected["Ratio of Distance to Stellar Radius (a/Rs)"])
        self.assertEqual(parsed["teff"], expected["Star Effective Temperature (K)"])

    def test_pinned_exotic_adopts_candidate_priors_without_nasa_queries_or_default_substitution(self):
        import builtins
        import runpy
        from contextlib import chdir
        from exotic.api.nea import NASAExoplanetArchive
        from app.planet_parameters import validate_parameters
        parameters = json.loads((Path(__file__).parent / "fixtures/candidate-parameters.json").read_text())
        metadata, _ = self.run_configuration(self.selection(planet_name=parameters["Planet Name"], planetary_parameters=parameters))
        expected = validate_parameters(parameters, parameters["Planet Name"])
        namespace = runpy.run_module("exotic.exotic", run_name="exotic.exotic")
        globals_ = namespace["main"].__globals__
        captured = []
        class ParametersCaptured(BaseException):
            pass
        def capture(_header, priors, _info):
            captured.append(priors.copy())
            raise ParametersCaptured
        with patch.dict(globals_, {"img_time_bjd_tdb": capture}), \
                patch.object(NASAExoplanetArchive, "planet_info", side_effect=AssertionError("Candidate priors must not query the confirmed catalog")), \
                patch.object(builtins, "input", side_effect=AssertionError("Complete priors must not prompt")), \
                patch("sys.argv", ["exotic", "-red", metadata.initialization_path, "-ov"]), chdir(self.root):
            with self.assertRaises(ParametersCaptured):
                namespace["main"]()
        self.assertEqual(len(captured), 1)
        priors = captured[0]
        for key, label in [("pName", "Planet Name"), ("ra", "Target Star RA"), ("dec", "Target Star Dec"),
                           ("pPer", "Orbital Period (days)"), ("pPerUnc", "Orbital Period Uncertainty"),
                           ("midT", "Published Mid-Transit Time (BJD-UTC)"), ("midTUnc", "Mid-Transit Time Uncertainty"),
                           ("rprs", "Ratio of Planet to Stellar Radius (Rp/Rs)"), ("rprsUnc", "Ratio of Planet to Stellar Radius (Rp/Rs) Uncertainty"),
                           ("aRs", "Ratio of Distance to Stellar Radius (a/Rs)"), ("aRsUnc", "Ratio of Distance to Stellar Radius (a/Rs) Uncertainty"),
                           ("inc", "Orbital Inclination (deg)"), ("incUnc", "Orbital Inclination (deg) Uncertainty"),
                           ("ecc", "Orbital Eccentricity (0 if null)"), ("omega", "Argument of Periastron (deg)"),
                           ("teff", "Star Effective Temperature (K)"), ("teffUncPos", "Star Effective Temperature (+) Uncertainty"),
                           ("teffUncNeg", "Star Effective Temperature (-) Uncertainty"), ("met", "Star Metallicity ([FE/H])"),
                           ("metUncPos", "Star Metallicity (+) Uncertainty"), ("metUncNeg", "Star Metallicity (-) Uncertainty"),
                           ("logg", "Star Surface Gravity (log(g))"), ("loggUncPos", "Star Surface Gravity (+) Uncertainty"),
                           ("loggUncNeg", "Star Surface Gravity (-) Uncertainty")]:
            self.assertEqual(priors[key], expected[label], key)

    def test_inspection_does_not_choose_stars_and_orders_by_time(self):
        metadata, review = self.inspect()
        self.assertEqual(metadata.frame_count, 3)
        self.assertEqual(review["frames"][0]["path"], "nested/z0.fits")
        self.assertFalse((self.root / "inits.json").exists())
        self.assertNotIn("target", review)
        self.assertTrue(review["calibrations"]["darks"])

    def test_startup_reports_completed_headers_and_selected_images_without_changing_inputs(self):
        updates = []
        metadata = prepare_observation(archive=self.archive, dataset=self.dataset, output=self.output,
            observer_code="TEST", selection=self.selection(excluded_frames=["nested/a1.fits"]),
            inspection_progress=lambda fraction, message: updates.append((fraction, message)))
        messages = [message for _, message in updates]
        self.assertIn("Extracting files 0 of 4", messages)
        self.assertIn("Extracting files 4 of 4", messages)
        self.assertIn("Reading FITS headers 0 of 3", messages)
        self.assertIn("Reading FITS headers 3 of 3", messages)
        self.assertIn("Preparing EXOTIC images 0 of 2", messages)
        self.assertIn("Preparing EXOTIC images 2 of 2", messages)
        self.assertEqual(messages[-1], "Writing EXOTIC configuration")
        self.assertEqual(metadata.frame_count, 2)
        for name, original in self.originals.items():
            self.assertEqual((self.dataset / name).read_bytes(), original)

    def test_settings_autofill_from_fits_and_recognized_observatory(self):
        _, review = self.inspect()
        self.assertEqual(review["settings"]["planet_name"], "CoRoT-2")
        self.assertEqual(review["settings_sources"]["planet_name"]["kind"], "missing")
        self.assertEqual(review["settings"]["pixel_binning"], "2x2")
        self.assertEqual(review["settings"]["filter_name"], "MObs CV")
        self.assertEqual(review["settings"]["latitude"], 31.68)
        self.assertEqual(review["settings_sources"]["latitude"]["kind"], "assumed")
        self.assertEqual(review["settings_sources"]["pixel_binning"]["kind"], "header")

    def test_legacy_review_refresh_is_read_only_and_preserves_frame_choices(self):
        from app.inspector import refresh_review_settings
        _, review = self.inspect()
        review.pop("settings_version")
        review.pop("settings_sources")
        review["settings"]["latitude"] = 31.675467
        source = self.dataset / review["frames"][0]["path"]
        original = source.read_bytes()
        stored_review = (self.root / "observation-review.json").read_bytes()
        refreshed = refresh_review_settings(self.dataset, review)
        self.assertEqual(refreshed["settings"]["latitude"], 31.68)
        self.assertEqual(refreshed["settings_sources"]["latitude"]["kind"], "assumed")
        self.assertEqual(refreshed["frames"], review["frames"])
        self.assertEqual(review["settings"]["latitude"], 31.675467)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual((self.root / "observation-review.json").read_bytes(), stored_review)

    def test_group_evidence_is_retained_on_inspection_and_legacy_refresh(self):
        from app.inspector import refresh_review_settings
        _, review = self.inspect()
        self.assertIn({"key": "OBJECT", "value": "CoRoT-2", "count": 3}, review["target_metadata"])
        source = self.dataset / review["frames"][0]["path"]
        with fits.open(source, mode="update") as hdus:
            hdus[0].header["OBJECT"] = "TRAPPIST-1"
            hdus[0].header["GROUPID"] = "06-26_T1e"
        review.pop("target_metadata")
        refreshed = refresh_review_settings(self.dataset, review)
        self.assertIn({"key": "GROUPID", "value": "06-26_T1e", "count": 1}, refreshed["target_metadata"])
        self.assertEqual(refreshed["frames"], review["frames"])
        self.assertNotIn("target_metadata", review)

    def test_preview_exposes_original_fits_header(self):
        from app.preview import _image_preview
        self.inspect()
        file = self.dataset / "nested/z0.fits"
        preview = _image_preview(file)
        self.assertIn("CoRoT-2", preview["fits_header"])
        self.assertIn("TELESCOP", preview["fits_header"])
        self.assertIn("Cecilia", preview["fits_header"])
        self.assertLessEqual(preview["minimum"], preview["auto_limits"][0])
        self.assertLess(preview["auto_limits"][0], preview["auto_limits"][1])
        self.assertLessEqual(preview["auto_limits"][1], preview["maximum"])

    def test_supplied_master_bias_is_not_treated_as_a_science_frame(self):
        self.inspect()
        fits.writeto(self.dataset / "masterbias.fits", np.full((100, 120), 100.))
        self.assertEqual(len(_science_files(self.dataset)), 3)

    def test_inspection_flags_all_science_frames_without_automatically_excluding_them(self):
        constant = self.root / "constant.fits"
        fits.writeto(constant, np.ones((100, 120)), fits.Header({"OBJECT": "CoRoT-2", "TELESCOP": "Cecilia",
                                                               "DATE-OBS": "2019-08-23T04:19:33", "EXPTIME": 60}))
        with zipfile.ZipFile(self.archive, "a") as bundle:
            bundle.write(constant, "nested/constant.fits")
        metadata, review = self.inspect()
        self.assertEqual(metadata.frame_count, 4)
        self.assertIn("same value", review["frames"][0]["warning"])
        self.assertTrue(all(frame["warning"] is None for frame in review["frames"][1:]))
        self.assertNotIn("excluded_frames", review)
        self.assertEqual((self.dataset / "nested/constant.fits").read_bytes(), constant.read_bytes())

    def test_starting_exotic_keeps_the_pixel_checks_inspection_saved(self):
        constant = self.root / "constant.fits"
        fits.writeto(constant, np.ones((100, 120)), fits.Header({"OBJECT": "CoRoT-2", "TELESCOP": "Cecilia",
                                                               "DATE-OBS": "2019-08-23T04:19:33", "EXPTIME": 60}))
        with zipfile.ZipFile(self.archive, "a") as bundle:
            bundle.write(constant, "nested/constant.fits")
        _, inspected = self.inspect()
        self.assertIn("same value", inspected["frames"][0]["warning"])
        selection = self.selection(excluded_frames=["nested/constant.fits"])
        with patch("app.inspector.frame_warning", side_effect=AssertionError("checked again")) as check:
            _, initialization = self.run_configuration(selection)
        check.assert_not_called()
        started = json.loads((self.root / "observation-review.json").read_text())
        self.assertEqual(started["frames"], inspected["frames"])
        staged = sorted(Path(initialization["user_info"]["Directory with FITS files"]).iterdir())
        self.assertEqual(len(staged), 3)
        #new image or version is measured
        review = self.root / "observation-review.json"
        for change in (lambda saved: saved["frames"][1].update(jd=saved["frames"][1]["jd"] + 1e-6),
                       lambda saved: saved["frames"][1].update(width=119),
                       lambda saved: saved.update(frame_checks_version=saved["frame_checks_version"] - 1),
                       lambda saved: saved["frames"][1].pop("warning")):
            saved = json.loads(json.dumps(inspected))
            change(saved)
            review.write_text(json.dumps(saved))
            with patch("app.inspector.frame_warning", return_value="measured again") as check:
                self.run_configuration(selection)
            self.assertGreaterEqual(check.call_count, 1)
            self.assertEqual(json.loads(review.read_text())["frames"][1]["warning"], "measured again")
        review.write_text(json.dumps(inspected))
        with patch("app.inspector.frame_warning", return_value="measured again") as check:
            self.inspect()
        self.assertEqual(check.call_count, 4)

    def test_reduction_cannot_start_without_user_selection(self):
        with self.assertRaisesRegex(ValueError, "Select the target"):
            self.run_configuration(None)
        self.assertFalse((self.root / "inits.json").exists())

    def test_selected_coordinates_pass_through_and_exclusions_really_omit_files(self):
        metadata, initialization = self.run_configuration(self.selection(excluded_frames=["nested/a1.fits"]))
        info = initialization["user_info"]
        self.assertEqual(info["Target Star X & Y Pixel"], [63, 48])
        self.assertEqual(info["Comparison Star(s) X & Y Pixel"], [[20, 35], [93, 70]])
        self.assertEqual(metadata.frame_count, 2)
        staged = sorted(Path(info["Directory with FITS files"]).iterdir())
        for path, source in zip(staged, ["nested/z0.fits", "nested/a2.fits"]):
            np.testing.assert_array_equal(fits.getdata(path), fits.getdata(self.dataset / source))
            self.assertEqual(fits.getheader(path)["TIMEPIXR"], .5)
        for name, original in self.originals.items():
            self.assertEqual((self.dataset / name).read_bytes(), original)
        self.assertIsNone(info["Directory of Darks"])
        manifest = json.loads((self.root / "reduction-selection.json").read_text())
        self.assertEqual(manifest["excluded_frames"], ["nested/a1.fits"])

    def test_incompatible_flat_is_reported_and_never_staged_for_exotic(self):
        from app.calibration import calibration_inventory
        original = self.add_calibration("flats/wrong-filter.fits", fits.Header({"FILTER": "R"}))
        self.inspect()
        inventory = calibration_inventory(self.dataset)
        self.assertIn({"file": "flats/wrong-filter.fits", "reason": "different filter"}, inventory["skipped"])
        _, initialization = self.run_configuration(self.selection())
        self.assertIsNone(initialization["user_info"]["Directory of Flats"])
        report = json.loads((self.root / "reduction-selection.json").read_text())["calibration"]
        self.assertEqual(report["skipped"][0]["file"], "flats/wrong-filter.fits")
        self.assertIn("different filter", report["skipped"][0]["reason"])
        self.assertEqual((self.dataset / "flats/wrong-filter.fits").read_bytes(), original)

    def test_detector_and_dimension_conflicts_are_reported_for_all_supplied_calibrations(self):
        self.add_calibration("biases/wrong-size.fits", shape=(50, 60))
        self.add_calibration("darks/other-telescope.fits", fits.Header({"TELESCOP": "Other telescope"}))
        self.add_calibration("flats/other-binning.fits", fits.Header({"CCDXBIN": 1, "CCDYBIN": 1}))
        _, initialization = self.run_configuration(self.selection())
        report = json.loads((self.root / "reduction-selection.json").read_text())["calibration"]
        skipped = {item["file"]: item["reason"] for item in report["skipped"]}
        self.assertIn("different image dimensions", skipped["biases/wrong-size.fits"])
        self.assertIn("different TELESCOP", skipped["darks/other-telescope.fits"])
        self.assertIn("different XBINNING", skipped["flats/other-binning.fits"])
        self.assertEqual(len(skipped), 3)
        self.assertIsNone(initialization["user_info"]["Directory of Biases"])
        self.assertIsNone(initialization["user_info"]["Directory of Flats"])
        self.assertIsNone(initialization["user_info"]["Directory of Darks"])

    def test_browser_stages_identical_fits_without_copying_calibrated_pixels(self):
        from app.inspector import _stage_browser_calibration
        cache = self.root / "preview-calibration" / ("a" * 64)
        cache.mkdir(parents=True)
        source = cache / "reference.fits"
        staged = self.root / "science-input" / "000000.fits"
        staged.parent.mkdir()
        data = np.arange(12000, dtype=np.float64).reshape(100, 120)
        data[50, 10] = np.nan
        fits.writeto(source, data, fits.Header({"BIASSUB": True}))
        report = {"applied": ["bias"], "cache_key": cache.name}
        header = fits.getheader(source)
        header["DATE-OBS"] = "2026-08-11T20:00:00"
        header.add_history("Calibrated")
        expected = self.root / "expected.fits"
        fits.writeto(expected, data, header)
        original = source.read_bytes()
        self.assertFalse(_stage_browser_calibration(source, staged, report, header, data.shape))
        with patch("app.inspector.sys.platform", "emscripten"):
            longer = header.copy()
            for _ in range(45):
                longer.add_history("Extra header")
            self.assertFalse(_stage_browser_calibration(source, staged, report, longer, data.shape))
            self.assertFalse(_stage_browser_calibration(expected, staged, report, header, data.shape))
            self.assertEqual(source.read_bytes(), original)
            self.assertTrue(_stage_browser_calibration(source, staged, report, header, data.shape))
        self.assertEqual(staged.read_bytes(), expected.read_bytes())

    def test_compatible_calibrations_are_applied_before_exotic_without_changing_originals(self):
        flat = self.add_calibration("flats/matching.fits", fits.Header({"FILTER": "CLEAR", "TELESCOP": "cecilia",
                                                                      "CCDXBIN": 2., "CCDYBIN": 2.}))
        bias = self.add_calibration("biases/matching.fits")
        _, initialization = self.run_configuration(self.selection())
        info = initialization["user_info"]
        for kind in ("Flats", "Biases", "Darks"):
            self.assertIsNone(info[f"Directory of {kind}"])
        np.testing.assert_allclose(fits.getdata(self.root / "science-input/000000.fits"),
                                   fits.getdata(self.dataset / "nested/z0.fits") - 1)
        self.assertEqual((self.dataset / "flats/matching.fits").read_bytes(), flat)
        self.assertEqual((self.dataset / "biases/matching.fits").read_bytes(), bias)

    def test_calibrations_are_checked_against_all_retained_frames_but_not_excluded_frames(self):
        self.add_calibration("flats/matching.fits", fits.Header({"FILTER": "clear"}))
        science = self.root / "other-filter.fits"
        fits.writeto(science, np.ones((100, 120)), fits.Header({"FILTER": "R", "DATE-OBS": "2019-08-23T04:24:33", "EXPTIME": 60}))
        with zipfile.ZipFile(self.archive, "a") as bundle:
            bundle.write(science, "nested/other-filter.fits")
        with self.assertRaisesRegex(ValueError, "different filter"):
            self.run_configuration(self.selection())
        metadata, initialization = self.run_configuration(self.selection(excluded_frames=["nested/other-filter.fits"]))
        self.assertEqual(metadata.frame_count, 3)
        report = json.loads((self.root / "reduction-selection.json").read_text())
        self.assertIn("flat", report["staged_frames"][0]["calibration"]["applied"])

    def test_calibration_validation_reuses_only_supplied_science_headers(self):
        from app import inspector
        self.add_calibration("flats/wrong.fits", fits.Header({"FILTER": "R"}))
        frames = self.inspect()[1]["frames"]
        known = {f["path"]: inspector._image_header(self.dataset / f["path"]) for f in frames[1:]}
        files = inspector._calibration_files(self.dataset)
        expected_skips, skips = [], []
        expected = inspector.validate_calibration_inputs(self.dataset, frames, skipped=expected_skips)
        with patch.object(inspector, "_calibration_files", return_value=files), \
                patch.object(inspector, "_image_header", wraps=inspector._image_header) as read:
            found = inspector.validate_calibration_inputs(self.dataset, frames, skipped=skips, known_headers=known)
        self.assertTrue(expected_skips)
        self.assertEqual((found, skips), (expected, expected_skips))
        self.assertCountEqual([call.args[0] for call in read.call_args_list],
                              [self.dataset / frames[0]["path"], *files["flats"], *files["darks"]])

    def test_unreadable_calibration_is_reported_and_excluded(self):
        with zipfile.ZipFile(self.archive, "a") as bundle:
            bundle.writestr("darks/broken.fits", b"not a FITS image")
        _, initialization = self.run_configuration(self.selection())
        report = json.loads((self.root / "reduction-selection.json").read_text())["calibration"]
        self.assertEqual(report["skipped"][0]["file"], "darks/broken.fits")
        self.assertIn("unreadable or unsupported", report["skipped"][0]["reason"])
        self.assertIsNone(initialization["user_info"]["Directory of Darks"])

    def test_archives_without_calibrations_remain_valid(self):
        with zipfile.ZipFile(self.archive, "w") as bundle:
            for name, original in self.originals.items():
                bundle.writestr(name, original)
        _, initialization = self.run_configuration(self.selection())
        info = initialization["user_info"]
        for key in ("Directory of Darks", "Directory of Flats", "Directory of Biases"):
            self.assertIsNone(info[key])

    def test_reference_must_be_retained_but_can_be_any_retained_frame(self):
        _, review = self.inspect()
        with self.assertRaisesRegex(ValueError, "must be retained"):
            validate_selection(self.selection(excluded_frames=["nested/z0.fits"]), review["frames"])
        later = self.selection(reference_frame="nested/a1.fits")
        self.assertEqual(len(validate_selection(later, review["frames"])), 3)
        selected = self.selection(reference_frame="nested/a1.fits", excluded_frames=["nested/z0.fits"])
        self.assertEqual(validate_selection(selected, review["frames"])[0]["path"], "nested/a1.fits")

    def test_later_reference_initialization_uses_mapped_coordinates_and_keeps_all_frames(self):
        selected = self.selection(reference_frame="nested/a1.fits")
        with patch("app.star_reference.reduction_coordinates", return_value=([60.5, 46.0], [[18.0, 33.0], [91.0, 68.0]])) as mapping:
            metadata, initialization = self.run_configuration(selected)
        self.assertEqual(mapping.call_args.args[2]["path"], "nested/z0.fits")
        self.assertEqual(initialization["user_info"]["Target Star X & Y Pixel"], [60.5, 46.0])
        self.assertEqual(initialization["user_info"]["Comparison Star(s) X & Y Pixel"], [[18.0, 33.0], [91.0, 68.0]])
        self.assertEqual(metadata.frame_count, 3)
        manifest = json.loads((self.root / "reduction-selection.json").read_text())
        self.assertEqual(manifest["reference_frame"], "nested/a1.fits")
        self.assertEqual(manifest["staged_frames"][0]["source"], "nested/z0.fits")
        for staged in manifest["staged_frames"]:
            np.testing.assert_array_equal(fits.getdata(self.root / "science-input" / staged["input"]),
                                          fits.getdata(self.dataset / staged["source"]))

    def test_off_frame_comparison_is_omitted_and_recorded_without_losing_frames(self):
        from types import SimpleNamespace
        selected = self.selection(reference_frame="nested/a1.fits")
        align = SimpleNamespace(find_transform=lambda *_: (lambda pixels: pixels + [0, 40], None))
        with patch.dict("sys.modules", {"astroalign": align}):
            metadata, initialization = self.run_configuration(selected)
        self.assertEqual(metadata.frame_count, 3)
        self.assertEqual(initialization["user_info"]["Target Star X & Y Pixel"], [63, 88])
        self.assertEqual(initialization["user_info"]["Comparison Star(s) X & Y Pixel"], [[20, 75]])
        manifest = json.loads((self.root / "reduction-selection.json").read_text())
        self.assertEqual(manifest["comparisons"], [[20, 35], [93, 70]])
        registration = manifest["star_registration"]
        self.assertEqual(registration["first_frame"], "nested/z0.fits")
        self.assertEqual(registration["retained_comparison_indices"], [0])
        self.assertEqual(registration["omitted_comparisons"][0]["label"], "C2")
        self.assertEqual(registration["comparisons"], [[20, 75]])
        for name, original in self.originals.items():
            self.assertEqual((self.dataset / name).read_bytes(), original)

    def test_invalid_coordinates_or_frame_paths_are_rejected(self):
        _, review = self.inspect()
        for changes in ({"target": [120, 10]}, {"excluded_frames": ["../other.fits"]},
                        {"excluded_frames": list(self.originals)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_selection(self.selection(**changes), review["frames"])
        for changes in ({"target": [1.2, 2]}, {"comparisons": []}, {"comparisons": [[63, 48]]}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.selection(**changes)

    def test_binning_filter_and_pixel_scale_are_not_overridden(self):
        _, initialization = self.run_configuration(self.selection(pixel_binning="3x3", filter_name="Johnson V"))
        self.assertEqual(initialization["user_info"]["Pixel Binning"], "3x3")
        self.assertEqual(initialization["user_info"]["Filter Name (aavso.org/filters)"], "Johnson V")
        self.assertIsNone(initialization["optional_info"]["Filter Minimum Wavelength (nm)"])
        self.assertEqual(initialization["user_info"]["Secondary Observer Codes (blank if none)"], "")
        _, review = self.inspect()
        self.assertEqual(review["settings"]["pixel_binning"], "2x2")
        self.assertEqual(review["settings"]["filter_name"], "MObs CV")

    def test_explicit_custom_bounds_reach_exotic_without_alias_substitution(self):
        _, initialization = self.run_configuration(self.selection(filter_name="v", filter_min_nm=380, filter_max_nm=386))
        self.assertEqual(initialization["user_info"]["Filter Name (aavso.org/filters)"], "Custom")
        self.assertIn("Original filter: v.", initialization["user_info"]["Observing Notes"])
        self.assertEqual(initialization["optional_info"]["Filter Minimum Wavelength (nm)"], 380)
        self.assertEqual(initialization["optional_info"]["Filter Maximum Wavelength (nm)"], 386)
        setup = json.loads((self.root / "observing-setup.json").read_text())
        self.assertEqual(setup["filter"], "v")

    def test_unknown_instrument_does_not_get_zero_coordinates_or_invented_binning(self):
        image = self.root / "unknown.fits"
        fits.writeto(image, np.ones((10, 10)), fits.Header({"OBJECT": "HAT-P-32", "DATE-OBS": "2020-01-01T01:00:00", "TELESCOP": "Unknown", "EXPTIME": 60}))
        with zipfile.ZipFile(self.archive, "w") as bundle:
            bundle.write(image, "unknown.fits")
        _, review = self.inspect()
        self.assertIsNone(review["settings"]["latitude"])
        self.assertIsNone(review["settings"]["longitude"])
        self.assertEqual(review["settings"]["pixel_binning"], "")
        self.assertEqual(review["settings"]["filter_name"], "")

    def test_mixed_compressed_extensions_preserve_pixels_and_original_compression(self):
        with zipfile.ZipFile(self.archive, "a") as bundle:
            compressed = gzip.compress(self.originals["nested/a2.fits"])
            bundle.writestr("nested/a2-copy.fits.gz", compressed)
        _, initialization = self.run_configuration(self.selection())
        staged = sorted(Path(initialization["user_info"]["Directory with FITS files"]).iterdir())
        self.assertEqual(len(staged), 4)
        self.assertEqual((self.dataset / "nested/a2-copy.fits.gz").read_bytes(), compressed)
        manifest = json.loads((self.root / "reduction-selection.json").read_text())
        zipped = next(frame for frame in manifest["staged_frames"] if frame["source"].endswith(".gz"))
        np.testing.assert_array_equal(fits.getdata(self.root / "science-input" / zipped["input"]), fits.getdata(self.dataset / "nested/a2.fits"))

    def test_preview_orientation_matches_zero_based_coordinates_and_preserves_fits(self):
        from app.preview import frame_pixels
        from app.reference_context import reference_context
        _, review = self.inspect()
        frame = review["frames"][0]
        path = self.dataset / frame["path"]
        before = path.read_bytes()
        preview = frame_pixels(self.dataset, reference_context(self.dataset, frame["path"]))
        pixels = np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f8").reshape(100, 120)
        np.testing.assert_array_equal(pixels, fits.getdata(path))
        self.assertGreater(pixels[-1, 60], pixels[0, 60])
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
