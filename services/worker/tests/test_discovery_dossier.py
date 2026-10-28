"""A handoff must retain ambiguity and current gaps across immutable attempts."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from app.discovery.dossier import build, write, ensure


class DossierTests(unittest.TestCase):
    def setUp(self):
        self.request = {'source_hash': 'a'*64, 'investigation_id': 'case-1'}
        self.candidate = {'rank': 1, 'period_days': 30., 'epoch_btjd': 1500., 'duration_hours': 4.,
                          'depth_ppm': 500., 'events': [{'epoch': 1500., 'depth_ppm': 500.}]}
        self.joint = {'rank': 1, 'status': 'ambiguous', 'best': {'period_days': 30.},
                      'alternatives': [{'period_days': 60., 'delta_chi2': 1.}]}
        self.result = {'tic': '123', 'candidates': [self.candidate], 'products': [
            {'sector': 1, 'pipeline': 'SPOC', 'sha256': 'b'*64},
            {'sector': 27, 'pipeline': 'QLP', 'sha256': 'c'*64}],
            'followup': {'joint': {'signals': [self.joint]}}}
        self.report = {'tic': '123', 'rank': 1, 'source_sha256': 'a'*64, 'state': 'needs_followup',
                       'science_state': 'awaiting_data', 'novelty_verified': False, 'planet_validated': False,
                       'created_at': 123., 'checks': [
                           {'key': 'flux', 'status': 'clear', 'finding': 'Passed'},
                           {'key': 'catalog', 'status': 'unavailable', 'finding': 'LEO unchecked'},
                           {'key': 'timing', 'status': 'not_evaluated', 'finding': 'Period remains ambiguous'}]}

    def test_aliases_and_independent_questions_survive_a_catalog_outage(self):
        d = build(self.request, self.result, self.candidate, self.report)
        self.assertEqual(d['joint_period_assessment'], self.joint)
        self.assertEqual(d['signal']['events'], self.candidate['events'])
        actions = {task['action'] for task in d['unresolved_questions']}
        self.assertTrue({'restore_catalog_access', 'resolve_period_hypotheses', 'verify_novelty', 'scientific_validation'} <= actions)
        self.assertFalse(d['planet_validated'])
        self.assertEqual(d['checks'], self.report['checks'])

    def test_old_success_cannot_override_a_current_gap_or_another_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            old = {**self.report, 'state': 'ready', 'science_state': 'supported', 'checks': []}
            (p/'investigation.json').write_text(json.dumps(old))
            d = build(self.request, self.result, self.candidate, self.report, p)
            self.assertEqual(len(d['prior_attempts']), 1)
            self.assertEqual(d['state'], 'needs_followup')
            self.assertEqual(d['checks'], self.report['checks'])
            old['source_sha256'] = 'd'*64
            (p/'investigation.json').write_text(json.dumps(old))
            self.assertEqual(build(self.request, self.result, self.candidate, self.report, p)['prior_attempts'], [])

    def test_serialized_dossier_hashes_actual_report_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            raw = json.dumps(self.report).encode(); (p/'investigation.json').write_bytes(raw)
            d = write(p, self.request, self.result, self.candidate, self.report)
            self.assertEqual(d['evidence_sha256']['investigation.json'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(json.loads((p/'dossier.json').read_text()), d)
            self.assertIn('2 distinct sectors', (p/'dossier.md').read_text())
            self.assertIn('Period remains ambiguous', (p/'dossier.md').read_text())

    def test_old_completed_report_gets_a_handoff_without_changing_science(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            raw = json.dumps(self.report).encode(); (p/'investigation.json').write_bytes(raw)
            (p/'result-123.json').write_text(json.dumps(self.result))
            ensure(p)
            self.assertEqual((p/'investigation.json').read_bytes(), raw)
            self.assertEqual(json.loads((p/'dossier.json').read_text())['checks'], self.report['checks'])
            before = (p/'dossier.json').read_bytes()
            ensure(p)
            self.assertEqual((p/'dossier.json').read_bytes(), before)

    def test_prior_report_is_packaged_with_its_exact_byte_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); previous, current = root/str(uuid4()), root/str(uuid4())
            previous.mkdir(); current.mkdir()
            raw = json.dumps({**self.report, 'created_at': 100.}, indent=2).encode()
            (previous/'investigation.json').write_bytes(raw)
            d = write(current, self.request, self.result, self.candidate, self.report, previous)
            attempt, = d['prior_attempts']
            self.assertTrue(attempt['report_available'])
            self.assertEqual((current/attempt['report_file']).read_bytes(), raw)
            self.assertEqual(d['evidence_sha256'][attempt['report_file']], hashlib.sha256(raw).hexdigest())
            self.assertEqual(d['checks'], self.report['checks'])

    def test_stale_prior_dossier_cannot_substitute_a_different_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); previous, current = root/str(uuid4()), root/str(uuid4())
            previous.mkdir(); current.mkdir()
            (previous/'investigation.json').write_text(json.dumps(self.report))
            identity = build(self.request, self.result, self.candidate, self.report)['identity']
            (previous/'dossier.json').write_text(json.dumps({'schema': 1, 'identity': identity,
                'prior_attempts': [{'job_id': previous.name, 'report_sha256': 'd'*64, 'created_at': 1}]}))
            with self.assertRaisesRegex(ValueError, 'Prior investigation report changed'):
                write(current, self.request, self.result, self.candidate, self.report, previous)

    def test_incomplete_legacy_report_does_not_break_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp); (p/'investigation.json').write_text('{}')
            ensure(p)
            self.assertFalse((p/'dossier.json').exists())

    def test_history_keeps_older_attempts_and_stops_a_reuse_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); one, two = root/str(uuid4()), root/str(uuid4())
            one.mkdir(); two.mkdir()
            for i,folder,next_folder in [(1,one,two),(2,two,one)]:
                (folder/'investigation.json').write_text(json.dumps({**self.report,'created_at':i}))
                (folder/'job.json').write_text(json.dumps({'reuse_job':next_folder.name}))
            d=build(self.request,self.result,self.candidate,self.report,one)
            self.assertEqual([a['created_at'] for a in d['prior_attempts']],[1,2])


if __name__ == '__main__':
    unittest.main()
