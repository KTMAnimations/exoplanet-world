from copy import deepcopy
from types import SimpleNamespace
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.discovery import timing_refinement as fit
from app.discovery.reports import candidate_lightcurve


def photons():
    time = np.arange(0., 27., .01)
    return np.rec.fromarrays([time, np.ones(len(time)), np.ones(len(time)), np.ones(len(time)),
        np.full(len(time), .001), np.ones(len(time)), np.ones(len(time))],
        names='time_btjd,raw_normalized,corrected_normalized,detrended_normalized,flux_error,sector,included_in_search')


def candidate(rank=1, lane='baseline'):
    return dict(rank=rank, lane_rank=rank, analysis_lane=lane, period_days=3., epoch_btjd=.1,
        duration_hours=2.4, snr=10., transits=9, depth_ppm=1000.,
        vetting={'status': 'concern', 'thresholds': {'MES': 6.2},
            'metrics': {'MES': 10., 'new_MES': 9., 'transit_per': 3.001,
                        'transit_epo': .11, 'transit_dur': .075}})


def refined(parent, rank):
    c = deepcopy(parent)
    p = fit.proposal(parent, [.5, 15.], photons()['time_btjd'])
    c.update(p, rank=rank)
    c['timing_refinement'] = {'version': fit.VERSION, 'origin_rank': parent['rank'],
        'original_ephemeris': {k: parent[k] for k in fit.EPHEMERIS}, 'fitted_ephemeris': p,
        'duration_days': parent['vetting']['metrics']['transit_dur']}
    return c


