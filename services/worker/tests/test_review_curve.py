import json
import time
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import review_curve as rc
from app.discovery import second_look as sl
from app.discovery.archive import ArchiveError
from test_second_look import Fixture, row, table, tois

PERIOD, EPOCH, HOURS = 3., 1400.5, 3.


def curve(sector, start, depths=(1500e-6, 1500e-6), secondary=0., noise=200e-6, seed=0):
    """A two-minute SPOC-like sector with box transits; odd and even depths may differ."""
    rng = np.random.default_rng(seed + sector)
    time = np.arange(start, start + 25, 2 / 1440)
    time = time[(time < start + 12) | (time > start + 13)]  # mid-sector downlink gap
    flux = 1 + rng.normal(0, noise, len(time)) + 2e-3 * np.sin(time / 4)  # slow variability to detrend
    phase = (time - EPOCH + PERIOD / 2) % PERIOD - PERIOD / 2
    cycles = np.round((time - EPOCH) / PERIOD).astype(int)
    inside = np.abs(phase) < HOURS / 48
    flux[inside] -= np.where(cycles[inside] % 2 == 1, depths[0], depths[1])
    shifted = (time - EPOCH) % PERIOD - PERIOD / 2
    flux[np.abs(shifted) < HOURS / 48] -= secondary
    return {'time': time, 'flux': flux, 'raw': flux.copy(), 'error': np.full(len(time), noise),
            'sector': np.full(len(time), sector),
            'metadata': {'sector': sector, 'pipeline': 'SPOC', 'cadence_seconds': 120.}}


def products(*sectors):
    return [{'sequence_number': s, 't_min': 58000 + s * 27, 't_max': 58025 + s * 27, 'dataURL': f'mast:TESS/s{s}.fits'} for s in sectors]


class RedNoiseTests(unittest.TestCase):
    def test_white_noise_keeps_beta_near_one_and_red_noise_raises_it(self):
        rng = np.random.default_rng(3)
        time = np.arange(0, 25, 2 / 1440)
        sectors, keep = np.full(len(time), 1), np.ones(len(time), dtype=bool)
        white = 1 + rng.normal(0, 300e-6, len(time))
        self.assertLess(rc.red_noise(time, white, sectors, keep, .125), 1.25)
        red = white + 400e-6 * np.sin(2 * np.pi * time / .4)
        beta = rc.red_noise(time, red, sectors, keep, .125)
        self.assertGreater(beta, 3)
        self.assertEqual(rc.red_noise(time[:20], white[:20], sectors[:20], keep[:20], .125), 1., 'Too little data: no correction')

    def test_significances_are_divided_by_beta(self):
        rng = np.random.default_rng(4)
        quiet = MeasureTests().measure([curve(40, 1390.), curve(41, 1418.)])
        self.assertLess(quiet['measured']['red_noise'], 1.3)
        noisy = [curve(40, 1390.), curve(41, 1418.)]
        for c in noisy:
            c['flux'] = c['flux'] + 500e-6 * np.sin(2 * np.pi * c['time'] / .35)
        loud = MeasureTests().measure(noisy)
        self.assertGreater(loud['measured']['red_noise'], 2)
        self.assertLess(loud['measured']['snr'], quiet['measured']['snr'])


class ChooseTests(unittest.TestCase):
    def test_sectors_with_predicted_transits_come_first(self):
        listed = products(*range(1, 13))
        epoch = 58000 + 2 * 27 + 10 - 56999.5  # one transit in sector 2, period 270 d: sectors 2, 12
        chosen = rc.choose(listed, 270., epoch, .2, __import__('app.discovery.archive', fromlist=['x']).recent_products)
        numbers = [p['sequence_number'] for p in chosen]
        self.assertEqual(len(numbers), rc.SECTORS)
        self.assertIn(2, numbers)
        self.assertIn(12, numbers)
        self.assertEqual(numbers, sorted(numbers))
        self.assertEqual(set(numbers) - {2, 12}, {8, 9, 10, 11}, 'Remaining slots use the most recent sectors')
        short = rc.choose(listed, 1., epoch, .1, __import__('app.discovery.archive', fromlist=['x']).recent_products)
        self.assertEqual([p['sequence_number'] for p in short], list(range(7, 13)))


