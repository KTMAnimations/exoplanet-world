import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.discovery import archive, contribution_science, inputs, process, science


class SupplementalInputs(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.root)})
        self.env.start()
        self.products, self.paths = [], []
        for sector, valid in [(1, True), (10, False)]:
            t = np.arange(0., 6., 5 / 1440)
            f = np.ones(len(t)) if valid else np.full(len(t), np.nan)
            if valid:
                f[abs(science.phase(t, .823, .2)) < .035] -= .004
            primary = fits.PrimaryHDU()
            primary.header['TICID'], primary.header['SECTOR'] = 123, sector
            table = fits.BinTableHDU.from_columns([
                fits.Column(name='TIME', format='D', array=t),
                fits.Column(name='PDCSAP_FLUX', format='D', array=f),
                fits.Column(name='PDCSAP_FLUX_ERR', format='D', array=np.full(len(t), .0005)),
                fits.Column(name='QUALITY', format='J', array=np.zeros(len(t), dtype=int)),
            ])
            table.header['TIMESYS'], table.header['BJDREFI'] = 'TDB', 2457000
            path = self.root / f'sector-{sector}.fits'
            fits.HDUList([primary, table]).writeto(path)
            self.products.append({'target_name': '123', 'sequence_number': sector,
                                  'provenance_name': 'SPOC', 'dataURL': f'mast:test-{sector}',
                                  'obsid': sector, 't_max': 60000 + sector})
            self.paths.append(path)
        self.request = {'targets': ['123'], 'sectors': [1], 'source': 'auto', 'survey': True,
                        'period_min': .5, 'period_max': 2., 'trend_days': 2., 'mask_known': False}

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_existing_quality_check_identifies_unusable_data(self):
        with self.assertRaises(archive.ArchiveError) as failure:
            science.load_curve(self.paths[1], self.products[1], '123')
        self.assertEqual(failure.exception.failure_kind, 'data_quality')
        self.assertIn('Fewer than 200 usable cadences', str(failure.exception))

    def test_supplemental_failure_preserves_every_valid_measurement_without_redownload(self):
        expected = science.load_curve(self.paths[0], self.products[0], '123')
        with patch.object(archive, 'download_product') as download:
            curves, unavailable = inputs.prepare_curves(self.paths, self.products, '123', [1])
        download.assert_not_called()
        self.assertEqual(len(curves), 1)
        for key in ('time', 'raw', 'flux', 'error', 'sector'):
            np.testing.assert_array_equal(curves[0][key], expected[key])
        self.assertEqual(curves[0]['metadata'], expected['metadata'])
        self.assertEqual(unavailable[0]['sector'], 10)
        self.assertEqual(unavailable[0]['uri'], self.products[1]['dataURL'])
        self.assertTrue(self.paths[1].exists(), 'A valid FITS file with unusable flux is not corrupt cache data')

    def test_requested_reference_quality_failure_remains_visible(self):
        with self.assertRaisesRegex(archive.ArchiveError, 'Fewer than 200'):
            inputs.prepare_curves(self.paths, self.products, '123', [1, 10])

    def test_identity_errors_cannot_be_hidden_as_missing_supplemental_data(self):
        good = science.load_curve(self.paths[0], self.products[0], '123')
        failure = archive.ArchiveError('The downloaded light curve does not match the requested TIC ID.')
        with patch.object(science, 'load_curve', side_effect=[good, failure, failure]), \
             patch.object(archive, 'download_product', return_value=self.paths[1]):
            with self.assertRaisesRegex(archive.ArchiveError, 'TIC ID'):
                inputs.prepare_curves(self.paths, self.products, '123', [1])

    def test_missing_requested_reference_cannot_be_replaced_by_another_sector(self):
        with self.assertRaisesRegex(archive.ArchiveError, 'reference sector is missing'):
            inputs.prepare_curves(self.paths, self.products, '123', [99])

    def test_native_and_browser_paths_keep_identical_inputs_and_missing_coverage(self):
        paths = {p['sequence_number']: path for p, path in zip(self.products, self.paths)}
        known = {'signals': [], 'checks': []}
        captured = []
        def search(curves, _known, _options, _progress):
            captured.extend(curves)
            return {'columns': ['time'], 'csv_data': [], 'candidates': []}
        native = self.root / 'native'
        archive.atomic_json(native / 'job.json', self.request)
        with patch.object(process, 'select_products', return_value=self.products[:1]), \
             patch.object(process, 'host_products', return_value=self.products), \
             patch.object(process, 'star_details', return_value={}), \
             patch.object(process, 'prefetch_products', side_effect=lambda products: [paths[p['sequence_number']] for p in products]), \
             patch.object(process, 'known_signals', return_value=known), \
             patch.object(process, 'write_curve', return_value={}), \
             patch.object(process, 'finish_tce_checks'), \
             patch('app.discovery.reports.build_reports'), patch.object(science, 'search', side_effect=search):
            process.main(native)
        saved = json.loads((native / 'result-123.json').read_text())
        browser = self.root / 'browser'
        browser.mkdir()
        with patch.object(archive, 'select_products', return_value=self.products[:1]), \
             patch.object(archive, 'host_products', return_value=self.products), \
             patch.object(archive, 'star_details', return_value={}), \
             patch.object(archive, 'known_signals', return_value=known), \
             patch.object(archive, 'download_product', side_effect=lambda p: paths[p['sequence_number']]):
            contribution_science.prepare_inputs(browser, self.request)
        curves, metadata = contribution_science.load_inputs(browser / 'browser-inputs.npz')
        self.assertEqual(len(captured), 1)
        self.assertEqual(saved['initial_coverage']['archive_selection'], metadata['coverage'])
        self.assertEqual(saved['products'], metadata['curves'])
        for key in ('time', 'raw', 'flux', 'error', 'sector'):
            np.testing.assert_array_equal(curves[0][key], captured[0][key])
        from app.discovery.retention import compact_result
        self.assertEqual(compact_result(saved)['initial_coverage'], saved['initial_coverage'])


if __name__ == '__main__':
    unittest.main()
