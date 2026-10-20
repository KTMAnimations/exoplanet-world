import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.star_reference import inside_image, reduction_coordinates


class StarReferenceTests(unittest.TestCase):
    def map(self, target, comparisons, shift, *, registration=None):
        selection = SimpleNamespace(reference_frame="later.fits", target=target, comparisons=comparisons)
        first = {"path": "first.fits", "width": 650, "height": 500}
        align = SimpleNamespace(find_transform=lambda *_: (lambda points: points + shift, None))
        with patch.dict("sys.modules", {"astroalign": align}), patch(
            "app.color_camera.read_identification_image", return_value=(np.ones((500, 650)), fits.Header())
        ):
            return reduction_coordinates(Path("/unused"), selection, first, registration=registration)

    def test_wasp44_drift_omits_two_edge_comparisons_and_keeps_eight(self):
        comparisons = [[366, 152], [453, 105], [278, 261], [537, 87], [536, 291],
                       [319, 468], [455, 382], [43, 465], [425, 73], [577, 241]]
        registration = {}
        target, mapped = self.map([352, 225], comparisons, np.array([-10, 51]), registration=registration)
        self.assertEqual(target, [342, 276])
        indices = [0, 1, 2, 3, 4, 6, 8, 9]
        self.assertEqual(mapped, [[comparisons[i][0] - 10, comparisons[i][1] + 51] for i in indices])
        self.assertEqual(registration["retained_comparison_indices"], indices)
        self.assertEqual([item["label"] for item in registration["omitted_comparisons"]], ["C6", "C8"])
        self.assertEqual(comparisons[5], [319, 468], "Saved reference coordinates are not changed")

    def test_a_single_visible_comparison_is_sufficient(self):
        self.assertEqual(self.map([100, 200], [[100, 490], [200, 100]], np.array([0, 20])),
                         ([100, 220], [[200, 120]]))

    def test_target_outside_frame_still_stops_the_run(self):
        with self.assertRaisesRegex(ValueError, "target star is outside"):
            self.map([100, 490], [[200, 100]], np.array([0, 20]))

    def test_no_visible_comparisons_requires_a_different_selection_or_frame(self):
        with self.assertRaisesRegex(ValueError, "No selected comparison"):
            self.map([100, 200], [[100, 490], [200, 495]], np.array([0, 20]))

    def test_image_bounds_are_finite_and_exclude_upper_edges(self):
        self.assertTrue(inside_image([0, 0], 650, 500))
        self.assertTrue(inside_image([649.9, 499.9], 650, 500))
        for pixel in [[-0.1, 10], [650, 10], [10, 500], [np.nan, 10], [10, np.inf]]:
            with self.subTest(pixel=pixel):
                self.assertFalse(inside_image(pixel, 650, 500))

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
