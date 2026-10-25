#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('score', Path(__file__).with_name('score-discovery-seeded-coverage.py'))
score = importlib.util.module_from_spec(spec); spec.loader.exec_module(score)


class CoverageScoringTests(unittest.TestCase):
    def row(self, label, *, complete, followup=False, previous=False):
        truth = {'toi': '1.01'}
        old = {'label': label, 'detected': previous, 'proposed_review': previous}
        found = [{'id': 'measured', 'decision': {'review_alert': True}}] if followup else []
        return score.reference_result('123', truth, old, found, complete, lambda *_: True)

    def test_pending_work_is_not_a_false_negative_or_correct_negative(self):
        rows = [self.row('positive', complete=False), self.row('negative', complete=False)]
        report = score.summarize(rows)
        for label in ['positive', 'negative']:
            self.assertEqual(report[label]['declared_references'], 1)
            self.assertEqual(report[label]['complete_without_followup_review'], 0)
            self.assertEqual(report[label]['unresolved_without_followup_review'], 1)
            self.assertIsNone(report[label]['followup_rate'])

    def test_previous_union_cannot_be_borrowed_as_new_followup_success(self):
        row = self.row('positive', complete=True, previous=True)
        self.assertTrue(row['union_review']); self.assertFalse(row['followup_review'])
        self.assertEqual(row['review_evidence'], [])
        report = score.summarize([row])['positive']
        self.assertEqual(report['followup_rate'], 0.)
        self.assertEqual(report['complete_without_followup_review'], 1)

    def test_completed_candidate_is_retained_while_later_work_is_unfinished(self):
        row = self.row('positive', complete=False, followup=True)
        self.assertTrue(row['followup_review']); self.assertTrue(row['union_review'])
        self.assertFalse(row['unresolved_without_followup_review'])
        self.assertIsNone(score.summarize([row])['positive']['followup_rate'])

    def test_unknown_and_conflicting_groups_are_not_declared_false(self):
        self.assertEqual(score.group_class([]), 'unadjudicated')
        self.assertEqual(score.group_class(['unadjudicated']), 'unadjudicated')
        self.assertEqual(score.group_class(['positive', 'negative']), 'conflicting_reference_matches')
        self.assertEqual(score.group_class(['negative']), 'known_negative')
        self.assertEqual(score.group_class(['positive']), 'known_positive')


if __name__ == '__main__': unittest.main()
