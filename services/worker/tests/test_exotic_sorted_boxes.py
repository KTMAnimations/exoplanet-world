"""Compare reused sorted rectangles with independent NumPy/SciPy results."""
import gc
import unittest
import warnings
import weakref
from unittest.mock import patch

import numpy as np

from app.exotic_aperture_cache import cached_aperture_kernel
from app.exotic_sorted_boxes import SortedBoxes, sorted_unique
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


def rectangle(data, xc, yc, radius):
    xv, yv = image_helpers()[0]['mesh_box']((xc, yc), np.round(radius),
                                            maxx=data.shape[1], maxy=data.shape[0])
    return dict(data=data, xc=xc, yc=yc, r=radius, dr=0., xv=xv, yv=yv)


class SortedRectangleTests(unittest.TestCase):
    def assert_bytes(self, actual, expected):
        self.assertEqual(actual.dtype, expected.dtype)
        self.assertEqual(actual.shape, expected.shape)
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_every_box_matches_independent_unique_including_edges_and_ties(self):
        rng = np.random.default_rng(829)
        for data in [rng.normal(size=(73, 81)), rng.integers(1, 40, (73, 81)).astype(float),
                     -rng.integers(1, 40, (73, 81)).astype('>f8')]:
            data[3:8, 5:11] = np.nan
            data[20, 20], data[22, 22] = np.inf, -np.inf
            boxes = SortedBoxes()
            for xc, yc in [(40.2, 35.7), (.1, .2), (80.9, 72.9), (40.5, 34.5)]:
                for radius in [0, 1, 2, 3, 8, 8.5, 9, 16, 17, 31, 32, 33, 63, 64, 65, 128, 8, 1]:
                    local = rectangle(data, xc, yc, radius)
                    actual = boxes.get(local)
                    if not local['xv'].size:
                        self.assertIsNone(actual)
                        continue
                    raw = np.asarray(data[local['yv'], local['xv']], dtype=float).ravel()
                    raw = raw[~np.isnan(raw)]
                    self.assert_bytes(actual, np.sort(raw))
                    if actual.size:
                        for value, reference in zip(sorted_unique(actual), np.unique(raw, return_counts=True)):
                            self.assert_bytes(value, reference)

    def test_boundaries_evict_and_never_retain_source_images(self):
        data = np.random.default_rng(23).normal(size=(400, 420))
        source = weakref.ref(data)
        boxes = SortedBoxes()
        for index in range(40):
            local = rectangle(data, 150 + index, 150 + index, 128)
            boxes.get(local)
            self.assertLessEqual(boxes.bytes, 16 * 1024**2)
            self.assertLessEqual(len(boxes.cache), 16)
            self.assertEqual(boxes.bytes, sum(a.nbytes for entry in boxes.cache.values() for a in entry[1:4]))
        del local, data
        gc.collect()
        self.assertIsNone(source())
        boxes.clear()
        self.assertEqual(boxes.bytes, 0)
        self.assertFalse(boxes.cache)

    def test_unsupported_inputs_fall_back_and_outer_nan_payloads_do_not_warn(self):
        boxes = SortedBoxes()
        data = np.ones((40, 40))
        for source in [data.astype('f4'), data.astype('i8')]:
            self.assertIsNone(boxes.get(rectangle(source, 20., 20., 5.)))
        for center, radius in [((-1, 20), 5), ((20, 20), 129)]:
            self.assertIsNone(boxes.get(rectangle(data, *center, radius)))
        local = rectangle(data, 20., 20., 5.)
        del local['xc']
        self.assertIsNone(boxes.get(local))
        local = rectangle(data, 20., 20., 5.)
        local.update(xv=np.array([[0, 39]]), yv=np.array([[0, 0]]))
        self.assertIsNone(boxes.get(local))
        boxes.clear()
        # Capacity 8 includes this signaling NaN, but radius 5 does not.
        data.view('u8')[12, 12] = 0x7ff0000000000001
        with np.errstate(all='raise'), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            actual = boxes.get(rectangle(data, 20., 20., 5.))
        self.assertFalse(caught)
        self.assert_bytes(actual, np.ones(121))

    def test_pinned_trials_sort_fewer_boxes_and_clear_between_frames(self):
        original = image_helpers()[0]['aperPhot']
        cached = cached_aperture_kernel(original, caller_code=measure_grid.__code__)
        background = cached.__globals__['skybg_phot']
        self.assertIsInstance(background.sorted_boxes, SortedBoxes)
        pixels = np.random.default_rng(37).normal(100, 3, (150, 170))
        radii, annuli = np.linspace(2, 8, 20), np.linspace(8, 20, 19)
        positions = {0: (70.2, 75.1), 1: (110.4, 83.7)}
        expected = measure_grid(original, pixels, positions, radii, annuli)
        with patch('app.exotic_sorted_boxes.np.argsort', wraps=np.argsort) as sort:
            actual = measure_grid(cached, pixels, positions, radii, annuli)
        self.assert_bytes(actual, expected)
        self.assertLessEqual(sort.call_count, 4)
        self.assertGreater(sort.call_count, 0)
        self.assertGreater(len(background.cache), 20)
        for data in [pixels + 7, np.full_like(pixels, 19.)]:
            expected = measure_grid(original, data, positions, radii, annuli)
            self.assert_bytes(measure_grid(cached, data, positions, radii, annuli), expected)
        # A mutable caller outside the supplied entry cannot observe cached data.
        data += 31
        self.assertEqual(cached(data, 0, 70.2, 75.1, 4., 8.), original(data, 0, 70.2, 75.1, 4., 8.))

    def test_actual_flux_warnings_and_rng_match_for_nonfinite_and_boundary_cases(self):
        original = image_helpers()[0]['aperPhot']
        cached = cached_aperture_kernel(original, caller_code=measure_grid.__code__)
        rng = np.random.default_rng(492)
        samples = [rng.integers(1, 20, (70, 75)).astype(float),
                   np.full((70, 75), np.nan), np.full((70, 75), -0.)]
        samples[0][10, 10], samples[0][50, 50] = np.inf, -np.inf
        samples[0][20:25, 20:25] = np.nan
        samples[2][::2] = 0.
        radii, annuli = np.array([1.5, 4., 8.]), np.array([3., 6., 12.])
        positions = {0: (.1, .2), 1: (74.9, 69.9), 2: (20.5, 20.5)}
        state = np.random.get_state()
        for pixels in samples:
            signatures = []
            for kernel in (original, cached):
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    values = measure_grid(kernel, pixels, positions, radii, annuli)
                signatures.append((values.tobytes(), [(type(w.message), str(w.message)) for w in caught]))
            self.assertEqual(*signatures)
        after = np.random.get_state()
        self.assertEqual(state[0], after[0])
        self.assert_bytes(state[1], after[1])
        self.assertEqual(state[2:], after[2:])
