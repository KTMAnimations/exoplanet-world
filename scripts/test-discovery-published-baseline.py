#!/usr/bin/env python3
"""A supplemental periodic trend needs measured support and untouched photons."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
spec = importlib.util.spec_from_file_location('published_study', Path(__file__).with_name('study-discovery-published-baseline.py'))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)
prep_spec = importlib.util.spec_from_file_location('multisector_prep', Path(__file__).with_name('prepare-discovery-multisector-study.py'))
prep = importlib.util.module_from_spec(prep_spec)
prep_spec.loader.exec_module(prep)


class PeriodicTrend(unittest.TestCase):
    def test_white_noise_does_not_trigger_an_unjustified_cosine_fit(self):
        t = np.arange(0., 20., .02)
        flux = 1 + np.random.default_rng(714).normal(0., .001, len(t))
        before = flux.copy()
        trend, report = study.periodic_trend(t, flux, np.ones(len(t), int))
        self.assertIsNone(trend)
        self.assertEqual(report['status'], 'not_applicable')
        np.testing.assert_array_equal(flux, before)

    def test_supported_periodic_variability_is_modelled_without_modifying_input(self):
        t = np.arange(0., 13., .02)
        flux = 1 + .02 * np.sin(2 * np.pi * t / .7) + np.random.default_rng(191).normal(0., .001, len(t))
        before = flux.copy()
        trend, report = study.periodic_trend(t, flux, np.ones(len(t), int))
        self.assertEqual(report['status'], 'complete')
        self.assertLess(abs(report['trial_period_days'] / .7 - 1), .01)
        self.assertLess(np.std(flux / trend), np.std(flux) / 3)
        self.assertEqual(len(trend), len(t))
        np.testing.assert_array_equal(flux, before)

    def test_fast_variability_cannot_use_a_trend_below_the_transit_timescale(self):
        t = np.arange(0., 8., .005)
        flux = 1 + .02 * np.sin(2 * np.pi * t / .07)
        trend, report = study.periodic_trend(t, flux, np.ones(len(t), int))
        self.assertIsNone(trend)
        self.assertIn('shorter than three minimum transit', report['reason'])


class FixedFiltering(unittest.TestCase):
    def test_later_long_transit_masks_do_not_remove_initial_measurements(self):
        t = np.arange(0., 4., .01)
        f = 1 + .01 * np.sin(2 * np.pi * t / 2.)
        original = f.copy()
        labels = np.ones(len(t))
        mask = (t > 1) & (t < 3)
        fixed, fixed_report = study.published_trend_model(t, np.ones(len(t)), refit=False)
        adaptive, adaptive_report = study.published_trend_model(t, np.ones(len(t)), refit=True)
        initial = fixed(t, f, labels, .25, np.zeros(len(t), bool)).copy()
        adaptive(t, f, labels, .25, np.zeros(len(t), bool))
        preserved = fixed(t, f, labels, .25, mask)
        depleted = adaptive(t, f, labels, .25, mask)
        self.assertTrue(np.isfinite(initial).all())
        np.testing.assert_array_equal(preserved, initial)
        self.assertGreater(np.sum(~np.isfinite(depleted)), 100)
        self.assertEqual(len(fixed_report['evaluations']), 1)
        self.assertEqual(len(adaptive_report['evaluations']), 2)
        np.testing.assert_array_equal(f, original)

    def test_fixed_model_cannot_reuse_a_trend_for_different_timestamps(self):
        t = np.arange(0., 4., .01)
        trend, _ = study.published_trend_model(t, np.ones(len(t)), refit=False)
        trend(t, np.ones(len(t)), np.ones(len(t)), .25)
        with self.assertRaisesRegex(ValueError, 'cadence identity'):
            trend(t + .01, np.ones(len(t)), np.ones(len(t)), .25)


class PreparedPhotons(unittest.TestCase):
    def prepare(self, folder):
        curves = []
        for sector, start in [(99, 2.), (1751, 1.)]:
            t = np.arange(start, start + 3., .01)
            flux = 1. + .01 * np.sin(t)
            curves.append(dict(time=t, raw=flux + .002, flux=flux,
                               error=np.linspace(.001, .002, len(t)), sector=np.full(len(t), sector),
                               metadata={'sector': sector, 'pipeline': 'test-fixture'}))
        rows, columns = prep.pack_curves(curves)
        np.savez_compressed(folder / 'input-curves.npz', rows=rows, columns=columns)
        record = dict(state='prepared', tic='123', partition='development',
                      arrays_sha256=study.digest(folder / 'input-curves.npz'),
                      inputs=[{'metadata': c['metadata']} for c in curves])
        (folder / 'input-curves.json').write_text(json.dumps(record))
        return curves

    def test_multiple_observations_round_trip_with_exact_errors_and_photons(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            curves = self.prepare(folder)
            restored, _, _ = study.load_prepared_curves(folder, '123')
            expected = {c['metadata']['sector']: c for c in curves}
            self.assertEqual(len(restored), 2)
            for actual in restored:
                for key in ('time', 'raw', 'flux', 'error', 'sector'):
                    np.testing.assert_array_equal(actual[key], expected[actual['metadata']['sector']][key])

    def test_changed_or_wrong_target_artifacts_cannot_enter_search(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            self.prepare(folder)
            with self.assertRaisesRegex(ValueError, 'different target'):
                study.load_prepared_curves(folder, '456')
            with (folder / 'input-curves.npz').open('ab') as stream:
                stream.write(b'changed')
            with self.assertRaisesRegex(ValueError, 'changed after validation'):
                study.load_prepared_curves(folder, '123')

    def test_separate_sector_search_preserves_original_photons_and_uncertainties(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            curves = self.prepare(folder)
            digest = study.digest(folder / 'input-curves.npz')
            selected, record, _ = study.load_prepared_curves(folder, '123', [1751])
            self.assertEqual(len(selected), 1)
            expected = next(c for c in curves if c['metadata']['sector'] == 1751)
            for key in ('time', 'raw', 'flux', 'error', 'sector'):
                np.testing.assert_array_equal(selected[0][key], expected[key])
            self.assertEqual(selected[0]['metadata'], expected['metadata'])
            self.assertEqual(len(record['inputs']), 2)
            self.assertEqual(study.digest(folder / 'input-curves.npz'), digest)
            for invalid in ([], [1751, 1751], [123]):
                with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'Selected study sectors'):
                    study.load_prepared_curves(folder, '123', invalid)

    def test_unusable_sector_is_explicit_without_discarding_valid_observations(self):
        from app.discovery import archive, science
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            curve = self.prepare(folder)[0]
            artifact = folder / 'fixture.fits'
            artifact.write_bytes(b'mocked-download')
            case = {'tic': '123', 'products': [{'dataURL': 'bad-sector'}, {'dataURL': 'valid-sector'}],
                    'coverage_selection': {'requested_sectors': [10, 99]}}
            with patch.object(archive, 'download_product', return_value=artifact), patch.object(
                    science, 'load_curve', side_effect=[archive.ArchiveError('No usable measurements'), curve]):
                outcome = prep.prepare_case(case, folder / 'prepared', folder)
            self.assertEqual(outcome['state'], 'prepared_partial')
            restored, record, _ = study.load_prepared_curves(folder / 'prepared/cases/123', '123')
            self.assertEqual(len(record['input_failures']), 1)
            self.assertEqual(record['input_failures'][0]['product']['dataURL'], 'bad-sector')
            for key in ('time', 'raw', 'flux', 'error', 'sector'):
                np.testing.assert_array_equal(restored[0][key], curve[key])

    def test_all_unusable_sectors_remain_a_failed_case(self):
        from app.discovery import archive, science
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            artifact = folder / 'fixture.fits'
            artifact.write_bytes(b'mocked-download')
            case = {'tic': '123', 'products': [{'dataURL': 'bad-sector'}], 'coverage_selection': {}}
            with patch.object(archive, 'download_product', return_value=artifact), patch.object(
                    science, 'load_curve', side_effect=archive.ArchiveError('No usable measurements')):
                outcome = prep.prepare_case(case, folder / 'prepared', folder)
            self.assertEqual(outcome['state'], 'failed')
            record = json.loads((folder / 'prepared/cases/123/input-curves.json').read_text())
            self.assertEqual(len(record['input_failures']), 1)
            self.assertFalse((folder / 'prepared/cases/123/input-curves.npz').exists())


class BlindNoiseSeeds(unittest.TestCase):
    def test_only_supported_blind_proposals_mask_noise_training(self):
        t = np.arange(0., 12., .01)
        f, s = np.ones(len(t)), np.ones(len(t))
        signal = dict(rank=1, period_days=3., epoch_btjd=.5, duration_hours=2., snr=8., transits=4)
        weak = {**signal, 'rank': 2, 'epoch_btjd': 1., 'snr': 6.}
        profile = {'state': 'complete', 'candidates': [signal, weak]}
        result = {'profiles': {'fixed-biweight-quarter-day': profile}}
        # Deliberately contradictory catalog metadata cannot affect the mask.
        a, info = study.blind_sho_seed({'tic': '123'}, result, t, f, s)
        b, _ = study.blind_sho_seed({'tic': '123', 'references': [{'pl_orbper': 9., 'pl_tranmid': 0.}]}, result, t, f, s)
        np.testing.assert_array_equal(a, b)
        self.assertEqual(len(info['proposals']), 1)
        self.assertTrue(a[np.argmin(abs(t - .5))])
        self.assertFalse(a[np.argmin(abs(t - 1.))])
        with self.assertRaisesRegex(ValueError, 'completed blind quarter-day'):
            study.blind_sho_seed({'tic': '123'}, {'profiles': {}}, t, f, s)

    def test_pinned_prior_search_must_have_identical_photons(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            t = np.arange(0., 4., .01)
            f, s = np.ones(len(t)), np.ones(len(t))
            artifact = folder / 'fixed-biweight-quarter-day.npz'
            columns = ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search']
            np.savez_compressed(artifact, rows=np.column_stack([t, f, f, f, f * .001, s, s]), columns=columns)
            seed = {'tic': '123', 'partition': 'development', 'state': 'complete', 'input_sha256': 'same-input',
                    'profiles': {'fixed-biweight-quarter-day': {'state': 'complete', 'candidates': []}}}
            path = folder / 'result.json'; path.write_text(json.dumps(seed))
            case = {'tic': '123', 'blind_seed_result': {'path': str(path), 'sha256': study.digest(path), 'arrays_sha256': study.digest(artifact)}}
            result = {'input_sha256': 'same-input'}
            mask, _ = study.blind_sho_seed(case, result, t, f, s)
            self.assertFalse(mask.any())
            with self.assertRaisesRegex(ValueError, 'cadence identity'):
                study.blind_sho_seed(case, result, t + .01, f, s)
            with self.assertRaisesRegex(ValueError, 'different input photons'):
                study.blind_sho_seed({**case, 'tic': '456'}, result, t, f, s)
            with artifact.open('ab') as stream:
                stream.write(b'changed')
            with self.assertRaisesRegex(ValueError, 'arrays changed'):
                study.blind_sho_seed(case, result, t, f, s)


class ProfileCheckpoints(unittest.TestCase):
    def test_interrupted_host_resumes_without_repeating_finished_search(self):
        from app.discovery import science
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            upstream, output = root / 'inputs', root / 'outputs'
            inputs = upstream / 'cases/123'; inputs.mkdir(parents=True)
            PreparedPhotons().prepare(inputs)
            case = {'tic': '123', 'partition': 'development',
                    'products': [{'sequence_number': 99}, {'sequence_number': 1751}],
                    'search_options': {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}}
            profiles = {k: study.PROFILES[k] for k in ('original', 'upper-robust-one-day')}
            columns = ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search']

            def result():
                return {'csv_data': np.ones((10, 7)), 'columns': columns, 'candidates': [], 'search_policy': {}}

            with patch.object(study, 'PREPARED_INPUTS', True), patch.object(study, 'PROFILES', profiles), patch.object(
                    science, 'bounded_combined_curves', side_effect=lambda curves, options: (curves, {})):
                with patch.object(science, 'enhanced_search', side_effect=[result(), KeyboardInterrupt]):
                    with self.assertRaises(KeyboardInterrupt):
                        study.run_case((case, upstream, output))
                folder = output / 'cases/123'
                checkpoint = json.loads((folder / 'checkpoint.json').read_text())
                self.assertEqual(set(checkpoint['profiles']), {'original'})
                self.assertFalse((folder / 'result.json').exists())
                first = folder / 'original.npz'
                before = study.digest(first), first.stat().st_mtime_ns
                with patch.object(science, 'enhanced_search', return_value=result()) as search:
                    self.assertEqual(study.run_case((case, upstream, output))['state'], 'complete')
                    search.assert_called_once()
                self.assertEqual(before, (study.digest(first), first.stat().st_mtime_ns))
                finished = json.loads((folder / 'result.json').read_text())
                self.assertEqual(set(finished['profiles']), set(profiles))
                with self.assertRaisesRegex(ValueError, 'changed inputs or implementation'):
                    study.resume_profiles(folder, {**finished, 'case_sha256': 'different case'})
                with first.open('ab') as stream:
                    stream.write(b'corrupt checkpoint')
                with self.assertRaisesRegex(ValueError, 'arrays changed'):
                    study.resume_profiles(folder, finished)


if __name__ == '__main__':
    unittest.main()
