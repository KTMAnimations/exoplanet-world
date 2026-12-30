"""sparse checks keep dense maxima rules"""
import json
import unittest
import warnings
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from app import frame_checks


class SparseFramePeakTests(unittest.TestCase):
    def setUp(self):
        y, x = np.mgrid[:303, :307]
        self.background = np.random.default_rng(991).normal(100, 1, y.shape)
        self.spikes = self.background.copy()
        for cx in range(30, 280, 40):
            for cy in range(30, 280, 40):
                self.spikes[cy, cx] = 2000 + cx
        self.stars = self.spikes + 1000 * np.exp(-((x-80)**2 + (y-80)**2) / 8.)

    def signature(self, data):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            try:
                value = ('result', json.dumps(frame_checks.image_statistics(data), allow_nan=True))
            except Exception as exc:
                value = ('exception', type(exc).__name__, str(exc))
        return value, [(type(w.message).__name__, str(w.message)) for w in caught]

    def compare(self, data):
        original = data.tobytes()
        actual = self.signature(data)
        self.assertEqual(data.tobytes(), original)
        #dense branch stays as numerical oracle
        with patch.object(frame_checks, '_sparse_peak_indices', return_value=None):
            self.assertEqual(actual, self.signature(data))
        self.assertEqual(data.tobytes(), original)

    def test_statistics_and_flags_match_for_noise_spikes_stars_plateaus_and_both_byte_orders(self):
        plateau = self.background.copy()
        plateau[30:70, 30:70] = 1000
        arrays = [self.background, self.spikes, self.stars, plateau,
                  self.background * 1e306, np.ones_like(self.background)]
        used = []
        original = frame_checks._sparse_peak_indices

        def counted(*args):
            result = original(*args)
            used.append(result is not None)
            return result

        with patch.object(frame_checks, '_sparse_peak_indices', side_effect=counted):
            for dtype in ('<f8', '>f8', '<f4', '>f4', '<i4'):
                for data in arrays:
                    if dtype == '<i4' and data.max() > 2**31:
                        continue
                    with np.errstate(over='ignore', invalid='ignore'):
                        converted = data.astype(dtype)
                    with self.subTest(dtype=dtype):
                        self.compare(converted)
                self.compare(self.spikes.astype(dtype)[:, ::-1])
        self.assertTrue(any(used))
        self.assertIn('Single-pixel', frame_checks.image_statistics(self.spikes)['warning'])
        self.assertIsNone(frame_checks.image_statistics(self.stars)['warning'])

    def test_nonfinite_payloads_and_custom_error_policies_keep_original_behavior(self):
        for dtype in ('<f8', '>f8', '<f4', '>f4'):
            bits = ([0, 0x8000000000000000, 0x7ff0000000000042, 0x7ff8000000000042, 0xfff0000000000000]
                    if '8' in dtype else [0, 0x80000000, 0x7f800042, 0x7fc00042, 0xff800000])
            for word in bits:
                for location in ((0, 0), (150, 150), (30, 30)):
                    data = self.spikes.astype(dtype)
                    data.view(np.dtype('u' + dtype[-1]).newbyteorder(data.dtype.byteorder))[location] = word
                    for policy in ('warn', 'raise', 'ignore'):
                        with self.subTest(dtype=dtype, word=hex(word), location=location, policy=policy):
                            with np.errstate(all=policy):
                                self.compare(data)

    def test_indices_preserve_row_order_ties_edges_and_strict_neighbor_comparisons(self):
        data = self.spikes.copy()
        data[0, 0] = 9999
        data[100:102, 100:102] = 5000  #equal adjacent peaks are not maxima
        data[170, 170] = np.nan
        center = data[3:-3, 3:-3]
        peaks = np.isfinite(center) & (center > 108)
        original = peaks.copy()
        actual = frame_checks._sparse_peak_indices(data, center, peaks)
        self.assertIsNotNone(actual)
        np.testing.assert_array_equal(peaks, original)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx or dy:
                    original &= center > data[3+dy:data.shape[0]-3+dy, 3+dx:data.shape[1]-3+dx]
        for actual_axis, expected_axis in zip(actual, np.nonzero(original)):
            np.testing.assert_array_equal(actual_axis, expected_axis)

    def test_small_integer_dense_and_nan_heavy_images_retain_the_dense_path(self):
        for data in (np.ones((20, 20)), np.ones((303, 307), dtype=np.int16)):
            center = data[3:-3, 3:-3]
            self.assertIsNone(frame_checks._sparse_peak_indices(data, center, center > 108))
        data = self.background.copy()
        center = data[3:-3, 3:-3]
        self.assertIsNone(frame_checks._sparse_peak_indices(data, center, np.ones(center.shape, dtype=bool)))
        data[:20] = np.nan
        self.assertIsNone(frame_checks._sparse_peak_indices(data, center, np.zeros(center.shape, dtype=bool)))
        self.compare(data)

    def test_raw_uint16_uses_sparse_checks_and_preserves_dense_warnings(self):
        for image in (self.spikes, self.stars, self.spikes[:, ::-1]):
            data = image.astype(np.uint16)
            data[99:101, 200:202] = 65535
            center = data[3:-3, 3:-3]
            self.assertIsNotNone(frame_checks._sparse_peak_indices(data, center, center > 108))
            self.compare(data)
        self.assertIsNone(frame_checks._sparse_peak_indices(data, center, center > 0))
        self.compare(np.asfortranarray(data))

    def test_failed_optional_index_allocation_uses_the_original_calculation(self):
        original = self.signature(self.spikes)

        def unavailable(*_args):
            raise MemoryError('Optional allocation unavailable')

        with patch.object(frame_checks, 'np', SimpleNamespace(**{**vars(np), 'isnan': unavailable})):
            self.assertEqual(self.signature(self.spikes), original)


if __name__ == '__main__':
    unittest.main()
