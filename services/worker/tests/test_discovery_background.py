import json
from itertools import count
from pathlib import Path
import signal
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np

from app.discovery import survey, background_followup, limits
from app.discovery.archive import atomic_json, root, trim_cache
from app.discovery.manager import DiscoveryManager, SHARED_OWNER


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        stellar = patch('app.discovery.survey.star_details',return_value={})
        stellar.start(); self.addCleanup(stellar.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.manager = DiscoveryManager()
        self.owner = uuid4()
        survey.control(self.manager, self.owner, 'start')
        self.row = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC', 'dataURL': 'mast:TESS/product/example_lc.fits'}

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def parent(self):
        with patch('app.discovery.survey.released_sectors', return_value={'sectors': [1]}), patch('app.discovery.survey.SURVEY_SOURCES', ('SPOC',)), patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        job = self.manager.list(self.owner)[0]
        folder = self.manager.directory(self.owner, job['id'])
        result = {'tic': '123', 'known': {'checks': [{'status': 'checked'}]},
                  'products': [{'sector': 1}], 'candidates': [{'rank': 1, 'period_days': 3, 'epoch_btjd': 0,
                  'duration_hours': 2, 'depth_ppm': 5000, 'transits': 4, 'matches': [], 'vetting': {'status': 'clear'}}]}
        atomic_json(folder / 'result-123.json', result)
        (folder / 'curve-123.csv').write_text('time,flux\n0,1\n')
        raw = self.manager.read(self.owner, job['id'])
        raw.update(state='complete', message='Complete')
        atomic_json(folder / 'job.json', raw)
        survey.advance(self.manager)
        entry_path = survey.directory(SHARED_OWNER) / 'entries' / f"{survey.entry_key('123', 1)}.json"
        entry = json.loads(entry_path.read_text())
        entry['completed_at'] = time.time() - 90000
        atomic_json(entry_path, entry)
        return job, folder, entry_path

    def new_sector(self):
        parent, folder, entry_path = self.parent()
        with patch('app.discovery.survey.observations', return_value={'data': [self.row, {**self.row, 'sequence_number': 2}]}):
            survey.watch_new_data(self.manager)
        survey.advance(self.manager)
        job = self.manager.read(SHARED_OWNER, survey.read(self.owner)['active_job'])
        self.assertEqual(job['operation'], 'followup')
        return parent, folder, entry_path, job

    def test_new_sector_runs_once_and_preserves_original_evidence_and_private_notes(self):
        parent, original, entry_path, job = self.new_sector()
        snapshot = (original / 'result-123.json').read_bytes()
        self.manager.save(self.owner, parent['id'], '123', 1, 'follow-up', 'Private note')
        child = self.manager.directory(self.owner, job['id'])
        time_values = np.arange(30., 42., .01)
        phase = (time_values + 1.5) % 3 - 1.5
        curve = {'time': time_values, 'flux': np.where(abs(phase) < 1/24, .995, 1.),
                 'error': np.full(len(time_values), .001), 'sector': np.full(len(time_values), 2),
                 'metadata': {'sector': 2, 'uri': 'fixture', 'sha256': 'fixture-hash'}}
        with patch('app.discovery.followup.select_products', return_value=[self.row]), patch('app.discovery.followup.download_product', return_value=Path('fixture')), patch('app.discovery.followup.load_curve', return_value=curve):
            background_followup.run(child, job, lambda *args: None)
        job.update(json.loads((child / 'outcome.json').read_text()))
        atomic_json(child / 'job.json', job)
        survey.advance(self.manager)
        entry = json.loads(entry_path.read_text())
        self.assertEqual(entry['job_id'], parent['id'])
        self.assertEqual(entry['latest_followup'], job['id'])
        self.assertEqual(entry['new_sectors'], [])
        self.assertEqual(entry['followups'][0]['measured_sectors'], [2])
        self.assertGreater(survey.shared_state()['next_check'], time.time())
        self.assertEqual(snapshot, (original / 'result-123.json').read_bytes())
        self.assertEqual((original / 'curve-123.csv').stat().st_ino, (child / 'curve-123.csv').stat().st_ino)
        result = json.loads((child / 'result-123.json').read_text())
        completed_snapshot = (child / 'result-123.json').read_bytes()
        with patch('app.discovery.followup.select_products') as download:
            background_followup.run(child, job, lambda *args: None)
        download.assert_not_called()
        self.assertEqual(completed_snapshot, (child / 'result-123.json').read_bytes())
        measured = result['followup']['sectors'][0]['signals'][0]
        self.assertAlmostEqual(measured['stats']['depth'][0], .005, delta=.0005)
        self.assertFalse(measured['refit'])
        self.assertTrue(result['followup']['source_sha256'])
        self.assertTrue(result['followup']['software']['astropy'])
        self.assertTrue((child / 'followup-source-reference.json').exists())
        self.assertTrue(result['followup']['source_bundle'])
        self.assertTrue((child / 'heldout-123-2.npz').exists())
        self.assertEqual(self.manager.status(self.owner, job['id'])['saved']['123:1']['notes'], 'Private note')
        self.assertEqual(self.manager.status(uuid4(), job['id'])['saved'], {})
        with patch('app.discovery.survey.observations', return_value={'data': []}):
            survey.advance(self.manager)
        self.assertEqual(len(self.manager.all_jobs()), 3)
        self.assertEqual(sum(self.manager.read(SHARED_OWNER,p.parent.name).get('operation') == 'source' for p in self.manager.all_jobs()),1)
        self.assertEqual(survey.status(self.owner)['screened'], 1)
        self.manager.save(self.owner, job['id'], '123', 1, 'rejected', 'New private assessment', 'eclipsing-binary')
        saved = self.manager.status(self.owner, parent['id'])['saved']['123:1']
        self.assertEqual((saved['disposition'], saved['reason']), ('rejected', 'eclipsing-binary'))
        self.assertEqual(survey.status(self.owner)['counts']['screened'], 1)
        self.assertEqual(survey.status(uuid4())['counts']['shortlist'], 1)
        self.assertEqual(snapshot, (original / 'result-123.json').read_bytes())

    def test_legacy_published_detection_enters_monitoring_and_queues_unmeasured_sectors(self):
        parent, original, entry_path = self.parent()
        result_path = original / 'result-123.json'
        result = json.loads(result_path.read_text())
        result['candidates'][0]['matches'] = [{'source': 'TCE', 'disposition': 'Automated signal; not a confirmed planet'}]
        result['followup'] = {'available_sectors': [2, 3], 'sectors': [{'sector': 2}]}
        atomic_json(result_path, result)
        snapshot = result_path.read_bytes()
        entry = json.loads(entry_path.read_text())
        entry['signals'][0]['status'] = 'known'
        for field in ('catalog_class', 'followup_eligible'):
            entry['signals'][0].pop(field, None)
        atomic_json(entry_path, entry)
        current = survey.status(self.owner)
        self.assertEqual(current['monitoring_count'], 1)
        self.assertEqual(current['counts']['shortlist'], 0)
        self.assertEqual(current['counts']['incomplete'], 1)
        with patch('app.discovery.survey.observations', return_value={'data': [{**self.row, 'sequence_number': s} for s in (1, 2, 3)]}):
            survey.watch_new_data(self.manager)
        survey.advance(self.manager)
        child = self.manager.read(SHARED_OWNER, survey.read(self.owner)['active_job'])
        self.assertEqual(child['sectors'], [3])
        self.assertEqual(child['operation'], 'followup')
        self.assertEqual(snapshot, result_path.read_bytes())

    def test_retained_sectors_are_bounded_deduplicated_and_never_overwrite_new_downloads(self):
        parent, original, entry_path = self.parent()
        result = json.loads((original / 'result-123.json').read_text())
        entry = json.loads(entry_path.read_text())
        history = []
        for sector in range(2, 11):
            job_id = str(uuid4())
            folder = original.parent / job_id
            folder.mkdir()
            (folder / f'heldout-123-{sector}.csv').write_text(f'sector {sector}')
            atomic_json(folder / 'result-123.json', {'followup': {'sectors': [{'sector': sector, 'product': {'uri': f'mast:{sector}'}}]}})
            history.append({'id': job_id})
        entry['followups'] = history
        atomic_json(entry_path, entry)
        child = original.parent / str(uuid4())
        child.mkdir()
        retained = background_followup.retain_sectors(child, original, result, {'sectors': [9, 10], 'parent_key': entry_path.stem})
        self.assertEqual(retained, background_followup.retain_sectors(child, original, result, {'sectors': [9, 10], 'parent_key': entry_path.stem}))
        from app.discovery.joint import MAX_SECTORS
        self.assertEqual(len(retained['used']), min(7, MAX_SECTORS-3))
        self.assertEqual(len(retained['not_combined']), max(0, 7-(MAX_SECTORS-3)))
        for item in retained['used']:
            self.assertNotIn(item['sector'], (1, 9, 10))
            source = original.parent / item['job'] / item['file']
            self.assertEqual(source.stat().st_ino, (child / item['file']).stat().st_ino)
            self.assertEqual(item['product']['uri'], f"mast:{item['sector']}")

    def test_restart_between_job_creation_and_cursor_write_recovers_without_duplicate(self):
        parent, original, entry_path, job = self.new_sector()
        state = survey.shared_state()
        state['active_job'] = None
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)
        survey.advance(DiscoveryManager())
        self.assertEqual(survey.read(self.owner)['active_job'], job['id'])
        self.assertEqual(len(self.manager.all_jobs()), 2)

    def test_failed_followup_is_retained_and_retries_after_backoff(self):
        parent, original, entry_path, job = self.new_sector()
        folder = self.manager.directory(self.owner, job['id'])
        job.update(state='failed', message='Temporary archive failure')
        atomic_json(folder / 'job.json', job)
        with patch('app.discovery.survey.observations', return_value={'data': []}):
            survey.advance(self.manager)
        entry = json.loads(entry_path.read_text())
        self.assertEqual(entry['new_sectors'], [2])
        self.assertGreater(entry['followup_retry_at'], time.time())
        self.assertEqual(entry['followups'][0]['state'], 'failed')
        self.assertNotIn('latest_followup', entry)
        self.assertEqual(len(self.manager.all_jobs()), 2)

    def test_restart_after_history_write_keeps_original_entry(self):
        parent, original, entry_path, job = self.new_sector()
        child = self.manager.directory(self.owner, job['id'])
        job.update(state='complete')
        atomic_json(child / 'job.json', job)
        atomic_json(child / 'result-123.json', {'followup': {'sectors': [{'sector': 2}]}})
        # Save only history, simulating a crash before the survey cursor write.
        background_followup.reconcile(self.manager, survey.shared_state())
        self.assertEqual(survey.shared_state()['active_job'], job['id'])
        survey.advance(DiscoveryManager())
        entry = json.loads(entry_path.read_text())
        self.assertEqual(entry['job_id'], parent['id'])
        self.assertEqual(entry['sector'], 1)
        self.assertEqual(len(entry['followups']), 1)
        self.assertIsNone(survey.shared_state()['active_job'])
        self.assertEqual(len(self.manager.all_jobs()), 2)

    def test_low_disk_space_blocks_admission_without_deleting_evidence(self):
        saved = root() / 'shared' / 'jobs' / 'saved' / 'result.json'
        atomic_json(saved, {'keep': True})
        with patch('app.discovery.limits.shutil.disk_usage', return_value=SimpleNamespace(free=limits.FREE_BYTES - 1)):
            with self.assertRaises(limits.CapacityError):
                self.manager.create(SHARED_OWNER, {'targets': ['123'], 'sectors': [1], 'survey': True, 'shared': True})
        self.assertEqual(json.loads(saved.read_text()), {'keep': True})

    def test_evidence_limit_reserves_job_space_and_counts_hardlinks_once(self):
        saved = root() / 'shared' / 'jobs' / 'saved'
        saved.mkdir(parents=True)
        file = saved / 'cadences.csv'
        file.write_bytes(b'x' * 1024)
        (saved / 'same.csv').hardlink_to(file)
        usage = limits.evidence_bytes()
        with patch('app.discovery.limits.EVIDENCE_BYTES', usage + 100):
            limits.check_capacity(reserve=100)
            with self.assertRaises(limits.CapacityError):
                limits.check_capacity(reserve=101)
        self.assertEqual(limits.disk_bytes([saved]), 1024)

    def test_cache_eviction_only_removes_disposable_data(self):
        cache = root() / 'cache'
        cache.mkdir()
        (cache / 'old.fits').write_bytes(b'x' * 200)
        saved = root() / 'shared' / 'jobs' / 'keep.json'
        atomic_json(saved, {'keep': True})
        with patch('app.discovery.limits.CACHE_BYTES', 100):
            trim_cache()
        self.assertFalse((cache / 'old.fits').exists())
        self.assertTrue(saved.exists())

    def test_storage_pressure_suspends_active_process_and_resumes_when_space_returns(self):
        parent, original, entry_path, job = self.new_sector()
        folder = self.manager.directory(self.owner, job['id'])
        class Process:
            pid = 123456
            polls = 0
            def poll(self):
                self.polls += 1
                return None if self.polls < 7 else 0
        def launch(*args, **kwargs):
            atomic_json(folder / 'outcome.json', {'state': 'complete', 'message': 'complete'})
            return Process()
        free_space = iter([0, limits.FREE_BYTES * 2])
        with patch('app.discovery.manager.check_capacity'), patch('app.discovery.manager.subprocess.Popen', side_effect=launch), patch('app.discovery.manager.os.killpg') as signals, patch.object(self.manager.stopping, 'wait', return_value=False), patch('app.discovery.manager.time.monotonic', side_effect=count(0, 6)), patch('shutil.disk_usage', side_effect=lambda _: SimpleNamespace(free=next(free_space, limits.FREE_BYTES * 2))):
            self.manager._run(folder / 'job.json')
        sent = [call.args[1] for call in signals.call_args_list]
        self.assertEqual(sent, [signal.SIGSTOP, signal.SIGCONT])



