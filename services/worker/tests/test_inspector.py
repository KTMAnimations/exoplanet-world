import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.inspector import _detect_stars, prepare_observation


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

    def test_supplies_seeds_when_no_sources_are_detected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "science.fits"
            fits.writeto(image, np.full((100, 120), 450, dtype=np.float32))
            target, comparisons = _detect_stars([image])

        self.assertEqual(len(target), 2)
        self.assertGreaterEqual(len(comparisons), 1)

    def test_inspection_does_not_run_coordinate_selection_or_require_20_frames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "source.fits"
            header = fits.Header(
                {
                    "OBJECT": "CoRoT-2",
                    "TELESCOP": "Cecilia",
                    "DATE-OBS": "2019-08-23T04:22:33",
                    "LATITUDE": 31.68,
                    "LONGITUD": -110.88,
                    "HEIGHT": 1268,
                }
            )
            fits.writeto(image, np.full((100, 120), 450, dtype=np.float32), header)
            archive = root / "observation.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.write(image, "source.fits")

            with patch("app.inspector._detect_stars", side_effect=AssertionError("must not run")):
                metadata = prepare_observation(
                    archive=archive,
                    dataset=root / "dataset",
                    output=root / "output",
                    observer_code="TEST",
                    build_initialization=False,
                )

        self.assertEqual(metadata.target, "CoRoT-2 b")
        self.assertEqual(metadata.frame_count, 1)
        self.assertEqual(metadata.initialization_path, "")

    def test_run_configuration_uses_nonblocking_coordinate_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "source.fits"
            header = fits.Header(
                {
                    "OBJECT": "CoRoT-2",
                    "TELESCOP": "Cecilia",
                    "DATE-OBS": "2019-08-23T04:22:33",
                    "LATITUDE": 31.68,
                    "LONGITUD": -110.88,
                    "HEIGHT": 1268,
                }
            )
            fits.writeto(image, np.full((100, 120), 450, dtype=np.float32), header)
            archive = root / "observation.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.write(image, "source.fits")
            metadata = prepare_observation(
                archive=archive,
                dataset=root / "dataset",
                output=root / "output",
                observer_code="TEST",
            )
            initialization = json.loads(Path(metadata.initialization_path).read_text())

        self.assertEqual(len(initialization["user_info"]["Target Star X & Y Pixel"]), 2)
        self.assertGreaterEqual(
            len(initialization["user_info"]["Comparison Star(s) X & Y Pixel"]), 1
        )


if __name__ == "__main__":
    unittest.main()
