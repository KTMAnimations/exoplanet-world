import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, RLock
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import archive, contribution, ledger, remote
from app.discovery.archive import atomic_json
from app.discovery.contribution_api import Poll, Submission


class Manager:
    def __init__(self):
        self.lock, self.stopping = RLock(), Event()
    def directory(self, owner, job, *, restore=True, touch=False):
        # Match the production manager's archive controls. These assignment
        # fixtures contain only loose files, so neither option changes the path.
        path = archive.root() / 'shared/jobs' / str(job)
        path.mkdir(parents=True, exist_ok=True)
        return path
    def read(self, owner, job):
        path = self.directory(owner, job) / 'job.json'
        if not path.is_file():
            raise FileNotFoundError()
        return json.loads(path.read_text())


TRACE = [{'period':2.3,'transit_time':1300.2,'duration':.1,'power':12.}]


class BrowserAssignments(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT':self.temp.name})
        self.env.start()
        self.enabled = patch('app.discovery.contribution.survey.enabled', return_value=True)
        self.enabled.start()
        self.manager = Manager()
        self.broker = contribution.Contributions(self.manager)
        self.peer, self.instance = str(uuid4()), uuid4()
        self.job = self.make_job()

    def tearDown(self):
        self.broker.close()
        self.enabled.stop(); self.env.stop(); self.temp.cleanup()

    def make_job(self):
        identifier = str(uuid4())
        directory = self.manager.directory(ledger.SHARED_OWNER, identifier)
        source = directory / 'browser-inputs.npz'
        source.write_bytes(b'canonical-input-fixture')
        job = {'id':identifier,'owner':ledger.SHARED_OWNER,'shared':True,'survey':True,'operation':'search',
               'state':'queued','targets':['123'],'sectors':[98],'source':'auto','period_min':.5,'period_max':15.,
               'trend_days':2.,'mask_known':False,'created_at':time.time(),'request_key':str(uuid4()),
               'browser_inputs':{'sha256':contribution.checksum(source),'bytes':source.stat().st_size}}
        atomic_json(directory / 'job.json', job)
        return identifier

    def poll(self, peer=None, instance=None, sequence=1, action='start', ready=True, **values):
        body = Poll(instance=instance or self.instance, sequence=sequence, action=action, ready=ready,
                    protocol=contribution.protocol(), **values)
        with self.manager.lock:
            return self.broker.poll(peer or self.peer, body)

    def test_public_executor_only_receives_own_input_capability(self):
        response = self.poll()
        assignment = response['assignment']
        self.assertEqual(assignment['id'], self.job)
        self.assertEqual(set(assignment), {'id','attempt','input_sha256','input_bytes','protocol'})
        path = self.broker.input(self.peer, self.instance, self.job, assignment['attempt'])
        self.assertEqual(path.read_bytes(), b'canonical-input-fixture')
        with self.assertRaises(ValueError):
            self.broker.input(str(uuid4()), self.instance, self.job, assignment['attempt'])
        with self.assertRaises(ValueError):
            self.broker.input(self.peer, uuid4(), self.job, assignment['attempt'])

    def test_second_tab_does_not_claim_duplicate_work(self):
        first = self.poll()
        second = self.poll(instance=uuid4())
        self.assertEqual(second['state'], 'another-tab')
        self.assertIsNone(second['assignment'])
        self.assertEqual(self.manager.read(None, self.job)['remote_execution']['attempt'], first['assignment']['attempt'])

    def test_background_timer_throttling_never_causes_implicit_takeover(self):
        first = self.poll()['assignment']
        second_instance = uuid4()
        with patch('app.discovery.contribution.time.time', return_value=time.time()+65):
            self.assertEqual(self.poll(instance=second_instance)['state'], 'another-tab')
            moved = self.poll(instance=second_instance, sequence=2, takeover=True)['assignment']
        self.assertEqual(moved['id'], self.job)
        self.assertNotEqual(moved['attempt'], first['attempt'])
        with self.assertRaises(ValueError):
            self.broker.submit(self.peer, self.instance, self.job, first['attempt'], TRACE)

    def test_pause_fences_late_heartbeats_and_results(self):
        assignment = self.poll()['assignment']
        self.poll(sequence=3, action='pause')
        self.poll(sequence=2, action='heartbeat')
        self.assertFalse(contribution.read_peer(self.peer)['active'])
        self.assertEqual(self.manager.read(None, self.job)['state'], 'queued')
        with self.assertRaises(ValueError):
            self.broker.submit(self.peer, self.instance, self.job, assignment['attempt'], TRACE)

    def test_expired_assignment_is_reclaimed_and_old_result_rejected(self):
        old = self.poll()['assignment']
        future = time.time() + contribution.LEASE_SECONDS + 2
        with patch('app.discovery.contribution.time.time', return_value=future):
            new_peer, new_instance = str(uuid4()), uuid4()
            new = self.poll(new_peer, new_instance)['assignment']
            self.assertEqual(new['id'], self.job)
            self.assertNotEqual(new['attempt'], old['attempt'])
            with self.assertRaises(ValueError):
                self.broker.submit(self.peer, self.instance, self.job, old['attempt'], TRACE)

    def test_independent_replica_then_only_native_can_verify(self):
        first = self.poll()['assignment']
        self.broker.submit(self.peer, self.instance, self.job, first['attempt'], TRACE)
        self.assertEqual(contribution.read_peer(self.peer)['submitted'], 1)
        # Repeating the identical POST is idempotent, including after release.
        self.broker.submit(self.peer, self.instance, self.job, first['attempt'], TRACE)
        self.assertEqual(contribution.read_peer(self.peer)['submitted'], 1)
        self.assertIsNone(self.poll(sequence=2, action='heartbeat')['assignment'])
        self.assertIsNone(ledger.claim('native-waiting'))
        self.assertIsNone(ledger.claim('paired-helper', remote=True))
        peer, instance = str(uuid4()), uuid4()
        second = self.poll(peer, instance)['assignment']
        self.assertEqual(second['id'], self.job)
        self.broker.submit(peer, instance, self.job, second['attempt'], TRACE)
        self.assertIsNone(ledger.claim('remote', remote=True))
        self.assertEqual(ledger.claim('native')['id'], self.job)
        self.assertTrue(self.manager.read(None, self.job)['browser_proposal'])

    def test_single_executor_falls_back_to_native_after_bounded_wait(self):
        assignment = self.poll()['assignment']
        self.broker.submit(self.peer, self.instance, self.job, assignment['attempt'], TRACE)
        future = time.time() + contribution.REPLICA_SECONDS + 2
        with patch('app.discovery.contribution.time.time', return_value=future):
            self.assertEqual(ledger.claim('native')['id'], self.job)

    def test_publication_recovery_preserves_one_receipt(self):
        assignment = self.poll()['assignment']
        with patch('app.discovery.contribution.save_peer', side_effect=OSError('interrupted publication')):
            with self.assertRaises(OSError):
                self.broker.submit(self.peer, self.instance, self.job, assignment['attempt'], TRACE)
        self.broker.recover()
        self.broker.recover()
        self.assertEqual(contribution.read_peer(self.peer)['submitted'], 1)
        self.broker.submit(self.peer, self.instance, self.job, assignment['attempt'], TRACE)
        self.assertEqual(contribution.read_peer(self.peer)['submitted'], 1)
        self.assertFalse(list((archive.root() / 'contribution-publications').glob('*.json')))

    def test_new_cookie_cannot_supply_flags_or_fabricate_nan_measurements(self):
        for trace in [[{'period':float('nan'),'transit_time':1.,'duration':.1,'power':5.}],
                      [{'period':2.,'transit_time':1.,'duration':.1,'power':5.,'validated':True}]]:
            with self.assertRaises(ValueError):
                contribution.validate_trace(trace)
        for value in (True, '2.3'):
            with self.assertRaises(ValueError):
                Submission(instance=self.instance, attempt=uuid4(), trace=[{**TRACE[0], 'period':value}])

    def test_ready_index_is_bounded_to_live_contributors(self):
        self.poll(ready=False)
        self.assertEqual(contribution.capacity(), 0)
        self.poll(sequence=2, action='heartbeat')
        self.assertEqual(contribution.capacity(), 1)
        with patch('app.discovery.contribution.time.time', return_value=time.time()+46):
            self.assertEqual(contribution.capacity(), 0)

    def test_server_restart_restores_browser_heartbeat_identity_and_reservation(self):
        assignment = self.poll()['assignment']
        job = self.manager.read(None, self.job)
        self.assertTrue(remote.restore(self.manager, job))
        with ledger.connection() as db:
            lease = db.execute('SELECT worker,expires FROM leases WHERE job=?',(self.job,)).fetchone()
            reserved = db.execute('SELECT bytes FROM reservations WHERE job=?',(self.job,)).fetchone()[0]
        self.assertEqual(lease['worker'], 'browser:'+self.peer)
        self.assertEqual(reserved, contribution.RESERVATION_BYTES-job['browser_inputs']['bytes'])
        with patch('app.discovery.contribution.time.time',return_value=time.time()+80):
            self.poll(sequence=2,action='heartbeat',job=self.job,attempt=assignment['attempt'])
        with ledger.connection() as db:
            renewed = db.execute('SELECT expires FROM leases WHERE job=?',(self.job,)).fetchone()[0]
        self.assertGreater(renewed, lease['expires'])

    def test_canonical_inputs_are_counted_and_capacity_wait_does_not_disable_peer(self):
        with patch('app.discovery.contribution.check_capacity',side_effect=contribution.CapacityError('Full')):
            status = self.poll()
        self.assertEqual(status['state'], 'waiting')
        self.assertTrue(contribution.read_peer(self.peer)['active'])
        self.assertIsNone(status['assignment'])
        self.assertGreaterEqual(ledger.evidence_bytes(), len(b'canonical-input-fixture'))
        self.assertIsNotNone(self.poll(sequence=2,action='heartbeat')['assignment'])


if __name__ == '__main__':
    unittest.main()