class TimingRefinementTests(unittest.TestCase):
    def scored_group(self, scores=(2., 3.), statuses=('not_evaluated', 'not_evaluated')):
        from app.discovery.covariance.policy import VERSION
        return [{'rank': i+1, 'vetting': {'status': status},
                 'covariance_review': {'version': VERSION, 'event_group_rank': 1,
                                       'source_sectors': [1], 'score': score, 'alert': True}}
                for i, (score, status) in enumerate(zip(scores, statuses))]

    def test_equal_status_prefers_higher_review_score_as_one_whole_assessment(self):
        group = self.scored_group()
        original = deepcopy(group)
        self.assertIs(fit.selected_candidates(group)[0], group[1])
        self.assertEqual(group, original)
        self.assertEqual(len(fit.review_groups(group)), 1)

    def test_native_status_precedes_score_and_exact_ties_remain_stable(self):
        group = self.scored_group(statuses=('clear', 'not_evaluated'))
        self.assertIs(fit.selected_candidates(group)[0], group[0])
        group = self.scored_group(scores=(3., 3.))
        self.assertIs(fit.selected_candidates(group)[0], group[0])

    def test_unqualified_or_withheld_scores_cannot_replace_alerted_assessment(self):
        group = self.scored_group(scores=(2., float('nan')))
        self.assertIs(fit.selected_candidates(group)[0], group[0])
        group = self.scored_group(scores=(2., 100.))
        group[1]['covariance_review']['alert'] = False
        self.assertIs(fit.selected_candidates(group)[0], group[0])

    def test_followup_does_not_repeat_or_mask_the_same_signal_with_its_alternative(self):
        from app.discovery import followup
        parent = candidate(); child = refined(parent, 2); child['vetting'] = {'status': 'clear'}
        data = photons()
        curve = {'time': data['time_btjd'], 'flux': data['detrended_normalized'], 'error': data['flux_error'],
                 'sector': np.full(len(data), 2), 'metadata': {'sector': 2}}
        for requested, expected in [(None, 2), ({1}, 1)]:
            result = {'tic': '123', 'products': [{'sector': 1}], 'candidates': [parent, child]}
            captured = []
            def measure(_curve, target, companions):
                captured.append((target['rank'], [c['rank'] for c in companions]))
                return {'verified': True}
            with tempfile.TemporaryDirectory() as directory, \
                    patch.object(followup, 'select_products', return_value=[{}]), \
                    patch.object(followup, 'download_product', return_value=Path('unused')), \
                    patch.object(followup, 'load_curve', return_value=curve), \
                    patch.object(followup, 'measure', side_effect=measure):
                followup.check_other_sectors(Path(directory), result, sectors=[2], eligible_ranks=requested)
            self.assertEqual(captured, [(expected, [expected])])

    def test_one_review_and_one_companion_per_physical_signal_preserve_manual_review(self):
        from app.discovery.survey import summarize
        parent = candidate(); child = refined(parent, 2); child['vetting'] = {'status': 'clear'}
        groups = fit.review_groups([parent, child])
        self.assertEqual(len(groups), 1)
        self.assertIs(groups[0][1], child)
        self.assertEqual(fit.companion_candidates([parent, child], child), [child])
        self.assertEqual(fit.companion_candidates([parent, child], parent), [parent])
        job = {'results': [{'tic': '123', 'candidates': [parent, child],
                           'known': {'checks': [{'status': 'checked'}]}}],
               'saved': {'123:1': {'disposition': 'follow-up', 'updated_at': 1}}}
        rows = summarize(job)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['rank'], 2)
        self.assertEqual(rows[0]['flux_status'], 'clear')
        self.assertEqual(rows[0]['review']['disposition'], 'follow-up')
        job['saved']['123:2'] = {'disposition': 'rejected', 'updated_at': 2}
        self.assertEqual(summarize(job)[0]['review']['disposition'], 'rejected')

    def test_refined_baseline_uses_parent_masks_on_first_measurement_and_replay(self):
        first, parent = candidate(1), candidate(2)
        first.update(period_days=1.17, epoch_btjd=.22)
        new = refined(parent, 3)
        originals = [first, parent]
        a = candidate_lightcurve(photons(), {**parent, '_tic': '123'}, originals)
        b = candidate_lightcurve(photons(), {**new, '_tic': '123'}, originals + [new])
        c = candidate_lightcurve(photons(), {**new, '_tic': '123'}, originals + [new])
        np.testing.assert_array_equal(a.time, b.time)
        np.testing.assert_array_equal(b.time, c.time)
        self.assertEqual(b.dur, new['timing_refinement']['duration_days'])
        # The parent also keeps its original masks when refinements are present.
        d = candidate_lightcurve(photons(), {**parent, '_tic': '123'}, originals + [new])
        np.testing.assert_array_equal(a.time, d.time)

    def test_refined_enhanced_photons_match_parent_with_supported_companion(self):
        parent, other = candidate(1, 'enhanced'), candidate(2, 'enhanced')
        other.update(period_days=1.7, epoch_btjd=.3)
        new = refined(parent, 3)
        signals = [parent, other]
        a = candidate_lightcurve(photons(), {**parent, '_tic': '123'}, signals, signals)
        b = candidate_lightcurve(photons(), {**new, '_tic': '123'}, signals + [new], signals)
        np.testing.assert_array_equal(a.time, b.time)
        self.assertLess(len(b.time), len(photons()))

    def test_corrupt_parent_or_ephemeris_cannot_borrow_a_mask_receipt(self):
        parent = candidate(); new = refined(parent, 2)
        for field in ['period_days', 'duration_hours', 'analysis_lane']:
            changed = deepcopy(new)
            changed[field] = 'enhanced' if field == 'analysis_lane' else changed[field] + .01
            with self.subTest(field=field), self.assertRaises(ValueError):
                fit.mask_origin(changed, [parent])
        with self.assertRaises(ValueError):
            fit.mask_origin(new, [])

    def test_weak_invalid_missing_and_already_clear_fits_do_not_expand_search(self):
        for update in [{'MES': float('nan')}, {'new_MES': 6.1}, {'transit_per': 20.}, {'transit_per': 3.05}, {'transit_dur': 0.}]:
            c = candidate(); c['vetting']['metrics'].update(update)
            self.assertIsNone(fit.proposal(c, [.5, 15.], photons()['time_btjd']))
        c = candidate(); c['vetting']['status'] = 'clear'
        self.assertIsNone(fit.proposal(c, [.5, 15.], photons()['time_btjd']))
        c = candidate(); c['vetting']['metrics'].pop('transit_epo')
        self.assertIsNone(fit.proposal(c, [.5, 15.], photons()['time_btjd']))

    def test_independent_full_vetting_preserves_parent_and_does_not_duplicate_on_replay(self):
        data = photons(); parent = candidate(); before = deepcopy(parent)
        result = {'candidates': [parent], 'searched_period_days': [.5, 15.], 'known': {'signals': []}}
        calls = []
        def vetter(data, c, context):
            calls.append((deepcopy(c), deepcopy(context)))
            c['vetting'] = {'status': 'clear', 'checks': [{'test': 'independent', 'status': 'clear'}]}
            return candidate_lightcurve(data, {**c, '_tic': '123'}, context['candidates'])
        fit.append_refinements(result, {'baseline': data}, vetter=vetter)
        self.assertEqual(parent, before)
        self.assertEqual(len(result['candidates']), 2)
        self.assertEqual(result['candidates'][1]['vetting']['checks'][0]['test'], 'independent')
        self.assertEqual(calls[0][1]['candidates'], [before])
        self.assertEqual(fit.mask_origin(result['candidates'][1], result['candidates']), 1)
        fit.append_refinements(result, {'baseline': data}, vetter=vetter)
        self.assertEqual(len(calls), 1)

    def test_unavailable_independent_checks_remain_explicit(self):
        c = candidate(); result = {'candidates': [c], 'searched_period_days': [.5, 15.], 'known': {'signals': []}}
        def unavailable(_data, candidate, _context):
            candidate['vetting'] = {'status': 'not_evaluated', 'reason': 'deliberately unavailable'}
        fit.append_refinements(result, {'baseline': photons()}, vetter=unavailable)
        self.assertEqual(len(result['candidates']), 1)
        self.assertEqual(result['timing_refinement']['attempts'][0]['state'], 'not_evaluated')


if __name__ == '__main__':
    unittest.main()
