import json
import math
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import hunt


def sector(number, start, length=25., cadence=2 / 1440, noise=400e-6, seed=0):
    rng = np.random.default_rng(seed + number)
    t = np.arange(start, start + length, cadence)
    t = t[(t < start + 12) | (t > start + 13)]  # orbit downlink gap
    flux = 1 + rng.normal(0, noise, len(t)) + 1.5e-3 * np.sin(t / 3.)  # slow variability
    return t, flux, np.full(len(t), number)


def stitched(*sectors):
    parts = [sector(n, start) for n, start in sectors]
    t, f, s = (np.concatenate([p[i] for p in parts]) for i in range(3))
    return t, f, f.copy(), s


def box(t, mid, hours, depth):
    return np.where(np.abs(t - mid) < hours / 48, 1 - depth, 1.)


class SearchTests(unittest.TestCase):
    def test_a_single_dip_is_found_at_its_time_with_its_depth(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1030.))
        model = box(t, 1005.3, 6., 3000e-6)
        result = hunt.analyze(t, f * model, raw * model, s)
        best = max(result['dips'], key=lambda d: d['snr'])
        self.assertAlmostEqual(best['mid_btjd'], 1005.3, delta=.1)
        self.assertAlmostEqual(best['depth'], 3000e-6, delta=600e-6)
        self.assertGreater(best['snr'], 15)
        self.assertNotIn('not-in-sap', best['flags'])
        clean = hunt.analyze(t, f, raw, s)
        self.assertFalse([d for d in clean['dips'] if not d['flags']], 'No unflagged dips in pure noise')

    def test_masked_transits_are_removed_and_leftovers_flagged(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1030.))
        model = box(t, 1003., 4., 5000e-6) * box(t, 1013.5, 4., 5000e-6) * box(t, 1034., 4., 5000e-6)
        signal = {'name': 'TOI-1.01', 'kind': 'transit', 'period_days': 10.5, 'epochs_btjd': [1003.],
                  'half_width_days': .75 * 4 / 24 + .02, 'timing_sigma_days': .01, 'duration_days': 4 / 24}
        result = hunt.analyze(t, f * model, raw * model, s, [signal])
        times = [d['mid_btjd'] for d in result['dips'] if d['snr'] > 15]
        self.assertFalse(any(abs(x - 1003.) < .3 or abs(x - 1013.5) < .3 for x in times), 'Catalogued transits are masked')
        self.assertTrue(any(abs(x - 1034.) < .2 for x in times), 'An unrelated dip remains')

    def test_steps_and_sap_absence_are_flagged(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1030.))
        dipped = f * box(t, 1005.3, 6., 3000e-6)
        result = hunt.analyze(t, dipped, raw, s)  # dip in PDCSAP only
        best = max(result['dips'], key=lambda d: d['snr'])
        self.assertIn('not-in-sap', best['flags'])
        stepped = f * np.where(t > 1007.2, 1 - 4000e-6, 1.)
        result = hunt.analyze(t, stepped, stepped.copy(), s)
        near = [d for d in result['dips'] if abs(d['mid_btjd'] - 1007.2) < .6]
        self.assertTrue(all({'step', 'one-sided'} & set(d['flags']) for d in near), 'A flux step is never a clean dip')

    def test_dips_inside_a_wider_dimming_are_flagged_wide(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1030.))
        phase = (t - 1001.) % 3.3
        # A spot dims the star for most of a day every 3.3-day rotation; detrending leaves its core as a dip.
        spotted = 1 - .01 * np.exp(-.5 * (np.minimum(phase, 3.3 - phase) / .3) ** 2)
        result = hunt.analyze(t, f * spotted, raw * spotted, s)
        strong = [d for d in result['dips'] if d['snr'] > 15 and not {'step', 'one-sided'} & set(d['flags'])]
        self.assertTrue(strong and all('wide' in d['flags'] for d in strong), 'Rotation minima are troughs, not transits')
        model = box(t, 1005.3, 6., 3000e-6)
        transit = max(hunt.analyze(t, f * model, raw * model, s)['dips'], key=lambda d: d['snr'])
        self.assertNotIn('wide', transit['flags'])
        self.assertLess(abs(transit['trough'][0]), .2, 'Flat surroundings')

    def test_thirty_minute_sectors_are_searched(self):
        rng = np.random.default_rng(5)
        t = np.arange(1000., 1025., 30 / 1440)
        f = 1 + rng.normal(0, 600e-6, len(t))
        model = box(t, 1010.2, 6., 4000e-6)
        result = hunt.analyze(t, f * model, f * model, np.full(len(t), 12))
        self.assertTrue(any(abs(d['mid_btjd'] - 1010.2) < .15 and d['snr'] > 10 for d in result['dips']))

    def test_binary_shape_is_removed_and_eclipse_residuals_flagged(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1030.))
        period = 2.3
        phase = (t - 1000.1) / period
        ellipsoidal = 1 - 4e-3 * np.cos(4 * np.pi * phase)
        eclipses = np.where(np.abs(((phase + .5) % 1) - .5) * period < .08, 1 - .2, 1.)
        transit = box(t, 1037.7, 7., 2500e-6)
        flux = f * ellipsoidal * eclipses * transit
        signals = [{'name': 'Primary eclipse', 'kind': 'eclipse', 'period_days': period, 'epochs_btjd': [1000.1], 'half_width_days': .14}]
        result = hunt.analyze(t, flux, flux.copy(), s, signals, period)
        found = [d for d in result['dips'] if abs(d['mid_btjd'] - 1037.7) < .2]
        self.assertTrue(found, 'A circumbinary-like dip survives the binary model')
        self.assertFalse({'binary-period', 'eclipse-phase'} & set(found[0]['flags']))
        leak = f * ellipsoidal * np.where(np.abs(((phase + .5) % 1) - .5) * period < .08, 1 - .2, 1.) \
            * np.where(np.abs(((phase - .5 + .5) % 1) - .5) * period < .06, 1 - 3e-3, 1.)  # unmasked secondary
        result = hunt.analyze(t, leak, leak.copy(), s, signals, period)
        self.assertFalse([d for d in result['dips'] if not d['flags']], 'The folded binary model removes a strictly periodic unmasked eclipse')

    def test_dips_repeating_at_the_binary_period_are_eclipse_residuals(self):
        t = np.arange(1000., 1025., hunt.BIN_DAYS)
        rng = np.random.default_rng(2)
        residual = rng.normal(0, 300e-6, len(t))
        period = 3.1
        residual[np.abs(((t - 1001.) / period + .5) % 1 - .5) * period < .1] -= 3000e-6
        segment, step = np.zeros(len(t), dtype=int), np.full(len(t), hunt.BIN_DAYS)
        sigma, beta = hunt.noise(residual, segment, np.ones(len(t), dtype=bool), (4.5,), step)
        product = {'residual': residual, 'sigma': sigma, 'beta': beta, 'step': step}
        dip = {'mid_btjd': 1001. + 2 * period, 'duration_hours': 4.5, 'depth': 3000e-6}
        self.assertTrue(hunt.repeats(dip, t, product, segment, period))
        self.assertFalse(hunt.repeats(dip, t, product, segment, period * 1.37), 'A different period does not repeat')


