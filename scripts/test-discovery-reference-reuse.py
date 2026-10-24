"""Integrity boundaries for reuse of independently completed measurements."""
from copy import deepcopy
import fcntl
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from discovery_reference_reuse import load_reference, read, sha


def key(source, group, profile):
    return hashlib.sha256(json.dumps([source, group, profile]).encode()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def publish(folder, settings, records):
    write(folder / 'settings.json', settings)
    index = {}
    for identity, record in records.items():
        path = folder / 'methods' / (identity + '.json')
        write(path, record)
        index[identity] = {'sha256': sha(path), 'state': record['state']}
    write(folder / 'index.json', index)
    write(folder / 'complete.json', {'settings_sha256': sha(folder / 'settings.json'),
                                     'index_sha256': sha(folder / 'index.json')})
    (folder / '.lock').touch()


class ReferenceReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        prepared = self.root / 'old-photons'
        prepared.mkdir()
        columns = ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']
        np.savez(prepared / 'input-curves.npz', columns=columns,
                 rows=np.array([[0, 1, 1, .001, 1], [1, 1, 1, .001, 1]]))
        meta = {'tic': '42', 'partition': 'tuning', 'state': 'prepared', 'columns': columns,
                'arrays_sha256': sha(prepared / 'input-curves.npz'), 'inputs': []}
        write(prepared / 'input-curves.json', meta)
        self.manifest_path = self.root / 'old-manifest.json'
        self.old_manifest = {'tic': '42', 'partition': 'tuning', 'star': {'radius': 1.},
            'stellar_source': 'Frozen TIC', 'options': {'mask_known': False},
            'profiles': ['original'], 'reference_extraction': 'declared', 'reference_sectors': [1],
            'extractions': [{'name': 'declared', 'prepared': str(prepared)}]}
        write(self.manifest_path, self.old_manifest)
        self.new_photons = self.root / 'new-photons'
        shutil.copytree(prepared, self.new_photons)
        write(self.new_photons / 'input-curves.json', {k: v for k, v in meta.items() if k != 'columns'})
        self.manifest = {**self.old_manifest, 'reference_extraction': 'reference',
                         'extractions': [{'name': 'reference', 'prepared': str(self.new_photons)}]}
        self.settings = {'manifest_sha256': sha(self.manifest_path), 'refine': True, 'vet': True,
            'vet_fits': False, 'tls_profiles': [], 'python': 'same Python', 'platform': 'same platform',
            'source': {'science.py': 'same science', 'services/worker/app/discovery/fitted_vetting.py': 'same fits'},
            'dependencies': {'numpy': 'same NumPy'},
            'inputs': {'declared': {'metadata_sha256': sha(prepared / 'input-curves.json'),
                                   'arrays_sha256': meta['arrays_sha256']}}}
        self.current = {**deepcopy(self.settings), 'vet_fits': True}
        self.prior, self.fitted = self.root / 'prior', self.root / 'fitted'
        self.identity = key('declared', 'reference', 'baseline-reference')
        self.record = {'extraction': 'declared', 'group': 'reference', 'profile': 'baseline-reference',
            'state': 'complete', 'sectors': [1], 'result': {'cadence_identity': {'sha256': 'same photons'},
                'candidates': [{'rank': 1, 'period_days': 2., 'vetting': {'status': 'clear'}}],
                'timing_fits': [{'original_rank': 1, 'fit': {'period_days': 2.}, 'seconds': .1}]}}
        publish(self.prior, self.settings, {self.identity: self.record})
        self.fit_config = {'previous_complete_sha256': sha(self.prior / 'complete.json'),
            'previous_index_sha256': sha(self.prior / 'index.json'),
            'manifest_sha256': sha(self.manifest_path), 'new_module_sha256': 'same fits'}
        self.recheck = {'state': 'complete', 'previous_method_sha256': sha(self.prior / 'methods' / (self.identity + '.json')),
            'cadence_identity': {'sha256': 'same photons'},
            'fitted_flux_vetting': [{'original_rank': 1, 'state': 'evaluated', 'vetting': {'status': 'concern'}}]}
        publish(self.fitted, self.fit_config, {self.identity: self.recheck})

    def load(self):
        return load_reference(self.manifest_path, self.prior, self.fitted,
                              self.manifest, self.current, key)

    def test_relabels_only_provenance_and_preserves_whole_checks(self):
        original = (self.prior / 'methods' / (self.identity + '.json')).read_bytes()
        reuse = self.load()
        record = reuse.records[key('reference', 'reference', 'baseline-reference')]
        self.assertEqual(record['result']['candidates'], self.record['result']['candidates'])
        self.assertEqual(record['result']['timing_fits'], self.record['result']['timing_fits'])
        self.assertEqual(record['result']['fitted_flux_vetting'], self.recheck['fitted_flux_vetting'])
        self.assertEqual(record['reference_reuse']['original_method'], self.identity)
        self.assertEqual((self.prior / 'methods' / (self.identity + '.json')).read_bytes(), original)
        reuse.verify()
        (self.prior / 'methods' / (self.identity + '.json')).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'changed during execution'):
            reuse.verify()

    def test_changed_target_stellar_inputs_and_search_options_are_rejected(self):
        original = deepcopy(self.manifest)
        for field, value in [('tic', '43'), ('partition', 'sealed-test'), ('star', {'radius': 2.}),
                             ('options', {'mask_known': True}), ('profiles', []), ('reference_sectors', [2])]:
            self.manifest = {**original, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.load()

    def test_changed_science_dependencies_runtime_and_uncovered_tls_are_rejected(self):
        original = deepcopy(self.current)
        for field, value in [('source', {}), ('dependencies', {'numpy': 'different'}),
                             ('python', 'different'), ('platform', 'different'),
                             ('tls_profiles', ['original']), ('refine', False)]:
            self.current = {**original, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.load()
        self.current = {**original, 'dependencies': {**original['dependencies'], 'transitleastsquares': 'unused'}}
        self.assertEqual(len(self.load().records), 1)

    def test_changed_photons_or_semantic_metadata_are_rejected(self):
        meta = read(self.new_photons / 'input-curves.json')
        write(self.new_photons / 'input-curves.json', {**meta, 'inputs': [{'changed': True}]})
        with self.assertRaisesRegex(ValueError, 'metadata differs'):
            self.load()
        write(self.new_photons / 'input-curves.json', meta)
        with (self.new_photons / 'input-curves.npz').open('ab') as output:
            output.write(b'changed')
        with self.assertRaisesRegex(ValueError, 'photons changed'):
            self.load()

    def test_missing_or_wrong_fitted_measurements_are_rejected(self):
        publish(self.fitted, self.fit_config, {})
        with self.assertRaisesRegex(ValueError, 'another search'):
            self.load()
        publish(self.fitted, self.fit_config, {self.identity: {**self.recheck, 'cadence_identity': {'sha256': 'different'}}})
        with self.assertRaisesRegex(ValueError, 'changed reference photons'):
            self.load()

    def test_live_or_corrupt_sources_are_rejected(self):
        with (self.prior / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, 'still being written'):
                self.load()
        (self.prior / 'index.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'completion evidence changed'):
            self.load()

    def test_failed_methods_are_not_reused_and_full_checks_survive_shortcut_mode(self):
        self.current['weak_short_circuit'] = True
        self.assertEqual(self.load().records[key('reference', 'reference', 'baseline-reference')]['result']['candidates'],
                         self.record['result']['candidates'])
        publish(self.prior, self.settings, {self.identity: {**self.record, 'state': 'failed'}})
        config = {**self.fit_config, 'previous_complete_sha256': sha(self.prior / 'complete.json'),
                  'previous_index_sha256': sha(self.prior / 'index.json')}
        recheck = {**self.recheck, 'previous_method_sha256': sha(self.prior / 'methods' / (self.identity + '.json'))}
        publish(self.fitted, config, {self.identity: recheck})
        self.assertEqual(self.load().records, {})


if __name__ == '__main__':
    unittest.main()
