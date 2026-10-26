"""Shared compute, private choices, and durable background lifecycle regressions."""
import io
import json
from pathlib import Path
import signal
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
import zipfile

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from app.discovery import survey
from app.discovery.api import router
from app.discovery.archive import atomic_json
from app.discovery.manager import DiscoveryManager, SHARED_OWNER


class SharedSurveyTests(unittest.TestCase):
    def setUp(self):
        stellar = patch('app.discovery.survey.star_details',return_value={})
        stellar.start(); self.addCleanup(stellar.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.manager = DiscoveryManager()
        self.a, self.b, self.tab_a, self.tab_b = [uuid4() for _ in range(4)]
        self.row = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC', 'dataURL': 'mast:TESS/product/example_lc.fits'}
        def authorize(authorization: str = Header(default='')):
            if authorization != 'Bearer test':
                raise HTTPException(401)
        app = FastAPI(); app.include_router(router(self.manager, authorize))
        self.client = TestClient(app, headers={'Authorization': 'Bearer test'})

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def start(self, owner=None, client=None):
        return survey.control(self.manager, owner or self.a, 'start', client or self.tab_a)

    def queued(self):
        self.start()
        with patch('app.discovery.survey.released_sectors', return_value={'sectors': [1]}), patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        return self.manager.list(self.a)[0]

    def complete(self, job):
        directory = self.manager.directory(self.a, job['id'])
        result = {'tic': '123', 'known': {'checks': [{'status': 'checked'}]}, 'products': [{'sector': 1, 'uri': self.row['dataURL'], 'sha256': 'test-hash'}],
                  'candidates': [{'rank': 1, 'period_days': 3, 'depth_ppm': 1000, 'transits': 4, 'matches': [], 'vetting': {'status': 'clear'}}]}
        atomic_json(directory / 'result-123.json', result)
        (directory / 'curve-123.csv').write_text('time_btjd,flux\n1,1\n')
        (directory / 'figure-123-lightcurve.png').write_bytes(b'png')
        raw = self.manager.read(self.a, job['id']); raw.update(state='complete', message='Search complete')
        atomic_json(directory / 'job.json', raw)
        return directory

    def finish(self, job):
        self.complete(job)
        survey.control(self.manager, self.a, 'pause')
        survey.advance(self.manager)

    def test_simultaneous_accounts_share_job_cursor_and_results(self):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda args: self.start(*args), [(self.a, self.tab_a), (self.b, self.tab_b)]))
        job = self.queued()
        self.assertEqual(self.manager.list(self.b)[0]['id'], job['id'])
        self.assertEqual(survey.read(self.a)['pending'], survey.read(self.b)['pending'])
        self.assertEqual(len(self.manager.all_jobs()), 1)
        self.complete(job)
        survey.control(self.manager, self.a, 'pause'); survey.control(self.manager, self.b, 'pause')
        survey.advance(self.manager)
        self.assertEqual(survey.status(self.a)['entries'], survey.status(self.b)['entries'])
        self.assertEqual(survey.status(self.a)['counts']['shortlist'], 1)
        self.start(self.b, self.tab_b)
        with patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        self.assertEqual(len(self.manager.all_jobs()), 1)

    def test_notes_and_screening_overrides_are_private_in_lists_details_and_exports(self):
        job = self.queued(); self.finish(job)
        directory = self.manager.directory(self.a, job['id'])
        original = (directory / 'job.json').read_bytes(), (directory / 'result-123.json').read_bytes()
        self.manager.save(self.a, job['id'], '123', 1, 'rejected', 'PRIVATE A NOTE')
        self.assertEqual(survey.status(self.a)['counts']['screened'], 1)
        self.assertEqual(survey.status(self.b)['counts']['shortlist'], 1)
        self.assertEqual(self.manager.status(self.b, job['id'])['saved'], {})
        self.manager.save(self.b, job['id'], '123', 1, 'follow-up', 'PRIVATE B NOTE')
        for owner, own, other in [(self.a, 'PRIVATE A NOTE', 'PRIVATE B NOTE'), (self.b, 'PRIVATE B NOTE', 'PRIVATE A NOTE')]:
            base = f'/discovery/{owner}'
            detail = self.client.get(f'{base}/jobs/{job["id"]}').text
            audit = self.client.get(base + '/survey/export').text
            with zipfile.ZipFile(io.BytesIO(self.client.get(f'{base}/jobs/{job["id"]}/export').content)) as archive:
                evidence = archive.read('search.json').decode()
            for payload in (detail, audit, evidence):
                self.assertIn(own, payload); self.assertNotIn(other, payload)
                self.assertNotIn(str(self.a if owner == self.b else self.b), payload)
            self.assertEqual(self.client.get(f'{base}/jobs/{job["id"]}/figures/figure-123-lightcurve.png').status_code, 200)
        self.assertEqual(original, ((directory / 'job.json').read_bytes(), (directory / 'result-123.json').read_bytes()))
        self.manager.save(self.a, job['id'], '123', 1, 'unreviewed', '')
        self.assertEqual(survey.status(self.a)['counts']['shortlist'], 1)

    def test_combined_figures_and_inputs_are_exported_with_authentication(self):
        job = self.queued()
        self.complete(job)
        directory = self.manager.directory(self.a, job['id'])
        (directory / 'figure-123-joint-1.png').write_bytes(b'joint figure')
        (directory / 'heldout-123-2.csv').write_text('retained data')
        source = directory / 'followup-source' / 'app' / 'discovery'
        source.mkdir(parents=True)
        (source / 'joint.py').write_text('# exact source')
        url = f'/discovery/{self.b}/jobs/{job["id"]}'
        self.assertEqual(self.client.get(url + '/figures/figure-123-joint-1.png').status_code, 200)
        self.assertEqual(self.client.get(url + '/figures/figure-123-joint-1.png', headers={'Authorization': ''}).status_code, 401)
        with zipfile.ZipFile(io.BytesIO(self.client.get(url + '/export').content)) as archive:
            self.assertEqual(archive.read('figure-123-joint-1.png'), b'joint figure')
            self.assertEqual(archive.read('heldout-123-2.csv'), b'retained data')
            self.assertIn('replot_combined.py', archive.namelist())
            self.assertEqual(archive.read('followup-source/app/discovery/joint.py'), b'# exact source')

    def test_one_account_cannot_cancel_or_delete_shared_evidence(self):
        job = self.queued()
        for method, body in [('post', {'action': 'cancel'}), ('delete', None)]:
            route = f'/discovery/{self.b}/jobs/{job["id"]}'
            response = self.client.post(route, json=body) if method == 'post' else self.client.delete(route)
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.manager.status(self.a, job['id'])['state'], 'queued')

    def test_new_repair_hypothesis_can_be_assessed_without_a_parent_rank(self):
        parent = self.manager.create(self.a, {'targets': ['123'], 'sectors': [1]})
        self.complete(parent)
        child = self.manager.enqueue_stage(self.a, parent['id'], 'recheck')
        self.complete(child)
        path = self.manager.directory(self.a, child['id']) / 'result-123.json'
        result = json.loads(path.read_text())
        result['candidates'].append({**result['candidates'][0], 'rank': 2})
        atomic_json(path, result)
        self.manager.save(self.a, child['id'], '123', 2, 'follow-up', 'New hypothesis')
        self.assertEqual(self.manager.status(self.a, child['id'])['saved']['123:2']['notes'], 'New hypothesis')
        self.assertEqual(self.manager.status(self.a, parent['id'])['saved']['123:2']['notes'], 'New hypothesis')
        with self.assertRaises(ValueError):
            self.manager.save(self.a, child['id'], '123', 99, 'follow-up', 'Absent')

    def test_private_child_reviews_inherit_parent_and_remain_account_scoped(self):
        parent = self.manager.create(self.a, {'targets':['123'],'sectors':[1]})
        self.complete(parent)
        child = self.manager.enqueue_stage(self.a,parent['id'],'render')
        self.complete(child)
        self.manager.save(self.a,child['id'],'123',1,'follow-up','Private child note')
        for job in (parent,child):
            self.assertEqual(self.manager.status(self.a,job['id'])['saved']['123:1']['notes'],'Private child note')
            route=f'/discovery/{self.b}/jobs/{job["id"]}'
            self.assertEqual(self.client.get(route).status_code,404)
            self.assertEqual(self.client.get(route+'/export').status_code,404)
            self.assertEqual(self.client.post(route,json={'action':'save','tic':'123','notes':'other'}).status_code,404)
        exported=self.client.get(f'/discovery/{self.a}/jobs/{child["id"]}/export')
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            self.assertIn('Private child note',archive.read('search.json').decode())

    def test_background_survives_all_tabs_leaving_but_explicit_pause_still_works(self):
        self.start(); self.start(self.b, self.tab_b)
        survey.control(self.manager, self.a, 'leave', self.tab_a)
        survey.control(self.manager, self.b, 'leave', self.tab_b)
        self.assertTrue(survey.enabled())
        self.assertTrue(survey.status(self.a)['background'])
        self.assertTrue(survey.status(self.a)['participating'])
        survey.control(self.manager, self.a, 'pause')
        self.assertFalse(survey.enabled())
        for owner in (self.a, self.b, uuid4()):
            self.assertFalse(survey.status(owner)['enabled'])
            self.assertEqual(survey.status(owner)['state'], 'paused')
        with patch('app.discovery.survey.observations') as fetch:
            survey.advance(self.manager)
        fetch.assert_not_called()
        self.start(self.b)
        self.assertTrue(survey.status(self.a)['enabled'])
        self.assertEqual(survey.status(self.a)['state'], 'running')

    def test_old_tab_heartbeats_and_leave_cannot_override_explicit_pause(self):
        self.start(); self.start(self.a, self.tab_b)
        survey.control(self.manager, self.a, 'pause')
        for owner in (self.a, self.b):
            survey.control(self.manager, owner, 'heartbeat', self.tab_a)
            survey.control(self.manager, owner, 'leave', self.tab_b)
        self.assertFalse(survey.enabled())

    def test_global_switch_ignores_old_participants_and_lease_expiry(self):
        with patch('app.discovery.survey.time.time', return_value=1000):
            self.start()
            atomic_json(survey.directory(self.b) / 'participation.json', {'state': 'running', 'background': True})
        with patch('app.discovery.survey.time.time', return_value=100000):
            self.assertTrue(survey.status(self.a)['enabled'])
            self.assertTrue(survey.status(self.b)['enabled'])
            response = survey.control(self.manager, self.b, 'heartbeat', self.tab_b)
            self.assertFalse(response['client_active'])
            survey.control(self.manager, self.a, 'pause')
            self.assertFalse(survey.enabled())
            survey.initialize_control()
            self.assertFalse(survey.enabled())

    def test_migration_preserves_running_background_and_cursor_without_touching_account_files(self):
        legacy = survey.directory(self.b) / 'participation.json'
        atomic_json(legacy, {'state': 'running', 'background': True, 'clients': {}})
        original = legacy.read_bytes()
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', {**survey.initial(), 'state': 'waiting', 'page': 12, 'next_check': 9999999999})
        with self.manager.lock:
            survey.initialize_control()
        self.assertTrue(survey.enabled())
        self.assertEqual(survey.read(self.a)['page'], 12)
        self.assertEqual(survey.read(self.a)['next_check'], 9999999999)
        survey.control(self.manager, self.a, 'pause')
        survey.initialize_control()
        self.assertFalse(survey.enabled())
        self.assertEqual(legacy.read_bytes(), original)

    def test_migration_does_not_revive_expired_browser_leases(self):
        atomic_json(survey.directory(self.a) / 'participation.json', {'state': 'running', 'clients': {str(self.tab_a): 1000}})
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', {**survey.initial(), 'state': 'running'})
        with patch('app.discovery.survey.time.time', return_value=100000), self.manager.lock:
            survey.initialize_control()
        self.assertFalse(survey.enabled())
        self.assertEqual(survey.read(self.b)['state'], 'paused')
        self.start(self.b)
        self.assertTrue(survey.enabled())

    def test_paused_server_stays_paused_when_an_account_returns(self):
        self.start(); survey.control(self.manager, self.a, 'pause')
        response = survey.control(self.manager, self.a, 'heartbeat', self.tab_a)
        self.assertFalse(response['client_active']); self.assertFalse(survey.enabled())

    def test_no_launch_after_explicit_pause(self):
        job = self.queued(); survey.control(self.manager, self.a, 'pause')
        with patch('app.discovery.manager.subprocess.Popen') as launch:
            self.manager._run(self.manager.directory(self.a, job['id']) / 'job.json')
        launch.assert_not_called()
        self.assertEqual(self.manager.status(self.a, job['id'])['state'], 'queued')

    def test_active_process_suspends_and_resumes_on_server_control(self):
        job = self.queued(); directory = self.manager.directory(self.a, job['id'])
        class Process:
            pid = 123456
            polls = 0
            def poll(self):
                self.polls += 1
                return None if self.polls < 7 else 0
        def launch(*args, **kwargs):
            atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'complete'})
            return Process()
        actions = iter(['pause', 'start', None])
        def wait(_):
            action = next(actions)
            if action == 'start':
                self.assertEqual(self.manager.status(self.a, job['id'])['state'], 'paused')
                self.assertFalse(survey.status(self.a)['enabled'])
            if action:
                survey.control(self.manager, self.b, action)
            return False
        with patch('app.discovery.manager.subprocess.Popen', side_effect=launch), patch('app.discovery.manager.os.killpg') as signals, patch.object(self.manager.stopping, 'wait', side_effect=wait):
            self.manager._run(directory / 'job.json')
        self.assertIn(((123456, signal.SIGSTOP),), signals.call_args_list)
        self.assertIn(((123456, signal.SIGCONT),), signals.call_args_list)
        self.assertEqual(self.manager.status(self.a, job['id'])['state'], 'complete')

    def test_activity_never_calls_server_pause_an_observation_wait(self):
        state = {'shared': True, 'state': 'paused', 'active_search': {'state': 'running'}}
        self.assertEqual(survey.activity(self.manager, state)['state'], 'pausing')
        state['active_search'].update(state='paused', pause_reason='inactive')
        self.assertEqual(survey.activity(self.manager, state)['state'], 'inactive')
        self.assertFalse(survey.activity(self.manager, state)['pause_after_current'])

    def test_legacy_reuse_keeps_source_and_notes_private_and_survives_private_deletion(self):
        request = {'targets': ['123'], 'sectors': [1], 'source': 'auto', 'period_min': .5, 'period_max': 15, 'trend_days': 2, 'mask_known': False, 'survey': True}
        job = self.manager.create(self.a, request)
        directory = self.complete(job)
        self.manager.save(self.a, job['id'], '123', 1, 'rejected', 'Legacy private note')
        original = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
        survey.reuse_legacy(self.manager); survey.reuse_legacy(self.manager)
        shared_id = survey.reused_id(job['id'])
        self.assertEqual(survey.status(self.b)['counts']['shortlist'], 1)
        self.assertEqual(survey.status(self.a)['counts']['screened'], 1)
        self.assertEqual(self.manager.status(self.b, shared_id)['saved'], {})
        self.assertNotIn('legacy_job', self.manager.status(self.b, shared_id))
        self.assertEqual(original, {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()})
        self.assertEqual(len(list((survey.directory(SHARED_OWNER) / 'entries').glob('*.json'))), 1)
        self.manager.delete(self.a, job['id'])
        self.assertEqual(self.manager.status(self.a, shared_id)['saved']['123:1']['notes'], 'Legacy private note')
        self.assertTrue((self.manager.directory(self.b, shared_id) / 'curve-123.csv').exists())
        self.assertEqual(self.client.get(f'/discovery/{self.b}/jobs/{job["id"]}').status_code, 404)

    def test_manual_searches_are_not_published_or_reused(self):
        job = self.manager.create(self.a, {'targets': ['123'], 'sectors': [1], 'source': 'auto'})
        self.complete(job); survey.reuse_legacy(self.manager)
        self.assertEqual(survey.status(self.b)['total'], 0)
        self.assertEqual(self.client.get(f'/discovery/{self.b}/jobs/{job["id"]}').status_code, 404)

    def test_background_routes_require_authentication_and_validate_legacy_client_ids(self):
        prefix = f'/discovery/{self.a}/survey'
        self.assertEqual(self.client.post(prefix, json={'action': 'start'}).status_code, 200)
        self.assertEqual(self.client.post(prefix, json={'action': 'start', 'client_id': '../x'}).status_code, 422)
        self.assertEqual(self.client.post(prefix, headers={'Authorization': ''}, json={'action': 'start', 'client_id': str(self.tab_a)}).status_code, 401)

    def test_restart_resumes_enabled_server_and_retires_legacy_queues(self):
        legacy = self.manager.create(self.b, {"targets": ["456"], "sectors": [1], "source": "auto", "survey": True})
        job = self.queued()
        survey.control(self.manager, self.a, "leave", self.tab_a)
        manager = DiscoveryManager()
        with patch('app.discovery.execution.Worker.assign') as run, patch('app.discovery.survey.advance'), patch('app.discovery.survey.watch_new_data'), patch('app.discovery.survey.observations') as fetch:
            try:
                manager.start()
                manager.stopping.wait(.9)
                self.assertEqual(manager.status(self.b, legacy['id'])['state'], 'cancelled')
                self.assertTrue(run.called)
                self.assertTrue(survey.enabled())
                fetch.assert_not_called()
            finally:
                manager.stop()
        self.assertEqual(survey.read(self.a)['active_job'], job['id'])

    def test_restart_does_not_launch_paused_server_even_with_legacy_participants(self):
        job = self.queued()
        atomic_json(survey.directory(self.b) / 'participation.json', {'state': 'running', 'background': True})
        survey.control(self.manager, self.b, 'pause')
        manager = DiscoveryManager()
        with patch('app.discovery.execution.Worker.assign') as run, patch('app.discovery.survey.advance'), patch('app.discovery.survey.watch_new_data'), patch('app.discovery.survey.observations') as fetch:
            try:
                manager.start()
                manager.stopping.wait(.9)
                run.assert_not_called()
                fetch.assert_not_called()
                self.assertFalse(survey.enabled())
                self.assertEqual(manager.status(self.a, job['id'])['state'], 'queued')
            finally:
                manager.stop()

    def test_http_control_is_global_but_requires_authentication(self):
        a, b = f'/discovery/{self.a}/survey', f'/discovery/{self.b}/survey'
        self.assertTrue(self.client.post(a, json={'action': 'start'}).json()['enabled'])
        self.assertTrue(self.client.get(b).json()['enabled'])
        self.assertEqual(self.client.post(b, headers={'Authorization': ''}, json={'action': 'pause'}).status_code, 401)
        self.assertTrue(self.client.get(a).json()['enabled'])
        self.assertFalse(self.client.post(b, json={'action': 'pause'}).json()['enabled'])
        self.assertEqual(self.client.get(a).json()['state'], 'paused')
        self.assertTrue(self.client.post(b, json={'action': 'start'}).json()['enabled'])
        self.assertEqual(self.client.get(a).json()['state'], 'running')