class GroupTests(unittest.TestCase):
    def test_a_train_recovers_its_period_and_a_pair_lists_allowed_periods(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1028.), (60, 1530.), (61, 1556.))
        period, epoch = 17.37, 1004.1
        model = np.ones(len(t))
        for k in range(-5, 40):
            model *= box(t, epoch + k * period, 5., 3500e-6)
        result = hunt.analyze(t, f * model, raw * model, s)
        found = hunt.groups(result, {'radius': 1., 'logg': 4.44, 'ra': 10., 'dec': 20.}, moment=1600.)
        trains = [g for g in found if g['kind'] == 'train']
        self.assertTrue(trains)
        self.assertAlmostEqual(trains[0]['best_period_days'], period, delta=.01)
        self.assertGreaterEqual(trains[0]['best_transits'], 5)
        lone = f * box(t, 1006., 8., 4000e-6) * box(t, 1561.5, 8., 4000e-6)
        result = hunt.analyze(t, lone, lone.copy(), s)
        pair = [g for g in hunt.groups(result, None, moment=1600.) if g['kind'] == 'pair']
        self.assertEqual(len(pair), 1)
        allowed = [p['period_days'] for p in pair[0]['survivors']]
        self.assertIn(555.5, [round(p, 1) for p in allowed])
        self.assertGreater(pair[0]['excluded'], 100, 'Most gap/n periods predict a covered transit that is absent')
        self.assertTrue(all(len(p['next']) == 2 for p in pair[0]['survivors']))


