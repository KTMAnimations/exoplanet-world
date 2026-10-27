import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('audit', Path(__file__).with_name('audit-discovery-development.py'))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def fixture(label=1, period=2, score=2, original=False):
    truth = {'name': 'fixture', 'period_days': 2, 'epoch_btjd': 10, 'duration_hours': 2, 'label': label}
    row = {'id': 'case', 'tic': '123', 'kind': 'catalog', 'state': 'complete', 'partition': 'development',
           'scores': [{'truth': truth, 'common_search_scope': True, 'matched_ranks': [999]}],
           'candidates': [{'rank': 1, 'origin': 'native', 'original_native_review': original,
                           'joint_assessment': {'period_days': period, 'epoch_btjd': 10}}]}
    pred = {'case': 'case', 'tic': '123', 'rank': 1, 'origin': 'native', 'score': score}
    return [row], [pred]


class AuditTests(unittest.TestCase):
    def test_rematches_ephemeris_instead_of_inherited_ranks(self):
        rows, predictions = fixture()
        self.assertEqual(audit.audit(rows, predictions)['groups']['positive']['retained'], 1)
        rows[0]['candidates'][0]['joint_assessment']['period_days'] = 3
        self.assertEqual(audit.audit(rows, predictions)['groups']['positive']['absent_from_candidate_pool'], 1)

    def test_aliases_count_against_negatives_not_as_positive_recoveries(self):
        for label, group, expected in [(0, 'negative', 1), (1, 'positive', 0)]:
            self.assertEqual(audit.audit(*fixture(label=label, period=4))['groups'][group]['retained'], expected)

    def test_missing_model_score_preserves_original_review(self):
        for original in (True, False):
            self.assertEqual(audit.audit(*fixture(score=None, original=original))['groups']['positive']['retained'], int(original))

    def test_review_rejection_is_not_a_search_miss(self):
        counts = audit.audit(*fixture(score=-2))['groups']['positive']
        self.assertEqual(counts['rejected_in_review'], 1)
        self.assertEqual(counts['absent_from_candidate_pool'], 0)

    def test_rejects_validation_or_mismatched_predictions(self):
        rows, predictions = fixture()
        rows[0]['partition'] = 'sealed-test'
        with self.assertRaises(ValueError): audit.audit(rows, predictions)
        rows[0]['partition'] = 'development'
        with self.assertRaises(ValueError): audit.audit(rows, [])
        with self.assertRaises(ValueError): audit.audit(rows, predictions * 2)
        with self.assertRaises(ValueError): audit.audit(rows * 2, predictions)
        predictions[0]['score'] = float('nan')
        with self.assertRaises(ValueError): audit.audit(rows, predictions)
        predictions[0]['score'] = 2
        predictions[0]['tic'] = 'wrong'
        with self.assertRaises(ValueError): audit.audit(rows, predictions)


if __name__ == '__main__': unittest.main()
