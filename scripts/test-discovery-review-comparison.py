import copy
import importlib.util
from pathlib import Path
import unittest


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


comparison = load('comparison', 'compare-discovery-review-predictions.py')
fixture = load('fixture', 'test-discovery-development-audit.py').fixture


class ComparisonTests(unittest.TestCase):
    def test_paired_signal_gains_and_fallback(self):
        rows, before = fixture(score=0)
        after = [{**before[0], 'score': 2}]
        result = comparison.compare(rows, before, after, repetitions=100)['groups']['positive']
        self.assertEqual((result['gains'], result['losses']), (1, 0))
        self.assertEqual(result['conditional_host_bootstrap_95_rate_change'], [1., 1.])
        rows[0]['candidates'][0]['original_native_review'] = True
        result = comparison.compare(rows, [{**before[0], 'score': None}], after, repetitions=100)
        self.assertEqual(result['groups']['positive']['gains'], 0)

    def test_all_realizations_resample_as_one_host(self):
        rows, before = fixture(score=0)
        row = copy.deepcopy(rows[0]); row['id'] = 'second'
        rows.append(row); before.append({**before[0], 'case': 'second', 'score': 2})
        after = [{**before[0], 'score': 2}, {**before[1], 'score': 0}]
        result = comparison.compare(rows, before, after, repetitions=100)['groups']['positive']
        self.assertEqual((result['hosts'], result['eligible']), (1, 2))
        self.assertEqual((result['gains'], result['losses']), (1, 1))
        self.assertEqual(result['conditional_host_bootstrap_95_rate_change'], [0., 0.])

    def test_rejects_holdouts_and_incomplete_predictions(self):
        rows, before = fixture()
        with self.assertRaises(ValueError):
            comparison.compare(rows, before, [], repetitions=100)
        rows[0]['partition'] = 'sealed-test'
        with self.assertRaises(ValueError):
            comparison.compare(rows, before, before, repetitions=100)

    def test_unlabelled_hosts_are_not_negative_controls(self):
        rows, before = fixture(score=0)
        rows[0].update(kind='native', scores=[])
        after = [{**before[0], 'score': 2}]
        result = comparison.compare(rows, before, after, repetitions=100)
        self.assertEqual(set(result['groups']), {'native'})
        self.assertEqual(result['groups']['native']['gains'], 1)

    def test_half_period_counts_against_negative_not_as_positive_recovery(self):
        for label, group, expected in [(0, 'negative', 1), (1, 'positive', 0)]:
            rows, before = fixture(label=label, period=4, score=0)
            result = comparison.compare(rows, before, [{**before[0], 'score': 2}], repetitions=100)
            self.assertEqual(result['groups'][group]['gains'], expected)


if __name__ == '__main__':
    unittest.main()
