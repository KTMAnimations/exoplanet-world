"""Exercise actual SQLite races, restarts and on-disk cache retention."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.store import Store, Conflict, CapacityError, identity, LEASE_SECONDS
from app.moons.cache import Cache


class Clock:
    def __init__(self):
        self.now = 1000.
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += seconds


class MoonsStorage(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='moons-storage-')
        self.addCleanup(self.directory.cleanup)
        self.clock = Clock()
        self.store = Store(Path(self.directory.name)/'moons',clock=self.clock)
        self.target = identity('test-star b')
        self.science = identity('science-1')
        self.store.upsert_targets([{'id':self.target,'name':'Test-star b','host':'TIC 1'}])
        self.cache = Cache(self.store,budget_bytes=100,free_bytes=0,ttl_seconds=100)

    def peer(self, *, memory=1024, slots=1, capabilities=None):
        peer,instance = str(uuid4()),str(uuid4())
        self.store.register(peer,instance,sequence=0,capabilities=capabilities or ['moons-screen-v1'],
                            memory_bytes=memory,input_bytes=1024,slots=slots)
        return peer,instance

    def task(self, **values):
        return self.store.enqueue(**{'target':self.target,'stage':'measure','science':self.science,
                                    'configuration':{},'memory_bytes':100,'input_bytes':50,**values})

    def put(self, label, content):
        identifier = identity(label)
        reservation = self.cache.reserve(identifier,len(content))
        self.cache.install(reservation,[content])
        return identifier

    def another_target(self, name):
        identifier=identity(name)
        self.store.upsert_targets([{'id':identifier,'name':name,'host':name}])
        return identifier

    def test_finish_earlier_planet_controls_before_newer_planet_orbits(self):
        peer=self.peer();first=self.task()
        assignment=self.store.claim(*peer)
        self.store.complete(first,*peer,assignment['attempt'],{'done':True})
        self.clock.advance(10)
        newer=self.another_target('Newer b');second=self.task(target=newer)
        assignment=self.store.claim(*peer)
        self.store.complete(second,*peer,assignment['attempt'],{'done':True})
        control=self.task(stage='control-measure',depends=[first],priority=25)
        orbit=self.task(target=newer,stage='joint',depends=[second],priority=80)
        independent=self.task(stage='independent',depends=[first],priority=100,exclude_peer=peer[0])
        assignment=self.store.claim(*peer)
        self.assertEqual(assignment['id'],control,'A later orbital stage cannot jump ahead of older controls')
        self.store.complete(control,*peer,assignment['attempt'],{'done':True})
        self.assertEqual(self.store.claim(*peer)['id'],orbit,'An independent check cannot block its original contributor')
        self.assertEqual(self.store.claim(*self.peer())['id'],independent,'Another contributor still takes the older independent check')

    def test_parallel_slot_finishes_an_active_planet_before_starting_another(self):
        peer=self.peer(slots=2)
        first=self.task();active=self.store.claim(*peer)
        self.assertEqual(active['id'],first)
        remaining=self.task(shard=1)
        fresh=self.task(target=self.another_target('Fresh b'),priority=100)
        second=self.store.claim(*peer)
        self.assertEqual(second['id'],remaining)
        self.assertEqual(self.store.task(fresh)['state'],'queued')
        self.assertEqual({row['id'] for row in self.store.assignments(*peer)},{first,remaining})

    def test_saved_fit_resumes_before_other_planets_pending_controls(self):
        peer=self.peer();first=self.task();assignment=self.store.claim(*peer)
        self.store.complete(first,*peer,assignment['attempt'],{'done':True})
        self.clock.advance(10)
        interrupted=self.task(target=self.another_target('Interrupted b'),stage='joint')
        assignment=self.store.claim(*peer)
        self.store.checkpoint(interrupted,*peer,assignment['attempt'],revision=2,data={'step':448})
        self.store.release(interrupted,*peer,assignment['attempt'])
        control=self.task(stage='control-measure',depends=[first],priority=100)
        resumed=self.store.claim(*peer)
        self.assertEqual(resumed['id'],interrupted)
        self.assertEqual(resumed['checkpoint']['data'],{'step':448})
        self.assertEqual(self.store.task(control)['state'],'queued')

    def test_historical_science_and_generation_do_not_promote_fresh_work(self):
        peer=self.peer();first=self.task();assignment=self.store.claim(*peer)
        self.store.complete(first,*peer,assignment['attempt'],{'done':True})
        for index,changes in enumerate(({'science':identity('updated-science')}, {'configuration':{'generation':identity('new-generation')}})):
            with self.subTest(changes=changes):
                fresh_target=self.another_target(f'Fresh {index}')
                if 'configuration' in changes:
                    for target in (self.target,fresh_target):
                        self.store.set_meta('run-generation:'+target,changes['configuration']['generation'])
                old_target_new_run=self.task(priority=0,**changes)
                fresh=self.task(target=fresh_target,priority=20,**changes)
                assignment=self.store.claim(*peer,science=changes.get('science',self.science))
                self.assertEqual(assignment['id'],fresh)
                self.store.complete(fresh,*peer,assignment['attempt'],{'done':True})
                self.assertEqual(self.store.task(old_target_new_run)['state'],'queued')

    def test_unavailable_older_work_does_not_hold_new_work_idle(self):
        peer=self.peer(memory=150);first=self.task();assignment=self.store.claim(*peer)
        self.store.complete(first,*peer,assignment['attempt'],{'done':True})
        self.task(stage='joint',memory_bytes=200)
        prerequisite=self.task(stage='independent',exclude_peer=peer[0])
        self.task(stage='control-joint',depends=[prerequisite])
        delayed=self.task(shard=1);assignment=self.store.claim(*peer)
        self.assertEqual(assignment['id'],delayed)
        self.store.release(delayed,*peer,assignment['attempt'],retry_after=60)
        fresh=self.task(target=self.another_target('Runnable b'),priority=-1)
        self.assertEqual(self.store.claim(*peer)['id'],fresh)

    def test_atomic_claims_across_independent_connections(self):
        tasks = {self.task(shard=i) for i in range(12)}
        peers = [self.peer() for _ in range(32)]
        def claim(peer):
            return Store(self.store.root,clock=self.clock).claim(*peer)
        with ThreadPoolExecutor(max_workers=16) as pool:
            assigned = [value for value in pool.map(claim,peers) if value]
        self.assertEqual(len(assigned),12)
        self.assertEqual({value['id'] for value in assigned},tasks)
        self.assertEqual(len({value['attempt'] for value in assigned}),12)
        self.assertEqual(self.store.summary()['tasks'],{'leased':12})

    def test_task_identity_includes_science_inputs_and_shards(self):
        first = self.task()
        self.assertEqual(self.task(priority=10),first)
        self.assertNotEqual(self.task(science=identity('science-2')),first)
        self.assertNotEqual(self.task(inputs=[identity('new-data')]),first)
        self.assertNotEqual(self.task(shard=1),first)
        self.assertEqual(sum(self.store.summary()['tasks'].values()),4)

    def test_current_counts_follow_science_and_include_control_tasks(self):
        peer,tab=self.peer()
        first=self.task();assigned=self.store.claim(peer,tab)
        self.store.complete(first,peer,tab,assigned['attempt'],{'state':'complete'})
        self.assertEqual(self.store.peer_summary(peer)['current_submitted'],1)
        self.store.set_meta('active-science',identity('science-2'))
        self.assertEqual(self.store.summary()['current_completed_contributions'],0)
        self.assertEqual(self.store.recent_results(peer),[])
        self.assertEqual([row['id'] for row in self.store.recent_results(peer,historical=True)],[first])
        second=self.task(science=identity('science-2'),stage='control-measure')
        assigned=self.store.claim(peer,tab)
        self.store.complete(second,peer,tab,assigned['attempt'],{'state':'complete'})
        self.assertEqual(self.store.peer_summary(peer)['submitted'],2)
        self.assertEqual(self.store.peer_summary(peer)['current_submitted'],1)
        self.assertEqual(self.store.summary()['current_completed_contributions'],1)
        self.assertEqual([row['id'] for row in self.store.recent_results(peer)],[second])

    def test_full_reset_clears_work_history_credit_and_fences_old_workers(self):
        peer,tab=self.peer();first=self.task();assigned=self.store.claim(peer,tab)
        self.store.complete(first,peer,tab,assigned['attempt'],{'state':'complete'})
        unfinished=self.task(shard=1);active=self.store.claim(peer,tab)
        self.store.checkpoint(unfinished,peer,tab,active['attempt'],revision=1,data={'step':1})
        stale_target=self.store.target(self.target)
        cached=self.put('previous-light-curve',b'light curve')
        reset=identity('full-reset');expected=self.store.reset_snapshot()
        audit=self.store.reset_survey(reset_id=reset,expected=expected)
        self.assertEqual(self.store.summary()['tasks'],{})
        self.assertEqual(self.store.summary()['completed_contributions'],0)
        self.assertEqual(self.store.peer_summary(peer)['submitted'],0)
        self.assertEqual(self.store.recent_results(peer,historical=True),[])
        self.assertIsNone(self.store.result(first))
        self.assertEqual(self.cache.summary()['stored_bytes'],0)
        self.assertFalse(self.cache.path(cached).exists())
        with self.assertRaises(Conflict):self.store.complete(unfinished,peer,tab,active['attempt'],{})
        with self.assertRaises(Conflict):self.store.patch_target(self.target,eligibility={'generation':'initial','state':'eligible'})
        self.store.upsert_targets([stale_target])
        self.assertEqual(self.store.target(self.target)['assessment']['generation'],reset)
        self.assertNotIn('eligibility',self.store.target(self.target))
        self.assertEqual(self.store.reset_survey(reset_id=reset,expected=expected),audit)
        self.store.register(peer,tab,sequence=0,capabilities=['moons-screen-v1'],memory_bytes=1024,input_bytes=1024)
        fresh=self.task(configuration={'generation':reset})
        self.assertNotEqual(fresh,first)
        self.assertEqual(self.store.claim(peer,tab)['id'],fresh)
        another=identity('new-target-after-reset')
        self.store.upsert_targets([{'id':another,'name':'New b','host':'New'}])
        self.assertEqual(self.store.generation(another),reset)

    def test_full_reset_rejects_a_stale_plan_without_deleting_work(self):
        before=self.store.reset_snapshot();task=self.task()
        with self.assertRaises(Conflict):self.store.reset_survey(reset_id=identity('stale-full-reset'),expected=before)
        self.assertEqual(self.store.task(task)['state'],'queued')

    def test_restart_checkpoint_late_upload_and_idempotent_credit(self):
        task = self.task()
        peer,instance = self.peer()
        old = self.store.claim(peer,instance)
        self.store.checkpoint(task,peer,instance,old['attempt'],revision=7,data={'next_block':8,'seed':42})
        self.clock.advance(LEASE_SECONDS+1)
        restarted = Store(self.store.root,clock=self.clock)
        other,tab = self.peer()
        current = restarted.claim(other,tab)
        self.assertEqual(current['checkpoint']['data']['next_block'],8)
        self.assertNotEqual(current['attempt'],old['attempt'])
        result = {'state':'measurements','events':[{'epoch':1,'midpoint':100.5}]}
        with self.assertRaises(Conflict):
            restarted.complete(task,peer,instance,old['attempt'],result)
        accepted = restarted.complete(task,other,tab,current['attempt'],result)
        replay = restarted.complete(task,other,tab,current['attempt'],result)
        self.assertFalse(accepted['duplicate'])
        self.assertTrue(replay['duplicate'])
        self.assertEqual(restarted.summary()['completed_contributions'],1)
        self.assertEqual(restarted.result(task),result)
        with self.assertRaises(Conflict):
            restarted.complete(task,other,tab,current['attempt'],{'changed':True})

    def test_takeover_pause_and_out_of_order_controls(self):
        task = self.task()
        peer,tab = self.peer()
        old = self.store.claim(peer,tab)
        other = str(uuid4())
        settings = dict(sequence=0,capabilities=['moons-screen-v1'],memory_bytes=1024,input_bytes=1024)
        with self.assertRaises(Conflict):
            self.store.register(peer,other,**settings)
        self.store.register(peer,other,takeover=True,**settings)
        with self.assertRaises(Conflict):
            self.store.complete(task,peer,tab,old['attempt'],{})
        new = self.store.claim(peer,other)
        self.store.heartbeat(peer,other,sequence=2,work=[{'id':task,'attempt':new['attempt'],'progress':20}])
        with self.assertRaises(Conflict):
            self.store.pause(peer,other,sequence=1)
        self.assertEqual(len(self.store.assignments(peer,other)),1)
        self.store.pause(peer,other,sequence=3)
        self.assertFalse(self.store.assignments(peer,other))
        with self.assertRaises(Conflict):
            self.store.register(peer,other,**{**settings,'sequence':2})

    def test_dependencies_resources_and_independent_replica(self):
        parent = self.task()
        small = self.peer(memory=50)
        self.assertIsNone(self.store.claim(*small))
        peer,tab = self.peer(memory=150,slots=2)
        child = self.task(stage='verify',depends=[parent],exclude_peer=peer)
        first = self.store.claim(peer,tab)
        self.assertEqual(first['id'],parent)
        self.assertIsNone(self.store.claim(peer,tab))
        self.store.complete(parent,peer,tab,first['attempt'],{'measurements':[]})
        self.assertIsNone(self.store.claim(peer,tab))
        other = self.peer()
        self.assertEqual(self.store.claim(*other)['id'],child)

    def test_slot_memory_and_current_science_do_not_block_smaller_work(self):
        large = self.task(memory_bytes=300, priority=100)
        old = self.task(science=identity('old-science'), priority=99)
        small = self.task(memory_bytes=100, shard=1)
        peer = self.peer(memory=500, slots=2)
        task = self.store.claim(*peer, science=self.science, maximum_task_memory=200)
        self.assertEqual(task['id'], small)
        self.assertIsNone(self.store.claim(*peer, science=self.science, maximum_task_memory=200))
        self.assertEqual(self.store.task(large)['state'], 'queued')
        self.assertEqual(self.store.task(old)['state'], 'queued')
        self.store.retire_science(self.science)
        self.assertEqual(self.store.task(old)['state'], 'superseded')
        self.assertEqual(self.store.task(small)['state'], 'leased')

    def test_result_acceptance_racing_heartbeat_preserves_other_slots(self):
        self.task(shard=0); self.task(shard=1)
        peer = self.peer(slots=2)
        first, second = self.store.claim(*peer), self.store.claim(*peer)
        self.store.complete(first['id'], *peer, first['attempt'], {'done': True})
        self.store.heartbeat(*peer, sequence=1, work=[{'id': item['id'], 'attempt': item['attempt']}
                                                  for item in (first, second)])
        self.assertEqual([item['id'] for item in self.store.assignments(*peer)], [second['id']])
        with self.assertRaises(Conflict):
            self.store.heartbeat(*peer, sequence=2, work=[{'id': first['id'], 'attempt': str(uuid4())}])

    def test_checkpoint_sequence_and_nonfinite_result(self):
        task = self.task()
        peer,tab = self.peer()
        attempt = self.store.claim(peer,tab)['attempt']
        self.store.checkpoint(task,peer,tab,attempt,revision=4,data={'step':4})
        with self.assertRaises(Conflict):
            self.store.checkpoint(task,peer,tab,attempt,revision=3,data={'step':3})
        with self.assertRaises(ValueError):
            self.store.complete(task,peer,tab,attempt,{'chi2':float('nan')})
        self.assertEqual(self.store.summary()['tasks'],{'leased':1})

    def test_parallel_slots_share_the_declared_input_allowance(self):
        self.task(input_bytes=600,shard=0)
        self.task(input_bytes=600,shard=1)
        peer,tab=self.peer(slots=2)
        self.assertIsNotNone(self.store.claim(peer,tab))
        self.assertIsNone(self.store.claim(peer,tab))

    def test_reservations_deduplicate_and_bound_concurrent_downloads(self):
        product = identity('same-sector')
        with ThreadPoolExecutor(max_workers=8) as pool:
            reservations = list(pool.map(lambda _:self.cache.reserve(product,60),range(8)))
        owner, = [r for r in reservations if r['state']=='download']
        self.assertEqual(sum(r['state']=='waiting' for r in reservations),7)
        with self.assertRaises(CapacityError):
            self.cache.reserve(identity('another-sector'),50)
        self.cache.install(owner,[b'a'*20,b'b'*20])
        self.assertEqual(self.cache.summary()['stored_bytes'],40)
        self.assertEqual(self.cache.summary()['reserved_bytes'],0)
        self.assertEqual(self.cache.reserve(product,60)['state'],'ready')

    def test_active_transfer_and_compute_inputs_survive_pressure(self):
        first = self.put('a',b'a'*60)
        with self.cache.open(first) as (stream,metadata,renew):
            self.assertEqual(stream.read(),b'a'*60)
            self.assertEqual(metadata['sha256'],hashlib.sha256(b'a'*60).hexdigest())
            with self.assertRaises(CapacityError):
                self.cache.reserve(identity('b'),50)
            renew()
        task = self.task(inputs=[first])
        peer,tab = self.peer()
        current = self.store.claim(peer,tab)
        self.clock.advance(101)
        self.cache.trim()
        self.assertTrue(self.cache.path(first).exists())
        self.store.release(task,peer,tab,current['attempt'])
        self.cache.trim()
        self.assertFalse(self.cache.path(first).exists())

    def test_protected_evidence_and_failed_admission_preserve_records(self):
        first = self.put('protected',b'p'*50)
        self.cache.protect(first)
        disposable = self.put('disposable',b'd'*40)
        task = self.task()
        peer,tab = self.peer()
        current = self.store.claim(peer,tab)
        self.store.complete(task,peer,tab,current['attempt'],{'state':'insensitive','limit':None})
        sentinel = Path(self.directory.name)/'observations'/'original.fits'
        sentinel.parent.mkdir()
        sentinel.write_bytes(b'private observation')
        with self.assertRaises(CapacityError):
            self.cache.reserve(identity('too-big'),70)
        self.assertTrue(self.cache.path(disposable).exists())
        self.clock.advance(101)
        self.cache.trim()
        self.assertTrue(self.cache.path(first).exists())
        self.assertFalse(self.cache.path(disposable).exists())
        self.assertEqual(self.store.result(task)['state'],'insensitive')
        self.assertEqual(sentinel.read_bytes(),b'private observation')

    def test_expired_downloader_is_fenced_and_partial_failure_releases_space(self):
        identifier = identity('product')
        expired = self.cache.reserve(identifier,80)
        self.clock.advance(181)
        replacement = self.cache.reserve(identifier,80)
        with self.assertRaises(Conflict):
            self.cache.install(expired,[b'old'])
        self.cache.install(replacement,[b'new'])
        with self.cache.open(identifier) as (stream,_,_):
            self.assertEqual(stream.read(),b'new')
        failed = self.cache.reserve(identity('failed'),20)
        def broken():
            yield b'partial'
            raise ConnectionError('Archive disconnected')
        with self.assertRaises(ConnectionError):
            self.cache.install(failed,broken())
        self.assertEqual(self.cache.summary()['reserved_bytes'],0)
        self.assertFalse(list(self.cache.root.glob('.partial-*')))

    def test_integrity_limits_and_path_boundaries(self):
        for bad in ['../observations/original','a'*63,'/tmp/file']:
            with self.assertRaises(ValueError):
                self.cache.path(bad)
        reserved = self.cache.reserve(identity('wrong-checksum'),20)
        with self.assertRaises(ValueError):
            self.cache.install(reserved,[b'data'],expected_sha256=identity('other'))
        reserved = self.cache.reserve(identity('oversized'),2)
        with self.assertRaises(CapacityError):
            self.cache.install(reserved,[b'large'])
        product = self.put('corrupt',b'valid')
        self.cache.path(product).write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            with self.cache.open(product):
                pass
        self.assertEqual(self.cache.summary()['reserved_bytes'],0)

    def test_catalogue_literal_search_and_ledger_restart(self):
        self.store.upsert_targets([{'id':identity('special'),'name':'Example_100% b','host':'TIC 2'}])
        self.assertEqual(self.store.targets(search='_100%')['total'],1)
        self.assertEqual(Store(self.store.root).targets()['total'],2)

    def test_crash_orphans_are_reclaimed_without_touching_unknown_files(self):
        reservation=self.cache.reserve(identity('in-progress'),50)
        active=self.cache._temporary(reservation['key'],reservation['owner'])
        active.write_bytes(b'active')
        orphan=self.cache._temporary(identity('crashed-writer'),str(uuid4()))
        orphan.write_bytes(b'left by a terminated process')
        unknown=self.cache.root/'keep-this.txt';unknown.write_text('not a generated cache file')
        self.cache.trim()
        self.assertTrue(active.exists())
        self.assertFalse(orphan.exists())
        self.assertTrue(unknown.exists())
        self.clock.advance(181)
        self.cache.trim()
        self.assertFalse(active.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
