import gc
import unittest
from unittest.mock import patch
import warnings
import weakref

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

    def test_annulus_counts_prove_modes_and_reuse_sums_without_holding_frame(self):
        for dtype in ("<f8", ">f8"):
            pixels = np.random.default_rng(930).normal(100., 1., (96, 97)).astype(dtype)
            pixels[45:52, 45:52] = 100.7
            reference = weakref.ref(pixels)
            self.compare(pixels, {0: (48.25, 48.75)})
            self.assertEqual(self.background.grid.hits, 380)
            self.assertEqual(self.background.grid.reused_sums, 360)
            del pixels
            gc.collect()
            self.assertIsNone(reference())

    def test_masked_centers_and_changed_modes_preserve_each_individual_sum(self):
        pixels = np.random.default_rng(327).poisson(100, (128, 129)).astype(float)
        self.compare(pixels, {0: (54.2, 54.25), 1: (54.2000000001, 54.25)})
        self.assertGreater(self.background.grid.reused_sums, 0)
        self.assertLess(self.background.grid.reused_sums, 720)
        pixels = pixels.copy()
        pixels[54, 54] = np.nan
        self.compare(pixels, {0: (54.2, 54.25)})
        self.assertEqual(self.background.grid.reused_sums, 0)

    def test_full_frame_scatter_bounds_only_run_for_unproven_backgrounds(self):
        pixels = np.random.default_rng(713).normal(500., 3., (96, 97))
        scatter = self.background.scatter
        with patch.object(scatter, "prepare", wraps=scatter.prepare) as check:
            pixels[0, 0] = np.inf
            self.compare(pixels, {0: (48.25, 48.75)})
            check.assert_not_called()
            pixels = pixels.copy()
            pixels[48, 48] = np.inf
            self.compare(pixels, {0: (48.25, 48.75)})
            check.assert_called_once()
            self.assertFalse(scatter.safe_source)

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
