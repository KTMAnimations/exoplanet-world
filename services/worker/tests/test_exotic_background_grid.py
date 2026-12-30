import unittest
from unittest.mock import patch
import warnings

import numpy as np
from app.exotic_aperture_cache import cached_aperture_kernel
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


class BackgroundGridTests(unittest.TestCase):
    def setUp(self):
        self.original = image_helpers()[0]['aperPhot']
        self.cached = cached_aperture_kernel(self.original, caller_code=measure_grid.__code__, batch_grid=True)
        self.background = self.cached.__globals__['skybg_phot']
        self.radii = np.linspace(1.5, 6, 20) * 1.5
        self.widths = np.linspace(6, 15, 19) * 1.5

    def compare(self, pixels, positions):
        def run(fn):
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter('always')
                values = measure_grid(fn, pixels, positions, self.radii, self.widths)
                return values.tobytes(), [(str(w.message), w.category) for w in seen]
        before = pixels.tobytes()
        self.assertEqual(run(self.original), run(self.cached))
        self.assertEqual(pixels.tobytes(), before)

    def test_complete_grid_edges_masked_pixels_ties_and_frame_isolation(self):
        rng = np.random.default_rng(1127)
        for frame in (rng.normal(200, 10, (96, 97)), rng.poisson(200, (96, 97)).astype('>f8')):
            frame[::9, ::11] = np.nan
            self.compare(frame, {0: (50.5, 47.5), 1: (1.2, .05), 2: (89.123, 94.5)})
            self.assertGreater(self.background.grid.hits, 200)
        #annulus cutoff removes high repeated value
        frame = rng.normal(100., 5., (96, 97))
        frame[45:52, 45:52] = 10000.
        self.compare(frame, {0: (48., 48.)})
        self.assertLess(self.background.grid.hits, 380)

    def test_degenerate_inputs_keep_native_warnings_and_fallback(self):
        for fill in [np.nan, -0.]:
            self.compare(np.full((80, 80), fill), {0: (40.25, 39.8)})
            self.assertEqual(self.background.grid.hits, 0)

    def test_calibrated_positive_zeros_keep_batched_modes(self):
        for dtype in ("<f8", ">f8"):
            pixels = np.random.default_rng(538).normal(24., 9., (96, 97)).astype(dtype)
            pixels[48, 48:51] = 0.
            pixels[60, 60] = np.nan
            self.compare(pixels, {0: (48.25, 48.75)})
            self.assertGreater(self.background.grid.hits, 350)
            pixels = pixels.copy()
            pixels[48, 48] = -0.
            self.compare(pixels, {0: (48.25, 48.75)})
            self.assertEqual(self.background.grid.hits, 0)

    def test_outside_pinned_loop_and_nonstandard_grid_use_original(self):
        pixels = np.ones((96, 96))
        self.cached(pixels, 0, 20., 20., 4., 5.)
        self.assertIsNone(self.background.grid)
        self.widths = self.widths[:2]
        self.compare(pixels, {0: (48., 48.)})
        self.assertIsNone(self.background.grid)

    def test_allocation_failure_or_custom_error_policy_keeps_the_per_trial_path(self):
        for guard in (patch('app.exotic_background_grid.FrameGrid.from_frame', side_effect=MemoryError),
                      np.errstate(divide="raise")):
            with guard:
                self.compare(np.ones((96, 96)), {0: (48., 48.)})
                self.assertIsNone(self.background.grid)
