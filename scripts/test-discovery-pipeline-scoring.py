import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('pipeline_score', Path(__file__).with_name('score-discovery-pipeline.py'))
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)


def clear():
    return {'status': 'clear', 'checks': [{'test': name, 'status': 'clear'}
            for name in sorted(score.screening_policy.FLUX_CHECKS)], 'metrics': {}}


TRUTH = {'toi': '1.01', 'tfopwg_disp': 'CP', 'pl_orbper': 2., 'pl_tranmid': 2457000.3, 'pl_trandurh': 2.}


class PipelineScoringTests(unittest.TestCase):
    def record(self):
        return {'extraction': 'SPOC', 'sectors': [1], 'state': 'complete', 'result': {
            'candidates': [{'rank': 1, 'period_days': 1., 'epoch_btjd': .3, 'duration_hours': 2., 'vetting': clear()}],
            'timing_fits': [{'original_rank': 1, 'fit': {'period_days': 2., 'epoch_btjd': .3, 'duration_hours': 2.}}]}}

    def test_fitted_match_cannot_borrow_original_pass(self):
        rows = score.original_rows('method', self.record())
        result, = score.reference_rows('123', [TRUTH], rows, True, True)
        self.assertTrue(result['detected'])
        self.assertFalse(result['review_alert'])
        self.assertEqual(result['review_evidence'], [])

    def test_only_matching_fitted_native_checks_can_supply_review(self):
        record = self.record()
        fit = record['result']['timing_fits'][0]['fit']
        evaluation = {'state': 'evaluated', 'original_rank': 1,
                      'fitted_ephemeris': copy.deepcopy(fit), 'vetting': clear()}
        record['result']['fitted_flux_vetting'] = [evaluation]
        result, = score.reference_rows('123', [TRUTH], score.original_rows('method', record), True, True)
        self.assertTrue(result['review_alert'])
        self.assertEqual(result['review_evidence'], ['method:fitted:1'])
        evaluation['fitted_ephemeris']['period_days'] = 3.
        with self.assertRaisesRegex(ValueError, 'does not belong'):
            score.original_rows('method', record)

    def test_unfinished_references_keep_denominator_and_are_not_quiet_negatives(self):
        rows = score.reference_rows('123', [TRUTH, {**TRUTH, 'toi': '2.01', 'tfopwg_disp': 'FP'}], [], False, False)
        result = score.summary(rows, [])
        for label in ['positive', 'negative']:
            self.assertEqual(result[label]['declared_references'], 1)
            self.assertEqual(result[label]['not_alerted_with_incomplete_execution'], 1)
            self.assertEqual(result[label]['not_alerted_with_missing_coverage'], 1)
            self.assertTrue(result[label]['fraction_is_lower_bound'])

    def test_terminal_timeout_is_still_incomplete_scientific_coverage(self):
        rows = score.reference_rows('123', [TRUTH], [], True, False)
        result = score.summary(rows, [])['positive']
        self.assertEqual(result['not_alerted'], 1)
        self.assertEqual(result['not_alerted_with_incomplete_execution'], 0)
        self.assertEqual(result['not_alerted_with_missing_coverage'], 1)
        self.assertTrue(result['fraction_is_lower_bound'])

    def test_unknown_alerts_define_bounds_and_are_not_presumed_false(self):
        groups = [{'reference_class': 'known_positive'}, {'reference_class': 'known_negative'}]
        groups += [{'reference_class': 'unadjudicated'} for _ in range(8)]
        result = score.summary([], groups)['alert_groups']
        self.assertEqual(result['known_false_fraction_lower_bound'], .1)
        self.assertEqual(result['known_false_fraction_upper_bound'], .9)
        self.assertEqual(score.group_class(['positive', 'negative']), 'conflicting_reference_matches')

    def test_additional_search_peak_does_not_inherit_a_native_alert(self):
        task = {'id': 'task', 'extraction': 'SPOC', 'sectors': [1]}
        payload = {'result': {'peaks': [{'period': 2., 'transit_time': .3, 'duration': 2/24}]}}
        result, = score.reference_rows('123', [TRUTH], score.additional_rows(task, payload), False, False)
        self.assertTrue(result['detected'])
        self.assertFalse(result['review_alert'])
        c = {'rank': 1, 'period_days': 2., 'epoch_btjd': .3, 'duration_hours': 2., 'vetting': clear()}
        c['decision'] = score.screening_policy.decide(c['vetting'], {'state': 'pending'})
        payload['result']['alternatives'] = [{'native': {'candidates': [c]}}]
        result, = score.reference_rows('123', [TRUTH], score.additional_rows(task, payload), False, False)
        self.assertTrue(result['review_alert'])
        c['decision']['review_alert'] = False
        with self.assertRaisesRegex(ValueError, 'differs from the frozen policy'):
            score.additional_rows(task, payload)


if __name__ == '__main__':
    unittest.main()
