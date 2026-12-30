"""nested box statistics with upstream fallback"""
import gc
import unittest
import warnings
import weakref
from unittest.mock import patch

import numpy as np
from scipy.stats import mode

from app.exotic_aperture_cache import cached_aperture_kernel
from app.exotic_background_geometry import BackgroundGeometry
from app.exotic_background_prefixes import PrefixStatistics
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


class BackgroundPrefixTests(unittest.TestCase):
    def setUp(self):
        self.helpers, _, self.messages = image_helpers()
        self.geometry = BackgroundGeometry(self.helpers['mesh_box'])
        self.prefixes = PrefixStatistics()

    def statistics(self, data, xc, yc, r, dr):
        self.geometry.get(data.shape, xc, yc, r, dr)
        return self.prefixes.get(self.geometry, data, xc, yc, r, dr)

    def test_optional_histogram_checks_real_window_and_falls_back(self):
        from app import exotic_background_prefixes as prefixes
        ordinary = PrefixStatistics._summarize
        self.assertIs(prefixes._summarizer(), ordinary)
        fields = np.array([1., -2., 1., -2., 3.]), np.array([0, 1, 1, 2, 2], dtype=np.int32), 3
        expected = ordinary(*fields).tobytes()
        for failure in ("mismatch", "error", "unsupported", None):
            calls = []

            def kernel(*args):
                calls.append(1)
                if failure == "error":
                    raise MemoryError
                if failure == "unsupported":
                    return None
                return np.zeros((4, 3)) if failure == "mismatch" else ordinary(*args)

            checked = prefixes._verified_summary(ordinary, kernel)
            for _ in range(3):
                self.assertEqual(checked(*fields).tobytes(), expected)
            self.assertEqual(len(calls), 1 if failure in ("error", "mismatch") else 3)

    def test_modes_ties_counts_and_maxima_are_exact_at_edges_and_rounding_boundaries(self):
        rng = np.random.default_rng(872)
        compared = 0
        for shape in [(1, 1), (8, 13), (95, 103), (300, 303)]:
            base = rng.integers(1, 50, shape).astype(float)
            for dtype in ('<f8', '>f8'):
                for data in [base.astype(dtype), (-base * 2**-1000).astype(dtype),
                             (base / 64 * 2**30).astype(dtype)]:
                    original = data.tobytes()
                    self.prefixes.clear()
                    self.geometry.clear()
                    for xc, yc in [(0., 0.), (.5, .5), (shape[1]-.1, shape[0]-.1),
                                   (shape[1]/2, shape[0]/2)]:
                        for box in [1., 3.5, 31.5, 32.5, 64., 127.5, 12., 33.]:
                            xv, yv, _ = self.geometry.get(shape, xc, yc, 0., box)
                            actual = self.prefixes.get(self.geometry, data, xc, yc, 0., box)
                            if not xv.size:
                                self.assertIsNone(actual)
                                continue
                            values = np.asarray(data[yv, xv], dtype=float)
                            expected = mode(values.ravel(), keepdims=False).mode
                            self.assertEqual(actual[0].tobytes(), expected.tobytes())
                            self.assertEqual(actual[1].tobytes(), values.max().tobytes())
                            self.assertEqual(actual[2], np.count_nonzero(values < expected + 2**-18))
                            compared += 1
                    self.assertEqual(data.tobytes(), original)
        self.assertEqual(compared, 768)

    def test_cache_is_bounded_readonly_and_does_not_retain_detector_pixels(self):
        data = np.ones((300, 303))
        reference = weakref.ref(data)
        for x in range(100, 140):
            actual = self.statistics(data, float(x), 100., 1., 127.)
            expected_size = self.geometry.get(data.shape, float(x), 100., 1., 127.)[0].size
            self.assertEqual(actual, (1., 1., expected_size))
            self.assertLessEqual(len(self.prefixes.cache), 16)
            self.assertLessEqual(self.prefixes.bytes, 64*1024)
            self.assertEqual(self.prefixes.bytes,
                             sum(entry[1].nbytes for entry in self.prefixes.cache.values()))
            self.assertTrue(all(not entry[1].flags.writeable for entry in self.prefixes.cache.values()))
        del data
        gc.collect()
        self.assertIsNone(reference())
        self.prefixes.clear()
        self.assertEqual((self.prefixes.bytes, len(self.prefixes.cache)), (0, 0))

    def test_failed_allocation_is_not_repeated_until_growth_eviction_or_clear(self):
        data = np.ones((300, 303))
        with patch.object(self.prefixes, 'build', side_effect=MemoryError) as build:
            self.assertIsNone(self.statistics(data, 100., 100., 1., 4.))
            self.assertIsNone(self.statistics(data, 100., 100., 1., 4.))
            self.assertEqual(build.call_count, 1)
            self.assertIsNone(self.statistics(data, 100., 100., 1., 30.))
            self.assertEqual(build.call_count, 2)
            for x in range(101, 118):
                self.statistics(data, float(x), 100., 1., 30.)
            self.statistics(data, 100., 100., 1., 30.)
            self.assertEqual(build.call_count, 20)
            self.prefixes.clear()
            self.statistics(data, 100., 100., 1., 30.)
            self.assertEqual(build.call_count, 21)
        self.assertEqual(self.prefixes.bytes, 0)

    def test_extra_pixels_are_checked_without_introducing_floating_point_warnings(self):
        for dtype in ('<f8', '>f8'):
            for word in [0x8000000000000000, 0x7ff0000000000042, 0xfff8000000000042,
                         0x7ff0000000000000, 0x7fefffffffffffff]:
                data = np.ones((300, 303), dtype=dtype)
                data.view(np.dtype('u8').newbyteorder(data.dtype.byteorder))[126, 126] = word
                self.prefixes.clear()
                #optional indexing adds no extra warning
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    self.assertIsNone(self.statistics(data, 100., 100., 1., 16.))
                self.assertEqual(caught, [])

    def signature(self, kernel, pixels, apers=None, annuli=None):
        apers = np.linspace(4.5, 18., 20) if apers is None else apers
        annuli = np.linspace(18., 45., 19) if annuli is None else annuli
        self.messages.clear()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            values = measure_grid(kernel, pixels, {0: (100.2, 99.7)}, apers, annuli)
        return values.dtype, values.shape, values.tobytes(), self.messages.copy(), [
            (type(w.message), str(w.message)) for w in caught]

    def kernel(self):
        original = self.helpers['aperPhot']
        cached = cached_aperture_kernel(original, caller_code=measure_grid.__code__)
        return original, cached, cached.__globals__['skybg_phot']

    def test_complete_grids_and_rng_are_exact_for_both_byte_orders(self):
        original, cached, background = self.kernel()
        base = np.random.default_rng(91).normal(100., 5., (300, 303))
        for dtype in ('<f8', '>f8'):
            pixels = base.astype(dtype)
            before = pixels.tobytes()
            state = np.random.get_state()
            self.assertEqual(self.signature(cached, pixels), self.signature(original, pixels))
            self.assertGreater(background.prefixes.hits, 0)
            self.assertEqual(pixels.tobytes(), before)
            after = np.random.get_state()
            self.assertEqual((state[0], state[2:]), (after[0], after[2:]))
            self.assertTrue(np.array_equal(state[1], after[1]))

    def test_failed_prefixes_keep_original_results_and_clear_between_frames(self):
        original, cached, background = self.kernel()
        pixels = np.random.default_rng(62).normal(100., 5., (300, 303))
        args = (np.array([20., 22.]), np.array([20., 22.]))
        expected = self.signature(original, pixels, *args)
        with patch.object(background.prefixes, 'build', side_effect=MemoryError) as build:
            self.assertEqual(self.signature(cached, pixels, *args), expected)
            self.assertEqual(self.signature(cached, pixels, *args), expected)
            build.assert_called_once()
        self.assertEqual(background.prefixes.hits, 0)
        changed = pixels + 20
        self.assertEqual(self.signature(cached, changed, *args), self.signature(original, changed, *args))
        self.assertGreater(background.prefixes.hits, 0)
        self.assertEqual(len(background.prefixes.cache), 1)

    def test_other_callers_small_boxes_and_nondefault_error_policies_do_not_build_prefixes(self):
        original, cached, background = self.kernel()
        pixels = np.random.default_rng(19).normal(100., 5., (300, 303))
        with patch.object(background.prefixes, 'build', side_effect=AssertionError('Unexpected indexing')):
            self.assertEqual(cached(pixels, 0, 100.2, 99.7, 20., 20.), original(pixels, 0, 100.2, 99.7, 20., 20.))
            pixels += 5  #callers may mutate arrays between calls
            self.assertEqual(cached(pixels, 0, 100.2, 99.7, 20., 20.), original(pixels, 0, 100.2, 99.7, 20., 20.))
            self.assertEqual(self.signature(cached, pixels, np.array([2.]), np.array([4.])),
                             self.signature(original, pixels, np.array([2.]), np.array([4.])))
            with np.errstate(under='warn'):
                self.assertEqual(self.signature(cached, pixels, np.array([20.]), np.array([20.])),
                                 self.signature(original, pixels, np.array([20.]), np.array([20.])))

    def test_exceptional_pixels_inside_or_outside_the_actual_box_keep_values_and_warnings(self):
        original, cached, background = self.kernel()
        base = np.random.default_rng(71).normal(100., 5., (300, 303))
        bits = [0, 0x8000000000000000, 0x7ff0000000000042, 0xfff8000000000042,
                0x7ff0000000000000, np.float64(2**40).view(np.uint64)]
        for dtype in ('<f8', '>f8'):
            for location in [(100, 100), (160, 160)]:
                for word in bits:
                    pixels = base.astype(dtype)
                    pixels.view(np.dtype('u8').newbyteorder(pixels.dtype.byteorder))[location] = word
                    before = pixels.tobytes()
                    with self.subTest(dtype=dtype, location=location, word=int(word)):
                        self.assertEqual(self.signature(cached, pixels, np.array([20.]), np.array([20.])),
                                         self.signature(original, pixels, np.array([20.]), np.array([20.])))
                        self.assertEqual(pixels.tobytes(), before)


if __name__ == '__main__':
    unittest.main()
