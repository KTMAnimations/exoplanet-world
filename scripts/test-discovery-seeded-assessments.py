#!/usr/bin/env python3
import copy
import fcntl
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

import discovery_seeded_assessments as joined
from discovery_raven_inputs import FEATURE_DOMAIN_POLICY, REVISION, save, validate_lightcurves, validate_manifest
from app.discovery import screening_policy

spec = importlib.util.spec_from_file_location('seeded_export_fixtures', Path(__file__).with_name('test-discovery-seeded-raven-export.py'))
fixtures = importlib.util.module_from_spec(spec); spec.loader.exec_module(fixtures)


class AssessmentJoinTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SeededExportTests('test_completed_alternatives_preserved_and_unfinished_seeds_explicit')
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        for candidate in f.payload['candidates']:
            candidate['vetting'] = {'status': 'concern', 'checks': [{'test': 'weak', 'status': 'concern'}]}
            candidate['decision'] = screening_policy.decide(candidate['vetting'], {'state': 'pending'})
        f.publish(); plan, _ = f.export()
        self.group = plan['groups'][0]['id']
        self.manifest = joined.read(plan['groups'][0]['manifest'])
        self.native_manifest = f.fixture.root / 'native-manifest.json'
        self.results = f.fixture.root / 'native'; self.results.mkdir()
        (self.results / '.lock').touch()
        self.packages = {'numpy': 'fixture'}
        self.publish_native()

    def publish_native(self, *, count=2, terminal='complete', states=None):
        manifest = {**self.manifest, 'candidates': self.manifest['candidates'][:count]}
        save(self.native_manifest, manifest)
        self.settings = {'manifest_sha256': joined.sha(self.native_manifest), 'release_revision': REVISION,
            'proposal_origin': 'blind_search', 'proposal_processing': 'independent', 'mask_multi': False,
            'skip_per_correction': True, 'seed': 0, 'classifiers': ['GP', 'XGB'], 'threshold': None,
            'feature_domain_policy': FEATURE_DOMAIN_POLICY, 'packages': self.packages,
            'cache_models': False, 'release_files': {}, 'lightcurves': validate_lightcurves(manifest),
            'runner': {name: joined.sha(fixtures.SOURCE / 'scripts' / name) for name in (
                'run-discovery-raven.py', 'discovery_raven_inputs.py', 'discovery_raven_compat.py')}}
        save(self.results / 'settings.json', self.settings)
        rows = validate_manifest(manifest)
        for index, row in enumerate(rows):
            row['state'] = states[index] if states else 'assessed'
            if row['state'] == 'assessed':
                row['result'] = {k: .95 for k in screening_policy.SCENARIOS | {'RAVEN'}}
                row['model_domain'] = {'policy': FEATURE_DOMAIN_POLICY, 'supported': True,
                    'training_radius_earth': [1, 16], 'implied_radius_earth': 2.}
            else:
                row['reason'] = 'native_candidate_failure'
        self.status = {'state': terminal, 'settings_sha256': joined.sha(self.results / 'settings.json'),
                       'attempt': '0001', 'finished_at': 1., 'candidates': rows}
        self.write_status()

    def write_status(self):
        attempt = self.results / 'attempts/0001'; attempt.mkdir(parents=True, exist_ok=True)
        save(self.results / 'status.json', self.status); save(attempt / 'result.json', self.status)
        receipt = self.results / 'complete.json'
        if self.status['state'] == 'complete':
            save(receipt, {'settings_sha256': joined.sha(self.results / 'settings.json'),
                          'artifacts': {'attempts/0001/result.json': joined.sha(attempt / 'result.json')}})
        else:
            receipt.unlink(missing_ok=True)

    def execute(self, native=None):
        native = native if native is not None else [{'group': self.group,
                    'manifest': str(self.native_manifest), 'results': str(self.results)}]
        with patch.object(joined, 'verify_release', return_value={}):
            return joined.join(self.fixture.run, self.fixture.output, native,
                release_source=self.fixture.fixture.root, release_receipts=[], expected_packages=self.packages)

    def test_exact_assessment_updates_priority_without_claiming_a_planet(self):
        result = self.execute()
        self.assertEqual(result['model_states'], {'assessed': 2})
        self.assertEqual(result['priorities'], {'review': 2})
        self.assertEqual(result['seed_states'], {'complete': 1, 'running': 1, 'unvisited': 1})
        for row in result['hypotheses']:
            self.assertEqual(row['before_model']['priority'], 'unresolved')
            self.assertTrue(row['decision']['retained']); self.assertFalse(row['decision']['validated_planet'])

    def test_missing_assessment_and_terminal_partial_result_stay_explicit(self):
        self.publish_native(count=1)
        self.assertEqual(self.execute()['model_states'], {'assessed': 1, 'pending': 1})
        self.publish_native(terminal='failed', states=['assessed', 'incomplete'])
        result = self.execute()
        self.assertEqual(result['model_states'], {'assessed': 1, 'incomplete': 1})
        self.assertEqual(result['native_receipts'][0]['terminal_state'], 'failed')
        self.assertTrue(all(r['decision']['retained'] for r in result['hypotheses']))

    def test_no_score_transfer_to_another_ephemeris_or_duplicate_run(self):
        manifest = joined.read(self.native_manifest); manifest['candidates'][0]['period_days'] += .1
        save(self.native_manifest, manifest)
        with self.assertRaisesRegex(ValueError, 'changed an exported measurement'):
            self.execute()
        self.publish_native()
        item = {'group': self.group, 'manifest': str(self.native_manifest), 'results': str(self.results)}
        with self.assertRaisesRegex(ValueError, 'More than one native assessment'):
            self.execute([item, item])

    def test_live_changed_and_unsupported_native_evidence_is_rejected(self):
        with (self.results / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, 'writer is still active'):
                self.execute()
        self.status['candidates'][0]['model_domain']['supported'] = False
        self.write_status()
        with self.assertRaisesRegex(ValueError, 'fitted-feature evidence'):
            self.execute()
        self.publish_native(); self.status['candidates'][0]['result']['RAVEN'] = .8; self.write_status()
        with self.assertRaisesRegex(ValueError, 'limiting scenario'):
            self.execute()
        self.publish_native(); result = self.results / 'attempts/0001/result.json'; result.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'differs from its saved attempt'):
            self.execute()

    def test_later_completed_seeds_do_not_rewrite_the_exported_snapshot(self):
        f = self.fixture; payload = {**copy.deepcopy(f.payload), 'seed': f.case['seeds'][2]}
        fixtures.runner.save(f.run / 'cases' / f.case['key'] / 'seed-002.json',
                             {'payload': payload, 'sha256': fixtures.runner.seed_digest(payload)})
        result = self.execute()
        self.assertEqual(len(result['hypotheses']), 2)
        self.assertEqual(result['seed_states']['unvisited'], 1)

    def test_no_native_work_is_pending_and_low_score_does_not_delete_detection(self):
        self.assertEqual(self.execute([])['model_states'], {'pending': 2})
        for value in self.status['candidates']:
            value['result'] = {k: .1 for k in screening_policy.SCENARIOS | {'RAVEN'}}
        self.write_status(); result = self.execute()
        self.assertEqual(result['priorities'], {'lower': 2})
        self.assertTrue(all(r['decision']['retained'] for r in result['hypotheses']))
        self.publish_native(states=['assessed', 'incomplete'])
        with self.assertRaisesRegex(ValueError, 'Complete native receipt contains incomplete'):
            self.execute()


if __name__ == '__main__': unittest.main()
