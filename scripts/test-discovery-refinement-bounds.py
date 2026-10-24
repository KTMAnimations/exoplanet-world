import unittest
from discovery_refinement_bounds import possible_period_recovery


class RecoveryBounds(unittest.TestCase):
    def test_a_reference_outside_every_allowed_fit_cannot_be_recovered(self):
        proposal = {'period_days': 11.7173, 'duration_hours': .5}
        self.assertFalse(possible_period_recovery(proposal, [{'pl_orbper': 11.3071674}]))

    def test_nearby_and_boundary_solutions_are_never_skipped(self):
        proposal = {'period_days': 3., 'duration_hours': 2.4}
        for reference in (3., 2.9, 3.1, 3.1 / .999):
            with self.subTest(reference=reference):
                self.assertTrue(possible_period_recovery(proposal, [{'pl_orbper': reference}]))
        self.assertTrue(possible_period_recovery(proposal, [{'pl_orbper': 10.}, {'pl_orbper': 3.}]))

    def test_unsupported_inputs_keep_work_instead_of_asserting_a_miss(self):
        self.assertTrue(possible_period_recovery({}, [{'pl_orbper': 3.}]))
        self.assertTrue(possible_period_recovery({'period_days': 3., 'duration_hours': 2.}, []))
        self.assertTrue(possible_period_recovery({'period_days': 3., 'duration_hours': 2.}, [{'pl_orbper': None}]))


if __name__ == '__main__':
    unittest.main()
