import logging
import unittest
from unittest.mock import patch
import warnings
import weakref

import numpy as np
from photutils.aperture import CircularAperture

from app.exotic_aperture_cache import ExactApertureMasks, cached_aperture_kernel, measure_frame as _measure_apertures
from app.exotic_background_grid import FrameGrid
from app.exotic_host_photometry import worker_kernel
from app.exotic_photometry import parallel_photometry
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


def frame(kernel, pixels, psf, results, apers, annuli):
    return _measure_apertures(kernel, pixels, 1, psf, results, len(psf) - 1)


class FrameApertureTests(unittest.TestCase):
    def setUp(self):
        self.scope, status, _ = image_helpers()
        self.scope.update(plateStatus=status, log=logging.getLogger(__name__))
        self.original = self.scope["aperPhot"]
        self.kernel = cached_aperture_kernel(self.original, caller_code=frame.__code__, batch_grid=True)
        self.radii = np.linspace(1.5, 6, 20) * 1.5
        self.widths = np.linspace(6, 15, 19) * 1.5
        self.pixels = np.random.default_rng(902).poisson(150, (112, 113)).astype(">f8")
        self.psf = {key: np.full((2, 7), np.nan) for key in ("target", "comp1", "comp2")}
        self.psf["target"][1, :2] = 29.4, 29.5
        self.psf["comp2"][1, :2] = 85.6, 84.45
        self.results = {key + suffix: np.full((2, 20, 19), -1.) for key in self.psf for suffix in ("", "_bg")}

    def measure(self, kernel):
        return frame(kernel, self.pixels, self.psf, self.results, self.radii, self.widths)

    def test_complete_frame_matches_each_original_aperphot_call_and_unavailable_comparison(self):
        for dtype in ("<f8", ">f8"):
            self.pixels = self.pixels.astype(dtype)
            before = self.pixels.tobytes()
            positions = {0: self.psf["target"][1, :2], 2: self.psf["comp2"][1, :2]}
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always")
                expected = measure_grid(self.original, self.pixels, positions, self.radii, self.widths).reshape(20, 19, 2, 2)
                self.assertTrue(self.measure(self.kernel))
            self.assertEqual(seen, [])
            for n, key in enumerate(("target", "comp2")):
                for k, suffix in enumerate(("", "_bg")):
                    self.assertEqual(self.results[key + suffix][1].tobytes(), expected[:, :, n, k].tobytes())
            for key in ("comp1", "comp1_bg"):
                self.assertTrue(np.isnan(self.results[key][1]).all())
            self.assertTrue(all(np.all(array[0] == -1) for array in self.results.values()))
            self.assertEqual(self.pixels.tobytes(), before)

    def test_canonical_masked_cutouts_match_values_warnings_and_nan_payloads(self):
        for dtype in ("<f8", ">f8"):
            self.pixels = self.pixels.astype(dtype)
            self.pixels[30, 34] = self.pixels[27, 36] = self.pixels[44, 33] = np.nan
            positions = {0: self.psf["target"][1, :2]}
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always")
                expected = measure_grid(self.original, self.pixels, positions, self.radii, self.widths).reshape(20, 19, 2)
                self.assertTrue(self.measure(self.kernel))
            self.assertEqual(seen, [])
            self.assertTrue(np.isnan(expected[:, :, 0]).any() and np.isfinite(expected[:, :, 0]).any())
            for j, key in enumerate(("target", "target_bg")):
                self.assertEqual(self.results[key][1].tobytes(), expected[:, :, j].tobytes())

    def test_native_big_endian_avoids_unnecessary_processes_and_releases_input(self):
        with parallel_photometry(self.scope, frame):
            adapter = self.scope["aperPhot"]
            reference = weakref.ref(self.pixels)
            self.assertTrue(self.measure(adapter))
            self.assertIsNone(adapter.pool)
            del self.pixels
            self.assertIsNone(reference())
        self.assertIs(self.scope["aperPhot"], self.original)

    def test_incomplete_frame_never_modifies_previous_stars(self):
        self.pixels[84, 86] = -np.nan
        self.assertFalse(self.measure(self.kernel))
        self.pixels[84, 86] = -0.
        self.assertFalse(self.measure(self.kernel))
        self.pixels[84, 86] = 200.
        self.results["comp2_bg"].flags.writeable = False
        self.assertFalse(self.measure(self.kernel))
        self.assertTrue(all(np.all(array == -1) for array in self.results.values()))

    def test_unsupported_context_or_grid_retains_original_loop(self):
        self.assertFalse(self.measure(self.original))
        self.assertFalse(_measure_apertures(self.kernel, self.pixels, 1, self.psf, self.results, 2))
        for guard in (patch("app.exotic_background_grid.FrameGrid._fluxes", side_effect=MemoryError),
                      np.errstate(divide="raise")):
            with guard:
                self.assertFalse(self.measure(self.kernel))
        self.widths = self.widths[:-1]
        self.assertFalse(self.measure(self.kernel))
        self.assertTrue(all(np.all(array == -1) for array in self.results.values()))

    def test_exact_cutouts_at_edges_and_pixel_boundaries(self):
        radii = np.linspace(1., 10.5, 20)
        factory = ExactApertureMasks(CircularAperture)
        grid = FrameGrid(None, np.repeat(radii, 19), np.tile(self.widths, 20))
        modes = np.random.default_rng(179).normal(150, 5, (20, 19))
        for x, y in ((.5, .5), (112.5, 111.5), (22., 23.5),
                     (np.nextafter(22.5, 23.), np.nextafter(22.5, 22.))):
            fluxes = grid._fluxes(self.pixels, x, y, modes, factory)
            for j, r in enumerate(radii):
                mask = CircularAperture(positions=[(x, y)], r=r).to_mask(method="exact")[0]
                cutout = mask.cutout(self.pixels)
                expected = np.array([(mask.data * (cutout - bg)).sum() for bg in modes[j]])
                self.assertEqual(fluxes[j].tobytes(), expected.tobytes())

    def test_host_batch_preserves_order_and_falls_back_on_irregular_radii(self):
        measure, events = worker_kernel()
        centers = np.array([[0., *self.psf["target"][1, :2]]])
        pairs = np.array([(r, w) for r in self.radii for w in self.widths])
        for irregular in (False, True):
            if irregular:
                pairs[1, 0] = np.nextafter(pairs[1, 0], np.inf)
            outputs = []

            def record(*args):
                result = original(*args)
                outputs.append(result is not None)
                return result

            original = FrameGrid._fluxes
            with patch.object(FrameGrid, "_fluxes", autospec=True, side_effect=record):
                result = measure(self.pixels, centers, pairs)
            expected = np.array([self.original(self.pixels, 0, *centers[0, 1:], r, w) for r, w in pairs])
            self.assertFalse(events.emitted)
            self.assertEqual(outputs, [not irregular])
            self.assertEqual(result[0].tobytes(), expected.tobytes())
