import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

from app.inspector import _detect_stars


class DetectStarsTests(unittest.TestCase):
    def test_accepts_undersampled_microobservatory_stars(self) -> None:
        rng = np.random.default_rng(7)
        data = rng.normal(450, 2, (200, 200))
        yy, xx = np.indices(data.shape)
        for x, y, peak in ((100, 100, 900), (140, 100, 850), (100, 140, 950)):
            data += peak * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 0.55**2))

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "science.fits"
            fits.writeto(image, data.astype(np.float32))
            target, comparisons = _detect_stars([image])

        self.assertEqual(target, [100, 100])
        self.assertGreaterEqual(len(comparisons), 1)


if __name__ == "__main__":
    unittest.main()
