import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from app.discovery import screening_execution as screening


class ScreeningExecutionTests(unittest.TestCase):
    def test_exact_weak_measurement_does_not_compute_full_phase_series(self):
        for mes, short in ((6.199, True), (6.2, False), (12., False)):
            candidate = {'rank': 1}
            context = {'tic': '123', 'candidates': [candidate]}
            lc = SimpleNamespace(metrics={'tic': 123}, weak_check_metrics=lambda: {'MES': mes})
            with patch.object(screening, 'supported', return_value=True), \
                    patch.object(screening.reports, 'candidate_lightcurve', return_value=lc), \
                    patch.object(screening.reports, 'vet_candidate') as full:
                screening.vet_candidate(None, candidate, context)
            self.assertEqual(lc.metrics, {'tic': 123})
            if short:
                full.assert_not_called()
                self.assertEqual(candidate['vetting']['metrics']['MES'], mes)
                self.assertEqual(candidate['vetting']['remaining_checks'], 'not_evaluated')
            else:
                full.assert_called_once_with(None, candidate, context, _prepared_lightcurve=lc)

    def test_only_finite_published_weak_failure_short_circuits(self):
        for mes, short in ((6.199, True), (6.2, False), (12., False), (np.nan, False), (None, False)):
            candidate = {'rank': 1}
            context = {'tic': '123', 'candidates': [candidate]}
            lc = SimpleNamespace(metrics={'MES': mes}, get_SES_MES=lambda: None)
            with patch.object(screening, 'supported', return_value=True), \
                    patch.object(screening.reports, 'candidate_lightcurve', return_value=lc), \
                    patch.object(screening.reports, 'vet_candidate') as full:
                screening.vet_candidate(None, candidate, context)
            self.assertEqual(full.call_count, 0 if short else 1)
            if short:
                self.assertEqual(candidate['vetting']['status'], 'concern')
                self.assertEqual(candidate['vetting']['remaining_checks'], 'not_evaluated')
            elif mes is not None and np.isfinite(mes):
                full.assert_called_once_with(None, candidate, context, _prepared_lightcurve=lc)
            else:
                full.assert_called_once_with(None, candidate, context)

    def test_changed_dependency_or_failed_precheck_uses_complete_native_path(self):
        for supported in (False, True):
            candidate = {'rank': 1};context = {'tic': '123', 'candidates': [candidate]}
            with patch.object(screening, 'supported', return_value=supported), \
                    patch.object(screening.reports, 'candidate_lightcurve', side_effect=ValueError('bad input')), \
                    patch.object(screening.reports, 'vet_candidate') as full:
                screening.vet_candidate(None, candidate, context)
            full.assert_called_once_with(None, candidate, context)

    def test_fitted_shortcut_changes_only_target_ephemeris_and_never_originals(self):
        candidates = [{'rank': 1, 'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2.,
                       'vetting': {'status': 'clear'}},
                      {'rank': 2, 'period_days': 5., 'epoch_btjd': 2., 'duration_hours': 3.}]
        original = copy.deepcopy(candidates)
        fits = [{'original_rank': 1, 'fit': {'period_days': 3.001, 'epoch_btjd': 1.01, 'duration_hours': 1.9}}]
        seen = []
        def weak(data, candidate, context):
            seen.append((copy.deepcopy(candidate), copy.deepcopy(context['candidates'])))
            return {'status': 'concern', 'execution_policy': screening.VERSION}, None
        with patch.object(screening, '_precheck', side_effect=weak), \
                patch.object(screening.reports, 'vet_candidate') as full:
            result = screening.vet_fitted_hypotheses(None, candidates, fits, {'tic': '123'})
        full.assert_not_called()
        self.assertEqual(candidates, original)
        self.assertEqual(seen[0][1][1], original[1])
        self.assertEqual(seen[0][0]['epoch_bjd_tdb'], 2457001.01)
        self.assertEqual(result[0]['fitted_ephemeris'], fits[0]['fit'])
        self.assertEqual(result[0]['original_ephemeris']['period_days'], 3.)

    def test_fitted_strong_invalid_and_duplicate_fits_follow_existing_contract(self):
        candidates = [{'rank': 1, 'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2.}]
        fits = [{'original_rank': 1, 'fit': {'error': 'no fit'}}]
        with patch.object(screening, '_precheck') as weak, \
                patch.object(screening.reports, 'vet_candidate') as full:
            result = screening.vet_fitted_hypotheses(None, candidates, fits, {'tic': '123'})
        weak.assert_not_called();full.assert_not_called()
        self.assertEqual(result[0]['state'], 'not_evaluated')
        with self.assertRaises(ValueError):
            screening.vet_fitted_hypotheses(None, candidates, fits * 2, {})

    def test_strong_candidates_never_share_the_prepared_object(self):
        candidates = [{'rank': rank} for rank in (1, 2)]
        context = {'tic': '123', 'candidates': candidates}
        curves = [SimpleNamespace(metrics={'MES': 12.}, get_SES_MES=lambda: None) for _ in candidates]
        with patch.object(screening, 'supported', return_value=True), \
                patch.object(screening.reports, 'candidate_lightcurve', side_effect=curves) as prepare, \
                patch.object(screening.reports, 'vet_candidate') as full:
            for candidate in candidates:
                screening.vet_candidate(None, candidate, context)
        self.assertEqual(prepare.call_count, 2)
        self.assertEqual(full.call_count, 2)
        for call, curve in zip(full.call_args_list, curves):
            self.assertIs(call.kwargs['_prepared_lightcurve'], curve)


if __name__ == '__main__':
    unittest.main()