class MeasureTests(unittest.TestCase):
    def measure(self, curves, item=None):
        loaded = {c['metadata']['sector']: c for c in curves}
        with patch('app.discovery.archive.prefetch_products', lambda chosen: [p['sequence_number'] for p in chosen]), \
                patch('app.discovery.science.load_curve', lambda path, product, tic: loaded[path]):
            return rc.measure(item or {'tic': '1', 'period_days': PERIOD, 'epoch_btjd': EPOCH, 'duration_hours': HOURS},
                              products(*loaded))

    def test_fold_measures_the_published_ephemeris_without_fitting(self):
        result = self.measure([curve(40, 1390.), curve(41, 1418.)])
        measured = result['measured']
        self.assertAlmostEqual(measured['depth_ppm'], 1500, delta=4 * measured['depth_error_ppm'])
        self.assertLess(measured['odd_even_sigma'], 3)
        self.assertLess(measured['secondary_sigma'], 3)
        self.assertEqual(result['ephemeris'], {'period_days': PERIOD, 'epoch_btjd': EPOCH, 'duration_hours': HOURS, 'duration_assumed': False})
        deepest = min(result['transit']['bins'], key=lambda b: b[1])
        self.assertLess(abs(deepest[0]), HOURS / 2, 'The dip is centred on SPOC\'s epoch')
        self.assertLessEqual(len(result['transit']['points']), rc.POINTS)
        self.assertTrue(all(abs(p[0]) <= 3 * HOURS for p in result['transit']['points']))
        self.assertEqual([s['sector'] for s in result['sectors']], [40, 41])
        json.dumps(result, allow_nan=False)

    def test_only_transits_with_measurements_are_marked(self):
        result = self.measure([curve(40, 1390.)])
        (sector,) = result['timeline']
        marks = sector['transits']
        self.assertEqual(sector['sector'], 40)
        self.assertEqual(len(marks), 8, '25 days at a 3-day period, less the transit inside the downlink gap')
        for mark in marks:
            self.assertFalse(1402 < mark < 1403, 'The downlink gap has no measurements')
            self.assertAlmostEqual((mark - EPOCH) / PERIOD, round((mark - EPOCH) / PERIOD), places=6)
        self.assertLessEqual(len(sector['points']), rc.TIMELINE_POINTS + 10)
        two = self.measure([curve(40, 1390.), curve(41, 1418.)])['timeline']
        self.assertEqual([s['sector'] for s in two], [40, 41])
        self.assertTrue(all(1390 <= m <= 1415 for m in two[0]['transits']) and all(m >= 1418 for m in two[1]['transits']))

    def test_binary_signatures_show_in_the_numbers(self):
        alternating = self.measure([curve(40, 1390., depths=(4000e-6, 0.)), curve(41, 1418., depths=(4000e-6, 0.))])
        self.assertGreater(alternating['measured']['odd_even_sigma'], 5)
        self.assertLess(min(b[1] for b in alternating['odd']), min(b[1] for b in alternating['even']))
        eclipsing = self.measure([curve(40, 1390., secondary=1000e-6), curve(41, 1418., secondary=1000e-6)])
        self.assertGreater(eclipsing['measured']['secondary_sigma'], 5)

    def test_missing_duration_is_reported_as_assumed(self):
        result = self.measure([curve(40, 1390.)], {'tic': '1', 'period_days': PERIOD, 'epoch_btjd': EPOCH, 'duration_hours': None})
        self.assertTrue(result['ephemeris']['duration_assumed'])
        with self.assertRaisesRegex(ValueError, 'period'):
            self.measure([curve(40, 1390.)], {'tic': '1', 'period_days': None, 'epoch_btjd': EPOCH, 'duration_hours': HOURS})

    def test_unusable_sectors_are_listed_not_hidden(self):
        good = curve(41, 1418.)
        def load(path, product, tic):
            if path == 40:
                raise ArchiveError('Fewer than 200 usable cadences remain after quality filtering.')
            return good
        with patch('app.discovery.archive.prefetch_products', lambda chosen: [p['sequence_number'] for p in chosen]), \
                patch('app.discovery.science.load_curve', load):
            result = rc.measure({'tic': '1', 'period_days': PERIOD, 'epoch_btjd': EPOCH, 'duration_hours': HOURS}, products(40, 41))
        self.assertEqual([s['sector'] for s in result['sectors']], [41])
        self.assertEqual(result['skipped'][0]['sector'], 40)
        with self.assertRaisesRegex(ArchiveError, 'No public'):
            rc.measure({'tic': '1', 'period_days': PERIOD, 'epoch_btjd': EPOCH, 'duration_hours': HOURS}, [])


