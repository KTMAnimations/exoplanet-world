#!/usr/bin/env python3
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

spec = importlib.util.spec_from_file_location('runner', Path(__file__).with_name('run-discovery-seeded-coverage.py'))
runner = importlib.util.module_from_spec(spec); spec.loader.exec_module(runner)


class SeededRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name); prepared = self.root / 'photons'; prepared.mkdir()
        t = np.arange(600) / 24
        np.savez(prepared / 'input-curves.npz', rows=np.column_stack((t, np.ones((600, 2)), np.full(600, .001), np.ones(600))),
                 columns=['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'])
        meta = {'tic': '123', 'partition': 'sealed-test', 'state': 'prepared',
                'arrays_sha256': runner.digest(prepared / 'input-curves.npz')}
        runner.save(prepared / 'input-curves.json', meta)
        manifest = {'tic': '123', 'partition': 'sealed-test', 'options': {'mask_known': False},
                    'extractions': [{'name': 'reference', 'prepared': str(prepared)}]}
        runner.save(self.root / 'seed-manifest.json', manifest)
        results = self.root / 'results'; results.mkdir()
        settings = {'manifest_sha256': runner.digest(self.root / 'seed-manifest.json'), 'partition': 'sealed-test',
                    'inputs': {'reference': {'arrays_sha256': meta['arrays_sha256'],
                        'metadata_sha256': runner.digest(prepared / 'input-curves.json')}}}
        runner.save(results / 'settings.json', settings)
        original = {'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2., 'depth_ppm': 1000.,
                    'snr': 12., 'transits': 8, 'rank': 1,
                    'matches': [{'period': 17., 'name': 'Never enter search'}], 'label': 'planet'}
        index = {}
        for number, candidate in enumerate([original, {**original, 'snr': 11.},
                                            {**original, 'period_days': 5., 'snr': 10.}]):
            identity = str(number); path = results / 'methods' / (identity + '.json')
            runner.save(path, {'state': 'complete', 'profile': 'profile-' + identity,
                              'result': {'candidates': [candidate]}})
            index[identity] = {'state': 'complete', 'sha256': runner.digest(path)}
        runner.save(results / 'index.json', index)
        runner.save(results / 'complete.json', {'settings_sha256': runner.digest(results / 'settings.json'),
                                                'index_sha256': runner.digest(results / 'index.json')})
        manifest['extractions'].append({'name': 'SPOC', 'prepared': str(prepared)})
        runner.save(self.root / 'expanded.json', manifest)
        self.case = {'tic': '123', 'partition': 'sealed-test', 'manifest': str(self.root / 'expanded.json'),
                     'seed_manifest': str(self.root / 'seed-manifest.json'), 'seed_results': str(results)}
        self.manifest = self.root / 'cohort.json'; runner.save(self.manifest, {'cases': [self.case]})
        self.output = self.root / 'run'

    def test_blind_inputs_and_grouping_work_without_tuning_only_assumptions(self):
        seeds, span, lineage = runner.load_seeds(self.case)
        self.assertEqual(len(seeds), 2)
        self.assertEqual(len(seeds[0]['equivalent_saved_proposals']), 1)
        self.assertEqual(len(lineage['methods']), 3)
        self.assertGreater(span, 24.)
        for seed in seeds:
            self.assertNotIn('matches', seed); self.assertNotIn('label', seed)
        result = runner.freeze(self.manifest, self.output, 4, 1, 60)
        self.assertEqual(result, {'hosts': 1, 'extraction_cases': 1, 'tasks': 2, 'seeds': 2})
        self.assertEqual(runner.read(self.output / 'protocol.json')['cases'][0]['extraction'], 'SPOC')

    def test_host_without_additional_photons_remains_in_coverage_ledger(self):
        expanded = runner.read(self.root / 'expanded.json'); expanded['extractions'] = []
        runner.save(self.root / 'expanded.json', expanded)
        result = runner.freeze(self.manifest, self.output, 4, 1, 60)
        self.assertEqual(result, {'hosts': 1, 'extraction_cases': 0, 'tasks': 0, 'seeds': 0})
        hosts = runner.read(self.output / 'protocol.json')['hosts']
        self.assertEqual(hosts[0]['tic'], '123')
        self.assertEqual(hosts[0]['state'], 'no_prepared_extractions')

    def test_reference_labels_and_changed_artifacts_are_rejected(self):
        runner.save(self.manifest, {'cases': [{**self.case, 'label': 'planet'}]})
        with self.assertRaisesRegex(ValueError, 'scoring labels'):
            runner.freeze(self.manifest, self.output, 4, 1, 60)
        self.assertFalse(self.output.exists())
        method = self.root / 'results/methods/0.json'; record = runner.read(method)
        record['result']['candidates'][0]['period_days'] = 17.
        runner.save(method, record)
        with self.assertRaisesRegex(ValueError, 'Changed completed seed'):
            runner.load_seeds(self.case)

    def test_interrupted_checkpoint_is_valid_and_completed_seed_is_not_recomputed(self):
        from app.discovery import seeded_coverage
        runner.freeze(self.manifest, self.output, 4, 1, 60)
        case = runner.read(self.output / 'cases/123-SPOC/input.json')
        path = self.output / 'cases/123-SPOC/seed-000.json'
        partial = {'candidates': [{'rank': 1}], 'cadence_identity': {'sha256': 'test'}}
        def interrupted(*args, checkpoint, **kwargs):
            checkpoint(partial)
            raise KeyboardInterrupt()
        with patch.object(seeded_coverage, 'follow_seed', side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            runner.worker(self.output, 0)
        saved = runner.saved_seed(path, case, 0)
        self.assertEqual(saved['state'], 'running'); self.assertEqual(saved['candidates'], partial['candidates'])
        with patch.object(seeded_coverage, 'follow_seed', return_value=partial) as follow:
            runner.worker(self.output, 0)
        follow.assert_called_once()
        completed = path.read_bytes()
        with patch.object(seeded_coverage, 'follow_seed', side_effect=AssertionError('must reuse')):
            runner.worker(self.output, 0)
        self.assertEqual(path.read_bytes(), completed)
        changed = runner.read(path); changed['payload']['candidates'][0]['rank'] = 999
        runner.save(path, changed)
        with self.assertRaisesRegex(ValueError, 'Changed published seed'):
            runner.worker(self.output, 0)


if __name__ == '__main__': unittest.main()
