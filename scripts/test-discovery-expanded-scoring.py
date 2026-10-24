#!/usr/bin/env python3
"""Scientific endpoint and evidence-integrity checks for expanded reports."""
import importlib.util
import json
from pathlib import Path
import tempfile
import shutil
import unittest
from unittest.mock import patch
from collections import Counter

import numpy as np

SPEC = importlib.util.spec_from_file_location('expanded_score', Path(__file__).with_name('score-discovery-expanded-evaluation.py'))
score = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(score)


def candidate(period=2., epoch=0.):
    return {'rank': 1, 'period_days': period, 'epoch_btjd': epoch, 'duration_hours': 2.}


TRUTH = {'toi': '1.01', 'tfopwg_disp': 'CP', 'pl_orbper': 2., 'pl_tranmid': 2457000., 'pl_trandurh': 2.}


class ScoringTests(unittest.TestCase):
    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
        score.bundle.cache_clear()

    def adopted_partial_fixture(self, root):
        case, folder, terminal = self.partial_fixture(root)
        results = folder / 'results'
        source = root / 'source'
        module = source / 'services/worker/app/discovery/fitted_vetting.py'
        module.parent.mkdir(parents=True)
        module.write_text('unchanged fitted checks')
        settings = score.read(results / 'settings.json')
        settings.update(vet=False, vet_fits=False, source={str(module.relative_to(source)): score.sha(module)})
        self.write(results / 'settings.json', settings)
        record = score.read(results / 'methods/m.json')
        record['result']['cadence_identity'] = {'sha256': 'same'}
        record['result']['candidates'] = [candidate()]
        self.write(results / 'methods/m.json', record)
        self.write(results / 'index.json', {'m': {'sha256': score.sha(results / 'methods/m.json')}})
        protocol = root / 'rechecks/protocol.json'
        self.write(protocol, {'tic': '1', 'prior': str(results), 'manifest': case['manifest'],
            'terminal': str(folder / 'outcome.json'), 'terminal_sha256': score.sha(folder / 'outcome.json'),
            'source_settings_sha256': score.sha(results / 'settings.json'),
            'source_index_sha256': score.sha(results / 'index.json'), 'manifest_sha256': case['manifest_sha256'],
            'groups': [['m']], 'available_methods': 1})
        batch = protocol.parent / 'batches/one'
        self.write(batch / 'outcome.json', {'state': 'complete', 'protocol_sha256': score.sha(protocol), 'method_ids': ['m']})
        self.write(batch / 'results/settings.json', {'include_original': True, 'previous_state': 'partial',
            'previous_complete_sha256': None, 'previous_index_sha256': score.sha(results / 'index.json'),
            'previous_settings_sha256': score.sha(results / 'settings.json'),
            'manifest_sha256': case['manifest_sha256'], 'terminal_outcome_sha256': score.sha(folder / 'outcome.json'),
            'terminal_outcome_path': str(folder / 'outcome.json'), 'selected_methods': ['m'],
            'new_module_sha256': score.sha(module)})
        self.write(batch / 'results/methods/m.json', {'state': 'complete', 'cadence_identity': {'sha256': 'same'},
            'previous_method_sha256': score.sha(results / 'methods/m.json'),
            'original_candidates': [{**candidate(), 'vetting': {'status': 'clear'}}]})
        self.publish_batch(batch)
        outcome = {'tic': '1', 'state': 'incomplete_adopted', 'prior': str(results), 'manifest': case['manifest']}
        return case, outcome, protocol, source, batch

    def publish_batch(self, batch):
        self.write(batch / 'results/index.json', {'m': {'sha256': score.sha(batch / 'results/methods/m.json')}})
        self.write(batch / 'results/complete.json', {'index_sha256': score.sha(batch / 'results/index.json'),
                                                   'settings_sha256': score.sha(batch / 'results/settings.json')})

    def test_adopted_partial_preserves_complete_checks_and_incomplete_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            case, outcome, protocol, source, _ = self.adopted_partial_fixture(Path(tmp))
            rows, _, _, evidence = score.load_adopted_partial(case, outcome, protocol, source)
            self.assertEqual(score.observed_signal(rows, TRUTH, complete=False),
                             {'recovered': True, 'flux_clear': True})
            self.assertEqual(score.observed_signal(rows, {**TRUTH, 'pl_orbper': 3.}, complete=False),
                             {'recovered': None, 'flux_clear': None})
            self.assertEqual(evidence['state'], 'verified_adopted_partial')
            self.assertEqual(evidence['published_methods'], 1)
            self.assertEqual(outcome['state'], 'incomplete_adopted')
            self.assertFalse((Path(outcome['prior']) / 'complete.json').exists())

    def test_adopted_partial_rejects_missing_duplicate_or_unfinished_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            case, outcome, protocol, source, batch = self.adopted_partial_fixture(Path(tmp))
            shutil.copytree(batch, batch.parent / 'duplicate')
            with self.assertRaisesRegex(ValueError, 'Duplicate or unexpected'):
                score.load_adopted_partial(case, outcome, protocol, source)
            shutil.rmtree(batch.parent / 'duplicate')
            receipt = score.read(batch / 'outcome.json')
            self.write(batch / 'outcome.json', {**receipt, 'state': 'timeout'})
            with self.assertRaisesRegex(ValueError, 'Incomplete or changed'):
                score.load_adopted_partial(case, outcome, protocol, source)
            shutil.rmtree(batch)
            with self.assertRaisesRegex(ValueError, 'Missing partial vetting methods'):
                score.load_adopted_partial(case, outcome, protocol, source)

    def test_adopted_partial_rejects_changed_inputs_science_and_method_lineage(self):
        with tempfile.TemporaryDirectory() as tmp:
            case, outcome, protocol, source, batch = self.adopted_partial_fixture(Path(tmp))
            with self.assertRaisesRegex(ValueError, 'another search'):
                score.load_adopted_partial({**case, 'tic': '2'}, outcome, protocol, source)
            path = batch / 'results/methods/m.json'
            original = score.read(path)
            self.write(path, {**original, 'previous_method_sha256': 'changed'})
            self.publish_batch(batch)
            with self.assertRaisesRegex(ValueError, 'Changed original partial method'):
                score.load_adopted_partial(case, outcome, protocol, source)
            self.write(path, original)
            self.publish_batch(batch)
            module = source / 'services/worker/app/discovery/fitted_vetting.py'
            module.write_text('changed checks')
            with self.assertRaisesRegex(ValueError, 'search science changed'):
                score.load_adopted_partial(case, outcome, protocol, source)
            module.write_text('unchanged fitted checks')
            Path(outcome['manifest']).write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Changed partial supplement source'):
                score.load_adopted_partial(case, outcome, protocol, source)

    def test_adopted_partial_rejects_live_or_completed_source(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            case, outcome, protocol, source, _ = self.adopted_partial_fixture(Path(tmp))
            prior = Path(outcome['prior'])
            with (prior / '.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    score.load_adopted_partial(case, outcome, protocol, source)
            (prior / 'complete.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'already complete'):
                score.load_adopted_partial(case, outcome, protocol, source)

    def test_partial_observations_prove_hits_but_never_misses(self):
        found = {'primary': candidate(), 'variants': [candidate()],
                 'original_clear': False, 'fitted_clear': False}
        self.assertEqual(score.observed_signal([found], TRUTH, complete=False),
                         {'recovered': True, 'flux_clear': None})
        self.assertEqual(score.observed_signal([], TRUTH, complete=False),
                         {'recovered': None, 'flux_clear': None})
        self.assertEqual(score.observed_signal([], TRUTH, complete=True),
                         {'recovered': False, 'flux_clear': False})
        found['fitted_clear'] = True
        self.assertEqual(score.observed_signal([found], TRUTH, complete=False),
                         {'recovered': True, 'flux_clear': True})

    def partial_fixture(self, root):
        def write(path, value):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))
        prepared = root / 'photons'
        prepared.mkdir()
        np.savez(prepared / 'input-curves.npz', rows=np.array([
            [-.01, 1, 1, .01, 1], [.01, 1, 1, .01, 1],
            [1.99, 1, 1, .01, 1], [2.01, 1, 1, .01, 1]]))
        write(prepared / 'input-curves.json', {'tic': '1', 'partition': 'tuning',
              'arrays_sha256': score.sha(prepared / 'input-curves.npz')})
        manifest = root / 'manifest.json'
        write(manifest, {'tic': '1', 'partition': 'tuning',
              'extractions': [{'name': 'reference', 'prepared': str(prepared)}]})
        results = root / 'run/results'
        write(results / 'settings.json', {'vet': True, 'vet_fits': True, 'refine': True,
              'partition': 'tuning', 'manifest_sha256': score.sha(manifest),
              'inputs': {'reference': {'arrays_sha256': score.sha(prepared / 'input-curves.npz'),
                                      'metadata_sha256': score.sha(prepared / 'input-curves.json')}}})
        write(results / 'methods/m.json', {'state': 'complete', 'extraction': 'reference',
              'profile': 'original', 'sectors': [1],
              'result': {'candidates': [{**candidate(), 'vetting': {'status': 'clear'}}]}})
        write(results / 'index.json', {'m': {'sha256': score.sha(results / 'methods/m.json')}})
        (results / '.lock').touch()
        outcome = {'tic': '1', 'state': 'timeout'}
        write(results.parent / 'outcome.json', outcome)
        return {'tic': '1', 'manifest': str(manifest), 'manifest_sha256': score.sha(manifest)}, results.parent, outcome

    def test_terminal_partial_hashes_and_source_completion_are_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            case, folder, outcome = self.partial_fixture(Path(tmp))
            rows, times, _, evidence = score.load_partial(case, folder, outcome)
            self.assertEqual(evidence['state'], 'verified_partial')
            self.assertEqual(evidence['published_methods'], 1)
            self.assertTrue(rows[0]['original_clear'])
            self.assertEqual(score.eligibility(times['reference'], TRUTH)['state'], 'eligible')
            completed = folder / 'results/complete.json'
            completed.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'contradicts completed'):
                score.load_partial(case, folder, outcome)
            completed.unlink()
            (folder / 'results/methods/m.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Changed completed method'):
                score.load_partial(case, folder, outcome)

    def test_partial_scoring_never_reads_a_live_writer_or_pending_run(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            case, folder, outcome = self.partial_fixture(Path(tmp))
            with (folder / 'results/.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                rows, _, _, evidence = score.load_partial(case, folder, outcome)
                self.assertEqual(rows, [])
                self.assertEqual(evidence['state'], 'writer_active')
            with self.assertRaisesRegex(ValueError, 'terminal native'):
                score.load_partial(case, folder, {'state': 'pending'})
            (folder / 'outcome.json').write_text(json.dumps({**outcome, 'state': 'failed'}))
            with self.assertRaisesRegex(ValueError, 'Changed terminal outcome'):
                score.load_partial(case, folder, outcome)

    def test_reference_reuse_rejects_changed_inputs_options_and_science(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case, folder, _ = self.partial_fixture(root)
            settings = score.read(folder / 'results/settings.json')
            manifest = score.read(Path(case['manifest']))
            manifest.update(options={'period_min': .5, 'period_max': 15},
                            star={'radius': 1.}, profiles=['original'],
                            reference_sectors=[1], reference_extraction='reference')
            cohort = root / 'cohort'
            old = cohort / 'cases/1'
            (old / 'results').mkdir(parents=True)
            (old / 'search-manifest.json').write_text(json.dumps(manifest))
            source = root / 'source'
            source.mkdir()
            (source / 'science.py').write_text('original science')
            settings['source'] = {'science.py': score.sha(source / 'science.py')}
            (old / 'results/settings.json').write_text(json.dumps(settings))
            def publish(value):
                Path(case['manifest']).write_text(json.dumps(value))
                case['manifest_sha256'] = score.sha(Path(case['manifest']))
            publish(manifest)
            self.assertEqual(score.verify_preserved_reference(cohort, case, settings, source)['state'], 'verified')
            for key, replacement in [('options', {}), ('star', {'radius': 2.}),
                                     ('profiles', ['different']), ('reference_sectors', [2])]:
                publish({**manifest, key: replacement})
                with self.assertRaisesRegex(ValueError, 'Reference options'):
                    score.verify_preserved_reference(cohort, case, settings, source)
            publish(manifest)
            (source / 'science.py').write_text('changed science')
            with self.assertRaisesRegex(ValueError, 'reference science changed'):
                score.verify_preserved_reference(cohort, case, settings, source)
            (source / 'science.py').write_text('original science')
            fitted_module = source / 'services/worker/app/discovery/fitted_vetting.py'
            fitted_module.parent.mkdir(parents=True)
            fitted_module.write_text('original fitted checks')
            fitted_config = {'new_module_sha256': score.sha(fitted_module)}
            self.assertEqual(score.verify_preserved_reference(cohort, case, settings, source, fitted_config)['state'], 'verified')
            fitted_module.write_text('changed fitted checks')
            with self.assertRaisesRegex(ValueError, 'fitted-vetting science changed'):
                score.verify_preserved_reference(cohort, case, settings, source, fitted_config)
            np.savez(root / 'photons/input-curves.npz', rows=np.zeros((4, 5)))
            with self.assertRaisesRegex(ValueError, 'reference photons changed'):
                score.verify_preserved_reference(cohort, case, settings, source)

    def test_period_phase_and_invalid_reference(self):
        self.assertTrue(score.match(candidate(epoch=6.), TRUTH))
        self.assertFalse(score.match(candidate(epoch=1.), TRUTH))
        self.assertFalse(score.match(candidate(period=4.), TRUTH))
        self.assertFalse(score.match(candidate(), {**TRUTH, 'pl_trandurh': None}))

    def test_duplicate_photons_do_not_fabricate_coverage(self):
        self.assertEqual(score.eligibility(np.array([0., 0., 2., 2.]), TRUTH)['observed_events'], 0)
        self.assertEqual(score.eligibility(np.array([-.01, .01, 1.99, 2.01]), TRUTH)['state'], 'eligible')
        self.assertEqual(score.eligibility(np.array([-.01, .01]), TRUTH)['state'], 'fewer_than_two_observed_events')

    def test_whole_configurations_are_not_mixed(self):
        c = candidate()
        c['vetting'] = {'status': 'concern', 'checks': [{'test': 'weak', 'status': 'clear'}]}
        fit = candidate(epoch=.01)
        record = {'state': 'complete', 'result': {'candidates': [c], 'timing_fits': [{'original_rank': 1, 'fit': fit}],
            'fitted_flux_vetting': [{'state': 'evaluated', 'original_rank': 1,
                'fitted_ephemeris': {k: fit[k] for k in ('period_days', 'epoch_btjd', 'duration_hours')},
                'vetting': {'status': 'concern', 'checks': [{'test': 'weak', 'status': 'concern'}]}}]}}
        rows = score.proposals(record, Counter())
        self.assertTrue(any(score.match(v, TRUTH) for r in rows for v in r['variants']))
        self.assertFalse(any(r['original_clear'] or r['fitted_clear'] for r in rows))
        record['result']['fitted_flux_vetting'][0]['fitted_ephemeris']['period_days'] = 3.
        with self.assertRaisesRegex(ValueError, 'Changed fitted ephemeris'):
            score.proposals(record, Counter())

    def test_fitted_match_cannot_borrow_an_original_pass(self):
        original = {**candidate(epoch=1.), 'vetting': {'status': 'clear'}}
        fit = candidate()
        record = {'state': 'complete', 'result': {'candidates': [original],
            'timing_fits': [{'original_rank': 1, 'fit': fit}]}}
        for evaluations in ([], [{'state': 'evaluated', 'original_rank': 1,
                'fitted_ephemeris': {k: fit[k] for k in ('period_days', 'epoch_btjd', 'duration_hours')},
                'vetting': {'status': 'concern'}}]):
            record['result']['fitted_flux_vetting'] = evaluations
            rows = score.proposals(record, Counter())
            self.assertEqual(score.observed_signal(rows, TRUTH, complete=True),
                             {'recovered': True, 'flux_clear': False})
            self.assertEqual(score.observed_signal(rows, TRUTH, complete=False),
                             {'recovered': True, 'flux_clear': None})
            alerts = score.alert_counts(rows, [TRUTH], np.arange(0, 20, .01))
            self.assertEqual(alerts, {'unadjudicated': 1})

    def test_fitted_assessment_must_be_unique(self):
        fit = candidate()
        assessment = {'state': 'evaluated', 'original_rank': 1,
            'fitted_ephemeris': {k: fit[k] for k in ('period_days', 'epoch_btjd', 'duration_hours')},
            'vetting': {'status': 'clear'}}
        record = {'state': 'complete', 'result': {'candidates': [candidate()],
            'timing_fits': [{'original_rank': 1, 'fit': fit}],
            'fitted_flux_vetting': [assessment, assessment]}}
        with self.assertRaisesRegex(ValueError, 'Duplicate fitted assessment'):
            score.proposals(record, Counter())

    def test_unmatched_alerts_are_unknown_and_aliases_stay_separate(self):
        def proposal(c):
            return {'primary': c, 'variants': [c], 'original_clear': True, 'fitted_clear': False}
        times = np.arange(0, 20, .01)
        result = score.alert_counts([proposal(candidate()), proposal(candidate()), proposal(candidate(period=4.))], [TRUTH], times)
        self.assertEqual(result, {'positive': 1, 'unadjudicated': 1})
        bounds = score.false_alert_bounds(result)
        self.assertEqual((bounds['minimum'], bounds['maximum']), (0., .5))
        self.assertIsNone(score.false_alert_bounds(Counter())['minimum'])

    def test_multiseason_period_drift_audits_duplicates_without_label_merging(self):
        # Two short-campaign period estimates both match the reference, yet
        # extrapolating them over years fails the frozen event-overlap merge.
        rows = [{'primary': c, 'variants': [c], 'original_clear': True, 'fitted_clear': False}
                for c in [candidate(), candidate(period=2.0004), candidate(period=4.)]]
        counts, audit = score.alert_audit(rows, [TRUTH], np.arange(0, 1000, .02))
        self.assertEqual(counts, {'positive': 2, 'unadjudicated': 1})
        self.assertEqual(audit['matched_reference_groups'], {'1.01': 2})
        self.assertEqual(audit['references_with_multiple_alert_groups'], 1)
        self.assertEqual(audit['extra_groups_matching_one_reference'], 1)
        unknown, no_labels = score.alert_audit(rows, [], np.arange(0, 1000, .02))
        self.assertEqual(unknown, {'unadjudicated': 3})
        self.assertEqual(no_labels['extra_groups_matching_one_reference'], 0)

    def test_changed_completion_evidence_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('settings', 'index'):
                (root / (name + '.json')).write_text('{}')
            (root / 'complete.json').write_text(json.dumps({
                'settings_sha256': score.sha(root / 'settings.json'), 'index_sha256': score.sha(root / 'index.json')}))
            self.assertEqual(score.bundle(root), ({}, {}))
            score.bundle.cache_clear()
            (root / 'index.json').write_text('{"tampered": true}')
            with self.assertRaisesRegex(ValueError, 'Changed method index'):
                score.bundle(root)

    def test_batch_completion_order_cannot_put_fits_before_originals(self):
        rows = [{'primary': candidate(p), 'variants': [candidate(p)],
                 'original_clear': original, 'fitted_clear': not original}
                for p, original in [(3., False), (2., True), (4., True)]]
        # A chain of overlapping proposals is not an equivalence relation.
        with patch.object(score, 'same_signal', side_effect=lambda a, b, _: abs(a['period_days'] - b['period_days']) <= 1):
            self.assertEqual(sum(score.alert_counts(rows, [], np.arange(20)).values()), 2)

    def test_missing_recheck_is_not_a_clear_assessment(self):
        record = {'state': 'complete', 'result': {'candidates': [candidate()], 'cadence_identity': {'sha256': 'same'}}}
        issues = Counter()
        rows = score.proposals(record, issues, {'state': 'failed'})
        self.assertEqual(issues['recheck_failed'], 1)
        self.assertEqual(issues['original_vetting_not_evaluated'], 1)
        self.assertFalse(rows[0]['original_clear'])

    def test_native_and_adopted_results_agree_and_missing_batches_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def write(path, obj):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(obj))
            def publish(folder, settings, record):
                write(folder / 'settings.json', settings)
                write(folder / 'methods/m.json', record)
                write(folder / 'index.json', {'m': {'sha256': score.sha(folder / 'methods/m.json')}})
                write(folder / 'complete.json', {'settings_sha256': score.sha(folder / 'settings.json'),
                                                'index_sha256': score.sha(folder / 'index.json')})
            prepared = root / 'photons'
            prepared.mkdir()
            np.savez(prepared / 'input-curves.npz', rows=np.array([[0, 1, 1, .01, 1], [2, 1, 1, .01, 1]]))
            write(prepared / 'input-curves.json', {'tic': '1', 'partition': 'tuning',
                  'arrays_sha256': score.sha(prepared / 'input-curves.npz')})
            manifest = root / 'manifest.json'
            write(manifest, {'tic': '1', 'partition': 'tuning', 'extractions': [{'name': 'reference', 'prepared': str(prepared)}]})
            settings = {'vet': True, 'vet_fits': True, 'refine': True, 'partition': 'tuning',
                        'manifest_sha256': score.sha(manifest), 'inputs': {'reference': {
                            'arrays_sha256': score.sha(prepared / 'input-curves.npz'),
                            'metadata_sha256': score.sha(prepared / 'input-curves.json')}}}
            c = {**candidate(), 'vetting': {'status': 'clear'}}
            record = {'state': 'complete', 'extraction': 'reference', 'sectors': [1],
                      'profile': 'original',
                      'result': {'candidates': [c], 'cadence_identity': {'sha256': 'same'}}}
            native = root / 'native'
            publish(native / 'results', settings, record)
            case = {'tic': '1', 'manifest': str(manifest), 'manifest_sha256': score.sha(manifest)}
            expected, _, _ = score.load_completed(case, native, {'state': 'complete'})
            prior = native / 'results'
            batch = root / 'vetting/batch'
            config = {'include_original': True, 'manifest_sha256': score.sha(manifest), 'selected_methods': ['m'],
                      'previous_complete_sha256': score.sha(prior / 'complete.json'),
                      'previous_index_sha256': score.sha(prior / 'index.json')}
            recheck = {'state': 'complete', 'original_candidates': [c], 'cadence_identity': {'sha256': 'same'},
                       'previous_method_sha256': score.sha(prior / 'methods/m.json')}
            publish(batch / 'results', config, recheck)
            write(batch / 'outcome.json', {'state': 'complete'})
            receipt = {'state': 'adopted_complete', 'prior': str(prior), 'manifest': str(manifest),
                       'source_complete_sha256': score.sha(prior / 'complete.json'), 'vetting': str(batch.parent)}
            actual, _, _ = score.load_completed(case, root, receipt)
            self.assertEqual(actual, expected)
            shutil.copytree(batch, batch.parent / 'duplicate')
            with self.assertRaisesRegex(ValueError, 'Duplicate or unexpected'):
                score.load_completed(case, root, receipt)
            shutil.rmtree(batch.parent)
            with self.assertRaisesRegex(ValueError, 'Missing adopted methods'):
                score.load_completed(case, root, receipt)


if __name__ == '__main__':
    unittest.main()