class OneGroupPerDipTests(unittest.TestCase):
    def test_three_unrelated_dips_form_at_most_one_pair(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1028.), (60, 1530.), (61, 1556.))
        model = box(t, 1006., 6., 3000e-6) * box(t, 1040.7, 6., 3000e-6) * box(t, 1561.3, 6., 3000e-6)
        result = hunt.analyze(t, f * model, raw * model, s)
        found = hunt.groups(result, None, moment=1600.)
        members = [m for g in found for m in g['members']]
        self.assertEqual(len(members), len(set(members)), 'A dip is reviewed in one group only')


class CatalogTests(unittest.TestCase):
    TOI = (b'tid,toi,tfopwg_disp,pl_tranmid,pl_tranmiderr1,pl_orbper,pl_orbpererr1,pl_trandurh,pl_trandep,st_tmag,st_rad,st_logg\n'
           b'5,100.01,PC,2459000.5,0.001,10.0,0.00001,3,1000,10.5,1.0,4.4\n'
           b'6,101.01,FP,2459001.5,0.001,2.0,0.00001,2,9000,9.5,1.0,4.4\n')
    PLANETS = (b'tic_id,pl_name,pl_tranmid,pl_tranmiderr1,pl_orbper,pl_orbpererr1,pl_trandur,sy_tmag\n'
               b'TIC 5,Star b,2459000.5,0.01,10.0,0.005,3,10.5\n')
    BINARIES = (b'TIC,Tmag,BJD0,Per,Morph,Wp-pf,Ws-pf,Phis-pf,Wp-2g,Ws-2g,Phis-2g\n'
                b'7,11.0,1500.25,3.5,0.3,0.04,0.03,0.51,,,\n'
                b'8,9.0,1500.25,3.5,0.9,0.2,0.2,0.5,,,\n'
                b'9,8.0,1500.25,4.0,0.2,0.02,0.02,1.0,,,\n')

    def test_every_entry_is_masked_and_secondaries_are_valid(self):
        data = hunt.parse_catalogs(self.TOI, self.PLANETS, self.BINARIES)
        self.assertTrue(all(s['mask'] for s in hunt.mask_signals('5', data, (2000., 2100.))), 'Near their epochs both entries are precise and masked')
        signals = hunt.mask_signals('5', data, (3000., 3100.))
        self.assertEqual(sorted(s['name'] for s in signals), ['Star b', 'TOI-100.01'], 'Both entries are kept: they can disagree')
        masked = {s['name']: s['mask'] for s in signals}
        self.assertEqual(masked, {'TOI-100.01': True, 'Star b': False}, 'An entry uncertain by a day is flagged, not masked')
        self.assertLess(next(s for s in signals if s['name'] == 'TOI-100.01')['half_width_days'], .2)
        eclipses = hunt.mask_signals('9', data, (2000., 2100.))
        secondary = next(s for s in eclipses if s['name'] == 'Secondary eclipse')
        self.assertAlmostEqual(secondary['epochs_btjd'][0], 1500.25 + .5 * 4.0, 'A secondary on top of the primary is replaced by phase 0.5')

    def test_targets_are_detached_binaries_and_planet_hosts(self):
        data = hunt.parse_catalogs(self.TOI, self.PLANETS, self.BINARIES)
        self.assertEqual(hunt.targets('systems', data), ['5'], 'FP-only hosts and binaries are not known systems')
        self.assertEqual(hunt.targets('binaries', data), ['9', '7'], 'Contact binaries are skipped; brightest first')


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.data = hunt.parse_catalogs(CatalogTests.TOI, CatalogTests.PLANETS, CatalogTests.BINARIES)
        self.data['checked_at'] = 1.
        self.catalogs = patch.object(hunt, 'catalogs', return_value=self.data)
        self.catalogs.start()
        hunt._targets.clear()

    def tearDown(self):
        self.catalogs.stop(); self.env.stop(); self.tmp.cleanup()

    def curves(self, dip=True):
        t, f, raw, s = stitched((40, 1000.), (41, 1030.))
        model = box(t, 1005.3, 6., 3000e-6) if dip else np.ones(len(t))
        return [{'time': t[s == n], 'flux': (f * model)[s == n], 'raw': (raw * model)[s == n], 'sector': s[s == n]} for n in (40, 41)]

    def test_detail_reports_saved_closeups_and_deduplicated_sector_overview(self):
        from uuid import uuid4
        base = {'mid_btjd': 10., 'duration_hours': 2., 'depth_ppm': 2000., 'snr': 10.,
                'flags': [], 'category': 2, 'grouped': None, 'sector': 4}
        first = {'dip': [[0, .998]], 'sector': [[5, 1.], [15, 1.]]}
        second = {'dip': [[0, .999]], 'sector': [[100, 1.], [110, 1.]]}
        dips = [{**base, 'id': 'a', 'cutout': first}, {**base, 'id': 'b'},
                {**base, 'id': 'c', 'mid_btjd': 105., 'sector': 31, 'cutout': second},
                {**base, 'id': 'd', 'cutout': {'dip': [], 'sector': first['sector']}}]
        hunt.save({'version': hunt.VERSION, 'tic': '5', 'campaign': 'systems', 'state': 'done',
                   'checked_at': time.time(), 'dips': dips})
        shown = hunt.detail(uuid4(), 'a')
        self.assertEqual({d['id']: d['has_cutout'] for d in shown['others']}, {'b': False, 'c': True, 'd': False})
        self.assertEqual(shown['overview'], [{'sector': 4, 'points': first['sector']}, {'sector': 31, 'points': second['sector']}])
        self.assertEqual(next(d for d in shown['others'] if d['id'] == 'c')['sector'], 31)

    def test_a_star_is_saved_indexed_and_reloaded(self):
        result = hunt.run('5', 'systems', star={'tmag': 10.5, 'radius': 1., 'logg': 4.4, 'ra': 1., 'dec': 2.}, curves=self.curves())
        self.assertEqual(result['state'], 'done')
        self.assertIn('TOI-100.01', [m['name'] for m in result['masked']])
        expected_masks = hunt.mask_signals('5', self.data, (1000., 1055. - 2 / 1440))
        for mask in result['masked']:
            original = next(s for s in expected_masks if s['name'] == mask['name'])
            self.assertEqual(mask['epochs_btjd'], original['epochs_btjd'])
            self.assertAlmostEqual(mask['half_width_days'], original['half_width_days'])
        best = result['dips'][0]
        self.assertAlmostEqual(best['mid_btjd'], 1005.3, delta=.1)
        self.assertIn('cutout', best)
        self.assertTrue(best['cutout']['dip'] and best['cutout']['raw'] and best['cutout']['sector'])
        json.dumps(result, allow_nan=False)
        hunt.save(result)
        self.assertEqual(hunt.load_star('5', 'systems')['dips'][0]['id'], best['id'])
        with hunt._index() as db:
            rows = db.execute('select tic, campaign, category from dips').fetchall()
        self.assertIn(('5', 'systems', best['category']), rows)
        self.assertEqual(hunt.dip_id('5', 'systems', 1005.3), hunt.dip_id('5', 'systems', 1005.3004), 'Stable across reruns')

    def test_overview_uses_saved_masks_and_never_replaces_them_with_new_catalogs(self):
        masks = [{'name': 'Star b', 'kind': 'transit', 'period_days': 4., 'epochs_btjd': [1000.], 'half_width_days': .2}]
        with patch.object(hunt, 'cached_mask_catalog', side_effect=AssertionError('No lookup for exact saved windows')):
            self.assertEqual(hunt.overview_masks({'masked': masks}, []), masks)

    def test_legacy_planet_masks_reuse_independent_nasa_snapshot_without_network(self):
        import hashlib
        from app.discovery import archive
        cache = archive.root() / 'cache'; cache.mkdir()
        snapshot = cache / (hashlib.sha256(b'catalog-v2:nasa-toi').hexdigest() + '.json')
        snapshot.write_text(json.dumps({'rows': [{'tic': '5', 'name': 'TOI 100.01', 'epoch': 2459000., 'period': 4.,
            'duration_hours': 2., 'time_reference': 'BJD', 'epoch_error_days': .001, 'period_error_days': .00001}]}))
        star = {'tic': '5', 'campaign': 'systems', 'masked': [{'name': 'TOI-100.01', 'kind': 'transit', 'period_days': 4.}]}
        overview = [{'sector': 4, 'points': [[2000., 1.], [2100., 1.]]}]
        with patch.object(archive, 'request_bytes', side_effect=AssertionError('No network while displaying masks')):
            masks = hunt.overview_masks(star, overview)
        self.assertEqual(masks[0]['epochs_btjd'], [2000.])
        self.assertTrue(masks[0]['estimated'])
        self.assertAlmostEqual(masks[0]['half_width_days'], .75 * 2 / 24 + 3 * math.hypot(.001, 12.5 * .00001))

    def test_legacy_eclipse_masks_use_saved_geometry_and_planets_are_estimates(self):
        overview = [{'sector': 4, 'points': [[2000., 1.], [2100., 1.]]}]
        binary = self.data['binaries']['9']
        original = hunt.mask_signals('9', self.data, (2000., 2100.))
        summaries = [{k: s[k] for k in ('name', 'kind', 'period_days')} for s in original]
        with patch.object(hunt, 'cached_mask_catalog', side_effect=AssertionError('Saved EB geometry needs no catalog')):
            shown = hunt.overview_masks({'tic': '9', 'campaign': 'binaries', 'binary': binary, 'masked': summaries}, overview)
        for mask, signal in zip(shown, original):
            self.assertEqual(mask['epochs_btjd'], signal['epochs_btjd'])
            self.assertEqual(mask['half_width_days'], signal['half_width_days'])
            self.assertNotIn('estimated', mask)
        planets = hunt.mask_signals('5', self.data, (2000., 2100.))
        summaries = [{k: s[k] for k in ('name', 'kind', 'period_days')} for s in planets if s.get('mask', True)]
        star = {'tic': '5', 'campaign': 'systems', 'masked': summaries}
        with patch.object(hunt, 'cached_mask_catalog', return_value=self.data):
            shown = hunt.overview_masks(star, overview)
            self.assertTrue(all(m['estimated'] for m in shown))
            self.assertEqual([m['name'] for m in shown], [m['name'] for m in summaries])
        with patch.object(hunt, 'cached_mask_catalog', return_value={'planets': {}}):
            self.assertEqual(hunt.overview_masks(star, overview), summaries, 'Missing timing stays unavailable, never invented')
        self.assertTrue(all('epochs_btjd' not in s for s in summaries), 'Displaying masks must not mutate saved searches')

    def test_targets_alternate_campaigns_and_skip_finished_stars(self):
        first = hunt.next_target()
        hunt._write_state(last=first[1])
        second = hunt.next_target()
        self.assertNotEqual(first[1], second[1])
        hunt.save({'version': hunt.VERSION, 'tic': '5', 'campaign': 'systems', 'state': 'done', 'checked_at': time.time(), 'dips': []})
        hunt._write_state(last='binaries')
        self.assertEqual(hunt.next_target(), ('9', 'binaries'), 'Known systems is finished; binaries continue')
        hunt.save({'version': hunt.VERSION, 'tic': '9', 'campaign': 'binaries', 'state': 'failed', 'checked_at': time.time(), 'error': 'x'})
        self.assertEqual(hunt.next_target(), ('7', 'binaries'), 'A recent failure waits a week')
        hunt.save({'version': hunt.VERSION, 'tic': '7', 'campaign': 'binaries', 'state': 'done', 'checked_at': time.time(), 'dips': []})
        self.assertIsNone(hunt.next_target())
        self.assertEqual(hunt.next_target(now=time.time() + 8 * 86400), ('9', 'binaries'))

    def test_a_new_version_searches_stars_with_dips_first_and_keeps_empty_ones(self):
        old = hunt.SAME_SEARCH[0]
        dip = {'id': 'x', 'mid_btjd': 1005.3, 'duration_hours': 6., 'depth_ppm': 3000., 'snr': 20., 'flags': [], 'category': 2, 'grouped': None}
        for tic, campaign, dips in (('5', 'systems', []), ('9', 'binaries', []), ('7', 'binaries', [dip])):
            hunt.save({'version': old, 'tic': tic, 'campaign': campaign, 'state': 'done', 'checked_at': time.time(), 'dips': dips})
        hunt._write_state(last='systems')
        self.assertEqual(hunt.next_target(), ('7', 'binaries'), 'A star with dips is searched again before brighter empty ones')
        hunt._write_state(last='binaries')
        self.assertEqual(hunt.next_target(), ('7', 'binaries'), 'Known systems has only an empty star, already searched')
        self.assertEqual({c: v['searched'] for c, v in hunt.status(None)['campaigns'].items()}, {'systems': 1, 'binaries': 1})
        hunt.save({'version': hunt.VERSION, 'tic': '7', 'campaign': 'binaries', 'state': 'done', 'checked_at': time.time(), 'dips': []})
        self.assertIsNone(hunt.next_target())
        self.assertEqual(hunt.status(None)['campaigns']['binaries']['searched'], 2)
        self.assertEqual(hunt.listing(None, 'binaries')['items'], [], 'Older dips are not listed')

    def test_maintain_waits_for_reductions_and_survey_pause(self):
        class Manager:
            def __init__(self, blocked):
                import threading
                self.stopping, self.blocked_by_observations = threading.Event(), blocked
        with patch('app.discovery.survey.enabled', return_value=True), patch.object(hunt, '_work') as work, patch.object(hunt, '_idle_until', 0.):
            self.assertFalse(hunt.maintain(Manager(True)), 'A running reduction keeps the CPU')
            self.assertTrue(hunt.maintain(Manager(False)))
            hunt._thread.join(2)
            work.assert_called_once()
            for tic, campaign in (('5', 'systems'), ('9', 'binaries'), ('7', 'binaries')):
                hunt.save({'version': hunt.VERSION, 'tic': tic, 'campaign': campaign, 'state': 'done', 'checked_at': time.time(), 'dips': []})
            self.assertTrue(hunt.maintain(Manager(False)))
            hunt._thread.join(2)
            self.assertEqual(work.call_count, 1, 'Nothing left to search')
            self.assertGreater(hunt._idle_until, time.time() + 3000, 'An empty queue rests for an hour')
            self.assertFalse(hunt.maintain(Manager(False)))
        with patch('app.discovery.survey.enabled', return_value=False):
            self.assertFalse(hunt.maintain(Manager(False)), 'The survey pause also pauses the hunt')


