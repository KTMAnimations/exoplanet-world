import copy
import unittest
from unittest.mock import patch

from app.discovery.fitted_vetting import vet_fitted_hypotheses, valid_ephemeris


class FittedVettingTests(unittest.TestCase):
    def test_separate_complete_evaluation_keeps_photons_companions_and_original_results(self):
        candidates = [dict(rank=i, period_days=3. + i, epoch_btjd=1500., duration_hours=2.,
                           vetting={'status': 'concern', 'checks': [{'test': 'weak', 'status': 'concern'}]})
                      for i in (1, 2)]
        before = copy.deepcopy(candidates)
        fit = dict(period_days=4.001, epoch_btjd=1512.003, duration_hours=2.5)
        data = object()

        def vet(actual_data, candidate, context):
            self.assertIs(actual_data, data)
            self.assertEqual(context['candidates'][1], before[1])
            self.assertIs(context['candidates'][0], candidate)
            self.assertEqual(candidate['epoch_bjd_tdb'], 2458512.003)
            self.assertNotIn('vetting', candidate)
            candidate['vetting'] = {'status': 'concern', 'checks': [{'test': 'odd_even', 'status': 'concern'}]}

        with patch('app.discovery.fitted_vetting.vet_candidate', side_effect=vet):
            result = vet_fitted_hypotheses(data, candidates, [{'original_rank': 1, 'fit': fit}], {'tic': '123'})
        self.assertEqual(candidates, before)
        self.assertEqual(result[0]['original_ephemeris']['period_days'], 4.)
        self.assertEqual(result[0]['fitted_ephemeris'], fit)
        self.assertEqual(result[0]['vetting']['checks'], [{'test': 'odd_even', 'status': 'concern'}])

    def test_missing_or_invalid_fit_never_becomes_a_pass(self):
        candidate = dict(rank=1, period_days=3., epoch_btjd=1500., duration_hours=2.)
        for fit in ({'error': 'Fit did not converge'}, {},
                    dict(period_days=float('nan'), epoch_btjd=1500., duration_hours=2.),
                    dict(period_days=3., epoch_btjd=1500., duration_hours=73.)):
            with patch('app.discovery.fitted_vetting.vet_candidate') as vet:
                result = vet_fitted_hypotheses(None, [candidate], [{'original_rank': 1, 'fit': fit}], {})
            vet.assert_not_called()
            self.assertEqual(result[0]['state'], 'not_evaluated')
            self.assertNotIn('vetting', result[0])
        self.assertFalse(valid_ephemeris(dict(period_days=True, epoch_btjd=1., duration_hours=1.)))

    def test_fit_origin_must_be_unambiguous(self):
        c = dict(rank=1, period_days=3., epoch_btjd=1500., duration_hours=2.)
        with self.assertRaises(ValueError):
            vet_fitted_hypotheses(None, [c, c], [], {})
        with self.assertRaises(ValueError):
            vet_fitted_hypotheses(None, [c], [{'original_rank': 2, 'fit': {}}], {})
        with self.assertRaises(ValueError):
            vet_fitted_hypotheses(None, [c], [{'original_rank': 1, 'fit': {}}] * 2, {})


if __name__ == '__main__':
    unittest.main()
