import importlib.util
from pathlib import Path
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('joint', ROOT / 'scripts/score-discovery-joint-holdout.py')
joint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(joint)
TRUTH = {'toi': '1.01', 'tfopwg_disp': 'CP', 'pl_orbper': 2.}


def match(candidate, truth):
    return candidate['period_days'] == truth['pl_orbper']


class JointHoldout(unittest.TestCase):
    def test_two_event_contract_adapter_preserves_the_frozen_missing_evidence_rule(self):
        sys.path.insert(0, str(ROOT / 'services/worker'))
        from app.discovery import vetting_policy, screening_policy
        v = {'status': 'concern', 'metrics': {'N_transit': 2, 'new_N_transit': 2, 'new_MES': 9.},
             'thresholds': {'MES': 6.2}, 'checks': [
             {'test': name, 'description': name, 'status': 'concern' if name == 'invalid_transits' else 'clear'}
             for name in sorted(screening_policy.FLUX_CHECKS)]}
        vetting_policy.apply(v)
        adapted, count = joint.frozen_flux_contract(v, vetting_policy)
        self.assertEqual(count, 1)
        self.assertEqual(next(c['status'] for c in v['checks'] if c['test'] == 'invalid_transits'), 'needs_data')
        for score in (.1, .8):
            model = {'state': 'assessed', 'result': {**dict.fromkeys(screening_policy.SCENARIOS, score), 'RAVEN': score}}
            self.assertEqual(screening_policy.decide(v, model), screening_policy.decide(adapted, model))
            self.assertFalse(screening_policy.decide(adapted, model)['priority'] == 'high')
        v['metrics']['new_N_transit'] = 1
        with self.assertRaisesRegex(ValueError, 'Invalid two-transit'): joint.frozen_flux_contract(v, vetting_policy)

    def test_missing_coverage_and_unfinished_search_are_not_negatives(self):
        for coverage, complete in [({'state': 'input_unavailable'}, False),
                                   ({'state': 'eligible'}, False),
                                   ({'state': 'fewer_than_two_observed_events'}, True)]:
            r = joint.reference_summary(TRUTH, [], coverage, complete, match)
            self.assertFalse(r['detected'])
            self.assertTrue(r['unresolved'])
        r = joint.reference_summary(TRUTH, [], {'state': 'eligible'}, True, match)
        self.assertFalse(r['unresolved'])
        self.assertFalse(r['detected'])

    def test_detection_review_and_high_priority_are_separate_endpoints(self):
        row = {'ephemeris': {'period_days': 2.}, 'decision': {'priority': 'review',
               'review_alert': True, 'model_state': 'unsupported'}}
        r = joint.reference_summary(TRUTH, [row], {'state': 'eligible'}, False, match)
        self.assertTrue(r['detected']); self.assertTrue(r['review_alert'])
        self.assertFalse(r['high_priority']); self.assertFalse(r['unresolved'])
        row['decision'].update(priority='unresolved', review_alert=False)
        r = joint.reference_summary(TRUTH, [row], {'state': 'eligible'}, True, match)
        self.assertTrue(r['detected']); self.assertTrue(r['unresolved'])
        self.assertFalse(r['review_alert'])

    def test_aliases_are_not_counted_as_exact_recovery(self):
        row = {'ephemeris': {'period_days': 4.}, 'decision': {'priority': 'high',
               'review_alert': True, 'model_state': 'assessed'}}
        r = joint.reference_summary(TRUTH, [row], {'state': 'eligible'}, True, match)
        self.assertEqual(r['alias_hypotheses'], 1)
        self.assertTrue(r['alias_review_alert']); self.assertTrue(r['alias_high_priority'])
        self.assertFalse(r['detected']); self.assertFalse(r['review_alert'])

    def test_published_binary_signal_is_negative_but_candidate_is_not(self):
        self.assertEqual(joint.reference_label({'tfopwg_disp': 'EB'}), 'negative')
        self.assertEqual(joint.reference_label({'tfopwg_disp': 'PC'}), 'unadjudicated')
        self.assertEqual(joint.reference_label({}), 'unadjudicated')

    def test_fitted_checks_cannot_borrow_an_original_pass(self):
        old = {'rank': 1., 'period_days': 2., 'epoch_btjd': 100., 'duration_hours': 2.,
               'depth_ppm': 500., 'vetting': {'status': 'clear'}}
        fit = {'period_days': 2.001, 'epoch_btjd': 100.01, 'duration_hours': 2.1, 'depth_ppm': 510.}
        eph = {k: fit[k] for k in ('period_days', 'epoch_btjd', 'duration_hours')}
        record = {'result': {'candidates': [old], 'timing_fits': [{'original_rank': 1., 'fit': fit}],
                  'fitted_flux_vetting': [{'original_rank': 1., 'state': 'evaluated', 'fitted_ephemeris': eph,
                                          'vetting': {'status': 'concern'}}]}}
        candidate = {'provenance': {'search_family': 'bls', 'rank': 1., 'variant': 'fitted'},
                     'period_days': fit['period_days'], 'epoch_bjd_tdb': fit['epoch_btjd'] + 2457000,
                     'duration_days': fit['duration_hours'] / 24, 'depth_ppm': fit['depth_ppm']}
        self.assertEqual(joint.hypothesis_vetting(record, candidate)['status'], 'concern')
        record['result']['fitted_flux_vetting'][0]['fitted_ephemeris'] = {**eph, 'period_days': 2.}
        with self.assertRaisesRegex(ValueError, 'another fit'): joint.hypothesis_vetting(record, candidate)


if __name__ == '__main__':
    unittest.main()