class BackgroundTests(Fixture):
    def setUp(self):
        super().setUp()
        lookup = patch.object(rc, 'variables', return_value={'status': 'checked', 'variables': [], 'failures': []})
        lookup.start()
        self.addCleanup(lookup.stop)

    def wait(self, identifier):
        for _ in range(200):
            result = rc.get(self.owner, identifier)
            if result['state'] in {'ready', 'failed'}:
                return result
            time.sleep(.02)
        self.fail('The curve never finished')

    def test_builds_once_in_the_background_then_serves_the_saved_curve(self):
        target = self.items()[0]
        calls = []
        def measure(item, products=None):
            calls.append(item['id'])
            time.sleep(.05)
            return {'measured': {'depth_ppm': 1}}
        with patch.object(rc, 'measure', measure):
            self.assertEqual(rc.get(self.owner, target['id'])['state'], 'building')
            self.assertEqual(rc.get(self.owner, target['id'])['state'], 'building', 'A second request joins the running build')
            ready = self.wait(target['id'])
        self.assertEqual(calls, [target['id']])
        self.assertEqual((ready['state'], ready['measured'], ready['signal']), ('ready', {'depth_ppm': 1}, target['id']))
        with patch.object(rc, 'measure', side_effect=AssertionError('rebuilt')):
            self.assertEqual(rc.get(self.owner, target['id'])['state'], 'ready')

    def test_survey_signals_use_their_own_measured_ephemeris(self):
        import tempfile
        from pathlib import Path
        folder = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (folder / 'result-123.json').write_text(json.dumps({'tic': 123, 'candidates': [
            {'rank': 1, 'period_days': 3.5, 'epoch_btjd': 1401.25, 'duration_hours': 2.5},
            {'rank': 2, 'period_days': 7., 'epoch_btjd': 1402., 'duration_hours': 4.}]}))
        class Manager:
            def read(self, owner, job): return {'id': 'job-1'}
            def directory(self, owner, job, restore=True):
                assert not restore, 'Reading a result never expands cold evidence'
                return folder
        with patch.object(rc, '_cached', side_effect=lambda item: item):
            item = rc.survey(Manager(), self.owner, 'job-1', 2)
            with self.assertRaises(FileNotFoundError):
                rc.survey(Manager(), self.owner, 'job-1', 3)
        self.assertEqual(item, {'id': 'survey-job-1-2', 'tic': '123', 'period_days': 7., 'epoch_btjd': 1402., 'duration_hours': 4.})

    def test_failures_are_shown_then_retried_later(self):
        target = self.items()[0]
        with patch.object(rc, 'measure', side_effect=ArchiveError('MAST is unavailable.')):
            rc.get(self.owner, target['id'])
            failed = self.wait(target['id'])
        self.assertEqual((failed['state'], failed['error']), ('failed', 'MAST is unavailable.'))
        with patch.object(rc, 'measure', side_effect=RuntimeError('bug')):
            saved = json.loads(rc._path(target['id']).read_text())
            saved['built_at'] = time.time() - rc.RETRY_SECONDS - 1
            rc._path(target['id']).write_text(json.dumps(saved))
            rc.get(self.owner, target['id'])
            crashed = self.wait(target['id'])
        self.assertEqual(crashed['state'], 'failed')
        self.assertNotIn('bug', crashed['error'], 'Internal errors are not shown to reviewers')
        with self.assertRaises(FileNotFoundError):
            rc.get(self.owner, '00000000-0000-4000-8000-000000000000')

    def test_pending_builds_are_bounded(self):
        many = [row(300 + i, 1, 3. + i * .01) for i in range(rc.PENDING + 2)]
        sl.build([('run-a', table(many))], tois([]), sl.folder() / 'signals.sqlite3')
        release = __import__('threading').Event()
        with patch.object(rc, 'measure', lambda item, products=None: release.wait(5) and {}):
            states = [rc.get(self.owner, item['id'])['state'] for item in self.items()[:rc.PENDING + 2]]
            release.set()
        self.assertEqual(states.count('queued'), 2)
        time.sleep(.2)


class TrimTests(unittest.TestCase):
    def test_only_the_newest_curves_are_kept(self):
        import os, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder, patch.object(rc, 'KEEP', 3):
            for index in range(5):
                path = Path(folder) / f'{index}.json'
                path.write_text('{}')
                os.utime(path, (1000 + index, 1000 + index))
            rc._trim(Path(folder))
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ['2.json', '3.json', '4.json'])


class CursorTests(Fixture):
    def test_after_continues_past_a_signal_even_when_earlier_ones_are_decided(self):
        queue = [i['id'] for i in self.items()]
        sl.decide(None, self.owner, queue[0], 'dismiss', 'systematics')
        self.assertEqual([i['id'] for i in self.items(after=queue[1])], queue[2:])
        self.assertEqual([i['id'] for i in self.items(after=queue[0])], queue[1:], 'A decided cursor still marks its place')
        self.assertEqual([i['id'] for i in self.items(after='00000000-0000-4000-8000-000000000000')], queue[1:],
                         'An unknown cursor starts from the beginning')


class VariableTests(Fixture):
    def test_catalogued_variables_come_from_the_investigation_checks(self):
        item = {'id': 'x', 'tic': '123', 'period_days': 2.45}
        found = {'status': 'checked', 'variables': [{'catalog': 'VSX', 'name': 'V690 Pup', 'type': 'EA', 'period_ratio': 1, 'binary': True}], 'failures': []}
        with patch.object(sl, 'positions', return_value={'123': [122.59, -35.77]}), \
                patch('app.discovery.archive_checks.known_variables', return_value=found) as known:
            self.assertEqual(rc.variables(item), found)
        self.assertEqual(known.call_args.args[:2], ({'ra': 122.59, 'dec': -35.77}, 2.45))
        with patch.object(sl, 'positions', return_value={'123': None}):
            self.assertEqual(rc.variables(item)['status'], 'unavailable', 'No TIC position: nothing to look up')
        with patch.object(sl, 'positions', side_effect=ArchiveError('MAST is down')):
            self.assertEqual(rc.variables(item)['failures'][0]['error'], 'MAST is down', 'An outage is reported, not raised')


if __name__ == '__main__':
    unittest.main()
