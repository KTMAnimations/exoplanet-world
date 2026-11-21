import ast
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from app import exotic_wcs_grid
from app.exotic_wcs_grid import banded_wcs_grid, comparison_coordinates


def pinned_namespace():
    source = Path(importlib.util.find_spec("exotic.exotic").origin)
    functions = [node for node in ast.parse(source.read_text()).body
                 if isinstance(node, ast.FunctionDef) and node.name in {"get_ra_dec", "save_comp_ra_dec"}]
    namespace = dict(np=np, WCS=WCS, fits=fits)
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), namespace)
    return namespace


def header(width, height, distorted=False):
    value = fits.Header()
    value["NAXIS"], value["NAXIS1"], value["NAXIS2"] = 2, width, height
    suffix = "-SIP" if distorted else ""
    value["CTYPE1"], value["CTYPE2"] = "RA---TAN" + suffix, "DEC--TAN" + suffix
    value["CRPIX1"], value["CRPIX2"] = width / 2 + .25, height / 2 - .5
    value["CRVAL1"], value["CRVAL2"] = 359.99, -20.
    value["CD1_1"], value["CD1_2"], value["CD2_1"], value["CD2_2"] = -1.08e-4, 3e-6, 2e-6, 1.08e-4
    if distorted:
        value["A_ORDER"], value["B_ORDER"] = 2, 2
        value["A_2_0"], value["A_1_1"], value["B_0_2"], value["B_1_1"] = 2e-6, -1e-6, 3e-6, 1e-6
    return value


class BandedWcsGridTests(unittest.TestCase):
    def test_comparison_report_keeps_pixels_and_omits_sky_position_for_failed_lt_solution(self):
        namespace = pinned_namespace()
        original = namespace["save_comp_ra_dec"]
        grid = np.full((5, 5), 2.5)
        with tempfile.TemporaryDirectory() as directory, comparison_coordinates(namespace):
            file = Path(directory) / "reference.fits"
            for telescope, status, expected in [("Liverpool Telescope", 3, None),
                                                ("Liverpool Telescope", 0, "2.5"),
                                                ("Other", 3, "2.5")]:
                hdu = fits.PrimaryHDU(grid)
                hdu.header.update(TELESCOP=telescope, WCS_ERR=status)
                hdu.writeto(file, overwrite=True)
                result = namespace["save_comp_ra_dec"](file, grid, grid, [1, 2])
                self.assertEqual(result, dict(ra=expected, dec=expected, x="1", y="2"))
            self.assertIsNone(namespace["save_comp_ra_dec"](None, None, None, [1, 2])["ra"])
        self.assertIs(namespace["save_comp_ra_dec"], original)

    def test_banded_grid_equals_the_pinned_all_pixel_grid(self):
        for distorted in (False, True):
            namespace = pinned_namespace()
            original = namespace["get_ra_dec"]
            image = header(67, 45, distorted)
            expected = original(image)
            # Force several uneven bands, including a short final one.
            with patch.object(exotic_wcs_grid, "BAND_PIXELS", 67 * 7), banded_wcs_grid(namespace):
                self.assertIsNot(namespace["get_ra_dec"], original)
                ra, dec = namespace["get_ra_dec"](image)
            self.assertIs(namespace["get_ra_dec"], original)
            with self.subTest(distorted=distorted):
                self.assertEqual((ra.shape, ra.dtype), (expected[0].shape, expected[0].dtype))
                np.testing.assert_array_equal(ra, expected[0])
                np.testing.assert_array_equal(dec, expected[1])

    def test_small_frames_use_the_pinned_function_unchanged(self):
        namespace = pinned_namespace()
        calls = []
        pinned = namespace["get_ra_dec"]
        namespace["get_ra_dec"] = lambda image: calls.append(image) or pinned(image)
        with banded_wcs_grid(namespace):
            namespace["get_ra_dec"](header(20, 10))
        self.assertEqual(len(calls), 1)

    def test_a_namespace_without_the_function_is_left_alone(self):
        namespace = {}
        with banded_wcs_grid(namespace):
            self.assertEqual(namespace, {})
