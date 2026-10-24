import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('ephemerides', Path(__file__).with_name('audit-discovery-ephemerides.py'))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class ReferenceSelection(unittest.TestCase):
    def row(self, **updates):
        return {'pl_name': 'test b', 'pl_tsystemref': 'BJD-TDB', 'pl_orbper': 3.,
                'pl_orbpererr1': .0001, 'pl_orbpererr2': -.0001,
                'pl_tranmid': 2457000., 'pl_tranmiderr1': .001, 'pl_tranmiderr2': -.001,
                'pl_pubdate': '2020-01', 'pl_refname': 'paper', **updates}

    def test_uncertain_time_system_and_identity_are_not_guessed(self):
        truth = {'pl_orbper': 3.}
        self.assertEqual(audit.select_reference(truth, [self.row(pl_tsystemref='BJD')], 2458000.)['state'], 'no_explicit_tdb_reference')
        self.assertEqual(audit.select_reference(truth, [self.row(), self.row(pl_name='test c')], 2458000.)['state'], 'ambiguous_identity')

    def test_period_and_epoch_stay_paired_in_best_published_row(self):
        first = self.row(pl_orbpererr1=.01, pl_orbpererr2=-.01, pl_tranmiderr1=.00001)
        second = self.row(pl_orbper=3.001, pl_tranmid=2457000.002, pl_tranmiderr1=.002)
        selected = audit.select_reference({'pl_orbper': 3.}, [first, second], 2458000.)
        self.assertEqual(selected['row'], second)
        self.assertEqual(selected['eligible_published_rows'], 2)

    def test_original_tolerance_cannot_expand_when_reference_changes(self):
        candidate = {'period_days': 3., 'epoch_btjd': 1000.}
        self.assertTrue(audit.match(candidate, 3., 2458000.02, 1.))
        self.assertFalse(audit.match(candidate, 3., 2458000.1, 1.))
        self.assertFalse(audit.match(candidate, 3.01, 2458000., 1.))


if __name__ == '__main__':
    unittest.main()
