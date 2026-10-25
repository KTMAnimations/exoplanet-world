#!/usr/bin/env python3
import copy
import importlib.util
from pathlib import Path
import unittest


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    loaded = importlib.util.module_from_spec(spec); spec.loader.exec_module(loaded)
    return loaded


adapter = module('seeded_export', 'export-discovery-seeded-raven.py')
fixtures = module('original_export_tests', 'test-discovery-raven-export.py')
runner = adapter.runner
SOURCE = Path(__file__).resolve().parents[1]


class SeededExportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.Export('test_whole_variants_and_exact_campaigns_survive_without_labels')
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        f = self.fixture; self.run = f.root / 'seeded'; self.output = f.root / 'seeded-export'
        metadata = adapter.read(f.prepared / 'input-curves.json'); metadata['inputs'] = metadata['inputs'][:2]
        runner.save(f.prepared / 'input-curves.json', metadata)
        self.case = {'key': '123-TESS-SPOC', 'tic': '123', 'partition': 'tuning',
                     'extraction': 'TESS-SPOC', 'sectors': [1, 2], 'prepared': str(f.prepared),
                     'input_sha256': adapter.sha(f.prepared / 'input-curves.npz'),
                     'metadata_sha256': adapter.sha(f.prepared / 'input-curves.json'),
                     'manifest': str(f.manifest), 'manifest_sha256': adapter.sha(f.manifest),
                     'seeds': [{'period_days': 3. + n, 'epoch_btjd': 2000., 'duration_hours': 2.}
                               for n in range(3)]}
        self.protocol = {'script_sha256': adapter.sha(runner.__file__), 'source': str(SOURCE),
                         'source_files': {str(p.relative_to(SOURCE)): adapter.sha(p)
                                          for p in (SOURCE / 'services/worker/app/discovery').glob('*.py')},
                         'cases': [self.case]}
        self.payload = {'state': 'complete', 'seed': self.case['seeds'][0],
                        'input_sha256': self.case['input_sha256'],
                        'cadence_identity': {'shape': [4, 7], 'sha256': 'frozen-native-photometry'},
                        'candidates': [fixtures.candidate(1), fixtures.candidate(2)]}
        self.publish()

    def publish(self):
        runner.save(self.run / 'protocol.json', self.protocol)
        folder = self.run / 'cases' / self.case['key']
        runner.save(folder / 'input.json', self.case)
        runner.save(folder / 'seed-000.json', {'payload': self.payload, 'sha256': runner.seed_digest(self.payload)})
        partial = {**self.payload, 'seed': self.case['seeds'][1], 'state': 'running'}
        runner.save(folder / 'seed-001.json', {'payload': partial, 'sha256': runner.seed_digest(partial)})

    def export(self):
        return adapter.export(self.run, self.case['key'], self.fixture.fits, self.output)

    def test_completed_alternatives_preserved_and_unfinished_seeds_explicit(self):
        plan, ready = self.export()
        self.assertEqual(plan['seed_states'], {'complete': 1, 'running': 1, 'unvisited': 1})
        self.assertFalse(plan['all_seeds_complete'])
        self.assertEqual(plan['hypothesis_counts'], {'pending': 2})
        self.assertEqual(ready['groups'][0]['state'], 'ready')
        manifest = adapter.read(plan['groups'][0]['manifest'])
        self.assertEqual(len(manifest['candidates']), 2)
        self.assertEqual([c['period_days'] for c in manifest['candidates']], [3., 4.])
        self.assertEqual([c['epoch_bjd_tdb'] for c in manifest['candidates']], [2459000., 2459000.])
        self.assertEqual(len(manifest['source_products']), 2)
        self.assertEqual(plan['methods'][0]['cadence_identity'], self.payload['cadence_identity'])
        self.assertEqual(self.export(), (plan, ready))

    def test_verdicts_and_catalog_matches_never_select_measurements(self):
        _, before = adapter.build(self.run, self.case['key'], self.fixture.fits)
        for candidate in self.payload['candidates']:
            candidate.update(vetting={'status': 'clear'}, decision={'priority': 'high'},
                             matches=[{'label': 'planet', 'period_days': 20.}])
        self.publish()
        _, after = adapter.build(self.run, self.case['key'], self.fixture.fits)
        fields = ('period_days', 'epoch_bjd_tdb', 'duration_days', 'depth_ppm')
        values = lambda groups: [[c[k] for k in fields] for g in groups.values() for c in g['candidates']]
        self.assertEqual(values(before), values(after))

    def test_changed_checkpoints_photons_and_frozen_case_are_rejected(self):
        path = self.run / 'cases' / self.case['key'] / 'seed-000.json'
        changed = adapter.read(path); changed['payload']['candidates'][0]['period_days'] = 30.
        runner.save(path, changed)
        with self.assertRaisesRegex(ValueError, 'Changed published seed'):
            self.export()
        self.publish()
        path = self.run / 'cases' / self.case['key'] / 'input.json'; changed = adapter.read(path)
        changed['tic'] = '456'; runner.save(path, changed)
        with self.assertRaisesRegex(ValueError, 'frozen extraction case'):
            self.export()
        self.publish()
        (self.fixture.prepared / 'input-curves.npz').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'follow-up photons'):
            self.export()

    def test_unsupported_source_and_parameter_domains_are_retained(self):
        metadata = adapter.read(self.fixture.prepared / 'input-curves.json')
        metadata['inputs'] = self.fixture.inputs
        runner.save(self.fixture.prepared / 'input-curves.json', metadata)
        self.case.update(sectors=[1, 2, 99], metadata_sha256=adapter.sha(self.fixture.prepared / 'input-curves.json'))
        self.publish(); plan, readiness = self.export()
        self.assertEqual(plan['hypothesis_counts'], {'unsupported_source_products': 2})
        self.assertEqual(readiness['groups'][0]['state'], 'unsupported_source_products')
        manifest = adapter.read(plan['groups'][0]['manifest'])
        self.assertEqual(len(manifest['source_products']), 3)
        self.assertEqual(len(manifest['candidates']), 2); self.assertEqual(manifest['lightcurves'], [])
        metadata['inputs'] = metadata['inputs'][:2]; runner.save(self.fixture.prepared / 'input-curves.json', metadata)
        self.case.update(sectors=[1, 2], metadata_sha256=adapter.sha(self.fixture.prepared / 'input-curves.json'))
        self.payload['candidates'][0]['period_days'] = 30.
        self.payload['candidates'][1]['depth_ppm'] = None
        self.publish(); plan, _ = adapter.build(self.run, self.case['key'], self.fixture.fits)
        self.assertEqual(plan['hypothesis_counts'], {'unsupported': 1, 'unassessable_input': 1})

    def test_missing_fits_is_pending_not_a_negative_and_snapshot_is_immutable(self):
        missing = next(self.fixture.fits.glob('*s0001*')); missing.unlink()
        plan, ready = self.export()
        self.assertEqual(ready['groups'][0]['state'], 'missing_lightcurves')
        self.assertEqual(plan['hypothesis_counts'], {'pending': 2})
        self.payload['candidates'][0]['period_days'] = 3.1; self.publish()
        with self.assertRaisesRegex(ValueError, 'Export inputs or implementation changed'):
            self.export()


if __name__ == '__main__': unittest.main()
