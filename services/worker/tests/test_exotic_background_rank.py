"""Compare the conservative rank proof against the original percentile/kernel."""
import unittest
import warnings
from unittest.mock import patch

import numpy as np

from app.exotic_aperture_cache import cached_aperture_kernel
from app.exotic_background_cache import FrameBackground, _mode_survives_percentile
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


class BackgroundRankTests(unittest.TestCase):
    def test_positive_decisions_preserve_mode_at_extreme_values_and_rank_boundaries(self):
        hits = 0
        for size in [1, 2, 3, 99, 100, 101, 102, 199, 200, 201, 4097, 257**2]:
            rank = max(0, (99 * (size - 1)) // 100 - 1)
            for mode in [-2**30, np.nextafter(-2**30, 0), -1000., -2**-20,
                         np.nextafter(0., 1.), 2**-20, 1000., np.nextafter(2**30, 0), 2**30]:
                for below in {0, max(0, rank-1), rank, min(size, rank+1), size}:
                    values = np.full(size, min(2**30, mode + 2**-17), dtype=float)
                    values[:below] = max(-2**30, mode - 2**-17)
                    if _mode_survives_percentile(values, mode):
                        hits += 1
                        self.assertGreaterEqual(np.nanpercentile(values, 99), mode)
        rng = np.random.default_rng(140)
        for _ in range(300):
            values = rng.uniform(-1., 1., 4097) * np.exp2(rng.integers(-1000, 31))
            for mode in [values.min(), np.median(values), np.nanpercentile(values, 99), values.max()]:
                if _mode_survives_percentile(values, mode):
                    hits += 1
                    self.assertGreaterEqual(np.nanpercentile(values, 99), mode)
        self.assertGreater(hits, 100)

    def setUp(self):
        self.helpers, self.status, self.messages = image_helpers()
        self.original = self.helpers['aperPhot']
        self.cached = cached_aperture_kernel(self.original, caller_code=measure_grid.__code__)
        self.background = self.cached.__globals__['skybg_phot']

    def signature(self, kernel, pixels, apers=(2., 4., 6.), annuli=(4., 8., 12.)):
        self.messages.clear()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            values = measure_grid(kernel, pixels, {0: (32.2, 31.7)}, np.asarray(apers), np.asarray(annuli))
        return (values.dtype, values.shape, values.tobytes(), self.messages.copy(),
                [(type(w.message), str(w.message)) for w in caught])

    def test_actual_trials_use_the_proof_and_keep_fluxes_and_inputs_exact(self):
        pixels = np.random.default_rng(91).integers(90, 110, (64, 64)).astype(float)
        before = pixels.tobytes()
        self.assertEqual(self.signature(self.cached, pixels), self.signature(self.original, pixels))
        self.assertGreater(self.background.percentile_hits, 0)
        self.assertGreater(self.background.early_hits, 0)
        self.assertGreater(self.background.whole_box_hits, 0)
        self.assertEqual(pixels.tobytes(), before)

    def test_both_float64_byte_orders_use_the_exact_mode_and_rank_proofs(self):
        base = np.random.default_rng(91).integers(90, 110, (64, 64)).astype(float)
        for dtype in ('<f8', '>f8'):
            for apers, annuli in [((2., 4., 6.), (4., 8., 12.)), ((10.,), (1.,))]:
                with self.subTest(dtype=dtype, apers=apers, annuli=annuli):
                    pixels = base.astype(dtype)
                    before = pixels.tobytes()
                    self.background.early_hits = self.background.whole_box_hits = 0
                    rng = np.random.get_state()
                    actual = self.signature(self.cached, pixels, apers, annuli)
                    self.assertEqual(actual, self.signature(self.original, pixels, apers, annuli))
                    self.assertGreater(self.background.early_hits, 0)
                    self.assertEqual(self.background.whole_box_hits > 0, len(apers) > 1)
                    self.assertEqual(pixels.tobytes(), before)
                    after = np.random.get_state()
                    self.assertEqual((rng[0], rng[2:]), (after[0], after[2:]))
                    self.assertTrue(np.array_equal(rng[1], after[1]))

    def test_non_native_float64_keeps_special_bits_warnings_and_fallbacks(self):
        base = np.random.default_rng(76).integers(90, 110, (64, 64)).astype(float)
        # Include signed zeros, signed quiet/signalling NaN payloads and the
        # proof's magnitude boundaries. Construct bits without FP arithmetic.
        bits = [0, 0x8000000000000000, 0x7ff8000000000042, 0xfff8000000000042,
                0x7ff0000000000042, 0xfff0000000000042, 0x7ff0000000000000,
                0xfff0000000000000, np.float64(2**30).view(np.uint64),
                np.float64(np.nextafter(2**30, np.inf)).view(np.uint64)]
        for dtype in ('<f8', '>f8'):
            for word in bits:
                pixels = base.astype(dtype)
                pixels.view(np.dtype('u8').newbyteorder(pixels.dtype.byteorder))[30, 30] = word
                before = pixels.tobytes()
                with self.subTest(dtype=dtype, bits=hex(int(word))):
                    self.assertEqual(self.signature(self.cached, pixels), self.signature(self.original, pixels))
                    self.assertEqual(pixels.tobytes(), before)
            for policy in [dict(under='warn'), dict(over='raise'), dict(invalid='ignore')]:
                with np.errstate(**policy):
                    self.background.early_hits = 0
                    pixels = base.astype(dtype)
                    self.assertEqual(self.signature(self.cached, pixels), self.signature(self.original, pixels))
                    self.assertEqual(self.background.early_hits, 0)
            pixels = base.astype(dtype)[:, ::-1]
            self.background.early_hits = 0
            self.assertEqual(self.signature(self.cached, pixels), self.signature(self.original, pixels))
            self.assertEqual(self.background.early_hits, 0)

    def test_whole_box_counts_bound_annulus_subsets_without_changing_modes(self):
        rng = np.random.default_rng(58)
        proven = 0
        for ordered in (False, True):
            for shape in [(1, 1), (2, 7), (8, 8), (32, 37), (257, 257)]:
                base = rng.integers(1, 41, shape).astype(float)
                for data in [base, base*(-2**25), base*(2**-1000),
                             np.full(shape, 2**30, dtype=float), np.full(shape, -2**30, dtype=float),
                             np.full(shape, np.nan), np.zeros(shape), np.full(shape, np.inf)]:
                    background = FrameBackground(self.helpers['skybg_phot'], None,
                        discard_scatter=True, reuse_sorted_boxes=ordered)
                    yv, xv = np.indices(shape)
                    records, safe_max, below = background.box_statistics(locals())
                    if safe_max is None:
                        self.assertIsNone(below)
                        continue
                    mode = records[0][-1]
                    self.assertEqual(below, int(np.count_nonzero(data < mode + 2**-18)))
                    for _ in range(12):
                        subset = rng.random(shape) < .6
                        count = int(np.sum(subset))
                        if count and below <= max(0, (99*(count-1))//100 - 1):
                            cutoff = np.nanpercentile(data[subset], 99)
                            self.assertGreaterEqual(cutoff, mode)
                            expected = self.helpers['mode'](data[data <= cutoff],
                                nan_policy='omit', keepdims=True).mode[0]
                            self.assertEqual(expected.tobytes(), mode.tobytes())
                            proven += 1
        self.assertGreater(proven, 20)

    def test_inconclusive_whole_box_bound_still_uses_the_annulus_proof(self):
        # A narrow annulus is too small for the whole-box bound, even though
        # its own 99th percentile retains the mode. Keep that useful fallback.
        pixels = np.random.default_rng(43).integers(90, 110, (64, 64)).astype(float)
        self.assertEqual(self.signature(self.cached, pixels, (10.,), (1.,)),
                         self.signature(self.original, pixels, (10.,), (1.,)))
        self.assertEqual(self.background.whole_box_hits, 0)
        self.assertGreater(self.background.early_hits, 0)

    def test_clipping_that_removes_the_full_box_mode_falls_back(self):
        yy, xx = np.mgrid[:64, :64]
        pixels = np.ones((64, 64))
        pixels[((xx-32.2)**2 + (yy-31.7)**2)**.5 <= 12] = 1000.
        actual = self.signature(self.cached, pixels, (10.,), (1.,))
        self.assertEqual(actual, self.signature(self.original, pixels, (10.,), (1.,)))
        self.assertEqual(self.background.percentile_hits, 0)
        result = measure_grid(self.cached, pixels, {0: (32.2, 31.7)}, np.array([10.]), np.array([1.]))
        self.assertEqual(result[0, 1], 1.)

    def test_unsupported_data_empty_annuli_and_error_policies_keep_original_behavior(self):
        rng = np.random.default_rng(76)
        base = rng.integers(90, 110, (64, 64)).astype(float)
        nan = base.copy(); nan[30, 30] = np.nan
        infinity = base.copy(); infinity[30, 30] = np.inf
        zero = base.copy(); zero[30, 30] = -0.
        for pixels in [nan, infinity, zero, base * 2**40, base[:, ::-1], base.astype('f4'),
                       base * 1e-15, np.full(base.shape, np.nan)]:
            with self.subTest(dtype=pixels.dtype, strides=pixels.strides):
                self.background.percentile_hits = 0
                self.assertEqual(self.signature(self.cached, pixels), self.signature(self.original, pixels))
                self.assertEqual(self.background.percentile_hits, 0)
        self.assertEqual(self.signature(self.cached, base.copy(), (10.,), (1e-12,)),
                         self.signature(self.original, base, (10.,), (1e-12,)))
        for policy in [dict(under='warn'), dict(over='raise'), dict(invalid='ignore')]:
            with np.errstate(**policy):
                self.background.percentile_hits = 0
                self.assertEqual(self.signature(self.cached, base.copy()), self.signature(self.original, base))
                self.assertEqual(self.background.percentile_hits, 0)

        with patch.object(np, '__version__', '2.0.0'):
            self.background.percentile_hits = 0
            self.assertEqual(self.signature(self.cached, base.copy()), self.signature(self.original, base))
            self.assertEqual(self.background.percentile_hits, 0)

    def test_other_percentile_callers_and_options_are_unchanged(self):
        values = np.array([1., np.nan, 5.])
        for q, kwargs in [(99, {}), (25, {'method': 'nearest'}), ([25, 75], {'keepdims': True})]:
            actual = np.asarray(self.background.clipped_percentile(values, q, **kwargs))
            expected = np.asarray(np.nanpercentile(values, q, **kwargs))
            self.assertEqual((actual.dtype, actual.shape, actual.tobytes()),
                             (expected.dtype, expected.shape, expected.tobytes()))
        self.assertEqual(self.background.percentile_hits, 0)
