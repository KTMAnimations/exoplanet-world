import re
import unittest
from unittest.mock import patch

import numpy as np
from app.discovery.tess_prf import CompleteGridTessPRF


class PrfGridTests(unittest.TestCase):
    def make(self, changed=None, invalid=False):
        records = []
        def read(instance, path):
            row, column = map(int, re.search(r'-row(\d+)-col(\d+)\.fits$', path).groups())
            yy, xx = np.indices((31, 31))
            x = 17 if (row, column) == changed else 15
            data = np.exp(-((xx-x)**2+(yy-15)**2)/18)
            if invalid:
                data[0, 0] = np.nan
            records.append((data, column, row))
            return data, column, row, .1, .1
        with patch.object(CompleteGridTessPRF, '_read_prf_calibration_file', read):
            result = CompleteGridTessPRF((21, 21), 76, 1, 1, 500, 500)
        return result, records

    def test_all_twenty_five_tiles_affect_model(self):
        baseline, records = self.make()
        self.assertEqual(len({(c, r) for _, c, r in records}), 25)
        for _, column, row in records:
            with self.subTest(row=row, column=column):
                changed, _ = self.make((row, column))
                self.assertGreater(np.max(abs(changed.supersampled_prf-baseline.supersampled_prf)), 1e-6)

    def test_independent_weighted_sum_and_detector_coordinates(self):
        result, records = self.make((513, 557))
        weights = np.array([1/max(np.hypot(c-510.5, r-510.5), 1e-6) for _, c, r in records])
        expected = np.average(np.stack([data for data, _, _ in records]), axis=0, weights=weights)
        expected /= expected.sum() * .01
        np.testing.assert_allclose(result.supersampled_prf, expected, rtol=5e-7, atol=1e-7)
        np.testing.assert_array_equal(result.col_coord, np.arange(501, 522))
        np.testing.assert_array_equal(result.row_coord, np.arange(501, 522))
        self.assertAlmostEqual(float(result.supersampled_prf.sum())*.01, 1., places=6)

    def test_invalid_tile_fails_instead_of_clear_source(self):
        with self.assertRaisesRegex(ValueError, 'invalid PRF'):
            self.make(invalid=True)

    def test_upstream_fitter_recovers_model_positions(self):
        from transitDiffImage.transitCentroids import render_prf, tess_PRF_centroid
        result, _ = self.make()
        extent = [500, 521, 500, 521]
        catalog = {'ticColPix': [510.3], 'ticRowPix': [510.7], 'dCol': 0., 'dRow': 0.}
        for point in ([510.3, 510.7], [512.1, 509.6]):
            with self.subTest(point=point):
                image = render_prf(result, [*point, 500., 2.], catalog)
                fitted, quality, *_ = tess_PRF_centroid(result, extent, image, catalog)
                np.testing.assert_allclose(fitted[:2], point, atol=.01)
                self.assertGreater(quality, .999)


if __name__ == '__main__':
    unittest.main()
