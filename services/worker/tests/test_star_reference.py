import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.star_reference import reduction_coordinates


class StarReferenceTests(unittest.TestCase):
    def test_first_frame_needs_no_registration(self):
        selection = SimpleNamespace(reference_frame="first.fits", target=(10, 20), comparisons=[(30, 40)])
        self.assertEqual(reduction_coordinates(Path("/unused"), selection, {"path": "first.fits"}), ([10, 20], [[30, 40]]))

    def test_later_frame_coordinates_transform_without_changing_fits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ["first.fits", "later.fits"]:
                fits.writeto(root / name, np.ones((100, 100)))
            originals = {file: file.read_bytes() for file in root.iterdir()}
            selection = SimpleNamespace(reference_frame="later.fits", target=(10, 20), comparisons=[(30, 40)])
            first = {"path": "first.fits", "width": 100, "height": 100}
            align = SimpleNamespace(find_transform=lambda source, destination: (lambda points: points + [3, -2], None))
            with patch.dict("sys.modules", {"astroalign": align}):
                self.assertEqual(reduction_coordinates(root, selection, first), ([13, 18], [[33, 38]]))
            align.find_transform = lambda source, destination: (lambda points: points - 200, None)
            with patch.dict("sys.modules", {"astroalign": align}), self.assertRaisesRegex(ValueError, "outside"):
                reduction_coordinates(root, selection, first)
            align.find_transform = lambda source, destination: (_ for _ in ()).throw(ValueError("no stars"))
            with patch.dict("sys.modules", {"astroalign": align}), self.assertRaisesRegex(ValueError, "Could not align"):
                reduction_coordinates(root, selection, first)
            for file, original in originals.items():
                self.assertEqual(file.read_bytes(), original)
