"""Frozen validation scores and live-path fallback for covariance review."""

import json
import copy
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from app.discovery.covariance import pipeline, review
from app.discovery import survey, reports


FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "discovery_covariance_scores.json").read_text())


class CovarianceLiveTests(TestCase):
    def test_covariance_alternatives_cannot_mask_secondary_eclipses(self):
        target = dict(rank=1, period_days=4., epoch_btjd=1001., duration_hours=2., snr=30., transits=7,
                      analysis_lane=None, covariance_review={'origin': 'covariance'}, vetting={'status': 'not_evaluated'})
        alternate = {**target, 'rank': 2, 'period_days': 2., 'vetting': {'status': 'clear'}}
        secondary = {**target, 'rank': 3, 'epoch_btjd': 1003., 'analysis_lane': 'baseline',
                     'covariance_review': {'origin': 'native'}, 'vetting': {'status': 'clear'}}
        companion = {**secondary, 'rank': 4, 'period_days': 2.73}
        supplemental = {**companion, 'rank': 5, 'analysis_lane': 'enhanced'}
        result = {'reference_covered_sectors': [54], 'products': [{'sector': 54}, {'sector': 55}],
                  'candidates': [target, alternate, secondary, companion, supplemental]}
        selected = reports.covariance_companions(result, target, [54])
        self.assertEqual([c['rank'] for c in selected], [4])
        t = np.arange(1000, 1027, 1/1440)
        from app.discovery.science import phase, candidate_mask
        flux = np.ones(len(t)); primary = abs(phase(t, 4., 1001.)) < 1/24
        eclipse = abs(phase(t, 4., 1003.)) < 1/24
        flux[primary] -= .01; flux[eclipse] -= .005
        data = np.rec.fromarrays([t, flux, flux, np.full(len(t), .001), np.ones(len(t))],
                                 names=['time_btjd', 'raw_normalized', 'detrended_normalized', 'flux_error', 'included_in_search'])
        class Captured:
            def __init__(self, tic, time, raw, values, error, *args, **kwargs):
                self.time, self.flux = time, values
        with patch('app.discovery.leo_ses.DiscoveryLightCurve', Captured):
            measured = reports.candidate_lightcurve(data, {**target, '_tic': '123'}, result['candidates'], companions=selected)
        # A half-period proposal or a second phase must never remove the
        # eclipse that the complete target assessment is supposed to test.
        excluded = candidate_mask(t, [target, companion], exclude_rank=1)
        np.testing.assert_array_equal(measured.time[np.isin(measured.time, t[eclipse])], t[eclipse & ~excluded])
        self.assertTrue(np.any(measured.flux == .995))

    def test_new_covariance_flux_assessment_protects_transits_and_preserves_original_photons(self):
        from app.discovery.cadence import read_table, write_table
        from app.discovery.science import detrend, phase
        from app.discovery.covariance.policy import VERSION
        times = np.arange(1000., 1027., 10 / 1440)
        sectors = np.ones(len(times))
        inside = abs(phase(times, 2.3, 1001.2)) < .07
        corrected = 1 + .01 * np.sin(times / 4) - .002 * inside + np.random.default_rng(61).normal(0, .0001, len(times))
        old_trend = detrend(times, corrected, sectors, 2.)
        rows = np.column_stack([times, corrected, corrected, corrected / old_trend,
                                np.full(len(times), .0001) / old_trend, sectors, np.ones(len(times))])
        candidate = {'rank': 1, 'period_days': 2.3, 'epoch_btjd': 1001.2, 'duration_hours': 3.36,
                     'snr': 20., 'transits': 10, 'matches': [], 'vetting': {'status': 'not_evaluated'},
                     'covariance_review': {'version': VERSION, 'origin': 'covariance', 'alert': True, 'score': 2.3,
                                           'photometry_file': 'curve-123-covariance.npz'}}
        result = {'tic': '123', 'known': {'signals': []}, 'candidates': [candidate]}
        def evaluate(data, selected, context, **kwargs):
            self.assertIs(context, result)
            selected['vetting'] = {'status': 'clear', 'metrics': {'MES': 20.}}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp); path = directory / 'curve-123-covariance.npz'
            write_table(path, ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search'], rows)
            original = path.read_bytes()
            with patch.object(reports, 'vet_candidate', side_effect=evaluate):
                reports.vet_covariance_hypothesis(directory, result, candidate)
            data = read_table(directory / candidate['vetting']['photometry_policy']['file'])
            self.assertEqual(path.read_bytes(), original)
            np.testing.assert_array_equal(data['corrected_normalized'], corrected)
            np.testing.assert_allclose(data['flux_error'] * corrected / data['detrended_normalized'], .0001, rtol=1e-14)
            self.assertEqual(candidate['covariance_review']['score'], 2.3)
            self.assertEqual(candidate['snr'], 20.)
            self.assertEqual(candidate['vetting']['sector_measurements'][0]['sector'], 1)
            self.assertEqual(reports.lane_data(directory, result, candidate, None).dtype.names, data.dtype.names)

    def test_observed_event_group_preserves_alert_union_and_one_complete_assessment(self):
        from app.discovery.timing_refinement import review_groups
        from app.discovery.covariance.policy import VERSION
        candidates = [{'rank': 1, 'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2.,
                       'vetting': {'status': 'clear', 'checks': [{'test': 'shape', 'status': 'clear'}]},
                       'covariance_review': {'version': VERSION, 'alert': False, 'source_sectors': [54]}},
                      {'rank': 2, 'period_days': 3.00001, 'epoch_btjd': 1., 'duration_hours': 2.,
                       'vetting': {'status': 'concern', 'checks': [{'test': 'shape', 'status': 'concern'}]},
                       'covariance_review': {'version': VERSION, 'alert': True, 'source_sectors': [54]}},
                      {'rank': 3, 'period_days': 1.5, 'epoch_btjd': 1., 'duration_hours': 2.,
                       'vetting': {'status': 'not_evaluated'},
                       'covariance_review': {'version': VERSION, 'alert': True, 'source_sectors': [54]}}]
        pipeline.annotate_event_groups([(c, c['covariance_review']) for c in candidates], np.arange(0, 27, .01))
        groups = review_groups(candidates)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0][1]['rank'], 2)
        self.assertEqual(groups[0][1]['vetting']['checks'][0]['status'], 'concern')
        self.assertEqual(candidates[0]['vetting']['status'], 'clear')
        self.assertEqual(candidates[2]['covariance_review']['event_group_rank'], 3)

    def test_new_scope_version_retains_the_frozen_followup_decision(self):
        from app.discovery.catalog_policy import followup_eligible
        from app.discovery.covariance.policy import VERSION
        for flux in ['clear', 'concern', 'not_evaluated']:
            candidate = {'matches': [], 'vetting': {'status': flux},
                         'covariance_review': {'version': VERSION, 'alert': False}}
            self.assertFalse(followup_eligible(candidate))
            candidate['covariance_review']['alert'] = True
            self.assertTrue(followup_eligible(candidate))

    def test_expired_reference_restores_only_original_hash_pinned_exposure(self):
        import hashlib
        row = FIXTURES[0]
        times = np.arange(2769., 2796., 1 / 48)
        curve = {'time': times, 'flux': 1 + .00001 * np.sin(times), 'raw': np.ones(len(times)),
                 'error': np.full(len(times), .001), 'sector': np.full(len(times), 54),
                 'metadata': {'pipeline': 'SPOC'}}
        request = {'survey': True, 'shared': True, 'period_min': .5, 'period_max': 15, 'mask_known': False}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            fits = directory / 'original.fits'; fits.write_bytes(b'original public photons')
            product = {'sector': 54, 'pipeline': 'SPOC', 'uri': 'mast:TESS/product/original_lc.fits',
                       'obsid': '123', 'sha256': hashlib.sha256(fits.read_bytes()).hexdigest()}
            result = {'tic': '123', 'star': {}, 'known': {'signals': []}, 'candidates': [],
                      'products': [product, {'sector': 55, 'pipeline': 'SPOC'}],
                      'reference_covered_sectors': [54], 'analysis_lanes': {'baseline': {'covered_sectors': [54]}}}
            with patch('app.discovery.archive.download_product', return_value=fits) as download, \
                    patch('app.discovery.science.load_curve', return_value=curve), \
                    patch.object(pipeline, 'search', return_value={'candidates': [row['gp']],
                        'noise_fit': row['noise_fit'], 'precision_preparation': {}, 'stages': {}}) as search:
                pipeline.apply_saved(directory, result, request)
            download.assert_called_once()
            self.assertEqual(download.call_args.args[0]['sequence_number'], 54)
            for actual, expected in zip(search.call_args.args[:3], pipeline.bin_photons(curve)):
                np.testing.assert_array_equal(actual, expected)
            self.assertEqual(result['covariance_review']['retained_input']['archive_restoration']['sha256'], product['sha256'])
            self.assertTrue((directory / 'curve-123-covariance.npz').exists())
            self.assertFalse((directory / 'curve-123-baseline.npz').exists())
            self.assertEqual(result['candidates'][0]['covariance_review']['photometry_file'], 'curve-123-covariance.npz')
            product['sha256'] = '0' * 64
            with patch('app.discovery.archive.download_product', return_value=fits), \
                    patch('app.discovery.science.load_curve') as decoder:
                with self.assertRaisesRegex(ValueError, 'differ'):
                    pipeline.apply_saved(directory, result, request)
            decoder.assert_not_called()

    def test_supplemental_photons_cannot_disable_or_supply_features_to_reference_review(self):
        row = FIXTURES[0]
        native = {**copy.deepcopy(row['native']), 'analysis_lane': 'baseline', 'lane_rank': 1}
        extra = {**copy.deepcopy(native), 'analysis_lane': 'enhanced', 'rank': 2}
        result = {'tic': '198386011', 'star': {}, 'known': {'signals': []}, 'candidates': [native, extra],
                  'products': [{'sector': 54, 'pipeline': 'SPOC'}, {'sector': 55, 'pipeline': 'SPOC'}],
                  'reference_covered_sectors': [54], 'analysis_lanes': {'baseline': {'covered_sectors': [54]}}}
        times = np.arange(2769, 2796, 1 / 48)
        reference = {'time': times, 'flux': np.ones(len(times)), 'error': np.full(len(times), .001),
                     'sector': np.full(len(times), 54), 'metadata': {'pipeline': 'SPOC'}}
        supplemental = {**reference, 'time': times + 1000, 'flux': np.zeros(len(times)), 'sector': np.full(len(times), 55)}
        request = {'survey': True, 'shared': True, 'sectors': [54], 'period_min': .5, 'period_max': 15, 'mask_known': False}
        response = {'candidates': [row['gp']], 'noise_fit': row['noise_fit'], 'precision_preparation': {}, 'stages': {}}
        with patch.object(pipeline, 'search', return_value=response) as search:
            pipeline.apply(result, [supplemental, reference], request)
        for actual, expected in zip(search.call_args.args[:3], pipeline.bin_photons(reference)):
            np.testing.assert_array_equal(actual, expected)
        self.assertEqual(result['covariance_review']['state'], 'complete')
        self.assertEqual(result['covariance_review']['native_hypotheses'], 1)
        self.assertEqual(result['covariance_review']['source_sectors'], [54])
        self.assertNotIn('covariance_review', extra)
        self.assertAlmostEqual(native['covariance_review']['score'], row['expected_score'], places=12)
        self.assertEqual(result['candidates'][-1]['covariance_review']['photometry_lane'], 'baseline')
        self.assertEqual(reports.photometry_lane(result['candidates'][-1]), 'baseline')
        # Missing/multi-sector reference lineage fails closed.
        result['analysis_lanes']['baseline']['covered_sectors'] = [54, 55]
        with patch.object(pipeline, 'search') as search:
            pipeline.apply(result, [reference, supplemental], request)
        search.assert_not_called()
        self.assertEqual(result['covariance_review']['state'], 'out_of_domain')

    def test_saved_reference_error_scale_is_restored_and_original_table_is_immutable(self):
        row = FIXTURES[0]
        result = {'tic': '123', 'star': {}, 'known': {'signals': []}, 'candidates': [],
                  'products': [{'sector': 54, 'pipeline': 'SPOC'}, {'sector': 55, 'pipeline': 'SPOC'}],
                  'reference_covered_sectors': [54], 'analysis_lanes': {'baseline': {'covered_sectors': [54]}},
                  'covariance_review': {'state': 'out_of_domain'}}
        request = {'survey': True, 'shared': True, 'period_min': .5, 'period_max': 15, 'mask_known': False}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / 'curve-123-baseline.csv'
            data = np.array([[2769., 1.1, 1., .001, 54], [2770., 1.2, 1., .002, 54]])
            np.savetxt(path, data, delimiter=',', header='time_btjd,corrected_normalized,detrended_normalized,flux_error,sector', comments='')
            original = path.read_bytes()
            with patch.object(pipeline, 'search', return_value={
                'candidates': [row['gp']], 'noise_fit': row['noise_fit'], 'precision_preparation': {}, 'stages': {}}) as search:
                pipeline.apply_saved(directory, result, request)
            np.testing.assert_allclose(search.call_args.args[2], [.0011, .0024])
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(result['covariance_review']['retained_input']['new_observations'])
            self.assertEqual(result['covariance_review']['state'], 'complete')
            candidate = result['candidates'][0]
            selected = reports.lane_data(directory, result, candidate, None)
            np.testing.assert_array_equal(selected['sector'], [54, 54])
            result['reference_covered_sectors'] = [55]
            with self.assertRaisesRegex(ValueError, 'do not match'):
                pipeline.apply_saved(directory, result, request)

    def test_frozen_validation_scores_exactly_reproduced(self):
        for row in FIXTURES:
            self.assertAlmostEqual(
                review.predict(row["gp"], row["native"], row),
                row["expected_score"], places=12,
            )

    def test_unavailable_odd_even_matches_training_without_hiding_measured_discrepancy(self):
        row = copy.deepcopy(FIXTURES[0])
        events = row['gp']['joint_assessment']['events']
        index = review.GP_FEATURES.index('odd_even_sigma')
        for value, expected in [(None, 0.), (0., 0.), (12., 12.), (50., 30.)]:
            with self.subTest(value=value):
                events['odd_even_sigma_full_covariance'] = value
                self.assertEqual(review.gp_features(row['gp'], row)[index], expected)
        events.pop('odd_even_sigma_full_covariance')
        self.assertEqual(review.gp_features(row['gp'], row)[index], 0.)

    def test_qualified_survey_preserves_native_and_adds_separate_covariance_hypothesis(self):
        row = FIXTURES[0]
        native = {**row["native"], "analysis_lane": "baseline", "lane_rank": 1,
                  "depth_ppm": 4500., "transits": 19, "matches": []}
        result = {"tic": "198386011", "star": {},
                  "known": {"signals": [], "checks": [{"status": "checked"}]},
                  "candidates": [native]}
        times = np.arange(2769, 2796, 1 / 48)
        curve = {"time": times, "flux": np.ones(len(times)), "error": np.full(len(times), .001),
                 "sector": np.full(len(times), 54), "metadata": {"pipeline": "SPOC"}}
        request = {"survey": True, "shared": True, "period_min": .5,
                   "period_max": 15, "mask_known": False}
        with patch.object(pipeline, "search", return_value={
            "candidates": [row["gp"]], "noise_fit": row["noise_fit"],
            "precision_preparation": {}, "stages": {},
        }):
            pipeline.apply(result, [curve], request)
        self.assertEqual(result["covariance_review"]["state"], "complete")
        self.assertEqual(result["candidates"][0]["vetting"], native["vetting"])
        self.assertTrue(result["candidates"][0]["covariance_review"]["alert"])
        self.assertEqual(result["candidates"][1]["analysis_lane"], None)
        self.assertTrue(result["candidates"][1]["covariance_review"]["alert"])
        self.assertNotEqual(result["candidates"][0]["rank"], result["candidates"][1]["rank"])
        rows = survey.summarize({"results": [result]})
        self.assertEqual(len(rows), 1, 'Equivalent complete assessments describe one observed event sequence')
        promoted = rows[0]
        self.assertEqual(result['candidates'][1]['vetting']['status'], 'not_evaluated')
        self.assertEqual(result['candidates'][1]['covariance_review']['event_group_rank'], native['rank'])
        self.assertTrue(promoted["followup_eligible"])
        self.assertEqual(survey.signal_group(promoted), "shortlist")

    def test_covariance_failure_keeps_original_review(self):
        native = FIXTURES[0]["native"]
        result = {"tic": "198386011", "candidates": [native]}
        times = np.arange(10, 11, 1 / 48)
        curve = {"time": times, "flux": np.ones(len(times)), "error": np.full(len(times), .001),
                 "sector": np.full(len(times), 54), "metadata": {"pipeline": "SPOC"}}
        request = {"survey": True, "shared": True, "period_min": .5,
                   "period_max": 15, "mask_known": False}
        with patch.object(pipeline, "search", side_effect=ValueError("qualification failed")):
            pipeline.apply(result, [curve], request)
        self.assertEqual(result["covariance_review"]["state"], "unavailable")
        self.assertEqual(result["candidates"], [native])