class GroupReviewTests(CampaignTests):
    def test_a_train_is_one_review_item_with_a_fold_and_one_decision(self):
        from uuid import uuid4
        t, f, raw, s = stitched((40, 1000.), (41, 1028.), (60, 1530.), (61, 1556.))
        model = np.ones(len(t))
        for k in range(-5, 40):
            model *= box(t, 1004.1 + k * 17.37, 5., 3500e-6)
        curves = [{'time': t[s == n], 'flux': (f * model)[s == n], 'raw': (raw * model)[s == n], 'sector': s[s == n]} for n in (40, 41, 60, 61)]
        result = hunt.run('5', 'systems', star={'tmag': 10.5, 'radius': 1., 'logg': 4.4, 'ra': 1., 'dec': 2.}, curves=curves)
        train = next(g for g in result['groups'] if g['kind'] == 'train')
        self.assertEqual(train['known'], [], 'TOI-100.01 has a 10-day period, not 17.37')
        self.assertAlmostEqual(train['periods'][0]['period_days'], 17.37, delta=.01, msg="The train's own period leads its table")
        self.assertEqual(train['periods'][0]['transits_seen'], max(len(train['members']), train['best_transits']))
        self.assertTrue(train['fold'])
        deepest = min(train['fold'], key=lambda row: row[1])
        self.assertLess(abs(deepest[0]), 2.5, 'The folded dips line up at zero hours')
        hunt.save(result)
        owner = uuid4()
        listing = hunt.listing(owner, 'systems')['items']
        members = [d for d in result['dips'] if d['group_id'] == train['id']]
        self.assertGreater(len(members), 2)
        leads = [i for i in listing if i['group_id'] == train['id']]
        self.assertEqual(len(leads), 1, 'One row for the whole train')
        self.assertEqual(leads[0]['members'], max(len(train['members']), train['best_transits']), 'Detections plus covered predictions that dip')
        self.assertAlmostEqual(leads[0]['period_days'], 17.37, delta=.01)
        shown = hunt.detail(owner, leads[0]['id'])['groups'][0]
        self.assertAlmostEqual(shown['periods'][0]['period_days'], 17.37, delta=.01)
        self.assertEqual(shown['best_transits'], leads[0]['members'], 'The review counts dips as the list does')
        self.assertGreater(shown['periods'][0]['next'][0]['mid_bjd_tdb'], hunt._now_btjd() + 2457000, 'Next transits are in the future when read')
        hunt.decide(owner, leads[0]['id'], 'dismiss', 'systematics')
        with hunt._decisions() as db:
            decided = {row[0] for row in db.execute('select dip from decisions where owner = ?', (str(owner),))}
        self.assertTrue({d['id'] for d in members} <= decided, 'One decision covers every dip of the train')
        hunt.decide(owner, leads[0]['id'], 'reset')
        with hunt._decisions() as db:
            self.assertEqual(db.execute('select count(*) from decisions where owner = ?', (str(owner),)).fetchone()[0], 0)


