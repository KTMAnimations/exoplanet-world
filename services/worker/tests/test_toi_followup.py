import math
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import toi_followup as fu
from app.discovery.archive import ArchiveError

HEADER = ('toi,tid,tfopwg_disp,pl_tranmid,pl_tranmiderr1,pl_tranmiderr2,pl_orbper,pl_orbpererr1,pl_orbpererr2,'
          'pl_trandurh,pl_trandep,st_tmag,st_rad,st_logg,pl_rade,ra,dec,rowupdate')
NOW = 2461340.0


def csv(*rows):
    return '\n'.join([HEADER, *rows]).encode()


def toi(name, epoch=2459000.5, epoch_err=.001, period=5., period_err=1e-5, hours=3., depth=5000., tmag=11.5):
    return f'"{name}",{100 + int(float(name))},"PC",{epoch},{epoch_err},-{epoch_err},{period},{period_err},-{period_err},{hours},{depth},{tmag},1.0,4.44,4.0,120.0,-30.0,"2026-01-01"'


class CatalogTests(unittest.TestCase):
    def rows(self, *lines):
        return fu.parse(csv(*lines))

    def test_parse_keeps_unknown_errors_unknown(self):
        (row,) = self.rows('"1.01",5,"PC",2459000.5,,,5.0,0,0,3,5000,11,1,4.4,3,10,20,""')
        self.assertIsNone(row['epoch_error_days'])
        self.assertIsNone(row['period_error_days'], 'A zero error is a placeholder, not perfect timing')
        self.assertEqual(row['tic'], '5')
        with self.assertRaises(ArchiveError):
            fu.parse(HEADER.encode())

    def test_lost_timing_uses_half_the_duration(self):
        cycles = math.ceil((NOW - 2459000.5) / 5.)
        # σ = n σ_P at the next transit; 3 h duration → threshold 1.5 h.
        fresh = toi('10.01', period_err=1.4 / 24 / cycles)
        stale = toi('11.01', period_err=1.6 / 24 / cycles)
        unknown = '"12.01",112,"PC",2459000.5,,,5.0,,,3,5000,11,1,4.4,3,10,20,""'
        found = fu.lost(self.rows(fresh, stale, unknown), NOW)
        self.assertEqual([row['toi'] for row, _, _ in found], ['11.01'], 'Missing errors never produce a timing claim')
        row, mids, sigma = found[0]
        self.assertGreater(mids[0], NOW)
        self.assertLess(mids[0] - NOW, 5.)
        self.assertTrue(np.all(np.diff(sigma) > 0), 'Uncertainty grows with each later transit')

    def test_shortest_observing_window_comes_first(self):
        cycles = math.ceil((NOW - 2459000.5) / 5.)
        wide = toi('20.01', period_err=6 / 24 / cycles)
        narrow = toi('21.01', period_err=2 / 24 / cycles)
        self.assertEqual([r['toi'] for r, _, _ in fu.lost(self.rows(wide, narrow), NOW)], ['21.01', '20.01'])

    def test_listing_filters_by_telescope_reach_and_pages(self):
        cycles = math.ceil((NOW - 2459000.5) / 5.)
        rows = [toi(f'{30 + i}.01', period_err=3 / 24 / cycles, depth=12000 if i % 2 else 4000, tmag=11.) for i in range(60)]
        rows.append(toi('99.01', period=700., depth=9000))
        with patch.object(fu, 'catalog', return_value={'checked_at': 1., 'rows': self.rows(*rows)}):
            small = fu.listing('lost', '6in', moment=NOW)
            medium = fu.listing('lost', '40cm', moment=NOW)
            second = fu.listing('lost', '40cm', 2, moment=NOW)
            gaps = fu.listing('gaps', 'all', moment=NOW)
            with self.assertRaises(ValueError):
                fu.listing('lost', 'giant', moment=NOW)
        self.assertEqual(small['matching'], 30)
        self.assertEqual((len(medium['items']), medium['has_more'], len(second['items'])), (50, True, 10))
        self.assertEqual(medium['counts'], {'lost': 60, 'gaps': 1})
        self.assertEqual([i['toi'] for i in gaps['items']], ['99.01'])
        item = medium['items'][0]
        self.assertAlmostEqual(item['window_hours'], 3 + 2 * item['timing_sigma_hours'])
        self.assertRegex(item['next'][0]['mid_utc'], r'^\d{4}-\d\d-\d\dT\d\d:\d\dZ$')
        self.assertIn('exofop', item['links'])

    def test_ground_counts_mark_tois_without_follow_up(self):
        counts = fu.ground_counts(b'TIC ID,TOI,Time Series Observations\n1,40.01,0\n2,41.01,3\n3,42.01,\n')
        self.assertEqual(counts, {'40.01': 0, '41.01': 3})
        cycles = math.ceil((NOW - 2459000.5) / 5.)
        rows = self.rows(*(toi(f'{40 + i}.01', period_err=3 / 24 / cycles) for i in range(3)))
        with patch.object(fu, 'catalog', return_value={'checked_at': 1., 'rows': rows, 'ground': counts}):
            every = fu.listing('lost', 'all', moment=NOW)
            fresh = fu.listing('lost', 'all', moment=NOW, unobserved=True)
        self.assertEqual({i['toi']: i['ground_series'] for i in every['items']}, {'40.01': 0, '41.01': 3, '42.01': None})
        self.assertEqual([i['toi'] for i in fresh['items']], ['40.01'], 'Unknown counts are not shown as unobserved')

    def test_exofop_counts_refresh_in_the_background_and_back_off(self):
        import json as jsonlib, threading
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {'EXORELAY_WORK_ROOT': folder}), \
                patch.object(fu, '_ground_failed', 0.), patch.object(fu, '_ground_thread', None):
            release, calls = threading.Event(), []
            def slow(url, **kwargs):
                calls.append(url)
                release.wait(5)
                return b'TIC ID,TOI,Time Series Observations\n1,40.01,2\n'
            with patch.object(fu, 'request_bytes', slow):
                self.assertEqual(fu.ground(), {}, 'A listing never waits on ExoFOP')
                self.assertEqual(fu.ground(), {}, 'A running refresh is not started twice')
                release.set(); fu._ground_thread.join(5)
            self.assertEqual(len(calls), 1)
            self.assertEqual(fu.ground(), {'40.01': 2})
            path = fu.root() / 'toi-followup' / 'exofop-counts.json'
            saved = jsonlib.loads(path.read_text()); saved['checked_at'] = 0; path.write_text(jsonlib.dumps(saved))
            with patch.object(fu, 'request_bytes', side_effect=ArchiveError('ExoFOP unavailable.')) as failing:
                self.assertEqual(fu.ground(), {'40.01': 2}, 'A stale copy is still shown while refreshing')
                fu._ground_thread.join(5)
                fu.ground()
            self.assertEqual(failing.call_count, 1, 'No retry within the hour after a failure')

    def test_utc_removes_light_travel_time(self):
        from astropy.time import Time
        (when,) = fu.utc([NOW], 120., -30.)
        difference = (NOW - Time(when.rstrip('Z'), format='isot', scale='utc').jd) * 86400
        self.assertLess(abs(difference - 69.2), 8.4 * 60 + 60, 'Within the barycentric correction plus the minute shown')

    def test_circular_duration_matches_the_sun_and_earth(self):
        hours = fu.circular_duration(365.25, 1.0, 4.438, 84)
        self.assertAlmostEqual(hours, 13.0, delta=.3)
        self.assertIsNone(fu.circular_duration(365.25, None, 4.4, 84))


