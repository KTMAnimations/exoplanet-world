"""Durability, account isolation and bounded execution of the discovery queues."""
import json
import os
from pathlib import Path
import signal
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.discovery import ledger, survey, limits
from app.discovery.archive import atomic_json, root
from app.discovery.execution import WorkerPool
from app.discovery.manager import DiscoveryManager, QueueFull, SHARED_OWNER


class SchedulerTests(unittest.TestCase):
    def test_reference_repair_advances_while_eight_local_details_wait(self):
        self.manager.worker_count = 1
        parent = self.job(state='complete', evidence_cache={'state': 'expired'})
        folder = self.manager.directory(SHARED_OWNER, parent['id'])
        atomic_json(folder / 'result-123.json', {'tic': '123', 'vetting_version': 3,
            'known': {'checks': [{'source': 'TOI', 'status': 'checked'}]}, 'candidates': [],
            'products': [{'sector': 1, 'pipeline': 'SPOC'}, {'sector': 2, 'pipeline': 'SPOC'}],
            'reference_covered_sectors': [1], 'analysis_lanes': {'baseline': {'covered_sectors': [1]}},
            'covariance_review': {'state': 'out_of_domain'}})
        self.entry(parent); ledger.mark_reconciled(parent['id'])
        for i in range(8): self.job(tic=str(1000+i), local_only=True, cache_rebuild_of=parent['id'])
        state = survey.shared_state(); state.update(schedule_turn=2, pending=[{'tic': '456', 'sector': 1}])
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)
        with patch('app.discovery.remote.capacity', return_value=0), patch('app.discovery.survey.observations') as network:
            survey.advance(self.manager)
        network.assert_not_called()
        repairs = ledger.jobs(operation='recheck', state='queued')
        self.assertEqual(len(repairs), 1)
        self.assertTrue(repairs[0]['data']['covariance_only'])
        self.assertEqual(len(ledger.jobs(operation='search', state='queued')), 8)

    def test_server_runs_details_rebuilds_no_paired_computer_claimed(self):
        parent = self.job(state='complete')
        waiting = self.job(local_only=True, cache_rebuild_of=parent['id'])
        self.assertIsNone(ledger.claim('server'), 'A paired computer gets the first chance')
        stale = self.job(local_only=True, cache_rebuild_of=parent['id'], created_at=time.time() - ledger.LOCAL_GRACE_SECONDS - 5)
        claimed = ledger.claim('server')
        self.assertEqual(claimed['id'], stale['id'])
        self.assertIsNone(ledger.claim('server-2'), f"{waiting['id']} is still within its grace")
        plain = self.job(local_only=True, created_at=time.time() - ledger.LOCAL_GRACE_SECONDS - 5)
        self.assertIsNone(ledger.claim('server-3'), f"{plain['id']}: other local-only work stays with paired computers")
        self.assertEqual(ledger.claim('server-4', local_grace=0)['id'], waiting['id'], 'With no helper connected, rebuilds run at once')

    def test_full_hard_queue_still_blocks_maintenance_admission(self):
        self.manager.worker_count = 1
        for i in range(12): self.job(tic=str(1000+i), local_only=True)
        with patch('app.discovery.remote.capacity', return_value=0), \
                patch('app.discovery.recheck.schedule') as review, \
                patch('app.discovery.background_followup.schedule') as follow:
            survey.advance(self.manager)
        review.assert_not_called(); follow.assert_not_called()

    def test_new_stars_keep_a_place_while_follow_up_work_fills_the_queue(self):
        self.manager.worker_count = 1
        parent = self.job(state='complete')
        stages = [self.job(operation='source', tic=str(2000+i), parent_job=parent['id']) for i in range(11)]
        state = survey.shared_state(); state.update(pending=[{'tic': '456', 'sector': 1}, {'tic': '457', 'sector': 1}])
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)
        def advance():
            with patch('app.discovery.remote.capacity', return_value=0), patch('app.discovery.survey.observations') as network, \
                    patch('app.discovery.recheck.schedule', return_value=False), patch('app.discovery.background_followup.schedule', return_value=False):
                survey.advance(self.manager)
            network.assert_not_called()
        advance()
        self.assertEqual([row['data']['targets'] for row in ledger.jobs(operation='search', state='queued')], [['456']],
                         'Follow-up work holds 11 of 12 places; the last is kept for a new star')
        advance()
        self.assertEqual(len(ledger.jobs(operation='search', state='queued')), 1, 'One place per worker, inside the cap of 12')
        self.assertEqual(ledger.job_count(active=True), 12)
        with self.assertRaises(QueueFull):
            self.manager.create(SHARED_OWNER, {**stages[0], 'id': None, 'targets': ['3000'], 'state': None})

    def test_search_backpressure_preserves_the_next_maintenance_turn(self):
        self.manager.worker_count = 1
        for i in range(8): self.job(tic=str(1000+i), local_only=True)
        state = survey.shared_state(); state.update(schedule_turn=2, pending=[{'tic': '456', 'sector': 1}])
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)
        with patch('app.discovery.remote.capacity', return_value=0), \
                patch('app.discovery.recheck.schedule', return_value=False) as review, \
                patch('app.discovery.survey._queue_pending') as fresh:
            survey.advance(self.manager)
        review.assert_called_once(); fresh.assert_not_called()
        self.assertEqual(survey.shared_state()['schedule_turn'], 3)

    def setUp(self):
        stellar = patch('app.discovery.survey.star_details',return_value={})
        stellar.start(); self.addCleanup(stellar.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXORELAY_WORK_ROOT':self.tmp.name})
        self.env.start()
        self.manager = DiscoveryManager()
        self.owner = str(uuid4())
        survey.control(self.manager,self.owner,'start')
        self.manager._legacy_reused = True

    def tearDown(self):
        self.manager.stop()
        self.env.stop()
        self.tmp.cleanup()

    def job(self, operation='search', state='queued', tic='123', **extra):
        job = {'id':str(uuid4()),'owner':SHARED_OWNER,'shared':True,'survey':True,'targets':[tic],'sectors':[1],
               'source':'auto','period_min':.5,'period_max':15,'trend_days':2,'mask_known':False,
               'state':state,'operation':operation,'created_at':time.time(),'saved':{},'message':'fixture',**extra}
        job['request_key'] = ledger.request_key(job)
        atomic_json(self.manager.directory(SHARED_OWNER,job['id'])/'job.json',job)
        return job

    def entry(self,job,**extra):
        path = survey.directory(SHARED_OWNER)/'entries'/f"{survey.entry_key(job['targets'][0],1)}.json"
        atomic_json(path,{'tic':job['targets'][0],'sector':1,'job_id':job['id'],'state':job['state'],'completed_at':time.time(),
                          'signals':[{'tic':job['targets'][0],'rank':1,'status':'review','catalog_status':'checked','flux_status':'clear','followup_eligible':True}],**extra})
        return path

    def test_restart_rebuild_repairs_missing_write_and_drops_missing_file(self):
        job = self.job(state='complete'); self.entry(job)
        path = self.manager.directory(SHARED_OWNER,job['id'])/'job.json'
        raw = json.loads(path.read_text()); raw['state']='running'
        path.write_text(json.dumps(raw))  # Crash after JSON replace, before index commit.
        self.assertEqual(ledger.jobs()[0]['state'],'complete')
        ledger.reconcile()
        self.assertEqual(ledger.jobs()[0]['state'],'running')
        path.unlink(); ledger.reconcile()
        self.assertEqual(ledger.jobs(),[])

    def test_atomic_reservations_cannot_overcommit_and_hardlinks_count_once(self):
        folder = root()/'shared'/'jobs'/'evidence'; folder.mkdir(parents=True)
        (folder/'a').write_bytes(b'x'*1000); (folder/'b').hardlink_to(folder/'a')
        before = ledger.evidence_bytes(); ledger.sync_files(folder)
        self.assertEqual(ledger.evidence_bytes()-before,1000)
        capacity = ledger.evidence_bytes()+200
        ledger.reserve('one',150,capacity)
        with self.assertRaises(limits.CapacityError): ledger.reserve('two',51,capacity)
        ledger.reserve('two',50,capacity)
        self.assertEqual(ledger.reserved_bytes(),200)
        ledger.release('one'); ledger.reserve('two',200,capacity)
        (folder/'a').unlink(); ledger.sync_files(folder)
        self.assertEqual(ledger.evidence_bytes()-before,1000)
        (folder/'b').unlink(); ledger.sync_files(folder)
        self.assertEqual(ledger.evidence_bytes(),before)

    def test_product_revision_and_configuration_are_independent_work(self):
        request = {'targets':['123'],'sectors':[1],'period_max':15,'products':[{'dataURL':'mast:HLSP/qlp/a_v01_llc.fits','version':1}]}
        one = ledger.request_key(request)
        two = ledger.request_key({**request,'products':[{'dataURL':'mast:HLSP/qlp/a_v02_llc.fits','version':2}]})
        three = ledger.request_key({**request,'period_max':20})
        self.assertEqual(len({one,two,three}),3)
        self.assertEqual(one,ledger.request_key({**request,'progress':99,'created_at':100}))

    def test_combined_coverage_skips_subsets_but_not_new_versions_or_new_joint_sets(self):
        first={'target_name':'123','sequence_number':1,'provenance_name':'SPOC','dataURL':'mast:TESS/product/a_lc.fits'}
        second={**first,'sequence_number':2,'dataURL':'mast:TESS/product/b_lc.fits'}
        third={**first,'sequence_number':3,'dataURL':'mast:TESS/product/c_lc.fits'}
        job=self.job()
        folder=self.manager.directory(SHARED_OWNER,job['id'])
        atomic_json(folder/'result-123.json',{'tic':'123','selected_products':[first,second]})
        job['state']='complete'; atomic_json(folder/'job.json',job)
        single={**job,'sectors':[2],'products':[second]}; pair={**job,'sectors':[1,2],'products':[first,second]}
        self.assertEqual(ledger.covered_requests([single,pair]),set())
        atomic_json(folder/'result-123.json',{'tic':'123','selected_products':[first,second],'reference_covered_sectors':[1,2]})
        atomic_json(folder/'job.json',job)
        corrected={**job,'products':[{**second,'version':2}]}; new={**job,'products':[first,third]}
        self.assertEqual(ledger.covered_requests([single,pair,corrected,new]),{ledger.request_key(single),ledger.request_key(pair)})
        separate=self.job(); directory=self.manager.directory(SHARED_OWNER,separate['id'])
        atomic_json(directory/'result-123.json',{'tic':'123','selected_products':[third]})
        separate['state']='complete'; atomic_json(directory/'job.json',separate)
        self.assertEqual(ledger.covered_requests([new]),set())

    def test_omitted_or_failed_enhanced_sectors_are_not_indexed_as_searched(self):
        first={'target_name':'123','sequence_number':1,'provenance_name':'SPOC','dataURL':'mast:TESS/product/a_lc.fits'}
        omitted={**first,'sequence_number':2,'dataURL':'mast:TESS/product/b_lc.fits'}
        job=self.job(state='complete')
        folder=self.manager.directory(SHARED_OWNER,job['id'])
        atomic_json(folder/'result-123.json',{'tic':'123','selected_products':[first,omitted],
            'reference_covered_sectors':[1],'enhanced_covered_sectors':[]})
        atomic_json(folder/'job.json',job)
        requested={**job,'products':[first,omitted],'reference_sectors':[1]}
        self.assertEqual(ledger.covered_requests([requested]),set())
        with ledger.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM coverage WHERE job=?',(job['id'],)).fetchone()[0],1)

    def test_private_coverage_does_not_suppress_shared_work_and_delete_cancels_intent(self):
        product={'target_name':'123','sequence_number':1,'provenance_name':'SPOC','dataURL':'mast:TESS/product/a_lc.fits'}
        job=self.manager.create(self.owner,{'targets':['123'],'sectors':[1],'products':[product]})
        folder=self.manager.directory(self.owner,job['id'])
        atomic_json(folder/'result-123.json',{'tic':'123','selected_products':[product],'reference_covered_sectors':[1]})
        job['state']='complete'; atomic_json(folder/'job.json',job)
        self.assertEqual(ledger.covered_requests([{**job,'shared':True}]),set())
        self.assertEqual(ledger.completed_keys([job['request_key']]),set())
        self.assertEqual(ledger.covered_requests([job]),{job['request_key']})
        ledger.stage_request(self.owner,{'operation':'source','parent_job':job['id']})
        self.manager.delete(self.owner,job['id'])
        self.assertEqual(ledger.pending_stages(),[])
        self.assertEqual(ledger.covered_requests([job]),set())

    def test_cohort_priority_retains_all_targets_and_fifo_slots(self):
        targets=[{'tic':str(tic),'sector':1} for tic in range(100,108)]
        cache=root()/'metadata'/'stars'; cache.mkdir(parents=True)
        for tic in range(104,108): atomic_json(cache/f'{tic}.json',{'checked_at':time.time(),'star':{'radius':.5}})
        ranked=ledger.prioritize_targets(targets)
        self.assertEqual({r['tic'] for r in ranked},{r['tic'] for r in targets})
        self.assertEqual(ranked[0]['tic'],'104')
        self.assertEqual(ranked[3]['tic'],'100')
        self.assertIn('cached stellar radius',ranked[0]['cohort']['reasons'][1])

    def test_a_search_that_failed_on_a_temporary_archive_error_is_retried_a_day_later(self):
        old = time.time() - 2*86400
        busy = self.job(state='failed', tic='501', products=[{'dataURL': 'mast:TESS/product/a_lc.fits'}], errors={'501': 'mast.stsci.edu could not be reached. Retry shortly.'})
        sparse = self.job(state='failed', tic='502', errors={'502': 'Fewer than 100 usable cadences remain after quality filtering.'})
        fresh = self.job(state='failed', tic='503', errors={'503': 'The archive request budget is busy. Retry shortly.'})
        for job, when in ((busy, old), (sparse, old - 60), (fresh, time.time())):
            self.entry(job, signals=[], errors=job['errors'], completed_at=when); ledger.mark_reconciled(job['id'])
        def advance():
            with patch('app.discovery.remote.capacity', return_value=0), patch('app.discovery.recheck.schedule', return_value=False), \
                    patch('app.discovery.background_followup.schedule', return_value=False), patch('app.discovery.survey._queue_pending', return_value=None):
                survey.advance(self.manager)
        advance()
        retried = [row['data'] for row in ledger.jobs(shared=True, state={'queued'})]
        self.assertEqual([job['targets'] for job in retried], [['501']], 'Only the old temporary failure is retried')
        self.assertEqual((retried[0]['transient_retries'], retried[0]['products']), (1, busy['products']))
        self.assertEqual(retried[0]['request_key'], busy['request_key'])
        advance()
        self.assertEqual(len(ledger.jobs(shared=True, state={'queued'})), 1, 'One retry per minute')
        entry = json.loads((survey.directory(SHARED_OWNER)/'entries'/f"{survey.entry_key('501',1)}.json").read_text())
        self.assertEqual(entry['transient_retries'], 1)
        self.assertGreater(entry['retry_after'], time.time() + 86000)
        self.assertIsNone(ledger.transient_failure(time.time() - 86400, 3), 'Waiting a day before the next retry')
        atomic_json(survey.directory(SHARED_OWNER)/'entries'/f"{survey.entry_key('501',1)}.json", {**entry, 'transient_retries': 3, 'retry_after': 0})
        self.assertIsNone(ledger.transient_failure(time.time() - 86400, 3), 'Three retries at most')

    def test_duplicate_page_is_consumed_once_without_scientific_reexecution(self):
        for index in range(100):
            job = self.job(state='complete',tic=str(index+1000)); self.entry(job); ledger.mark_reconciled(job['id'])
        state = survey.shared_state()
        state.update(pending=[{'tic':str(i+1000),'sector':1} for i in range(100)],schedule_turn=0)
        atomic_json(survey.directory(SHARED_OWNER)/'survey.json',state)
        with patch.object(self.manager,'create') as create, patch('app.discovery.survey.observations') as network:
            survey.advance(self.manager)
        create.assert_not_called(); network.assert_not_called()
        self.assertEqual(survey.shared_state()['pending'],[])
        self.assertEqual(survey.shared_state()['duplicates_skipped'],100)

    def test_manifest_join_flags_all_matching_monitored_hosts(self):
        paths = [self.entry(self.job(state='complete',tic=str(tic))) for tic in (123,456)]
        rows = [{'target_name':str(tic),'sequence_number':2,'provenance_name':'SPOC','dataURL':f'mast:TESS/product/{tic}_lc.fits'} for tic in (123,456,789)]
        ledger.index_products(rows); survey.apply_manifest(rows)
        self.assertEqual([json.loads(path.read_text())['new_sectors'] for path in paths],[[2],[2]])
        self.assertEqual(len(ledger.products_for('123')),1)

    def test_filtered_counts_keep_account_reviews_private(self):
        job = self.job(state='complete'); self.entry(job)
        atomic_json(self.manager.reviews(self.owner,job['id']),{'123:1':{'disposition':'rejected','notes':'private'}})
        self.assertEqual(ledger.entry_page(self.owner,view='shortlist')['matching'],0)
        self.assertEqual(ledger.entry_page(str(uuid4()),view='shortlist')['matching'],1)
        self.assertEqual(ledger.entry_page(self.owner)['counts']['screened'],1)

    def test_status_reads_only_a_page_of_evidence(self):
        for index in range(120): self.entry(self.job(state='complete',tic=str(index+1000)))
        reads=[]; original=Path.read_text
        def tracked(path,*args,**kwargs):
            reads.append(path); return original(path,*args,**kwargs)
        with patch.object(Path,'read_text',tracked): result=survey.status(self.owner)
        self.assertEqual(result['total'],120); self.assertEqual(len(result['entries']),30)
        self.assertLessEqual(sum(path.parent.name=='entries' for path in reads),30)

    def test_stage_queue_fairness_and_exclusive_claims(self):
        for operation in ('search','followup','source','recheck','render','pixels'):
            for index in range(10): self.job(operation,tic=str(index+1000))
        claims = [ledger.claim(f'worker{i}') for i in range(9)]
        self.assertEqual(len({row['id'] for row in claims}),9)
        self.assertEqual({row['operation'] for row in claims},{'search','followup','source','recheck','render','pixels'})
        self.assertIsNone(ledger.claim('paused-worker',shared_enabled=False))

    def test_investigations_get_half_the_turns_without_starving_other_stages(self):
        stages = ('search', 'followup', 'source', 'recheck', 'render', 'pixels', 'investigate')
        for operation in stages:
            for index in range(8): self.job(operation, tic=str(index+1000))
        claims = [ledger.claim(f'worker{i}') for i in range(12)]
        self.assertEqual(claims[0]['operation'], 'investigate')
        self.assertEqual(sum(row['operation'] == 'investigate' for row in claims), 6)
        self.assertEqual({row['operation'] for row in claims}, set(stages))
        self.assertEqual(len({row['id'] for row in claims}), 12)
        self.assertIsNone(ledger.claim('paused', shared_enabled=False))

    def test_helpers_and_browsers_take_investigation_inputs_before_new_targets(self):
        for browser in (False, True):
            with self.subTest(browser=browser):
                fresh = self.job(tic='900')
                ordinary = self.job(tic='901', cache_rebuild_of='old-display', parent_job='old-display', local_only=True)
                dependency = self.job(tic='902', cache_rebuild_of='old-investigation', parent_job='old-investigation',
                                      local_only=True, investigation_dependency=True)
                self.assertEqual(ledger.claim(f'helper-{browser}', remote=True, browser=browser)['id'], dependency['id'])
                self.assertEqual(ledger.claim(f'helper-display-{browser}', remote=True, browser=browser)['id'], ordinary['id'])
                self.assertEqual(ledger.claim(f'helper-new-{browser}', remote=True, browser=browser)['id'], fresh['id'])

    def test_server_prioritizes_investigation_input_verification_and_respects_replica_wait(self):
        fresh = self.job()
        waiting = self.job(local_only=True, cache_rebuild_of='old', investigation_dependency=True,
                           browser_submitted_count=1, browser_replica_until=time.time()+600)
        self.assertEqual(ledger.claim('server')['id'], fresh['id'])
        self.assertIsNone(ledger.claim('server-wait'))
        ready = self.job(local_only=True, cache_rebuild_of='old2', investigation_dependency=True,
                         browser_proposal=True, browser_submitted_count=2)
        self.assertIsNone(ledger.claim('helper', remote=True), 'Native verification cannot return to a helper')
        self.assertEqual(ledger.claim('verifier')['id'], ready['id'])
        self.assertIsNone(ledger.claim('verifier2'), waiting['id'])

    def test_ready_investigations_do_not_wait_for_other_investigations_missing_inputs(self):
        dependency = self.job(local_only=True, cache_rebuild_of='old', investigation_dependency=True)
        ready = self.job(operation='investigate')
        self.assertEqual(ledger.claim('server', local_grace=0)['id'], ready['id'])
        self.assertEqual(ledger.claim('server2', local_grace=0)['id'], dependency['id'])

    def test_render_is_idempotent_and_does_not_block_behind_other_search(self):
        parent=self.job(state='complete'); self.job(tic='456')
        first=self.manager.request_render(self.owner,parent['id']); second=self.manager.request_render(self.owner,parent['id'])
        self.assertEqual(first['render_job'],second['render_job'])
        self.assertEqual(first['id'],parent['id'])
        self.assertEqual(first['stage_jobs'][0]['operation'],'render')

    def test_parent_status_follows_source_grandchild(self):
        parent=self.job(state='complete')
        followup=self.job(operation='followup',state='complete',parent_job=parent['id'])
        source=self.manager.enqueue_stage(self.owner,followup['id'],'source')
        stages=self.manager.status(self.owner,parent['id'])['stage_jobs']
        self.assertEqual({stage['id'] for stage in stages},{followup['id'],source['id']})
        self.assertEqual(stages[0]['state'],'queued')

    def test_outbox_recovers_queue_admission_failure(self):
        parent=self.job(state='complete')
        with patch.object(self.manager,'create',side_effect=limits.CapacityError('full')):
            with self.assertRaises(limits.CapacityError): self.manager.enqueue_stage(self.owner,parent['id'],'source')
        self.assertEqual(len(ledger.pending_stages()),1)
        self.manager.drain_stages()
        self.assertEqual(ledger.pending_stages(),[])
        self.assertEqual(len(ledger.jobs(parent=parent['id'],operation='source')),1)

    def test_source_identity_changes_with_config_or_day_and_daily_outages_retry(self):
        parent = self.job(state='complete')
        config = Path(self.tmp.name)/'validation.json'
        config.write_text('{"enabled":false,"private_note":"secret"}')
        with patch.dict(os.environ,{'DISCOVERY_TRICERATOPS_CONFIG':str(config)}):
            with patch('app.discovery.stage_policy.time.time',return_value=864000):
                first=self.manager.enqueue_stage(self.owner,parent['id'],'source')
                same=self.manager.enqueue_stage(self.owner,parent['id'],'source')
            self.assertEqual(first['id'],same['id'])
            self.assertNotIn('secret',json.dumps(first))
            config.write_text('{"enabled":true}')
            with patch('app.discovery.stage_policy.time.time',return_value=864000):
                second=self.manager.enqueue_stage(self.owner,parent['id'],'source')
            self.assertNotEqual(first['id'],second['id'])
            second.update(state='failed')
            atomic_json(self.manager.directory(SHARED_OWNER,second['id'])/'job.json',second)
            self.manager.completed_stages(second)
            ledger.defer_source_retry(parent['id'],0)
            self.manager.drain_stages()
            jobs=ledger.jobs(parent=parent['id'],operation='source')
            self.assertEqual(len(jobs),3)
            self.assertEqual(jobs[-1]['data']['source_retry_attempt'],1)
            latest=jobs[-1]['data']; latest.update(state='failed',source_retry_attempt=3)
            atomic_json(self.manager.directory(SHARED_OWNER,latest['id'])/'job.json',latest)
            self.manager.completed_stages(latest)
            ledger.defer_source_retry(parent['id'],0)
            self.manager.drain_stages()
            self.assertEqual(len(ledger.jobs(parent=parent['id'],operation='source')),3)

    def test_stop_keeps_runtime_lease_until_pending_maintenance_finishes(self):
        from threading import Event
        entered, release = Event(), Event()
        late = []
        def maintenance(context):
            entered.set(); release.wait(4)
            if not context.stopping.is_set(): late.append(True)
        with patch('app.discovery.survey.advance',side_effect=maintenance), patch('app.discovery.survey.watch_new_data'), patch('app.discovery.execution.WorkerPool.tick'):
            self.manager.start()
            self.assertTrue(entered.wait(2))
            self.manager.stop()
            self.assertIsNotNone(self.manager._supervisor_lock)
            with self.assertRaises(RuntimeError): self.manager.start()
            release.set(); self.manager._maintenance.join(2)
            self.assertEqual(late,[])
            self.assertIsNone(self.manager._supervisor_lock)

    def occupied_pool(self):
        pool=WorkerPool(self.manager); pool.workers=pool.workers[:1]
        worker=pool.workers[0]; job=self.job(state='running')
        worker.job=job; worker.path=self.manager.directory(SHARED_OWNER,job['id'])/'job.json'
        worker.process=Mock(pid=123456); worker.process.poll.return_value=None
        worker.next_storage=time.monotonic()+1000
        return pool,worker,job

    def test_global_pause_observation_priority_and_active_timeout(self):
        pool,worker,job=self.occupied_pool()
        with patch('app.discovery.execution.os.killpg') as kill:
            pool.tick(False,False)
            self.assertEqual(self.manager.read(SHARED_OWNER,job['id'])['pause_reason'],'inactive')
            paused_elapsed=worker.elapsed
            worker.last-=100
            pool.tick(True,True)
            self.assertEqual(worker.elapsed,paused_elapsed)
            self.assertEqual(self.manager.read(SHARED_OWNER,job['id'])['pause_reason'],'observations')
            pool.tick(True,False)
            self.assertEqual([call.args[1] for call in kill.call_args_list],[signal.SIGSTOP,signal.SIGCONT])
        worker.elapsed=pool.timeout+1
        with patch('app.discovery.execution.terminate'), patch('app.discovery.execution.os.killpg'):
            pool.tick(True,True)
        self.assertEqual(self.manager.read(SHARED_OWNER,job['id'])['state'],'failed')
        self.assertIn('active compute budget',self.manager.read(SHARED_OWNER,job['id'])['message'])

    def test_shared_artifact_overrun_pauses_active_worker(self):
        pool,worker,job=self.occupied_pool(); worker.next_storage=0
        with patch('app.discovery.execution.EVIDENCE_BYTES',0), patch('app.discovery.execution.os.killpg'):
            pool.tick(True,False)
        self.assertEqual(self.manager.read(SHARED_OWNER,job['id'])['pause_reason'],'storage')

    def test_intentionally_deferred_tce_does_not_recheck_all_screened_signals(self):
        from app.discovery.recheck import missing_catalog
        result={'candidates':[{'vetting':{'status':'concern'}}], 'known':{'checks':[{'source':'TCE (selected sectors)','status':'not_requested'}]}}
        self.assertFalse(missing_catalog(result))
        result['known']['checks'].append({'source':'TOI','status':'unavailable'})
        self.assertTrue(missing_catalog(result))

    def test_cancel_and_restart_release_leases_without_losing_results(self):
        pool,worker,job=self.occupied_pool()
        folder=worker.path.parent
        atomic_json(folder/'result-123.json',{'keep':True})
        ledger.reserve(job['id'],10,limits.EVIDENCE_BYTES)
        with patch('app.discovery.execution.terminate'): pool.stop()
        self.assertEqual(self.manager.read(SHARED_OWNER,job['id'])['state'],'queued')
        self.assertEqual(ledger.reserved_bytes(),0)
        self.assertEqual(json.loads((folder/'result-123.json').read_text()),{'keep':True})

    def test_actual_worker_reuses_interpreter_and_recycles(self):
        # Empty target jobs exercise the real protocol/imports with no archive I/O.
        pool=WorkerPool(self.manager); pool.workers=pool.workers[:1]; pool.max_jobs=2
        first=self.job(targets=[]); second=self.job(targets=[])
        pids=[]; deadline=time.monotonic()+25
        try:
            while time.monotonic()<deadline:
                pool.tick(True,False)
                worker=pool.workers[0]
                if worker.job and worker.process: pids.append(worker.process.pid)
                if all(self.manager.read(SHARED_OWNER,j['id'])['state']=='failed' for j in (first,second)): break
                time.sleep(.025)
            self.assertTrue(pids)
            self.assertEqual(len(set(pids)),1)
            self.assertIsNone(pool.workers[0].process)
            self.assertEqual([self.manager.read(SHARED_OWNER,j['id'])['message'] for j in (first,second)],['0 of 0 targets screened']*2)
        finally: pool.stop()


if __name__=='__main__': unittest.main()
