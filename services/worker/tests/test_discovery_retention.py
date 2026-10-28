"""Expiry preserves screening decisions; detail opens rebuild once, locally."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.discovery import archive, cadence, ledger, retention, survey
from app.discovery.api import router
from app.discovery.manager import DiscoveryManager, SHARED_OWNER

OPTIONS = dict(targets=['123'], sectors=[1], source='auto', period_min=.5,
               period_max=15., trend_days=2., mask_known=False, shared=True, survey=True)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, EXOPLANET_WORLD_WORK_ROOT=self.temp.name,
                              EXORELAY_WORK_ROOT=self.temp.name)
        self.env.start()
        self.manager = DiscoveryManager()
        archive.atomic_json(archive.root()/'detail-cache-policy.json',{'schema':1,'enabled':True})
        self.viewer = str(uuid4())
        self.product = dict(target_name='123', sequence_number=1, provenance_name='SPOC',
                            dataURL='mast:TESS/product/tess-example_lc.fits', obsid=1)
        self.result = dict(tic='123', algorithm='unchanged-science', cadences=2, quality_rejected=0,
            time_system='BTJD', curve=[[1., 1.], [2., .99]], periodogram=[[1., 2.]],
            candidates=[dict(rank=1, period_days=2.123456789012345, epoch_btjd=1., depth_ppm=1000.,
                depth_error_ppm=1.23456789012345, transits=3, flags=[], matches=[], folded=[[0., .99]],
                vetting={'status':'clear', 'checks':[], 'metrics':{'exact':1.23456789012345}})],
            known={'signals':[], 'checks':[{'source':'TOI','status':'checked'}]},
            selected_products=[self.product], products=[{'uri':self.product['dataURL'],'sha256':'a'*64}],
            source_bundle={'sha256':'b'*64}, software={'numpy':'pinned'}, options=OPTIONS)
        app = FastAPI()
        app.include_router(router(self.manager, lambda: None))
        self.client = TestClient(app)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def complete(self, job=None, **updates):
        job = job or self.manager.create(SHARED_OWNER, {**OPTIONS, 'products':[self.product]})
        job = {**job, 'state':'complete', 'completed_at':time.time()-2*retention.TTL,
               'stages_queued':True, **updates}
        folder = self.manager.directory(job['owner'], job['id'])
        archive.atomic_json(folder/'job.json', job)
        archive.atomic_json(folder/'result-123.json', copy.deepcopy(self.result))
        cadence.write_curve(folder,'123',['time','flux'],[[1.123456789012345,-0.0],[2.,np.nan]])
        (folder/'pixels-123-1.fits').write_bytes(b'original FITS evidence')
        (folder/'figure-123-lightcurve.png').write_bytes(b'original figure')
        ledger.sync_files(folder)
        return self.manager.read(job['owner'],job['id'])

    def expire(self, job):
        self.assertTrue(retention.compact(self.manager, job))
        return self.manager.read(job['owner'],job['id'])

    def test_expiry_keeps_exact_scalar_decisions_provenance_and_manifests(self):
        job=self.complete();folder=self.manager.directory(job['owner'],job['id'])
        before=(folder/'result-123.json').read_bytes()
        manifest=(folder/'curve-123.meta.json').read_bytes()
        entry=archive.root()/'shared/entries/original.json'
        archive.atomic_json(entry,{'tic':'123','job_id':job['id'],'signals':[],'state':'complete'})
        entry_bytes=entry.read_bytes()
        job=self.expire(job)
        result=json.loads((folder/'result-123.json').read_text())
        self.assertNotIn('curve',result);self.assertNotIn('periodogram',result)
        self.assertNotIn('folded',result['candidates'][0])
        self.assertEqual(result['candidates'][0]['depth_error_ppm'],self.result['candidates'][0]['depth_error_ppm'])
        self.assertEqual(result['candidates'][0]['vetting'],self.result['candidates'][0]['vetting'])
        self.assertEqual(result['source_bundle'],self.result['source_bundle'])
        self.assertEqual(result['products'],self.result['products'])
        self.assertEqual(result['screening_summary'],survey.summarize({'results':[self.result]}))
        self.assertEqual(job['evidence_cache']['result_hashes']['result-123.json'],hashlib.sha256(before).hexdigest())
        self.assertEqual((folder/'curve-123.meta.json').read_bytes(),manifest)
        self.assertEqual(entry.read_bytes(),entry_bytes)
        self.assertFalse((folder/'curve-123.npz').exists())
        self.assertFalse((folder/'pixels-123-1.fits').exists())
        self.assertFalse((folder/'figure-123-lightcurve.png').exists())
        self.assertTrue((folder/'job.json').exists())

    def test_opens_across_accounts_share_one_local_only_rebuild_and_priority(self):
        job=self.expire(self.complete())
        background=self.manager.create(SHARED_OWNER,{**OPTIONS,'targets':['456']})
        first=self.manager.request_details(self.viewer,job['id'])
        second=self.manager.request_details(str(uuid4()),job['id'])
        self.assertEqual(first['evidence']['job_id'],second['evidence']['job_id'])
        child=self.manager.read(SHARED_OWNER,first['evidence']['job_id'])
        self.assertTrue(child['local_only']);self.assertEqual(child['cache_rebuild_of'],job['id'])
        self.assertEqual(child['products'],[self.product])
        server=ledger.claim('server')
        self.assertEqual(server['id'],background['id'])
        self.assertIsNone(ledger.claim('another-server'))
        self.assertEqual(ledger.claim('local',remote=True)['id'],child['id'])

    def test_investigation_promotes_an_existing_rebuild_without_changing_its_science(self):
        job = self.expire(self.complete())
        opened = self.manager.request_details(self.viewer, job['id'])
        before = self.manager.read(SHARED_OWNER, opened['evidence']['job_id'])
        with self.assertRaises(retention.DetailsPending):
            retention.require_parent(self.manager, self.viewer, {'operation': 'investigate', 'source_job': job['id']})
        after = self.manager.read(SHARED_OWNER, before['id'])
        self.assertTrue(after['investigation_dependency'])
        self.assertEqual({k: v for k, v in after.items() if k != 'investigation_dependency'},
                         {k: v for k, v in before.items() if k != 'investigation_dependency'})
        self.assertEqual(len(ledger.jobs(parent=job['id'])), 1)

    def test_investigation_creates_a_prioritized_public_rebuild(self):
        job = self.expire(self.complete())
        with self.assertRaises(retention.DetailsPending):
            retention.require_parent(self.manager, self.viewer, {'operation': 'investigate', 'source_job': job['id']})
        children = ledger.jobs(parent=job['id'])
        self.assertEqual(len(children), 1)
        self.assertTrue(children[0]['data']['investigation_dependency'])
        self.assertEqual(ledger.claim('browser', remote=True, browser=True)['id'], children[0]['id'])

    def test_failed_rebuild_needs_explicit_retry(self):
        job=self.expire(self.complete())
        opened=self.manager.request_details(self.viewer,job['id'])
        child=self.manager.read(SHARED_OWNER,opened['evidence']['job_id'])
        child['state']='failed'
        archive.atomic_json(self.manager.directory(SHARED_OWNER,child['id'])/'job.json',child)
        self.assertEqual(self.manager.request_details(self.viewer,job['id'])['evidence']['state'],'failed')
        self.assertEqual(len(ledger.jobs(parent=job['id'])),1)
        retried=self.manager.request_details(self.viewer,job['id'],retry=True)
        self.assertNotEqual(retried['evidence']['job_id'],child['id'])

    def test_a_rebuild_stopped_by_the_archive_retries_when_the_page_opens_again(self):
        job=self.expire(self.complete())
        child=self.manager.read(SHARED_OWNER,self.manager.request_details(self.viewer,job['id'])['evidence']['job_id'])
        child.update(state='failed',message='Local search failed',errors={'123':'mast.stsci.edu could not be reached. Retry shortly.'})
        archive.atomic_json(self.manager.directory(SHARED_OWNER,child['id'])/'job.json',child)
        reopened=self.manager.request_details(self.viewer,job['id'])
        self.assertEqual(reopened['evidence']['state'],'queued')
        self.assertNotEqual(reopened['evidence']['job_id'],child['id'])
        self.assertEqual(reopened['evidence']['message'],'Details queued')

    def test_browser_computation_still_gets_required_native_verification(self):
        job=self.expire(self.complete())
        response=self.manager.request_details(self.viewer,job['id'])
        child=self.manager.read(SHARED_OWNER,response['evidence']['job_id'])
        self.assertIsNone(ledger.claim('server-before-local-work'))
        child.update(browser_submitted_count=1,browser_proposal=True)
        archive.atomic_json(self.manager.directory(SHARED_OWNER,child['id'])/'job.json',child)
        self.assertEqual(self.manager.status(self.viewer,job['id'])['evidence']['message'],'Checking locally computed details')
        self.assertEqual(ledger.claim('native-verifier')['id'],child['id'])

    def test_waiting_details_explain_a_pause_or_outdated_helper(self):
        job=self.expire(self.complete())
        self.manager.request_details(self.viewer,job['id'])
        archive.atomic_json(archive.root()/'shared/survey.json',{'enabled':False,'state':'paused'})
        self.assertEqual(self.manager.status(self.viewer,job['id'])['evidence']['message'],'Discovery is paused.')
        archive.atomic_json(archive.root()/'shared/survey.json',{'enabled':True,'state':'running'})
        with patch('app.discovery.remote.capacity',return_value=0), patch('app.discovery.remote.status',
                return_value=[{'enabled':True,'online':True,'update_required':True}]):
            self.assertEqual(self.manager.status(self.viewer,job['id'])['evidence']['message'],
                             'Update the local helper to prepare details.')

    def test_regenerated_details_keep_original_summary_and_reviews_separate(self):
        job=self.expire(self.complete())
        folder=self.manager.directory(SHARED_OWNER,job['id']);original=(folder/'result-123.json').read_bytes()
        self.manager.save(self.viewer,job['id'],'123',1,'known','original assessment')
        opened=self.manager.request_details(self.viewer,job['id'])
        child=self.complete(self.manager.read(SHARED_OWNER,opened['evidence']['job_id']))
        self.manager.completed_stages(child)
        self.assertEqual(self.manager.status(self.viewer,job['id'])['evidence']['state'],'rebuilt')
        self.assertEqual(self.manager.status(self.viewer,child['id'])['saved'],{})
        self.manager.save(self.viewer,child['id'],'123',1,'follow-up','new version')
        self.assertEqual(self.manager.status(self.viewer,job['id'])['saved']['123:1']['notes'],'original assessment')
        self.assertEqual(self.manager.status(self.viewer,child['id'])['saved']['123:1']['notes'],'new version')
        self.assertEqual((folder/'result-123.json').read_bytes(),original)
        self.assertTrue(self.manager.read(SHARED_OWNER,child['id'])['evidence_cache']['accessed_at']>time.time()-10)

    def test_automatic_stages_wait_then_use_the_new_version(self):
        job=self.expire(self.complete())
        request={**OPTIONS,'operation':'recheck','parent_job':job['id'],'recheck_basis':job['id']}
        with self.assertRaises(retention.DetailsPending):self.manager.create(SHARED_OWNER,request)
        child_id=self.manager.read(SHARED_OWNER,job['id'])['details_job']
        self.complete(self.manager.read(SHARED_OWNER,child_id))
        stage=self.manager.create(SHARED_OWNER,request)
        self.assertEqual(stage['parent_job'],child_id)
        self.assertEqual(stage['recheck_basis'],child_id)
        self.assertEqual(stage['original_references']['parent_job'],job['id'])

    def pending_entry(self, job, **extra):
        path=survey.directory(SHARED_OWNER)/'entries'/f"{survey.entry_key('123',1)}.json"
        archive.atomic_json(path,dict(tic='123',sector=1,job_id=job['id'],state='complete',
            completed_at=time.time()-2*retention.TTL,
            signals=survey.summarize({'results':[self.result]}),**extra))
        return path

    def test_followup_dependency_wait_does_not_pause_unrelated_searches(self):
        from app.discovery import background_followup
        job=self.expire(self.complete())
        path=self.pending_entry(job,new_sectors=[2])
        survey.control(self.manager,self.viewer,'start')
        state=survey.shared_state();before=copy.deepcopy(state)
        self.assertFalse(background_followup.schedule(self.manager,state))
        self.assertEqual(state,before)
        self.assertGreater(json.loads(path.read_text())['followup_retry_at'],time.time())
        children=ledger.jobs(parent=job['id'])
        self.assertEqual(len(children),1)
        self.assertEqual(children[0]['data']['cache_rebuild_of'],job['id'])
        fresh=self.manager.create(SHARED_OWNER,{**OPTIONS,'targets':['456']})
        self.assertEqual(fresh['state'],'queued')
        # One pending target cannot enqueue duplicate rebuilds or tight retries.
        self.assertFalse(background_followup.schedule(self.manager,state))
        self.assertEqual(len(ledger.jobs(parent=job['id'])),1)

    def test_recheck_dependency_wait_is_target_scoped_and_retried_promptly(self):
        from app.discovery import recheck
        job=self.complete()
        folder=self.manager.directory(SHARED_OWNER,job['id'])
        result=copy.deepcopy(self.result)
        result['known']['checks'][0]['status']='unavailable'
        archive.atomic_json(folder/'result-123.json',result)
        job=self.expire(job)
        path=self.pending_entry(job)
        state={'state':'running','next_check':0};before=copy.deepcopy(state)
        self.assertFalse(recheck.schedule(self.manager,state))
        self.assertEqual(state,before)
        self.assertEqual(len(ledger.jobs(parent=job['id'])),1)
        self.assertNotIn(path,ledger.entry_paths(SHARED_OWNER,due='recheck'))
        with patch('app.discovery.ledger.time.time',return_value=time.time()+61):
            self.assertIn(path,ledger.entry_paths(SHARED_OWNER,due='recheck'))

    def test_followup_real_storage_pressure_still_pauses_admission(self):
        from app.discovery import background_followup
        from app.discovery.limits import CapacityError
        job=self.complete();self.pending_entry(job,new_sectors=[2])
        state={'state':'running','next_check':0}
        with patch.object(self.manager,'create',side_effect=CapacityError('No room')):
            self.assertTrue(background_followup.schedule(self.manager,state))
        self.assertEqual(state['wait_reason'],'storage')
        self.assertGreater(state['next_check'],time.time())

    def test_api_expired_open_is_queued_not_a_missing_file_error(self):
        job=self.expire(self.complete());base=f'/discovery/{self.viewer}/jobs/{job["id"]}'
        response=self.client.post(base,json={'action':'details'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['evidence']['message'],'Details queued')
        export=self.client.get(base+'/export')
        self.assertEqual(export.status_code,409)
        self.assertIn('rebuild',export.json()['detail'])
        summary=self.client.get(base+'/export?summary=true')
        self.assertEqual(summary.status_code,200)
        self.assertEqual(summary.json()['job']['results'][0]['candidates'][0]['period_days'],
                         self.result['candidates'][0]['period_days'])
        self.assertNotIn('curve',summary.json()['job']['results'][0])
        source=self.client.post(base,json={'action':'source'})
        self.assertEqual(source.status_code,200)
        self.assertEqual(source.json()['evidence']['state'],'queued')

    def test_recent_views_saved_notes_and_active_investigations_are_protected(self):
        viewed=self.complete();retention.touch(self.manager,viewed)
        saved=self.complete();self.manager.save(self.viewer,saved['id'],'123',1,'follow-up','keep')
        parent=self.complete()
        self.manager.create(SHARED_OWNER,{**OPTIONS,'operation':'investigate','parent_job':parent['id'],
                            'investigation_id':str(uuid4())})
        ordinary=self.complete()
        with patch.object(retention,'CACHE_BYTES',1):
            for _ in range(4):retention.maintain(self.manager)
        for job in (viewed,saved,parent):
            self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,job['id'])))
            self.assertTrue((self.manager.directory(SHARED_OWNER,job['id'])/'curve-123.npz').exists())
        self.assertTrue(retention.expired(self.manager.read(SHARED_OWNER,ordinary['id'])))

    def test_private_searches_and_normal_observations_cannot_be_compacted(self):
        private=self.complete(self.manager.create(self.viewer,{**OPTIONS,'shared':False,'survey':False}))
        folder=self.manager.directory(self.viewer,private['id']);original=(folder/'curve-123.npz').read_bytes()
        self.assertFalse(retention.compact(self.manager,private))
        self.assertEqual((folder/'curve-123.npz').read_bytes(),original)
        forged={**private,'shared':True,'survey':True}
        with patch.object(self.manager,'directory',return_value=folder):
            with self.assertRaisesRegex(ValueError,'Only automatic Discovery'):retention.compact(self.manager,forged)

    def test_interrupted_expiry_resumes_without_rehashing_the_compact_summary(self):
        job=self.complete();folder=self.manager.directory(SHARED_OWNER,job['id'])
        original_hash=hashlib.sha256((folder/'result-123.json').read_bytes()).hexdigest()
        unlink=Path.unlink
        def fail_raw(path,*args,**kwargs):
            if path.suffix=='.npz':raise OSError('simulated interruption')
            return unlink(path,*args,**kwargs)
        with patch.object(Path,'unlink',fail_raw):
            with self.assertRaises(OSError):retention.compact(self.manager,job)
        partial=self.manager.read(SHARED_OWNER,job['id'])
        self.assertEqual(partial['evidence_cache']['state'],'expiring')
        self.assertTrue(retention.compact(self.manager,partial))
        saved=self.manager.read(SHARED_OWNER,job['id'])
        self.assertEqual(saved['evidence_cache']['result_hashes']['result-123.json'],original_hash)
        with ledger.connection() as db:
            self.assertEqual(ledger.evidence_bytes(),db.execute('SELECT SUM(size) FROM blocks').fetchone()[0])

    def test_native_rebuild_preserves_sector_selection_and_scientific_numbers(self):
        from contextlib import ExitStack
        from app.discovery import process, reports, evidence
        products=[dict(self.product,sequence_number=sector,obsid=sector,
                       dataURL=f'mast:TESS/product/tess-sector{sector}_lc.fits') for sector in (1,2)]
        def curve(_path,product,_target):
            sector=product['sequence_number'];t=np.arange(0,18,.02)+(sector-1)*27
            flux=1+np.random.default_rng(sector).normal(0,.0005,len(t))
            flux[np.abs((t-.6+1.6)%3.2-1.6)<.06]-=.015
            return dict(time=t,flux=flux,raw=flux.copy(),error=np.full(len(t),.0005),
                sector=np.full(len(t),sector),metadata={'sector':sector,'pipeline':'SPOC',
                'uri':product['dataURL'],'sha256':str(sector)*64,'flux_column':'PDCSAP_FLUX',
                'input_cadences':len(t),'retained_cadences':len(t),'cadence_seconds':1728})
        def report(folder,result,**_kwargs):
            for candidate in result['candidates']:
                candidate['vetting']={'status':'clear','checks':[]}
            evidence.snapshot_source(folder,result)
        with ExitStack() as stack:
            stack.enter_context(patch.object(process,'star_details',return_value={'123':{'teff':6000,'radius':1.}}))
            available=stack.enter_context(patch.object(process,'host_products',return_value=products))
            stack.enter_context(patch.object(process,'prefetch_products',side_effect=lambda rows:[Path('fixture.fits')]*len(rows)))
            stack.enter_context(patch('app.discovery.science.load_curve',side_effect=curve))
            stack.enter_context(patch.object(process,'known_signals',return_value={'signals':[],'checks':[]}))
            stack.enter_context(patch.object(process,'finish_tce_checks'))
            stack.enter_context(patch.object(reports,'build_reports',side_effect=report))
            job=self.manager.create(SHARED_OWNER,{**OPTIONS,'products':[products[0]]})
            folder=self.manager.directory(SHARED_OWNER,job['id'])
            process.main(folder)
            original=json.loads((folder/'result-123.json').read_text())
            self.assertTrue(any(abs(candidate['period_days']/3.2-1)<.005 for candidate in original['candidates']))
            job.update(state='complete',completed_at=time.time()-2*retention.TTL,stages_queued=True)
            archive.atomic_json(folder/'job.json',job)
            self.expire(job)
            opened=self.manager.request_details(self.viewer,job['id'])
            child=self.manager.read(SHARED_OWNER,opened['evidence']['job_id'])
            self.assertEqual([p['sequence_number'] for p in child['products']],[1,2])
            available.side_effect=AssertionError('A rebuild must not expand into newly released sectors')
            rebuilt_folder=self.manager.directory(SHARED_OWNER,child['id'])
            process.main(rebuilt_folder)
            rebuilt=json.loads((rebuilt_folder/'result-123.json').read_text())
            for key in ('candidates','curve','periodogram','products','analysis_lanes','cadences','algorithm'):
                self.assertEqual(rebuilt[key],original[key],key)

    def test_over_budget_screened_out_searches_expire_before_followed_ones(self):
        followed=self.complete(completed_at=time.time()-7200);screened=self.complete(completed_at=time.time()-3600)
        entries=survey.directory(SHARED_OWNER)/'entries'
        archive.atomic_json(entries/'followed.json',{'tic':'123','sector':1,'job_id':followed['id'],'state':'complete',
            'completed_at':followed['completed_at'],'signals':[{'rank':1,'status':'review','catalog_status':'checked','followup_eligible':True}]})
        archive.atomic_json(entries/'screened.json',{'tic':'123','sector':1,'job_id':screened['id'],'state':'complete',
            'completed_at':screened['completed_at'],'signals':[]})
        size=retention._profile(self.manager,time.time())['bytes']
        with patch.object(retention,'CACHE_BYTES',size-1):
            retention.maintain(self.manager)
        self.assertTrue(retention.expired(self.manager.read(SHARED_OWNER,screened['id'])))
        self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,followed['id'])),'The older search still has a signal to follow')

    def test_details_stay_a_week_within_the_budget(self):
        recent=self.complete(completed_at=time.time()-3*86400)
        retention.maintain(self.manager)
        self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,recent['id'])))
        self.assertGreaterEqual(retention.CACHE_BYTES,2*1024**3)

    def test_a_search_a_queued_investigation_waits_on_keeps_its_details(self):
        waiting=self.complete();ordinary=self.complete()
        archive.atomic_json(archive.root()/'shared'/'investigations'/'waiting.json',
            {'id':'waiting','state':'queued','source_job':waiting['id'],'parent_job':waiting['id'],'shared':True})
        with patch.object(retention,'CACHE_BYTES',1):
            for _ in range(4):retention.maintain(self.manager)
        self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,waiting['id'])), 'Expiring it would only queue a rebuild')
        self.assertTrue(retention.expired(self.manager.read(SHARED_OWNER,ordinary['id'])))

    def test_cache_inventory_uses_indexes_instead_of_reading_expired_folders(self):
        job=self.expire(self.complete())
        with patch.object(Path,'rglob',side_effect=AssertionError('Inventory traversed scientific files')):
            profile=retention._profile(self.manager,time.time())
        self.assertEqual(profile['bytes'],0)
        self.assertFalse(profile['candidates'])
        with ledger.connection() as db:
            plan=db.execute("EXPLAIN QUERY PLAN SELECT payload FROM jobs WHERE shared=1 AND "
                "COALESCE(json_extract(payload,'$.evidence_cache.state'),'ready') IN ('ready','expiring') "
                "AND state IN ('complete','failed','cancelled')").fetchall()
        self.assertIn('jobs_evidence_cache',' '.join(str(tuple(row)) for row in plan))

    def test_notes_saved_during_expiry_planning_protect_the_evidence(self):
        job=self.complete();profile=retention._profile
        def save_during_profile(manager,now):
            result=profile(manager,now)
            manager.save(self.viewer,job['id'],'123',1,'follow-up','saved during planning')
            return result
        with patch.object(retention,'_profile',side_effect=save_during_profile):
            self.assertEqual(retention.maintain(self.manager),0)
        retention.maintain(self.manager)
        self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,job['id'])))
        self.assertTrue((self.manager.directory(SHARED_OWNER,job['id'])/'curve-123.npz').exists())

    def test_old_data_is_not_expired_until_rollout_is_enabled(self):
        job=self.complete();policy=archive.root()/'detail-cache-policy.json'
        policy.unlink()
        self.assertEqual(retention.maintain(self.manager),0)
        self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,job['id'])))
        archive.atomic_json(policy,{'schema':1,'enabled':True})
        retention.maintain(self.manager)
        self.assertTrue(retention.expired(self.manager.read(SHARED_OWNER,job['id'])))

    def test_new_stage_references_invalidate_an_expiry_plan(self):
        parent=self.complete();checks=self.complete();profile=retention._profile
        def stage_during_profile(manager,now):
            result=profile(manager,now)
            manager.create(SHARED_OWNER,{**OPTIONS,'operation':'followup',
                'parent_job':parent['id'],'checks_job':checks['id']})
            return result
        with patch.object(retention,'_profile',side_effect=stage_during_profile):
            self.assertEqual(retention.maintain(self.manager),0)
        retention.maintain(self.manager)
        for job in (parent,checks):
            self.assertFalse(retention.expired(self.manager.read(SHARED_OWNER,job['id'])))
            self.assertTrue((self.manager.directory(SHARED_OWNER,job['id'])/'curve-123.npz').exists())


if __name__=='__main__':unittest.main()
