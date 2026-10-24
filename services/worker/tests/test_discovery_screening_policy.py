import unittest

from app.discovery.screening_policy import decide, FLUX_CHECKS, SCENARIOS


def flux(concerns=()):
    return {'status': 'concern' if concerns else 'clear', 'checks': [
        {'test': k, 'status': 'concern' if k in concerns else 'clear'} for k in sorted(FLUX_CHECKS)]}


def model(score):
    return {'state': 'assessed', 'result': {**dict.fromkeys(SCENARIOS, score), 'RAVEN': score}}


class ScreeningPolicy(unittest.TestCase):
    def test_independent_evidence_and_conflicts_keep_their_meaning(self):
        self.assertEqual(decide(flux(), model(.8))['priority'], 'high')
        for v, m in [(flux(), model(.1)), (flux(['odd_even']), model(.8)),
                     (flux(['invalid_transits']), model(.8)),
                     (flux(), {'state': 'unsupported'})]:
            d = decide(v, m)
            self.assertEqual(d['priority'], 'review')
            self.assertTrue(d['review_alert'])
            self.assertFalse(d['validated_planet'])

    def test_missing_or_partial_evidence_is_not_a_full_pass_or_a_negative(self):
        for m in ({'state': 'pending'}, {'state': 'incomplete'}, {'state': 'unsupported'}):
            self.assertEqual(decide(flux(['weak']), m)['priority'], 'unresolved')
        partial = {'status': 'clear', 'checks': [{'test': 'weak', 'status': 'clear'}]}
        self.assertEqual(decide(partial, model(.1))['priority'], 'unresolved')
        self.assertEqual(decide(partial, model(.8))['priority'], 'review')

    def test_measured_concern_can_lower_priority_without_erasing_detection(self):
        d = decide({'status': 'concern', 'checks': [{'test': 'weak', 'status': 'concern'}]}, model(.1))
        self.assertEqual(d['priority'], 'lower')
        self.assertFalse(d['review_alert'])
        self.assertTrue(d['retained'])
        self.assertFalse(d['validated_planet'])

    def test_nonfinite_missing_or_inconsistent_scenarios_are_not_scores(self):
        invalid = [model(float('nan')), model(True), model(1.1)]
        wrong = model(.8); wrong['result']['RAVEN'] = .9; invalid.append(wrong)
        missing = model(.8); del missing['result']['EB']; invalid.append(missing)
        invalid.append({'state': 'unsupported', 'result': model(.8)['result']})
        for m in invalid:
            with self.assertRaises(ValueError): decide(flux(), m)

    def test_duplicate_checks_cannot_manufacture_a_full_pass(self):
        v = flux(); v['checks'].append(v['checks'][0])
        with self.assertRaises(ValueError): decide(v, model(.8))

    def test_native_nsfp_convention_does_not_replace_its_combined_score(self):
        m = model(.99); m['result']['NSFP'] = .91
        self.assertEqual(decide(flux(), m)['model_score'], .99)
        m['result']['NSFP'] = .89
        with self.assertRaises(ValueError): decide(flux(), m)
        m['result']['RAVEN'] = .89
        self.assertEqual(decide(flux(), m)['model_score'], .89)

    def test_catalog_labels_do_not_change_decisions(self):
        m = model(.8); v = flux(['odd_even']); expected = decide(v, m)
        for label in ('CP', 'FP', 'PC'):
            self.assertEqual(decide({**v, 'catalog_label': label}, {**m, 'catalog_label': label}), expected)

    def test_two_intact_transits_with_other_checks_clear_receive_review(self):
        from app.discovery.vetting_policy import apply
        v = flux(['invalid_transits'])
        for check in v['checks']:
            check['description'] = check['test']
        v.update(metrics={'N_transit': 2, 'new_N_transit': 2, 'new_MES': 9.}, thresholds={'MES': 6.2})
        self.assertTrue(apply(v))
        for assessment in [model(.1), model(.8), {'state': 'unsupported'}, {'state': 'incomplete'}]:
            d = decide(v, assessment)
            self.assertEqual(d['priority'], 'review')
            self.assertTrue(d['review_alert'])
            self.assertEqual(d['reason'], 'two_transits_need_more_observations')
            self.assertEqual(d['flux_state'], 'needs_data')
            self.assertFalse(d['validated_planet'])
        # Missing or concerning evidence cannot borrow the two-event rule.
        odd_even = next(c for c in v['checks'] if c['test'] == 'odd_even')
        for state, expected in [('not_evaluated', 'unresolved'), ('concern', 'lower')]:
            odd_even['status'] = state
            self.assertEqual(decide(v, model(.1))['priority'], expected)
        odd_even['status'] = 'clear'
        partial = {**v, 'checks': [c for c in v['checks'] if c['test'] != 'secondary']}
        self.assertEqual(decide(partial, model(.1))['priority'], 'unresolved')
        v['metrics']['new_N_transit'] = 1
        with self.assertRaisesRegex(ValueError, 'missing-data'): decide(v, model(.8))


if __name__ == '__main__':
    unittest.main()
