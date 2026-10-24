import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.discovery import archive


def product(sector, source='SPOC', tic='123', version=1):
    return {'target_name': tic, 'sequence_number': sector, 'provenance_name': source,
            'dataURL': f'mast:TESS/product/fixture_s{sector}_v{version}_lc.fits',
            'obsid': sector, 't_exptime': 120, 's_ra': 1., 's_dec': 2.}


class ArchiveSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        environment = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name})
        environment.start()
        self.addCleanup(environment.stop)

    def snapshot(self, products=None):
        with patch.object(archive, 'host_products', return_value=products if products is not None else [product(1)]):
            return archive.host_products_snapshot('123', 'auto')

    def test_snapshot_keeps_every_page_and_same_pipeline_selection(self):
        pages = [{'data': [product(1, 'QLP'), product(1), product(2, version=1)], 'paging': {'pagesFiltered': 2}},
                 {'data': [product(2, version=2), product(3)], 'paging': {'pagesFiltered': 2}}]
        with patch.object(archive, 'observations', side_effect=pages) as fetch:
            snapshot = archive.host_products_snapshot('123', 'auto')
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual([call.kwargs['page'] for call in fetch.call_args_list], [1, 2])
        self.assertEqual(snapshot['products'], [product(1), product(2, version=2), product(3)])
        self.assertEqual(archive.snapshot_host_products(snapshot, '123', 'auto'), snapshot['products'])
        self.assertEqual(snapshot['origin'], archive.MAST)
        self.assertEqual(snapshot['cache_ttl_seconds'], 3600)

    def test_unavailable_or_truncated_listing_cannot_be_labeled_complete(self):
        with patch.object(archive, 'host_products', side_effect=archive.ArchiveError('Unavailable')):
            with self.assertRaises(archive.ArchiveError):
                archive.host_products_snapshot('123')
        with patch.object(archive, 'observations', return_value={'data': [product(1)], 'paging': {'pagesFiltered': 21}}):
            with self.assertRaises(archive.ArchiveError):
                archive.host_products_snapshot('123')

    def test_invalid_stale_foreign_or_mutated_snapshots_require_direct_lookup(self):
        snapshot = self.snapshot()
        self.assertIsNone(archive.snapshot_host_products(snapshot, '124'))
        self.assertIsNone(archive.snapshot_host_products(snapshot, '123', 'QLP'))
        self.assertIsNone(archive.snapshot_host_products(None, '123'))
        for field, value in [('resolved_at', time.time() - 3601),
                             ('resolved_at', time.time() + 61), ('resolved_at', True),
                             ('products', [product(1), product(1)]), ('products', [product(2), product(1)]),
                             ('products', [product(1, tic='124')]), ('origin', 'https://untrusted.test')]:
            with self.subTest(field=field, value=value):
                modified = {**copy.deepcopy(snapshot), field: value}
                # Even self-consistent but foreign, stale, or malformed metadata
                # cannot bypass the ordinary archive selection.
                payload = {key: entry for key, entry in modified.items() if key != 'sha256'}
                modified['sha256'] = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                self.assertIsNone(archive.snapshot_host_products(modified, '123'))
        modified = copy.deepcopy(snapshot)
        modified['products'][0]['dataURL'] = product(2)['dataURL']
        self.assertIsNone(archive.snapshot_host_products(modified, '123'))

    def test_stellar_snapshot_preserves_original_cache_age_and_missing_lookup_fallback(self):
        star = {'radius': .7, 'mass': .8, 'teff': 4200., 'gaia_id': '123456', 'gaia_release': 'Gaia DR2'}
        checked = time.time() - 60
        path = self.base / 'discovery' / 'metadata' / 'stars' / '123.json'
        archive.atomic_json(path, {'schema': 2, 'checked_at': checked, 'star': star})
        with patch.object(archive, 'host_products', return_value=[product(1)]), \
             patch.object(archive, 'star_details', return_value={'123': star}):
            snapshot = archive.host_products_snapshot('123', include_stars=True)
        self.assertEqual(snapshot['stellar']['checked_at'], checked)
        self.assertEqual(archive.snapshot_star_details(snapshot, '123'), star)
        modified = copy.deepcopy(snapshot)
        modified['stellar']['checked_at'] = time.time() - 7 * 86400
        payload = {key: entry for key, entry in modified.items() if key != 'sha256'}
        modified['sha256'] = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertIsNone(archive.snapshot_star_details(modified, '123'), 'Transfer cannot refresh expired stellar properties')
        with patch.object(archive, 'host_products', return_value=[product(1)]), \
             patch.object(archive, 'star_details', side_effect=archive.ArchiveError('TIC unavailable')):
            missing = archive.host_products_snapshot('123', include_stars=True)
        self.assertNotIn('stellar', missing)
        self.assertEqual(archive.snapshot_host_products(missing, '123'), [product(1)])
        self.assertIsNone(archive.snapshot_star_details(missing, '123'))

    def test_process_uses_identical_expansion_and_retains_full_server_evidence(self):
        from app.discovery import process
        available = [{**product(sector), 't_max': 60000 + sector * 30} for sector in range(1, 12)]
        available.append({**product(1751), 't_max': 60065})
        snapshot = self.snapshot(available)
        selected = [product(1, version=2)]
        request = {'targets': ['123'], 'sectors': [1], 'source': 'auto', 'survey': True,
                   'products': selected, 'period_min': .5, 'period_max': 10., 'trend_days': .5, 'mask_known': True}
        searched = []
        def search(curves, known, options, update):
            searched.append([curve['metadata']['sector'] for curve in curves])
            return {'columns': ['time'], 'csv_data': [], 'candidates': []}
        def run(name, metadata):
            directory = self.base / name
            archive.atomic_json(directory / 'job.json', {**request, 'archive_metadata': metadata})
            with patch('app.discovery.process.star_details', return_value={}), \
                 patch('app.discovery.process.host_products', return_value=available) as fallback, \
                 patch('app.discovery.process.prefetch_products', side_effect=lambda rows: [self.base / 'fixture.fits'] * len(rows)), \
                 patch('app.discovery.science.load_curve', side_effect=lambda path, row, tic: {'metadata': {'sector': row['sequence_number']}}), \
                 patch('app.discovery.science.search', side_effect=search), \
                 patch('app.discovery.process.known_signals', return_value={'signals': [], 'checks': []}) as known, \
                 patch('app.discovery.process.write_curve', return_value={}), \
                 patch('app.discovery.reports.build_reports'), patch('app.discovery.process.finish_tce_checks'):
                process.main(directory)
                result = json.loads((directory / 'result-123.json').read_text())
                return result, fallback.call_count, known.call_args.args[1]
        direct, direct_calls, direct_mask = run('direct', None)
        transferred, transferred_calls, transferred_mask = run('transferred', {'123': snapshot})
        self.assertEqual(direct_calls, 1)
        self.assertEqual(transferred_calls, 0, 'A complete valid assignment snapshot avoids local MAST entirely')
        self.assertEqual(searched, [[1, 4, 5, 6, 7, 8, 9, 10, 11]] * 2)
        self.assertEqual(direct_mask, transferred_mask, 'Known-signal checks use the same expanded sectors')
        self.assertEqual(direct['selected_products'], transferred['selected_products'])
        self.assertEqual(transferred['selected_products'][0], selected[0], 'Explicit manifest product still wins')
        coverage = transferred['initial_coverage']['archive_selection']
        self.assertTrue(coverage['expanded'])
        self.assertEqual(coverage['available_sectors'], [*range(1, 12), 1751])
        self.assertEqual(coverage['omitted_sectors'], [2, 3, 1751])
        self.assertEqual(coverage.pop('server_snapshot'), snapshot)
        self.assertEqual(coverage, direct['initial_coverage']['archive_selection'])
        stale = {**snapshot, 'resolved_at': 1}
        _, fallback_calls, _ = run('stale', {'123': stale})
        self.assertEqual(fallback_calls, 1)

    def test_process_uses_transferred_star_without_requesting_unreachable_tic_service(self):
        from app.discovery import process
        star = {'radius': .7, 'mass': .8, 'ra': 1., 'dec': 2.}
        archive.atomic_json(self.base / 'discovery' / 'metadata' / 'stars' / '123.json',
                            {'schema': 2, 'checked_at': time.time(), 'star': star})
        with patch.object(archive, 'host_products', return_value=[product(1)]), \
             patch.object(archive, 'star_details', return_value={'123': star}):
            snapshot = archive.host_products_snapshot('123', include_stars=True)
        directory = self.base / 'stellar-job'
        archive.atomic_json(directory / 'job.json', {'targets': ['123'], 'sectors': [1], 'source': 'auto',
                            'survey': True, 'products': [product(1)], 'period_min': .5, 'period_max': 10.,
                            'trend_days': .5, 'mask_known': True, 'archive_metadata': {'123': snapshot}})
        with patch('app.discovery.process.star_details', side_effect=AssertionError('Local TIC service must not be contacted')), \
             patch('app.discovery.process.host_products', side_effect=AssertionError('Local host listing must not be contacted')), \
             patch('app.discovery.process.prefetch_products', return_value=[self.base / 'fixture.fits']), \
             patch('app.discovery.science.load_curve', return_value={'metadata': {'sector': 1}}), \
             patch('app.discovery.science.search', return_value={'columns': ['time'], 'csv_data': [], 'candidates': []}) as search, \
             patch('app.discovery.process.known_signals', return_value={'signals': [], 'checks': []}), \
             patch('app.discovery.process.write_curve', return_value={}), \
             patch('app.discovery.reports.build_reports'), patch('app.discovery.process.finish_tce_checks'):
            process.main(directory)
        result = json.loads((directory / 'result-123.json').read_text())
        self.assertEqual(search.call_args.args[2]['star'], star)
        self.assertEqual(result['star'], star)
        self.assertEqual(result['initial_coverage']['archive_selection']['server_snapshot'], snapshot)

    def test_actual_search_and_vetting_measurements_match_direct_metadata(self):
        import numpy as np
        from app.discovery import process
        available = [product(1), product(2)]
        snapshot = self.snapshot(available)
        request = {'targets': ['123'], 'sectors': [1], 'source': 'auto', 'survey': True,
                   'products': [product(1)], 'period_min': .5, 'period_max': 6., 'trend_days': .5, 'mask_known': True}
        def curve(path, row, tic):
            sector = row['sequence_number']
            times = np.arange(0, 18, .02) + 20 * (sector - 1)
            flux = 1 + np.random.default_rng(42 + sector).normal(0, .0005, len(times))
            flux[np.abs((times - .6 + 1.6) % 3.2 - 1.6) < .06] -= .006
            return {'time': times, 'raw': flux.copy(), 'flux': flux, 'error': np.full(len(times), .0005),
                    'sector': np.full(len(times), sector),
                    'metadata': {'sector': sector, 'input_cadences': len(times), 'retained_cadences': len(times)}}
        results = []
        for name, metadata in [('direct-science', {}), ('transferred-science', {'123': snapshot})]:
            directory = self.base / name
            archive.atomic_json(directory / 'job.json', {**request, 'archive_metadata': metadata})
            # Replace only archive transport. Both branches execute real BLS,
            # detrending, LEO vetting, and retained-cadence serialization.
            with patch('app.discovery.process.star_details', return_value={}), \
                 patch('app.discovery.process.host_products', return_value=available), \
                 patch('app.discovery.process.prefetch_products', return_value=[self.base / 'fixture.fits'] * 2), \
                 patch('app.discovery.science.load_curve', side_effect=curve), \
                 patch('app.discovery.process.known_signals', return_value={'signals': [], 'checks': []}):
                process.main(directory)
            results.append(json.loads((directory / 'result-123.json').read_text()))
        self.assertTrue(any(abs(candidate['period_days'] - 3.2) < .02 for candidate in results[0]['candidates']))
        self.assertNotIn('report_error', results[0])
        self.assertNotIn('report_error', results[1])
        self.assertEqual(results[0]['candidates'], results[1]['candidates'])
        self.assertEqual(results[0]['selected_products'], results[1]['selected_products'])
        self.assertEqual(results[0]['products'], results[1]['products'])


if __name__ == '__main__':
    unittest.main()
