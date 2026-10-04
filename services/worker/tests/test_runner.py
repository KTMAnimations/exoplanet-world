import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

from app.runner import ExoticRunError, _remove_corrupt_reference_files, _validate_exotic_output


class ValidateExoticOutputTests(unittest.TestCase):
    def test_accepts_complete_exotic_output_without_wrapper_science_vetoes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "AAVSO_test.txt").write_text(
                "#PRIORS=Rp/R*=0.1\n#RESULTS=Rp/R*=0.8 +/- 0.01\n",
                encoding="utf-8",
            )
            (output / "FinalLightCurve_test.png").write_bytes(b"plot")
            _validate_exotic_output(output)

    def test_requires_the_files_exotic_promises_to_produce(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ExoticRunError):
                _validate_exotic_output(Path(directory))

    def test_removes_only_corrupt_ldtk_fits_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            valid = cache / "valid.fits"
            corrupt = cache / "corrupt.fits"
            fits.writeto(valid, np.ones((3, 3), dtype=np.float32))
            corrupt.write_bytes(b"")

            removed = _remove_corrupt_reference_files(cache)

            self.assertEqual(removed, 1)
            self.assertTrue(valid.exists())
            self.assertFalse(corrupt.exists())


if __name__ == "__main__":
    unittest.main()