class QueueFullTests(unittest.TestCase):
    def test_a_full_queue_schedules_nothing_and_does_not_abort_maintenance(self):
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from app.discovery import background_followup, recheck
        from app.discovery.manager import QueueFull
        manager = MagicMock()
        manager.create.side_effect = QueueFull('The discovery queue is full. Try again shortly.')
        manager.read.return_value = {'id': 'parent', 'targets': ['1'], 'sectors': [5], 'source': 'auto', 'period_min': .5,
                                     'period_max': 15, 'trend_days': 2, 'mask_known': False}
        entry = {'job_id': 'parent', 'tic': '1', 'new_sectors': [6], 'signals': [{'catalog_class': 'unresolved'}]}
        with patch.object(background_followup.ledger, 'entry_paths', return_value=[Path('/tmp/entry.json')]), \
                patch('app.discovery.survey.read_entry', return_value=entry), patch('app.discovery.survey.needs_review', return_value=True), \
                patch.object(background_followup.ledger, 'jobs', return_value=[]), patch.object(background_followup, 'atomic_json') as saved:
            state = {}
            self.assertFalse(background_followup.schedule(manager, state))
        saved.assert_not_called()  # the follow-up stays due for the next pass
        self.assertEqual(state, {})
        self.assertIn('QueueFull', open(recheck.__file__).read(), 'Saved-check repairs handle a full queue the same way')
