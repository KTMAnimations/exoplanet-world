from copy import deepcopy
import unittest

from app.discovery import vetting_policy, survey
from app.discovery.catalog_policy import followup_eligible
from app.discovery.reports import threshold_audit


def pair():
    return {'status': 'concern', 'reason': 'LEO-Vetter thresholds',
            'metrics': {'N_transit': 2, 'new_N_transit': 2, 'new_MES': 20},
            'thresholds': {'MES': 6.2, 'N_transit': 3},
            'checks': [{'test': 'invalid_transits', 'status': 'concern',
                        'description': 'not enough valid transits', 'missing_metrics': []}]}


class TwoTransitPolicyTests(unittest.TestCase):
    def test_retains_pair_for_monitoring_without_overriding_published_threshold(self):
        vetting = pair()
        original_thresholds = deepcopy(vetting['thresholds'])
        # Verify this is the actual upstream count rejection, not a fake pass.
        checks, _ = threshold_audit(vetting['metrics'])
        self.assertEqual(next(c['status'] for c in checks if c['test'] == 'invalid_transits'), 'concern')
        self.assertTrue(vetting_policy.apply(vetting))
        self.assertEqual(vetting['status'], 'not_evaluated')
        self.assertEqual(vetting['checks'][0]['status'], 'needs_data')
        self.assertEqual(vetting['checks'][0]['leo_status'], 'concern')
        self.assertEqual(vetting['thresholds'], original_thresholds)
        candidate = {'rank': 1, 'period_days': 11.38, 'depth_ppm': 3000, 'transits': 2,
                     'matches': [], 'vetting': vetting}
        result = {'tic': '123', 'known': {'checks': [{'status': 'checked'}]}, 'candidates': [candidate]}
        signal = survey.summarize({'results': [result]})[0]
        self.assertEqual(survey.signal_group(signal), 'incomplete')
        self.assertTrue(survey.needs_review(signal))
        self.assertTrue(followup_eligible(candidate))
        self.assertEqual(signal['reason'], vetting_policy.REASON)
        snapshot = deepcopy(vetting)
        self.assertFalse(vetting_policy.apply(vetting))
        self.assertEqual(vetting, snapshot)

    def test_weak_single_damaged_and_missing_evidence_still_cannot_pass(self):
        for changed in ({'new_MES': 6.1}, {'new_MES': None}, {'new_MES': float('nan')},
                        {'N_transit': 1, 'new_N_transit': 1}, {'N_transit': 3},
                        {'new_N_transit': 1}, {'new_N_transit': None}):
            with self.subTest(changed=changed):
                vetting = pair()
                vetting['metrics'].update(changed)
                self.assertFalse(vetting_policy.apply(vetting))
                self.assertEqual(vetting['status'], 'concern')
                self.assertFalse(followup_eligible({'vetting': vetting}))

    def test_other_failures_are_not_waived(self):
        for name in ('weak', 'single_event', 'odd_even', 'secondary', 'bad_shape', 'bad_fit', 'chases'):
            with self.subTest(name=name):
                vetting = pair()
                vetting['checks'].append({'test': name, 'status': 'concern', 'description': name, 'missing_metrics': []})
                vetting_policy.apply(vetting)
                self.assertEqual(vetting['status'], 'concern')
                self.assertFalse(followup_eligible({'vetting': vetting}))

    def test_known_planet_or_false_positive_is_not_enrolled_by_event_count(self):
        vetting = pair()
        vetting_policy.apply(vetting)
        for match in ({'source': 'Confirmed'}, {'disposition': 'FP'}):
            self.assertFalse(followup_eligible({'vetting': vetting, 'matches': [match]}))

    def test_saved_rejections_are_migrated_once(self):
        result = {'candidates': [{'vetting': pair()}]}
        self.assertTrue(vetting_policy.needs_update(result))
        vetting_policy.apply(result['candidates'][0]['vetting'])
        self.assertFalse(vetting_policy.needs_update(result))
