"""Additional exposures follow each hypothesis's actual input coverage."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import followup, background_followup, retention
from app.discovery.covariance.policy import VERSION


class ReferenceFollowupTests(unittest.TestCase):
    def test_followup_of_repaired_child_updates_original_survey_entry(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); (base / 'entries').mkdir(); child = base / 'followup'; child.mkdir()
            entry_path = base / 'entries' / 'key.json'
            entry_path.write_text(json.dumps({'job_id': 'original', 'tic': '123', 'new_sectors': [2],
                                               'initial_followup_pending': True}))
            (child / 'result-123.json').write_text(json.dumps({'followup': {'sectors': [{'sector': 2}]}}))
            job = {'id': 'followup', 'parent_job': 'repair', 'parent_key': 'key', 'state': 'complete', 'sectors': [2]}
            manager = Mock(); manager.read.return_value = {'parent_job': 'original'}
            with patch('app.discovery.survey.directory', return_value=base), \
                    patch('app.discovery.ledger.jobs', return_value=[{'path': str(child / 'job.json'), 'data': job}]), \
                    patch('app.discovery.ledger.mark_reconciled') as reconciled:
                background_followup.reconcile(manager, {})
            entry = json.loads(entry_path.read_text())
            self.assertEqual(entry['latest_followup'], 'followup')
            self.assertEqual(entry['new_sectors'], [])
            self.assertFalse(entry['initial_followup_pending'])
            manager.completed_stages.assert_called_once_with(job)
            reconciled.assert_called_once_with('followup')

    def test_followup_uses_new_hypotheses_and_photons_from_the_checked_child(self):
        from app.discovery.manager import SHARED_OWNER
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); parent = base / 'original'; checked = base / 'checked'; destination = base / 'followup'
            for folder in [parent, checked, destination]: folder.mkdir()
            original = {'tic': '123', 'products': [], 'candidates': [{'rank': 1, 'matches': [], 'vetting': {'status': 'clear'}}]}
            revised = {**original, 'candidates': original['candidates'] + [{'rank': 2, 'matches': [],
                        'covariance_review': {'version': VERSION, 'alert': True}, 'vetting': {'status': 'not_evaluated'}}]}
            (parent / 'result-123.json').write_text(json.dumps(original))
            (checked / 'result-123.json').write_text(json.dumps(revised))
            (checked / 'curve-123-covariance.npz').write_bytes(b'retained reference photons')
            def measure(directory, result, **kwargs):
                self.assertEqual({c['rank'] for c in result['candidates']}, {1, 2})
                self.assertEqual(kwargs['eligible_ranks'], {1, 2})
                result['followup'] = {'status': 'waiting_for_data', 'sectors': []}
            with patch('app.discovery.manager.DiscoveryManager') as manager, \
                    patch.object(background_followup, 'retain_sectors', return_value=[]), \
                    patch('app.discovery.evidence.snapshot_source'), patch('app.discovery.joint.add_joint_report'), \
                    patch.object(followup, 'check_other_sectors', side_effect=measure):
                manager.return_value.directory.return_value = parent
                result = background_followup._run_target(destination, {'owner': SHARED_OWNER, 'parent_job': 'original',
                    'checks_job': 'checked', 'targets': ['123'], 'sectors': [2]}, lambda *a: None)
            self.assertEqual(result['followup']['checks_job'], 'checked')
            self.assertEqual((destination / 'curve-123-covariance.npz').read_bytes(), b'retained reference photons')
            self.assertEqual(json.loads((parent / 'result-123.json').read_text()), original)

    def test_lineage_metadata_does_not_require_rebuilding_an_expired_original(self):
        from types import SimpleNamespace
        jobs = {'original': {'id': 'original', 'evidence_cache': {'state': 'expired'}},
                'checked': {'id': 'checked', 'evidence_cache': {'state': 'ready'}}}
        manager = SimpleNamespace(read=lambda owner, job_id: jobs[job_id])
        for operation, field in [('followup', 'checks_job'), ('investigate', 'source_job')]:
            request = {'operation': operation, 'parent_job': 'original', field: 'checked'}
            with patch.object(retention, 'request') as rebuild:
                self.assertEqual(retention.require_parent(manager, 'owner', request), request)
            rebuild.assert_not_called()

    def test_supplemental_photons_are_available_to_reference_hypothesis_with_exposure_caveat(self):
        reference = {'rank': 1, 'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2., 'matches': [],
                     'vetting': {'status': 'not_evaluated'},
                     'covariance_review': {'version': VERSION, 'alert': True, 'source_sectors': [1]}}
        expanded = {**reference, 'rank': 2, 'period_days': 5., 'covariance_review': {}, 'vetting': {'status': 'clear'}}
        result = {'tic': '123', 'reference_covered_sectors': [1], 'enhanced_covered_sectors': [2, 3],
                  'products': [{'sector': s} for s in [1, 2, 3]], 'candidates': [reference, expanded]}
        curve = {'time': np.arange(20.), 'flux': np.ones(20), 'error': np.full(20, .001), 'metadata': {'sector': 2}}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(followup, 'select_products', return_value=[{}]), \
                patch.object(followup, 'download_product'), patch.object(followup, 'load_curve', return_value=curve), \
                patch.object(followup, 'measure', return_value={'refit': False}) as measured:
            followup.check_other_sectors(Path(tmp), result, sectors=[1, 2, 3])
            prediction = json.loads((Path(tmp) / 'prediction-123.json').read_text())
        self.assertEqual(prediction['training_sectors_by_rank'], {'1': [1], '2': [1, 2, 3]})
        self.assertEqual(result['followup']['available_sectors'], [2, 3])
        self.assertEqual(measured.call_count, 2)
        self.assertTrue(all(call.args[1]['rank'] == 1 for call in measured.call_args_list))
        self.assertTrue(all(row['previously_searched'] for row in result['followup']['sectors']))
        self.assertTrue(all([s['rank'] for s in row['signals']] == [1] for row in result['followup']['sectors']))

    def test_legacy_coverage_without_verified_reference_lineage_is_not_relabelled_unused(self):
        candidate = {'rank': 1, 'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2., 'matches': [],
                     'vetting': {'status': 'clear'}}
        result = {'tic': '123', 'reference_covered_sectors': [1], 'enhanced_covered_sectors': [2, 3],
                  'products': [{'sector': s} for s in [1, 2, 3]], 'candidates': [candidate]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(followup, 'download_product') as download:
            followup.check_other_sectors(Path(tmp), result, sectors=[1, 2, 3])
        download.assert_not_called()
        self.assertEqual(result['followup']['status'], 'waiting_for_data')
