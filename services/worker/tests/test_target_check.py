import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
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
        self.review = {"color_review_version": 1, "frames": [{"path": self.path.name, "width": 32, "height": 32, "error": None}]}
        (self.root / "observation-review.json").write_text(json.dumps(self.review))
        self.revision = review_revision(self.review)

    def write(self, flag=0, *, pixel=(16, 16), nonfinite=False):
        values = np.full((32, 32), 100., dtype=np.float32)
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
        # A calibrated science count below the raw header threshold is still
        # invalid when the observatory flagged its original detector pixel.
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
        self.assertEqual(self.check((8, 8))["state"], "clear")

    def test_unflagged_brightness_does_not_invent_a_saturation_rejection(self):
        self.write()
        with fits.open(self.path, mode="update") as hdus:
            hdus["SCI"].data[16, 16] = 50000.
        self.assertEqual(self.check()["state"], "clear")

    def test_reference_identity_and_coordinates_are_validated(self):
        self.write()
        for target in ((32, 16), (-1, 16), (float("nan"), 16), (16.5, 16)):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.check(target)
        with self.assertRaisesRegex(ValueError, "review changed"):
            check_reference_target(self.dataset, self.path.name, (16, 16), "0" * 64)
        with self.assertRaisesRegex(ValueError, "not part"):
            check_reference_target(self.dataset, "../outside.fits", (16, 16))

    def test_non_lco_data_keeps_existing_reduction_policy(self):
        fits.writeto(self.path, np.ones((32, 32)))
        self.assertEqual(self.check()["state"], "not_applicable")

    def test_browser_command_and_native_check_match(self):
        self.write(flag=2)
        with patch.object(engine, "ROOT", self.root.parent):
            result = engine.dispatch({"jobId": self.root.name, "command": "target-check", "reference_file": self.path.name,
                                      "revision": self.revision, "target": [16, 16]})
            self.assertEqual(result, self.check())
            # Advisory results and advisory failures must never decide whether
            # the browser reduction reaches its normal preparation path.
            selection = self.selection()
            class PreparationReached(Exception):
                pass
            with patch.dict(sys.modules, {"browser_support": browser_support}), \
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