class KnownPeriodTests(CampaignTests):
    def test_a_train_at_a_catalogued_period_is_a_timing_refresh_not_a_new_planet(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1028.), (60, 1530.), (61, 1556.))
        model = np.ones(len(t))
        for k in range(-5, 80):
            model *= box(t, 1004.3 + k * 10.03, 3., 3500e-6)  # TOI-100.01 is listed at 10.0 d
        curves = [{'time': t[s == n], 'flux': (f * model)[s == n], 'raw': (raw * model)[s == n], 'sector': s[s == n]} for n in (40, 41, 60, 61)]
        result = hunt.run('5', 'systems', star={'tmag': 10.5, 'radius': 1., 'logg': 4.4, 'ra': 1., 'dec': 2.}, curves=curves)
        trains = [g for g in result['groups'] if g['kind'] == 'train']
        self.assertTrue(trains and all('TOI-100.01' in g['known'] for g in trains))
        members = [d for d in result['dips'] if d['group_id'] == trains[0]['id']]
        self.assertTrue(members and all('known-period' in d['flags'] and d['category'] == 3 for d in members))

    def test_dips_a_catalogued_period_apart_are_that_planet_off_its_ephemeris(self):
        signal = {'name': 'TOI-2556.01', 'kind': 'transit', 'period_days': 8.0149, 'epochs_btjd': [2966.96], 'duration_days': .19, 'depth_ppm': 4700}
        dip = lambda mid, hours=4.5, depth=4.6e-3: {'mid_btjd': mid, 'duration_hours': hours, 'depth': depth, 'flags': []}
        dips = [dip(2231.64), dip(2239.64), dip(2503.14), dip(2400.), dip(2511.16, depth=1e-3), dip(2519.17, hours=19.)]
        self.assertEqual(hunt.known_spacing(dips, [signal]), {2231.64, 2239.64}, 'Only similar dips one or two periods apart')

    def test_a_train_that_divides_a_catalogued_period_resolves_its_alias(self):
        signal = {'name': 'TOI-4706.01', 'kind': 'transit', 'period_days': 735.982363, 'epochs_btjd': [1483.1146], 'epoch_error_days': .0012,
                  'duration_days': .2204, 'depth_ppm': 9100}
        group = {'best_period_days': 22.3032, 'dips': [3668.8546, 4271.0419], 'duration_hours': 3., 'depth_ppm': 10800}
        self.assertEqual(hunt.known_periods(group, [signal]), (['TOI-4706.01'], {'TOI-4706.01': 33}))
        shifted = {**group, 'dips': [3670.3546, 4272.5419]}
        self.assertEqual(hunt.known_periods(shifted, [signal]), ([], {}), 'The catalogued transit must lie on the ephemeris')
        self.assertEqual(hunt.known_periods({**group, 'best_period_days': 10.02}, [{**signal, 'period_days': 20.}]), (['TOI-4706.01'], {}),
                         'Twice the period refines the timing')

    def test_a_stored_period_table_gains_its_own_period_first(self):
        group = {'best_period_days': 2.6981, 'best_transits': 5, 'members': [1.] * 9, 'gap_days': 1367.956}
        stored = [{'n': n, 'period_days': 1367.956 / n, 'transits_seen': 2, 'covered': 2} for n in range(1, 31)]
        rows = hunt.lead_with_best(group, stored)
        self.assertEqual((round(rows[0]['period_days'], 4), rows[0]['n'], rows[0]['transits_seen']), (2.6981, 507, 9))
        self.assertEqual(len(rows), 30)
        self.assertEqual(hunt.lead_with_best({**group, 'best_period_days': 1367.956}, stored)[0]['n'], 1, 'A pair keeps its widest period')

    def test_flagged_dips_rank_after_clean_ones_whatever_their_group(self):
        self.assertEqual(hunt.category({'flags': ['near-gap']}, 'train'), 3)
        self.assertEqual(hunt.category({'flags': []}, 'train'), 0)
        self.assertEqual(hunt.category({'flags': []}, 'pair'), 1)
        self.assertEqual(hunt.category({'flags': []}, None), 2)
        self.assertEqual(hunt.category({'flags': ['step']}, 'train'), 4)

    def test_a_train_at_a_multiple_of_the_binary_period_is_an_eclipse_residual(self):
        t, f, raw, s = stitched((40, 1000.), (41, 1028.), (60, 1530.), (61, 1556.))
        period = 3.1
        model = np.ones(len(t))
        for k in range(-5, 220):
            model *= box(t, 1001.2 + k * 2 * period, 4., 3000e-6)  # every other cycle: eccentric-orbit leakage
        curves = [{'time': t[s == n], 'flux': (f * model)[s == n], 'raw': (raw * model)[s == n], 'sector': s[s == n]} for n in (40, 41, 60, 61)]
        self.data['binaries']['9']['period_days'] = period
        self.data['binaries']['9']['epoch_btjd'] = 1000.  # eclipses masked elsewhere in phase
        result = hunt.run('9', 'binaries', star={'tmag': 8., 'radius': 1., 'logg': 4.4, 'ra': 1., 'dec': 2.}, curves=curves)
        leaked = [d for d in result['dips'] if abs(((d['mid_btjd'] - 1001.2) / (2 * period) + .5) % 1 - .5) * 2 * period < .2]
        self.assertTrue(leaked)
        self.assertTrue(all('binary-period' in d['flags'] and d['category'] == 4 for d in leaked), 'Hidden as eclipse residuals')
        self.assertFalse([g for g in result['groups'] if g['kind'] == 'train'], 'No train is offered for review')

    def test_group_periods_at_binary_harmonics_are_flagged(self):
        self.assertTrue(hunt.harmonic(14.8142, 7.4071))
        self.assertTrue(hunt.harmonic(3.70356, 7.4071))
        self.assertFalse(hunt.harmonic(95.17, 14.6086), 'TOI-1338 b (6.51 binary periods) is not a harmonic')


