import json
import os
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
from astropy.io import fits

from app.models import ReductionSelection
from app.reference_context import review_revision
from app.target_check import check_reference_target
from services.browser_runner import browser_support, engine


class TargetCheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / str(uuid4())
        self.dataset = self.root / "dataset"
        self.dataset.mkdir(parents=True)
        self.path = self.dataset / "reference.fits.fz"
        self.review = {"color_review_version": 1, "frames": [{"path": self.path.name, "width": 64, "height": 64, "error": None}]}
        (self.root / "observation-review.json").write_text(json.dumps(self.review))
        self.revision = review_revision(self.review)

    def write(self, flag=0, *, pixel=(16, 16), nonfinite=False):
        yy, xx = np.mgrid[:64, :64]
        values = (100. + 800. * np.exp(-((xx-16.2)**2 + (yy-16.4)**2) / 6.)
                  + 1000. * np.exp(-((xx-48.3)**2 + (yy-48.1)**2) / 6.)).astype(np.float32)
        if nonfinite:
            values[pixel] = np.nan
        mask = np.zeros_like(values, dtype=np.uint8)
        mask[pixel] = flag
        header = fits.Header({"ORIGIN": "LCOGT", "RLEVEL": 91, "L1IDBIAS": "bias.fits", "L1IDFLAT": "flat.fits", "SATURATE": 46200.,
                              "DATE-OBS": "2024-10-24T04:32:38.425", "EXPTIME": 10., "FILTER": "V"})
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(values, header, name="SCI"),
                      fits.CompImageHDU(mask, name="BPM")]).writeto(self.path, overwrite=True)
        return self.path.read_bytes()

    def check(self, target=(16, 16)):
        return check_reference_target(self.dataset, self.path.name, target, self.revision)

    def test_saturation_uses_original_mask_and_never_changes_pixels(self):
        original = self.write(flag=2)
        #flagged detector pixel stays invalid
        result = self.check()
        self.assertEqual(result["state"], "warning")
        self.assertFalse(result["blocking"])
        self.assertEqual(result["reason"], "saturated")
        self.assertEqual(result["saturated_pixels"], 1)
        self.assertEqual(result["scope"], "reference")
        self.assertIn("this reference frame", result["message"])
        self.assertEqual(self.path.read_bytes(), original)

    def test_other_mask_bits_and_nonfinite_pixels_are_distinguished(self):
        for flag in (1, 8):
            with self.subTest(flag=flag):
                self.write(flag)
                result = self.check()
                self.assertEqual(result["reason"], "masked")
                self.assertEqual(result["saturated_pixels"], 0)
        self.write(nonfinite=True)
        self.assertEqual(self.check()["reason"], "nonfinite")
        self.write(flag=3)
        self.assertEqual(self.check()["reason"], "saturated")

    def test_masks_outside_target_core_do_not_warn_and_selection_changes_recheck(self):
        self.write(flag=2, pixel=(16, 19))
        self.assertEqual(self.check()["state"], "clear")
        self.assertEqual(self.check((19, 16))["state"], "warning")
        self.assertEqual(self.check((48, 48))["state"], "clear")

    def test_unflagged_brightness_does_not_invent_a_saturation_rejection(self):
        self.write()
        with fits.open(self.path, mode="update") as hdus:
            hdus["SCI"].data[16, 16] = 50000.
        self.assertEqual(self.check()["state"], "clear")

    def test_frames_across_the_night_report_saturation_where_each_solution_places_the_target(self):
        self.write()
        yy, xx = np.mgrid[:64, :64]

        def solved(header, x, y):
            header.update({"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 120.0, "CRVAL2": -30.0, "CRPIX1": x + 1., "CRPIX2": y + 1.,
                           "CD1_1": -1e-4, "CD1_2": 0., "CD2_1": 0., "CD2_2": 1e-4, "WCSERR": 0})

        with fits.open(self.path, mode="update") as hdus:
            solved(hdus["SCI"].header, 16, 16)
        frames = [{"path": self.path.name, "width": 64, "height": 64, "error": None}]
        #field drifts ten pixels a frame
        for index, (flag, wcs_error) in enumerate([(2, 0), (2, 0), (0, 0), (1, 0), (2, 4)]):
            x, y = 16 + 10 * (index % 4), 20 + index
            values = (100. + 800. * np.exp(-((xx-x)**2 + (yy-y)**2) / 6.)).astype(np.float32)
            mask = np.zeros_like(values, dtype=np.uint8)
            mask[y, x] = flag
            mask[16, 16] = 2 if not flag else 0  #reference frame flag is not target flag
            header = fits.Header({"ORIGIN": "LCOGT", "RLEVEL": 91, "L1IDBIAS": "bias.fits", "L1IDFLAT": "flat.fits"})
            solved(header, x, y)
            header["WCSERR"] = wcs_error
            name = f"frame-{index}.fits.fz"
            fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(values, header, name="SCI"), fits.CompImageHDU(mask, name="BPM")]).writeto(self.dataset / name)
            frames.append({"path": name, "width": 64, "height": 64, "error": None})
        self.review["frames"] = frames
        (self.root / "observation-review.json").write_text(json.dumps(self.review))
        self.revision = review_revision(self.review)
        before = {path.name: path.read_bytes() for path in self.dataset.iterdir()}
        result = self.check()
        self.assertEqual(result["state"], "clear")
        self.assertEqual(result["frames"], [
            {"file": "frame-0.fits.fz", "saturated": True, "masked": True}, {"file": "frame-1.fits.fz", "saturated": True, "masked": True},
            {"file": "frame-2.fits.fz", "saturated": False, "masked": False}, {"file": "frame-3.fits.fz", "saturated": False, "masked": True}])
        self.assertEqual({path.name: path.read_bytes() for path in self.dataset.iterdir()}, before)
        self.assertLess(len(json.dumps(result)), 4096)
        #no reference solution means no inference
        with fits.open(self.path, mode="update") as hdus:
            del hdus["SCI"].header["CTYPE1"]
        self.assertEqual(self.check()["frames"], [])

    def test_advisory_matches_existing_exotic_initialization_parameters_exactly(self):
        from app.calibration import read_image
        from app.exotic_centroids import guarded_centroid, initial_target_measurement, target_measurement_available
        from test_exotic_centroids import image_helpers
        for flag, pixel in ((0, (16, 16)), (2, (16, 16)), (1, (16, 19)), (8, (16, 19))):
            with self.subTest(flag=flag, pixel=pixel):
                original = self.write(flag, pixel=pixel)
                pixels, _ = read_image(self.path)
                helpers, status, _ = image_helpers()
                status.initializeFilenames([self.path.name])
                status.setCurrentFilename(self.path.name)
                fitted = guarded_centroid(helpers["fit_centroid"], helpers["mesh_box"], status)
                expected = initial_target_measurement(fitted, pixels, (16, 16))
                result = self.check()
                actual = np.array([np.nan if value is None else value for value in result["measurement"]["parameters"]])
                np.testing.assert_array_equal(actual, expected)
                self.assertEqual(result["measurement"]["available"], target_measurement_available(expected))
                self.assertEqual(self.path.read_bytes(), original)

    def test_server_uses_shared_runtime_and_cache_follows_input_and_runtime_changes(self):
        from app.exotic_reduction import reference_target_check, TargetCheckBusy, _target_check_lock
        self.write()
        runtime = self.root / "runtime"
        runtime.mkdir()
        manifest = runtime / "runtime.json"
        manifest.write_text(json.dumps({"workerSha256": "test", "libraries": 1}))
        launched = {}
        def command(request, directory):
            launched.update(request=request, output=Path(directory) / "result.json")
            return ["test-runtime"], launched["output"]
        def run(*_args, **_kwargs):
            selection = launched["request"]["selection"]
            result = check_reference_target(self.dataset, selection["reference_file"], selection["target"], selection["revision"])
            result["measurement"]["runtime"] = "wasm"  #mock only the process boundary
            launched["output"].write_text(json.dumps(result))
            return Mock(returncode=0)
        with patch("app.local_results.worker_digest", return_value="test"), patch("app.exotic_portable.runtime_directory", return_value=runtime), \
             patch("app.exotic_reduction.command", side_effect=command) as launch, patch("app.exotic_reduction.subprocess.run", side_effect=run):
            def finished(*args):
                from app import exotic_reduction
                try:
                    return reference_target_check(*args)
                except TargetCheckBusy:
                    exotic_reduction._target_check_task[1].result(timeout=10)
                    return reference_target_check(*args)
            first = finished(self.dataset, self.path.name, (16, 16), self.revision)
            self.assertEqual(first, reference_target_check(self.dataset, self.path.name, (16, 16), self.revision))
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(launched["request"]["operation"], "target-check")
            self.write(flag=2)
            changed = finished(self.dataset, self.path.name, (16, 16), self.revision)
            self.assertFalse(changed["measurement"]["available"])
            self.assertEqual(launch.call_count, 2)
            finished(self.dataset, self.path.name, (48, 48), self.revision)
            self.assertEqual(launch.call_count, 3)
            manifest.write_text(json.dumps({"workerSha256": "test", "libraries": 2}))
            finished(self.dataset, self.path.name, (48, 48), self.revision)
            self.assertEqual(launch.call_count, 4)
            from threading import Event
            from app import exotic_reduction
            entered, release = Event(), Event()
            original_run = run
            def slow_run(*args, **kwargs):
                entered.set()
                if not release.wait(5): raise RuntimeError("test task blocked")
                return original_run(*args, **kwargs)
            with patch("app.exotic_reduction.subprocess.run", side_effect=slow_run):
                with self.assertRaises(TargetCheckBusy):
                    reference_target_check(self.dataset, self.path.name, (32, 32), self.revision)
                self.assertTrue(entered.wait(5))
                try:
                    for _ in range(3):
                        with self.assertRaises(TargetCheckBusy):
                            reference_target_check(self.dataset, self.path.name, (32, 32), self.revision)
                    self.assertEqual(launch.call_count, 5)
                finally:
                    release.set()
                    exotic_reduction._target_check_task[1].result(timeout=10)
            with patch("app.exotic_reduction.subprocess.run", side_effect=subprocess.TimeoutExpired("test", 180)):
                with self.assertRaises(TargetCheckBusy):
                    reference_target_check(self.dataset, self.path.name, (33, 33), self.revision)
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    exotic_reduction._target_check_task[1].result(timeout=10)
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    reference_target_check(self.dataset, self.path.name, (33, 33), self.revision)
            _target_check_lock.acquire()
            try:
                with self.assertRaises(TargetCheckBusy):
                    reference_target_check(self.dataset, self.path.name, (34, 34), self.revision)
            finally:
                _target_check_lock.release()

    def test_reference_identity_and_coordinates_are_validated(self):
        self.write()
        for target in ((64, 16), (-1, 16), (float("nan"), 16), (16.5, 16)):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.check(target)
        with self.assertRaisesRegex(ValueError, "review changed"):
            check_reference_target(self.dataset, self.path.name, (16, 16), "0" * 64)
        with self.assertRaisesRegex(ValueError, "not part"):
            check_reference_target(self.dataset, "../outside.fits", (16, 16))

    def test_non_lco_data_keeps_existing_reduction_policy(self):
        fits.writeto(self.path, np.ones((64, 64)))
        self.assertEqual(self.check()["state"], "not_applicable")

    def test_browser_command_and_native_check_match(self):
        self.write(flag=2)
        with patch.object(engine, "ROOT", self.root.parent):
            result = engine.dispatch({"jobId": self.root.name, "command": "target-check", "reference_file": self.path.name,
                                      "revision": self.revision, "target": [16, 16]})
            self.assertEqual(result, self.check())
            #advisory failures never block normal preparation
            from app.exotic_fit_validation import MINIMUM_FIT_FRAMES
            for index in range(1, MINIMUM_FIT_FRAMES):
                file = self.dataset / f"frame-{index}.fits.fz"
                file.write_bytes(self.path.read_bytes())
                self.review["frames"].append({**self.review["frames"][0], "path": file.name})
            (self.root / "observation-review.json").write_text(json.dumps(self.review))
            selection = self.selection()
            class PreparationReached(Exception):
                pass
            #engine gets job folder from environment
            with patch.dict(os.environ), patch.dict(sys.modules, {"browser_support": browser_support}), \
                 patch("app.target_check.check_reference_target", side_effect=RuntimeError("Advisory unavailable")) as advisory, \
                 patch("app.runner.inspect_observation", side_effect=PreparationReached) as inspect:
                with self.assertRaises(PreparationReached):
                    engine.reduce(self.root, {"observerCode": "TEST", "selection": selection.model_dump(mode="json")})
                inspect.assert_called_once()
                advisory.assert_not_called()

    def selection(self):
        return ReductionSelection(reference_frame=self.path.name, target=(16, 16), comparisons=[(8, 8)],
                                  planet_name="WASP-33 b", pixel_binning="1x1", filter_name="V",
                                  latitude=30., longitude=-104., elevation=2030.)

    def test_initialization_preserves_masked_pixels_without_an_advisory_gate(self):
        from app.inspector import prepare_observation
        from app.lco_inputs import native_lco_inputs
        original = self.write(flag=2)
        with fits.open(self.path) as hdus:
            hdus["BPM"].data[:] = 0
            hdus["SCI"].header["DATE-OBS"] = "2024-10-24T04:32:48.425"
            hdus.writeto(self.dataset / "healthy.fits.fz")
        with patch("app.lco_archive.directory_members", return_value=True), \
             patch("app.target_check.check_reference_target", side_effect=RuntimeError("Advisory unavailable")) as advisory:
            metadata = prepare_observation(archive=self.root / "input.zip", dataset=self.dataset, output=self.root / "output",
                                           observer_code="TEST", selection=self.selection())
            advisory.assert_not_called()
        self.assertEqual(metadata.frame_count, 2)
        self.assertEqual(self.path.read_bytes(), original)
        with native_lco_inputs(self.root):
            self.assertTrue(np.isnan(fits.getdata(self.root / "science-input/000000.fits")[16, 16]))
            self.assertTrue(np.isfinite(fits.getdata(self.root / "science-input/000001.fits")[16, 16]))