def sector(start, length, epoch, period, depth, rng, cadence=10 / 1440):
    time = np.arange(start, start + length, cadence)
    flux = 1 + rng.normal(0, 300e-6, len(time))
    phase = (time - epoch + period / 2) % period - period / 2
    flux[np.abs(phase) < 4 / 48] -= depth
    return time, flux


class PeriodTests(unittest.TestCase):
    def check(self, spans, epoch=1500., true=50., gap=400., depth=8000e-6):
        rng = np.random.default_rng(1)
        curves = {}
        for index, (start, length) in enumerate(spans):
            time, flux = sector(start, length, epoch, true, depth, rng)
            curves[index + 1] = {'time': time, 'flux': flux, 'raw': flux, 'error': np.full(len(time), 300e-6),
                                 'sector': np.full(len(time), index + 1), 'metadata': {'sector': index + 1}}
        products = [{'sequence_number': n, 't_max': 60000 + n} for n in curves]
        row = {'toi': '500.01', 'tic': '1', 'period_days': gap, 'epoch_bjd': epoch + 2457000, 'epoch_error_days': .001,
               'period_error_days': .002, 'duration_hours': 4., 'depth_ppm': depth * 1e6, 'star_radius': 1., 'star_logg': 4.44,
               'ra': 10., 'dec': 20.}
        with patch('app.discovery.archive.prefetch_products', lambda chosen: [p['sequence_number'] for p in chosen]), \
                patch('app.discovery.science.load_curve', lambda path, product, tic: curves[path]), \
                patch.object(fu, 'now_bjd', return_value=NOW):
            return fu.check(row, products)

    def test_absent_transits_rule_periods_out_and_the_true_period_survives(self):
        # Sectors around both catalog transits, and four between them; one holds a 50-day transit.
        result = self.check([(1490, 25), (1555, 25), (1640, 25), (1700, 25), (1760, 25), (1890, 25)])
        remaining = {alias['n']: alias for alias in result['remaining']}
        self.assertIn(8, remaining, 'The true 50-day period is never ruled out')
        self.assertGreaterEqual(remaining[8]['transits_seen'], 1)
        for n in (3, 5, 6, 7, 9, 10, 16):
            self.assertNotIn(n, remaining, f'gap/{n} predicts a covered transit that is absent')
        self.assertGreater(result['excluded'], 100)
        self.assertEqual(len(result['catalog_transits']), 2)
        self.assertAlmostEqual(result['catalog_transits'][0]['depth_ppm'], 8000, delta=600)
        self.assertEqual(len(remaining[8]['next']), 2)
        self.assertGreater(remaining[8]['next'][0]['mid_bjd_tdb'], NOW)

    def test_uncovered_periods_stay_possible(self):
        result = self.check([(1490, 25), (1890, 25)])
        self.assertIn(2, {alias['n'] for alias in result['remaining']}, 'No data at gap/2 predictions: not ruled out')

    def test_missing_depth_or_data_is_reported(self):
        with self.assertRaisesRegex(ArchiveError, 'No public'):
            fu.check({'toi': '1.01', 'tic': '1', 'period_days': 400., 'epoch_bjd': 2458500., 'duration_hours': 4., 'depth_ppm': 5000.,
                      'epoch_error_days': .001, 'period_error_days': .001, 'star_radius': 1., 'star_logg': 4.4, 'ra': 1., 'dec': 1.}, [])
        with self.assertRaisesRegex(ValueError, 'depth'):
            fu.check({'toi': '1.01', 'tic': '1', 'period_days': 400., 'epoch_bjd': 2458500., 'duration_hours': 4., 'depth_ppm': None}, [])


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        rows = fu.parse(csv(toi('600.01', period=900.), toi('601.01')))
        self.catalog = patch.object(fu, 'catalog', return_value={'checked_at': 1., 'rows': rows})
        self.catalog.start()

    def tearDown(self):
        self.catalog.stop(); self.env.stop(); self.tmp.cleanup()

    def wait(self, name):
        for _ in range(200):
            result = fu.periods(name)
            if result['state'] != 'building':
                return result
            time.sleep(.02)
        self.fail('never finished')

    def test_checks_run_once_and_only_for_two_transit_tois(self):
        calls = []
        with patch.object(fu, 'check', lambda row: calls.append(row['toi']) or {'excluded': 3, 'remaining': []}):
            self.assertEqual(fu.periods('600.01')['state'], 'building')
            ready = self.wait('600.01')
            self.assertEqual(fu.periods('600.01')['excluded'], 3)
        self.assertEqual((ready['state'], calls), ('ready', ['600.01']))
        with self.assertRaises(FileNotFoundError):
            fu.periods('601.01')
        with self.assertRaises(FileNotFoundError):
            fu.periods('999.01')

    def test_failures_are_shown(self):
        with patch.object(fu, 'check', side_effect=ArchiveError('MAST is unavailable.')):
            fu.periods('600.01')
            failed = self.wait('600.01')
        self.assertEqual((failed['state'], failed['error']), ('failed', 'MAST is unavailable.'))



