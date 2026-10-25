#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'services/worker'))
from app.discovery import archive, science

spec = importlib.util.spec_from_file_location('prepare_reference', Path(__file__).with_name('prepare-discovery-reference.py'))
prepare = importlib.util.module_from_spec(spec); spec.loader.exec_module(prepare)


class ReferencePreparationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name); self.output = self.root / 'reference'
        self.product = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC',
                        'dataURL': 'mast:TESS/product/test-s1_lc.fits', 'obsid': 1, 't_exptime': 120, 't_max': 59000.}
        primary = fits.PrimaryHDU(); primary.header.update(TICID=123, SECTOR=1)
        times = np.arange(251)[::-1] * .02
        quality = np.zeros(251, dtype=int); quality[0] = 1
        table = fits.BinTableHDU.from_columns([
            fits.Column(name='TIME', format='D', array=times),
            fits.Column(name='PDCSAP_FLUX', format='D', array=1000 + np.sin(times)),
            fits.Column(name='SAP_FLUX', format='D', array=1200 + np.cos(times)),
            fits.Column(name='PDCSAP_FLUX_ERR', format='D', array=np.full(251, .5)),
            fits.Column(name='QUALITY', format='J', array=quality)])
        table.header.update(TIMESYS='TDB', BJDREFI=2457000)
        self.fixture = self.root / 'original.fits'
        fits.HDUList([primary, table]).writeto(self.fixture)
        self.case = {'tic': '123', 'partition': 'sealed-test', 'products': [self.product],
                     'star': {'teff': 5500.}, 'expected_input_hashes': {self.product['dataURL']: prepare.digest(self.fixture)}}

    def download(self, product):
        path = self.output / 'runtime' / 'download.fits'; path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.fixture, path)
        return path

    def execute(self):
        with patch.object(archive, 'download_product', side_effect=self.download), \
             patch('app.discovery.ledger.sync_files'):
            return prepare.prepare(self.case, SOURCE, self.output, minimum_free_bytes=0)

    def test_exact_native_normalization_completed_reuse_and_tamper_detection(self):
        expected = science.load_curve(self.fixture, self.product, '123')
        result = self.execute(); self.assertEqual(result['cadences'], 250)
        with np.load(self.output / 'input-curves.npz') as data:
            np.testing.assert_array_equal(data['rows'], np.column_stack([
                expected[k] for k in ('time', 'raw', 'flux', 'error', 'sector')]))
        self.assertEqual(prepare.read(self.output / 'input-curves.json')['partition'], 'sealed-test')
        self.assertTrue(self.fixture.exists()); self.assertFalse((self.output / 'runtime/download.fits').exists())
        with patch.object(archive, 'download_product', side_effect=AssertionError('must reuse')):
            self.assertEqual(prepare.prepare(self.case, SOURCE, self.output)['state'], 'reused')
        data = self.output / 'input-curves.npz'; data.write_bytes(data.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, 'photons or provenance changed'):
            self.execute()

    def test_changed_fits_and_wrong_target_are_errors_and_owned_download_is_removed(self):
        self.case['expected_input_hashes'][self.product['dataURL']] = 'wrong'
        with self.assertRaisesRegex(ValueError, 'FITS bytes changed'):
            self.execute()
        self.assertFalse((self.output / 'runtime/download.fits').exists())
        self.assertFalse((self.output / 'complete.json').exists())
        self.output = self.root / 'wrong-target'
        self.case.update(tic='456', products=[{**self.product, 'target_name': '456'}], expected_input_hashes={})
        with self.assertRaisesRegex(archive.ArchiveError, 'TIC ID'):
            self.execute()
        self.assertFalse((self.output / 'complete.json').exists())

    def test_reference_selection_uses_archive_dates_and_is_preserved_after_interruption(self):
        self.case.update(products=[], expected_input_hashes={})
        old_special = {**self.product, 'sequence_number': 1751, 't_max': 58000.}
        with patch.object(archive, 'host_products', return_value=[self.product, old_special]), \
             patch.object(archive, 'download_product', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                prepare.prepare(self.case, SOURCE, self.output, minimum_free_bytes=0)
        self.assertEqual(prepare.read(self.output / 'selection.json')['products'], [self.product])
        with patch.object(archive, 'host_products', side_effect=AssertionError('selection must stay frozen')):
            self.assertEqual(self.execute()['state'], 'prepared')

    def test_labels_reserve_and_shared_cache_protection(self):
        self.case['label'] = 'planet'
        with self.assertRaisesRegex(ValueError, 'only acquisition metadata'):
            self.execute()
        del self.case['label']
        with patch('shutil.disk_usage', return_value=type('Usage', (), {'free': 0})()), \
             patch.object(archive, 'download_product') as download:
            with self.assertRaisesRegex(RuntimeError, 'free-space reserve'):
                prepare.prepare(self.case, SOURCE, self.output)
            download.assert_not_called()
        with patch.object(archive, 'download_product', return_value=self.fixture):
            with self.assertRaises(ValueError):
                prepare.prepare(self.case, SOURCE, self.output, minimum_free_bytes=0)
        self.assertTrue(self.fixture.exists())


if __name__ == '__main__': unittest.main()
