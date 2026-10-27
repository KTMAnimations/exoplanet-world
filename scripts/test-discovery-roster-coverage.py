import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('audit', Path(__file__).with_name('audit-discovery-roster-coverage.py'))
audit = importlib.util.module_from_spec(spec); spec.loader.exec_module(audit)


class AccountingTests(unittest.TestCase):
    def host(self, tic, disposition='CP'):
        return {'tic': tic, 'products': [{'provenance_name': 'SPOC'}],
                'references': [{'toi': tic+'.01', 'tfopwg_disp': disposition, 'pl_orbper': 2.}]}

    def test_missing_failed_unscorable_and_unreported_scores_stay_in_denominator(self):
        hosts = [self.host(str(i)) for i in range(4)]
        rows = [{'tic': h['tic'], 'references': h['references'], 'state': state, 'scores': scores}
                for h, state, scores in [(hosts[1], 'failed', []), (hosts[2], 'complete', []),
                    (hosts[3], 'complete', [{'toi': '3.01', 'scorable': False}])]]
        result = audit.audit(hosts, rows)
        counts = result['disjoint_signal_outcomes_by_disposition']['CP']
        self.assertEqual(counts, {'all_signals': 4, 'execution_incomplete': 2,
                                 'score_incomplete': 1, 'reference_unscorable': 1})

    def test_alias_does_not_become_strict_recovery_or_planet_truth(self):
        host = self.host('1', 'PC')
        row = {**host, 'state': 'complete', 'scores': [{'toi': '1.01', 'scorable': True,
                'within_declared_search': True, 'observable_periodic': True, 'recovered': False, 'aliases': [1]}]}
        result = audit.audit([host], [row])
        self.assertEqual(result['disjoint_signal_outcomes_by_disposition']['PC']['eligible_not_detected'], 1)
        self.assertEqual(result['overlapping_diagnostics_by_disposition']['PC']['eligible_alias_only'], 1)
        self.assertNotIn('CP', result['disjoint_signal_outcomes_by_disposition'])

    def test_duplicate_outcomes_cannot_inflate_counts(self):
        host = self.host('1'); row = {**host, 'state': 'failed'}
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            audit.audit([host], [row, row])


if __name__ == '__main__':
    unittest.main()
