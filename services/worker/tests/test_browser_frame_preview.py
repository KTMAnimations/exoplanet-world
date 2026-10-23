import base64
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

from services.browser_runner import engine


class BrowserFramePreviewTests(unittest.TestCase):
    def test_missing_calibration_shows_uploaded_pixels_without_enabling_explicit_calibration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = root / "dataset"
            dataset.mkdir()
            pixels = np.arange(100, dtype=np.float64).reshape(10, 10) + 100
            header = fits.Header({"EXPTIME": 30., "FILTER": "V", "TELESCOP": "Fixture", "INSTRUME": "CCD"})
            fits.writeto(dataset / "science.fits", pixels, header)
            review = {"frames": [{"path": "science.fits", "name": "science.fits", "width": 10, "height": 10,
                                   "observed_at": None, "error": None, "warning": None}]}
            (root / "observation-review.json").write_text(json.dumps(review))

            preview = engine.frame(root, {"index": 0}, calibrated=True)
            self.assertEqual(preview["preview_view"], "uploaded")
            self.assertEqual(preview["calibration"]["applied"], [])
            self.assertFalse(preview["calibration"].get("existing_calibration"))
            self.assertEqual(preview["file"], "science.fits")
            np.testing.assert_array_equal(
                np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f4" if preview["pixels"]["dtype"] == "float32-le" else "<f8").astype(np.float64).reshape(10, 10), pixels)
            with self.assertRaisesRegex(ValueError, "no compatible bias, dark or flat"):
                engine.frame(root, {"index": 0}, calibrated=True, strict_calibration=True)


if __name__ == "__main__":
    unittest.main()
