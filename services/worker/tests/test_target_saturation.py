import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits


def night(root: Path, saturated_frames: int, total=6, target=(60, 40)):
    (root / "science-input").mkdir()
    (root / "dataset").mkdir()
    files = {}
    for index in range(total):
        mask = np.zeros((100, 120), dtype=np.uint8)
        mask[5, 5] = 2  # A saturated star elsewhere in the field is not the target.
        if index < saturated_frames:
            mask[target[1] + 2, target[0] - 3] = 2
        fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(np.ones((100, 120), dtype=np.float32), name="SCI"),
                      fits.ImageHDU(mask, name="BPM")]).writeto(root / "dataset" / f"frame{index}.fits")
        files[f"{index:06d}.fits"] = {"source": f"dataset/frame{index}.fits"}
    (root / "science-input" / "lco-inputs.json").write_text(json.dumps({"version": 1, "files": files}))
    (root / "inits.json").write_text(json.dumps({"user_info": {"Target Star X & Y Pixel": list(target)}}))


NO_FIT = ("EXOTIC reduction failed: ValueError: No usable light-curve fit remained after testing the selected stars and apertures. "
          "Review the target, comparison stars, frame exclusions, and observation timestamps.")


class TargetSaturationTests(unittest.TestCase):
    def test_a_no_fit_failure_names_saturation_when_lco_flags_the_target_in_most_frames(self):
        from app.runner import exotic_failure_message
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            night(root, saturated_frames=6)
            message = exotic_failure_message(NO_FIT + "\n", root)
            self.assertIn("The target star is saturated", message)
            self.assertIn("6 of 6 frames checked", message)
            self.assertIn("running again will not help", message)

    def test_a_clean_target_another_failure_or_a_night_without_masks_keeps_exotics_own_message(self):
        from app.runner import exotic_failure_message
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            night(root, saturated_frames=2)
            self.assertEqual(exotic_failure_message(NO_FIT + "\n", root), NO_FIT)
            other = "EXOTIC reduction failed: ValueError: something else"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            night(root, saturated_frames=6)
            self.assertEqual(exotic_failure_message(other + "\n", root), other)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(exotic_failure_message(NO_FIT + "\n", Path(directory)), NO_FIT)


if __name__ == "__main__":
    unittest.main()
