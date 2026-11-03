"""Previously reported signals stay out; new events around the same host survive."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app.discovery import hunt, reported_signals as reports


class ReportedSignalsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict('os.environ', {'EXOPLANET_WORLD_WORK_ROOT': self.tmp.name})
        self.env.start(); self.addCleanup(self.env.stop)

    def index(self, rows=(), complete=True):
        return reports.CatalogIndex({'rows': list(rows), 'complete': complete, 'checks': []})

    def save(self, dip, **extra):
        hunt.save({'version': hunt.VERSION, 'tic': dip['tic'], 'campaign': dip['campaign'], 'state': 'done',
            'checked_at': 1., 'star': {'ra': 300.33238, 'dec': 44.986143, 'tmag': 12.9},
            'sectors': [82], 'dips': [dip], 'groups': [], **extra})

    def dip(self, **changes):
        return {'id': 'signal', 'tic': '239289191', 'campaign': 'systems', 'mid_btjd': 3537.5872022,
                'period_days': None, 'duration_hours': 4.5, 'depth_ppm': 18989., 'snr': 30., 'flags': [],
                'category': 2, 'grouped': None, 'group_id': None, 'sector': 82, **changes}

    def test_kepler_1518_false_positive_matches_in_position_period_and_time(self):
        reference = {'source': 'Kepler KOI', 'name': 'KOI-3741.01', 'disposition': 'FALSE POSITIVE',
            'period': 2.617280959, 'epoch': 132.391963 + 2454833, 'duration_hours': 9.661,
            'time_reference': 'BJD_TDB', 'ra': 300.33237, 'dec': 44.986141}
        dip = self.dip(period_days=2.61725274255, group_id='train', grouped='train', category=0)
        self.save(dip, groups=[{'id': 'train', 'best_period_days': dip['period_days'], 'best_transits': 2, 'members':
            [dip['mid_btjd'] - 3 * dip['period_days'], dip['mid_btjd']], 'known': []}])
        answer = reports.assess(dip, self.index([reference]))
        self.assertEqual(answer['status'], 'known')
        self.assertEqual(answer['matches'][0]['name'], 'KOI-3741.01')
        self.assertEqual(answer['matches'][0]['disposition'], 'FALSE POSITIVE')
        self.assertEqual(reports.assess(dip, self.index([{**reference, 'ra': 301.}]))['status'], 'unmatched', 'A nearby field is not the same host')

    def test_new_signal_around_a_binary_or_planet_host_is_not_hidden_by_host_identity(self):
        references = [{'tic': '239289191', 'source': 'TESS eclipsing binaries', 'name': 'Primary eclipse',
            'period': 3.5, 'epoch': 2459000., 'duration_hours': 2., 'time_reference': 'BJD'}]
        dip = self.dip(mid_btjd=2001.2, period_days=17.37)
        self.save(dip)
        self.assertEqual(reports.assess(dip, self.index(references))['status'], 'unmatched')
        self.assertFalse(self.index(references).period_association(dip['tic'], dip['period_days']))
        self.assertEqual(reports.assess({**dip, 'period_days': None}, self.index(references))['status'], 'unmatched')
        self.assertEqual(reports.assess({**dip, 'mid_btjd': 2000., 'period_days': None}, self.index(references))['status'], 'known', 'An actual eclipse stays excluded')

    def test_equal_periods_with_different_event_times_are_not_declared_the_same_signal(self):
        dip = self.dip(mid_btjd=2001., period_days=10., duration_hours=2.)
        self.save(dip, groups=[{'id': 'g', 'members': [2001., 2011.], 'known': []}])
        dip['group_id'] = 'g'
        ref = {'tic': dip['tic'], 'source': 'TOI', 'name': 'TOI 1.01', 'period': 10.,
               'epoch': 2459005., 'duration_hours': 2.}
        self.assertEqual(reports.assess(dip, self.index([ref]))['status'], 'unmatched')

    def test_catalog_outage_never_establishes_absence_but_retained_matches_still_exclude(self):
        dip = self.dip()
        self.save(dip)
        self.assertEqual(reports.assess(dip, self.index(complete=False))['status'], 'incomplete')
        ref = {'tic': dip['tic'], 'source': 'TOI', 'name': 'TOI 1.01', 'period': 3.,
               'epoch': dip['mid_btjd'] + 2457000, 'duration_hours': 4.}
        self.assertEqual(reports.assess(dip, self.index([ref], complete=False))['status'], 'known')
        self.assertEqual(reports.assess({**dip, 'flags': ['known-period']}, self.index(complete=False))['status'], 'known')

    def test_failed_required_catalogs_are_reported_without_claiming_complete_coverage(self):
        index = reports.CatalogIndex({'rows': [], 'complete': False, 'checks': [
            {'source': 'TOI', 'status': 'checked'},
            {'source': 'TESS eclipsing binaries', 'status': 'unavailable'},
            {'source': 'Published candidates', 'status': 'unavailable', 'optional': True}]})
        self.assertEqual(reports.unavailable(index), ['TESS eclipsing binaries'])
        self.assertFalse(index.checked('123'))

    def test_missing_epoch_is_an_unfinished_association_not_a_new_signal(self):
        dip = self.dip(period_days=10.)
        self.save(dip)
        ref = {'tic': dip['tic'], 'source': 'CTOI', 'name': 'CTOI 1.01', 'period': 10., 'epoch': None}
        self.assertEqual(reports.assess(dip, self.index([ref]))['status'], 'incomplete')

    def test_known_rows_are_removed_before_counts_and_pagination_without_changing_evidence(self):
        def result(tic, dip):
            return {'version': hunt.VERSION, 'tic': tic, 'campaign': 'systems', 'state': 'done', 'checked_at': 1.,
                    'star': {'tmag': 11.}, 'sectors': [1], 'groups': [], 'dips': [dip]}
        for i in range(55):
            hunt.save(result(str(100+i), self.dip(id=f'known-{i}', tic=str(100+i), flags=['known-period'], snr=100-i)))
        fresh = self.dip(id='new', tic='999', snr=8.)
        hunt.save(result('999', fresh))
        path = hunt.folder() / 'stars' / 'systems' / '999.json.gz'
        original = path.read_bytes()
        with patch.object(reports, 'snapshot', return_value={'rows': [], 'checks': [], 'complete': True}):
            page = hunt.listing('viewer', novel=True)
            self.assertEqual([row['id'] for row in page['items']], ['new'])
            self.assertEqual((page['total'], page['previously_reported'], page['has_more']), (1, 55, False))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(hunt.listing('viewer', novel=False)['total'], 56, 'Saved history is still accessible')

    def test_legacy_catalogs_include_rejected_koi_and_k2_candidates_with_correct_epoch_units(self):
        koi = [{'kepoi_name': 'K03741.01', 'koi_disposition': 'FALSE POSITIVE', 'koi_period': 2.617280959,
                'koi_time0bk': 132.391963, 'koi_duration': 9.661, 'ra': 300.33237, 'dec': 44.986141}]
        k2 = [{'epic_candname': 'EPIC 1.01', 'tic_id': 'TIC 123', 'disposition': 'FALSE POSITIVE',
               'pl_orbper': 8., 'pl_tranmid': 2459000., 'pl_trandur': 2. / 24}]
        with patch.object(reports.archive, 'request_bytes', side_effect=[json.dumps(koi).encode(), json.dumps(k2).encode()]):
            first, second = reports.legacy_catalog('Kepler KOI'), reports.legacy_catalog('K2')
        self.assertEqual(first['rows'][0]['epoch'], 2454965.391963)
        self.assertEqual(first['rows'][0]['name'], 'KOI-3741.01')
        self.assertEqual(second['rows'][0]['tic'], '123')
        self.assertEqual(second['rows'][0]['disposition'], 'FALSE POSITIVE')
        self.assertEqual(second['rows'][0]['duration_hours'], 2.)

    def test_stale_snapshots_preserve_positive_matches_without_claiming_complete_coverage(self):
        data = {'rows': [{'tic': '1', 'period': 3., 'source': 'CTOI'}], 'checks': [],
                'complete': True, 'checked_at': time.time() - 21601}
        reports.archive.atomic_json(reports._path(), data)
        saved = reports._path().read_bytes()
        result = reports.snapshot(start=False)
        self.assertFalse(result['complete'])
        self.assertEqual(result['rows'], data['rows'])
        self.assertEqual(reports._path().read_bytes(), saved)

    def test_concurrent_viewers_start_one_background_catalog_refresh(self):
        entered, release = threading.Event(), threading.Event()
        def refresh(): entered.set(); release.wait(2)
        with patch.object(reports, '_thread', None), patch.object(reports, '_attempted', 0), patch.object(reports, '_refresh', side_effect=refresh) as update:
            try:
                self.assertFalse(reports.snapshot()['complete'])
                self.assertTrue(entered.wait(1))
                for _ in range(8): reports.snapshot()
                update.assert_called_once()
            finally:
                release.set()
                reports._thread.join(2)

    def test_main_reports_filter_known_results_before_totals_but_keep_new_binary_signals(self):
        from app.discovery import investigations
        base = {'tic': '1', 'updated_at': 1., 'state': 'ready', 'science_state': 'supported',
                'catalog_class': 'unmatched', 'period_days': 17.37}
        rows = [{**base, 'id': 'new', 'binary_catalog': {'period_days': 3.5}},
                {**base, 'id': 'known', 'state': 'reported', 'catalog_class': 'confirmed'},
                {**base, 'id': 'candidate', 'catalog_class': 'unresolved', 'catalog_match': {'name': 'TOI 1.01'}}]
        data = {'rows': [{'tic': '1', 'source': 'TESS eclipsing binaries', 'period': 3.5}], 'complete': True}
        with patch.object(reports, 'snapshot', return_value=data), patch.object(investigations, 'visible', return_value=rows), \
                patch.object(investigations, 'removal_path', return_value=Path(self.tmp.name) / 'missing'), \
                patch.object(investigations, 'requested', return_value=False), patch.object(investigations, 'queue_positions', return_value={}), \
                patch.object(investigations, 'public_record', side_effect=lambda manager, owner, row: row), \
                patch('app.discovery.survey.enabled', return_value=True):
            page = investigations.listing(None, 'viewer', novel=True)
        self.assertEqual([row['id'] for row in page['items']], ['new'])
        self.assertEqual((page['total'], page['counts']['ready'], page['scopes']['automatic']), (1, 1, 1))


if __name__ == '__main__':
    unittest.main()