class ApiTests(unittest.TestCase):
    setUp, tearDown, wait = BackgroundTests.setUp, BackgroundTests.tearDown, BackgroundTests.wait

    def test_routes_validate_inputs(self):
        from uuid import uuid4
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.discovery.api import router
        from app.discovery.manager import DiscoveryManager
        app = FastAPI(); app.include_router(router(DiscoveryManager(), lambda: None))
        client, base = TestClient(app), f'/discovery/{uuid4()}/toi-followup'
        with patch.object(fu, 'now_bjd', return_value=NOW):
            listing = client.get(base, params={'view': 'gaps', 'reach': 'all'})
        self.assertEqual(listing.status_code, 200)
        self.assertEqual([i['toi'] for i in listing.json()['items']], ['600.01'])
        self.assertEqual(client.get(base, params={'reach': 'giant'}).status_code, 422)
        self.assertEqual(client.get(base, params={'view': 'all'}).status_code, 422)
        self.assertEqual(client.get(f'{base}/1812/periods').status_code, 422)
        self.assertEqual(client.get(f'{base}/601.01/periods').status_code, 404, 'Only two-transit TOIs are checked')
        with patch.object(fu, 'check', return_value={'excluded': 0, 'remaining': []}):
            self.assertEqual(client.get(f'{base}/600.01/periods').json()['state'], 'building')
            self.wait('600.01')


if __name__ == '__main__':
    unittest.main()
