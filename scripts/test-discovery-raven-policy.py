import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('policy', Path(__file__).with_name('score-discovery-raven-policy.py'))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


def group(identity, state='assessed', score=.7, refs=('1.01',)):
    result = {key: score for key in ('BEB', 'EB', 'HEB', 'HTP', 'NEB', 'NHEB', 'NTP', 'NSFP', 'RAVEN')}
    return {'anchor_id': identity, 'state': state, 'result': result,
            'anchor_evaluation_references': list(refs), 'evaluation_references': ['1.01']}


def host(groups, label='positive'):
    return {'tic': '1', 'signals': [{'toi': '1.01', 'label': label}], 'groups': groups}


class PolicyTests(unittest.TestCase):
    def test_missing_unsupported_and_incomplete_are_never_negative_predictions(self):
        for groups in ([], [group('a', 'unsupported')], [group('a', 'pending')],
                       [group('a', 'assessed', .1), group('b', 'incomplete')]):
            with self.subTest(groups=groups):
                result = policy.audit([host(groups, 'negative')])
                self.assertEqual(result['signals'][0]['state'], 'unresolved')
                self.assertEqual(result['hypothesis_alert_counts'], {})

    def test_positive_evidence_and_complete_below_cutoff(self):
        result = policy.audit([host([group('a', score=.6), group('b', 'incomplete')])])
        self.assertEqual(result['signals'][0]['state'], 'above_cutoff')
        result = policy.audit([host([group('a', score=.1), group('b', score=.4)])])
        self.assertEqual(result['signals'][0]['state'], 'below_cutoff')
        self.assertEqual(result['signal_counts']['positive']['reference_signals'], 1)

    def test_member_match_does_not_label_unmatched_anchor(self):
        result = policy.audit([host([group('a', refs=())])])
        self.assertEqual(result['signals'][0]['state'], 'unresolved')
        self.assertEqual(result['hypothesis_alert_counts'], {'unadjudicated': 1})

    def test_repeated_alerts_do_not_inflate_known_signal_count(self):
        result = policy.audit([host([group('a'), group('b'), group('c')])])
        self.assertEqual(result['signal_counts']['positive']['above_cutoff'], 1)
        self.assertEqual(result['hypothesis_alert_counts']['positive'], 3)
        self.assertEqual(result['extra_groups_for_known_signals'], 2)

    def test_changed_identity_and_nonfinite_posteriors_fail(self):
        row = host([group('a')])
        for rows in ([row, copy.deepcopy(row)], [host([group('a'), group('a')])],
                     [host([group('a', score=float('nan'))])], [host([group('a', refs=('2.01',))])]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                policy.audit(rows)


if __name__ == '__main__':
    unittest.main()
