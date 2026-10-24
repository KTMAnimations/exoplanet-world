"""Verify exact reference preservation and honest incomplete coverage."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'services/worker'))
from app.discovery import archive

spec = importlib.util.spec_from_file_location('prepare_campaigns', SOURCE / 'scripts/prepare-discovery-campaigns.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


def product(sector, pipeline='SPOC'):
    prefix = 'mast:TESS/product/' if pipeline == 'SPOC' else 'mast:HLSP/qlp/'
    return dict(target_name='123', sequence_number=sector, provenance_name=pipeline,
                dataURL=prefix + f's{sector}_v01_lc.fits', obsid=sector, t_exptime=120)


class PreparationTests(unittest.TestCase):
    def fixture(self, root):
        t = np.arange(250) * .02
        rows = np.column_stack((t, 1 + t * .01, 1 - t * .002, np.full(250, .001), np.ones(250)))
        folder = root / 'original'; folder.mkdir()
        prepare.write_arrays(folder / 'input-curves.npz', rows)
        prepare.save(folder / 'input-curves.json', {'tic': '123', 'partition': 'tuning', 'state': 'prepared',
            'arrays_sha256': prepare.digest(folder / 'input-curves.npz'),
            'inputs': [{'product': product(1), 'sha256': 'original-fits-sha', 'metadata': {'sector': 1}}]})
        manifest = root / 'original-manifest.json'
        prepare.save(manifest, dict(tic='123', partition='tuning', options={'period_min': .5, 'period_max': 15.,
                     'trend_days': 2., 'mask_known': False}, reference_extraction='original', reference_sectors=[1],
                     extractions=[{'name': 'original', 'prepared': str(folder)}]))
        return rows, manifest

    def execute(self, root, failure=None):
        rows, manifest = self.fixture(root)
        out = root / 'campaigns'
        listing = {'data': [product(1), product(2, 'QLP')], 'paging': {'pagesFiltered': 1}}
        downloaded = out / 'runtime' / 'extra.fits'
        def download(item):
            downloaded.parent.mkdir(parents=True, exist_ok=True)
            downloaded.write_bytes(b'external-fits-fixture')
            return downloaded
        def load(*args):
            if failure:
                raise archive.ArchiveError(failure)
            return dict(time=rows[:, 0] + 20, raw=rows[:, 1], flux=rows[:, 2], error=rows[:, 3],
                        sector=np.full(len(rows), 2), metadata={'sector': 2})
        with patch('app.discovery.archive.observations', return_value=listing), \
             patch('app.discovery.archive.download_product', side_effect=download) as request, \
             patch('app.discovery.science.load_curve', side_effect=load), \
             patch('app.discovery.ledger.sync_files'):
            result = prepare.prepare(manifest, SOURCE, out, minimum_free_bytes=0)
        self.assertEqual(request.call_count, 1)
        self.assertFalse(downloaded.exists())
        return rows, manifest, out, result

    def test_exact_reference_photons_reused_and_completed_evidence_guarded(self):
        with tempfile.TemporaryDirectory() as temporary:
            rows, manifest, out, result = self.execute(Path(temporary))
            self.assertEqual(result['extractions'], 2)
            with np.load(out / 'extractions/reference/input-curves.npz') as data:
                np.testing.assert_array_equal(data['rows'], rows)
            with np.load(out / 'extractions/QLP/input-curves.npz') as data:
                np.testing.assert_array_equal(data['rows'][:, 1:4], rows[:, 1:4])
            with patch('app.discovery.archive.observations') as query:
                self.assertEqual(prepare.prepare(manifest, SOURCE, out)['state'], 'reused')
                query.assert_not_called()
            p = out / 'extractions/QLP/input-curves.npz'
            p.write_bytes(p.read_bytes() + b'corrupt')
            with self.assertRaisesRegex(ValueError, 'Completed preparation evidence changed'):
                prepare.prepare(manifest, SOURCE, out)

    def test_supplemental_quality_loss_is_visible_in_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            _, _, out, result = self.execute(Path(temporary), 'Fewer than 200 usable cadences remain after quality filtering.')
            self.assertEqual(result['input_failures'], 1)
            self.assertEqual(result['extractions'], 1)
            manifest = prepare.read(out / 'search-manifest.json')
            missing = manifest['input_coverage']['extractions'][1]
            self.assertEqual(missing['state'], 'unavailable')
            self.assertEqual(missing['requested_sectors'], [2])
            self.assertEqual(missing['input_failures'][0]['failure_kind'], 'data_quality')

    def test_wrong_target_remains_a_fatal_input_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(archive.ArchiveError, 'does not match'):
                self.execute(Path(temporary), 'The downloaded light curve does not match the requested TIC ID.')
            self.assertFalse((Path(temporary) / 'campaigns/search-manifest.json').exists())


if __name__ == '__main__':
    unittest.main()