class ApiTests(CampaignTests):
    def client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.discovery.api import router
        from app.discovery.manager import DiscoveryManager
        app = FastAPI(); app.include_router(router(DiscoveryManager(), lambda: None))
        return TestClient(app)

    def test_review_flow_is_per_account_and_validated(self):
        from uuid import uuid4
        result = hunt.run('5', 'systems', star={'tmag': 10.5, 'radius': 1., 'logg': 4.4, 'ra': 1., 'dec': 2.}, curves=self.curves())
        hunt.save(result)
        owner, other = uuid4(), uuid4()
        client, base = self.client(), f'/discovery/{owner}/hunt'
        status = client.get(base).json()
        self.assertEqual(status['campaigns']['systems']['searched'], 1)
        listing = client.get(f'{base}/dips', params={'campaign': 'systems'}).json()
        self.assertTrue(listing['items'])
        target = listing['items'][0]
        self.assertEqual(target['decision'], None)
        detail = client.get(f'{base}/dips/{target["id"]}').json()
        self.assertIn('TOI-100.01', [m['name'] for m in detail['masked']])
        self.assertTrue(detail['cutout']['dip'])
        self.assertEqual(client.post(f'{base}/dips/{target["id"]}', json={'action': 'dismiss'}).status_code, 422, 'A dismissal needs a reason')
        self.assertEqual(client.post(f'{base}/dips/{target["id"]}', json={'action': 'keep', 'period': 3}).status_code, 422)
        kept = client.post(f'{base}/dips/{target["id"]}', json={'action': 'keep'}).json()
        self.assertEqual(kept['decision']['decision'], 'keep')
        self.assertNotIn(target['id'], [i['id'] for i in client.get(f'{base}/dips').json()['items']])
        self.assertEqual([i['id'] for i in client.get(f'{base}/dips', params={'review': 'kept'}).json()['items']], [target['id']])
        self.assertIn(target['id'], [i['id'] for i in client.get(f'/discovery/{other}/hunt/dips').json()['items']], 'Decisions stay with the reviewer')
        client.post(f'{base}/dips/{target["id"]}', json={'action': 'reset'})
        self.assertIn(target['id'], [i['id'] for i in client.get(f'{base}/dips').json()['items']])
        self.assertEqual(client.get(f'{base}/dips/{uuid4()}').status_code, 404)
        with hunt._index() as db:  # an older version's rows stay out of review until the star is searched again
            db.execute("update stars set version = 'hunt-0'")
        self.assertEqual(client.get(f'{base}/dips').json()['items'], [])
        self.assertEqual(client.get(base).json()['campaigns']['systems']['review'], 0)
        self.assertEqual(client.get(f'{base}/dips/{target["id"]}').status_code, 404)
        self.assertEqual(client.get(f'{base}/dips', params={'campaign': 'everything'}).status_code, 422)
        after = client.get(f'{base}/dips', params={'after': target['id']}).json()['items']
        self.assertNotIn(target['id'], [i['id'] for i in after])


if __name__ == '__main__':
    unittest.main()
