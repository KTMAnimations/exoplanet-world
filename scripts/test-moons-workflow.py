"""Run the actual queue, NPZ batches, science, publication and control graph."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np

spec=importlib.util.spec_from_file_location('moon_fixture',Path(__file__).with_name('test-moons-inference.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
from app.moons.store import Store,identity,Conflict
from app.moons.cache import Cache
from app.moons.manager import Manager
from app.moons.archive import normalised_key
from app.moons.engine import run,CAPABILITY,JOINT_CAPABILITY


class Workflow(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(prefix='moons-workflow-');self.addCleanup(self.directory.cleanup)
        self.store=Store(Path(self.directory.name)/'moons')
        self.cache=Cache(self.store,budget_bytes=64*1024**2,free_bytes=0)
        self.manager=Manager(self.store,self.cache,budget=180,followup_budget=360)
        self.target={**copy.deepcopy(fixture.TARGET),'id':identity('fixture-target'),'host':'Fixture',
            'tic':'123','catalogue':{'provider':'test','checked_at':1,'sha256':'old'},
            'parameter_sha256':identity(fixture.TARGET['parameters']),
            'coverage':{'state':'pending','products':[]},'assessment':{'state':'not-searched'}}
        self.product={'target_name':'123','sequence_number':1,'provenance_name':'SPOC','t_exptime':300,
                      'obsid':1,'t_min':99,'t_max':266,'dataURL':'mast:TESS/product/fixture_lc.fits'}
        self.product['product_key']=identity({k:self.product.get(k) for k in
            ('dataURL','obsid','sequence_number','provenance_name','t_exptime')})
        self.input=normalised_key(self.product)
        curve=fixture.physical_fixture(moon=False,events=12)
        curve['metadata']['product']=self.product
        output=io.BytesIO();np.savez_compressed(output,**{k:v for k,v in curve.items() if k!='metadata'},metadata=np.asarray(json.dumps(curve['metadata'])))
        self.cache.install(self.cache.reserve(self.input,1024**2),[output.getvalue()])
        self.store.upsert_targets([self.target])
        self.coverage={'state':'available','products':[self.product]}
        with patch('app.moons.manager.archive.coverage',return_value=self.coverage):
            self.manager.inventory(self.target['id'])
        self.peers=[(str(uuid4()),str(uuid4())) for _ in range(2)]
        for peer,instance in self.peers:
            self.store.register(peer,instance,sequence=0,capabilities=[CAPABILITY,JOINT_CAPABILITY],memory_bytes=1024**3,input_bytes=64*1024**2)

    def execute(self,assignment,peer,instance,*,interrupt=False):
        task=assignment['id'];attempt=assignment['attempt'];specification=assignment['specification']
        context={parent:self.manager.context(task,peer,instance,attempt,parent) for parent in specification['dependencies']}
        paths={identifier:self.cache.path(self.manager.input(task,peer,instance,attempt,identifier)['key'])
               for identifier in specification['inputs']}
        revision=assignment['checkpoint']['revision'] if assignment['checkpoint'] else 0
        def progress(value):
            nonlocal revision
            if 'checkpoint' in value:
                revision+=1
                self.store.checkpoint(task,peer,instance,attempt,revision=revision,data=value['checkpoint'])
                if interrupt:raise InterruptedError('application closed')
        result=run(specification,paths,context,
            checkpoint=assignment['checkpoint']['data'] if assignment['checkpoint'] else None,emit=progress)
        return result,self.manager.publish(task,peer,instance,attempt,result)

    def test_complete_actual_science_graph_with_two_contributors(self):
        executed=[]
        for _ in range(40):
            accepted=False
            for peer,instance in self.peers:
                assignment=self.manager.claim(peer,instance)
                if assignment:
                    output,receipt=self.execute(assignment,peer,instance)
                    self.assertTrue(receipt['accepted']);executed.append(output);accepted=True
            if not accepted:break
        states=self.store.summary()['tasks']
        self.assertNotIn('queued',states)
        self.assertNotIn('leased',states)
        self.assertEqual(len(executed),28) # measurement, diagnostics, two orbital fits, eight three-stage controls
        self.assertEqual(self.store.summary()['completed_contributions'],28)
        joint=next(value for value in executed if value['stage']=='joint')
        self.assertEqual(len(joint['review_curves']['events']),12)
        self.assertTrue(joint['review_curves']['events'][-1]['held_out'])
        self.assertTrue(joint['continuation'])
        assessment=self.store.target(self.target['id'])['assessment']
        self.assertEqual(assessment['controls_completed'],8)
        self.assertEqual(len(assessment['calibration']['sensitivity']),4)
        self.assertFalse(assessment['moon_confirmed'])
        self.assertEqual(assessment['calibration']['null']['trials'],4)
        rows=self.store.target_tasks(self.target['id'])
        ordinary=next(row for row in rows if row['stage']=='joint')
        independent=next(row for row in rows if row['stage']=='independent')
        self.assertNotEqual(ordinary['peer'],independent['peer'])
        self.assertLess(self.cache.summary()['stored_bytes'],1024**2)
        json.dumps(self.manager.detail(self.target['id']),allow_nan=False)

    def test_failed_campaign_does_not_block_good_measurements_or_count_as_completed(self):
        peer,instance=self.peers[0]
        good=self.manager.claim(peer,instance);self.execute(good,peer,instance)
        bad={**self.product,'sequence_number':2,'dataURL':'mast:TESS/product/unusable_lc.fits','product_key':identity('bad')}
        self.store.patch_target(self.target['id'],coverage={'state':'available','products':[self.product,bad]})
        self.manager.reconcile(self.target['id'])
        # Acquire the failing measurement directly; existing follow-up tasks
        # from the earlier inventory are irrelevant to this input transition.
        bad_task=next(row for row in self.store.target_tasks(self.target['id']) if row['stage']=='measure' and row['id']!=good['id'])
        with self.store.connection(write=True) as db:db.execute('UPDATE tasks SET priority=1000 WHERE id=?',(bad_task['id'],))
        assignment=self.store.claim(peer,instance,science=self.manager.science)
        self.assertEqual(assignment['id'],bad_task['id'])
        bad_input=normalised_key(bad)
        self.store.set_meta('input-rejection:'+bad_input,{'reason':'Fewer than 200 usable cadences remain.','raw_sha256':'a'*64})
        with self.assertRaises(Conflict):self.manager.input(assignment['id'],peer,instance,assignment['attempt'],bad_input)
        self.assertEqual(self.store.task(bad_task['id'])['state'],'unusable')
        self.assertIsNone(self.store.result(bad_task['id']))
        self.assertEqual(self.store.summary()['completed_contributions'],1)
        assessment=self.store.target(self.target['id'])['assessment']
        self.assertEqual(assessment['measured_sectors'],1)
        self.assertEqual(assessment['available_sectors'],2)
        self.assertEqual(len(assessment['excluded_campaigns']),1)
        following=self.manager.claim(peer,instance)
        self.assertEqual(following['specification']['stage'],'diagnostics')
        self.assertEqual(following['specification']['inputs'],[self.input])
        self.execute(following,peer,instance)
        # A late heartbeat for the rejected campaign must preserve other slots.
        self.store.heartbeat(peer,instance,sequence=1,work=[{'id':assignment['id'],'attempt':assignment['attempt']}])

    def test_unusable_primary_uses_a_verified_alternative_before_excluding_campaign(self):
        alternate={**self.product,'dataURL':'mast:TESS/product/alternate_lc.fits','t_exptime':20}
        primary={**self.product,'alternatives':[alternate]}
        self.store.patch_target(self.target['id'],coverage={'state':'available','products':[primary]})
        self.store.set_meta('input-rejection:'+self.input,{'reason':'No usable photometry.'})
        self.manager.reconcile(self.target['id'])
        assignment=self.manager.claim(*self.peers[0])
        selected=assignment['specification']['configuration']['products'][0]
        self.assertEqual(selected['product']['dataURL'],alternate['dataURL'])
        self.assertNotEqual(selected['input'],self.input)
        self.assertFalse(self.store.target(self.target['id'])['assessment']['excluded_campaigns'])

    def test_controls_are_not_starved_by_new_planets(self):
        peer,instance=self.peers[0]
        for _ in range(3):self.execute(self.manager.claim(peer,instance),peer,instance)
        unrelated={**self.target,'id':identity('later-target'),'name':'Later b','host':'Other star'}
        self.store.upsert_targets([unrelated])
        self.store.enqueue(target=unrelated['id'],stage='measure',science=self.manager.science,
                           configuration={},capability=CAPABILITY,priority=1000)
        assignment=self.manager.claim(peer,instance)
        self.assertEqual(assignment['specification']['stage'],'control-measure')
        self.assertEqual(assignment['specification']['target'],self.target['id'])

    def test_restarted_runner_resumes_and_receipt_is_idempotent(self):
        peer,instance=self.peers[0]
        assignment=self.manager.claim(peer,instance)
        with self.assertRaises(InterruptedError):self.execute(assignment,peer,instance,interrupt=True)
        self.store.release(assignment['id'],peer,instance,assignment['attempt'])
        restarted=self.manager.claim(*self.peers[1])
        self.assertIsNotNone(restarted['checkpoint'])
        result,receipt=self.execute(restarted,*self.peers[1])
        replay=self.manager.publish(restarted['id'],*self.peers[1],restarted['attempt'],result)
        self.assertTrue(replay['duplicate'])
        with self.assertRaises(Conflict):
            self.manager.publish(assignment['id'],peer,instance,assignment['attempt'],result)
        self.assertEqual(self.store.summary()['completed_contributions'],1)

    def test_progress_reports_real_stage_totals_and_measurement_plots(self):
        peer,instance=self.peers[0];assignment=self.manager.claim(peer,instance);updates=[]
        result=run(assignment['specification'],{self.input:self.cache.path(self.input)},{},emit=updates.append)
        stages=[item['stage'] for item in updates]
        for expected in ('locate','shape','measure-1','measure-2','shadows','summary'):
            self.assertIn(expected,stages)
        for item in updates:
            if item.get('progress') is not None:
                self.assertAlmostEqual(item['progress'],100*item['completed']/item['total'])
        self.assertIsNone(updates[-1]['progress'])
        self.assertEqual(len(result['review_curves']['events']),12)
        self.assertTrue(all(curve['has_moon'] is False for curve in result['review_curves']['events']))
        for curve in result['review_curves']['events']:
            points=np.asarray(curve['points'])
            self.assertEqual(int(points[:,5].sum()),curve['original_points'])
            self.assertTrue(np.isfinite(points).all())
            self.assertTrue(np.all(points[:,4]>0))
        self.manager.publish(assignment['id'],peer,instance,assignment['attempt'],result)
        following=self.manager.claim(peer,instance)
        self.execute(following,peer,instance) # complementary diagnostics precede orbital fitting
        following=self.manager.claim(peer,instance);updates=[]
        run(following['specification'],{self.input:self.cache.path(self.input)},{assignment['id']:result},emit=updates.append)
        complete=next(i for i,value in enumerate(updates) if value.get('stage')=='moon-fit' and value.get('progress')==100)
        self.assertTrue(any(value['stage']=='validation' and value.get('progress') is None for value in updates[complete+1:]))
        self.assertIsNone(updates[-1]['progress'])

    def test_catalogue_refresh_does_not_repeat_identical_science(self):
        before=[row['id'] for row in self.store.target_tasks(self.target['id'])]
        target=self.store.target(self.target['id']);target['catalogue']['checked_at']=200;target['catalogue']['sha256']='new'
        self.store.upsert_targets([target])
        with patch('app.moons.manager.archive.coverage',return_value=self.coverage):self.manager.inventory(target['id'])
        self.assertEqual(before,[row['id'] for row in self.store.target_tasks(target['id'])])

    def test_unassigned_inputs_and_mismatched_results_are_rejected(self):
        peer,instance=self.peers[0];assignment=self.manager.claim(peer,instance)
        with self.assertRaises(ValueError):self.manager.input(assignment['id'],peer,instance,assignment['attempt'],identity('other'))
        with self.assertRaises(ValueError):self.manager.publish(assignment['id'],peer,instance,assignment['attempt'],{'moon_confirmed':True})
        self.assertEqual(self.store.summary()['completed_contributions'],0)

    def test_generation_reset_fences_leases_and_retains_history_and_credit(self):
        peer,instance=self.peers[0];first=self.manager.claim(peer,instance)
        self.execute(first,peer,instance)
        active=self.manager.claim(peer,instance)
        self.assertEqual(self.store.peer_summary(peer)['current_submitted'],1)
        self.assertEqual(self.store.summary()['current_completed_contributions'],1)
        reset=identity('reviewed-reset')
        audit=self.store.reset_completed(expected_targets=[self.target['id']],reset_id=reset,reason='Test authorised reset')
        self.assertEqual(self.store.summary()['completed_contributions'],1)
        self.assertEqual(self.store.summary()['current_completed_contributions'],0)
        self.assertEqual(self.store.peer_summary(peer)['current_submitted'],0)
        self.assertEqual(self.store.recent_results(peer),[])
        self.assertEqual([row['id'] for row in self.store.recent_results(peer,historical=True)],[first['id']])
        with self.assertRaises(Conflict):self.store.authorize(active['id'],peer,instance,active['attempt'])
        self.assertEqual(self.store.task(active['id'])['state'],'superseded')
        self.manager.reconcile(self.target['id'])
        fresh=self.manager.claim(*self.peers[1])
        self.assertEqual(fresh['specification']['stage'],'measure')
        self.assertNotEqual(fresh['id'],first['id'])
        self.assertEqual(fresh['specification']['configuration']['generation'],reset)
        self.assertEqual(self.manager.detail(self.target['id'])['results'],[])
        historical=self.manager.detail(self.target['id'],run=first['id'])
        self.assertTrue(historical['historical'])
        self.assertEqual(historical['results'][0]['id'],first['id'])
        self.assertEqual(self.store.completed_runs()['total'],0)
        self.assertEqual(self.store.reset_completed(expected_targets=[self.target['id']],reset_id=reset,reason='Replay'),audit)
        self.assertIsNotNone(self.store.result(first['id']))
        self.assertEqual(self.store.peer_summary(peer)['submitted'],1)
        with self.assertRaises(Conflict):
            self.store.enqueue(target=self.target['id'],stage='diagnostics',science=self.manager.science,
                configuration={'generation':reset},depends=[first['id']])
        self.execute(fresh,*self.peers[1])
        self.assertEqual(self.store.completed_runs()['total'],1)
        self.assertEqual(self.store.summary()['current_completed_contributions'],1)
        self.assertEqual(self.store.peer_summary(self.peers[1][0])['current_submitted'],1)
        self.assertEqual(self.store.peer_summary(peer)['current_submitted'],0)
        self.store.restore_reset(reset);self.manager.reconcile(self.target['id'])
        self.assertEqual(self.store.generation(self.target['id']),'initial')
        self.assertEqual(self.store.summary()['completed_contributions'],2)
        self.assertEqual(self.store.summary()['current_completed_contributions'],1)
        self.assertEqual(self.store.peer_summary(peer)['current_submitted'],1)
        self.assertEqual(self.store.peer_summary(self.peers[1][0])['current_submitted'],0)
        self.assertEqual(self.store.recent_results(peer,historical=True),[])
        self.assertEqual(self.manager.detail(self.target['id'])['results'][0]['id'],first['id'])
        self.assertTrue(self.manager.detail(self.target['id'],run=fresh['id'])['historical'])

    def test_science_upgrade_requeues_cached_coverage_without_archive_downloads(self):
        self.manager.science=identity('upgraded-science')
        with patch('app.moons.manager.archive.refresh_catalogue'),patch('app.moons.manager.archive.coverage',side_effect=AssertionError('Metadata already cached')):
            self.manager.maintenance(inventory_limit=0)
        tasks=self.store.target_tasks(self.target['id'])
        self.assertEqual(sum(row['state']=='queued' for row in tasks),1)
        self.assertEqual(sum(row['state']=='superseded' for row in tasks),1)

    def test_operator_plan_backup_apply_restore_preserve_accepted_results(self):
        import subprocess
        first=self.manager.claim(*self.peers[0]);self.execute(first,*self.peers[0])
        plan=Path(self.directory.name)/'reset-plan.json'
        command=[sys.executable,str(Path(__file__).with_name('reset-moons-analyses.py')),
                 '--root',str(self.store.root),'--plan',str(plan)]
        subprocess.run(command,check=True,capture_output=True)
        reset=json.loads(plan.read_text())['id']
        subprocess.run([*command,'--apply'],check=True,capture_output=True)
        self.assertTrue((self.store.root/'reset-backups'/f'{reset}.sqlite3').is_file())
        self.assertEqual(self.store.generation(self.target['id']),reset)
        self.assertEqual(self.store.summary()['completed_contributions'],1)
        subprocess.run([*command,'--apply'],check=True,capture_output=True)
        subprocess.run([*command,'--restore'],check=True,capture_output=True)
        self.assertEqual(self.store.generation(self.target['id']),'initial')
        self.assertIsNotNone(self.store.result(first['id']))

    def test_insufficient_data_never_queues_or_claims_orbital_searches(self):
        first=self.manager.claim(*self.peers[0])
        result=run(first['specification'],{self.input:self.cache.path(self.input)},{})
        result['measurement']['events']=result['measurement']['events'][:3]
        self.manager.publish(first['id'],*self.peers[0],first['attempt'],result)
        self.assertEqual(self.store.target(self.target['id'])['eligibility']['state'],'insufficient-data')
        self.assertEqual(self.store.summary()['targets'],0)
        self.assertEqual(self.store.targets(qualified_only=True)['total'],0)
        self.assertIsNone(self.manager.claim(*self.peers[0]))
        self.assertEqual({row['stage'] for row in self.store.target_tasks(self.target['id'])},{'measure'})

    def test_full_operator_reset_has_only_an_external_backup(self):
        import subprocess,sqlite3
        first=self.manager.claim(*self.peers[0]);self.execute(first,*self.peers[0])
        sentinel=Path(self.directory.name)/'observations'/'retained.fits'
        sentinel.parent.mkdir();sentinel.write_bytes(b'unrelated observation')
        plan=Path(self.directory.name)/'fresh-plan.json'
        legacy=self.store.root/'reset-backups'/f'{identity("older-backup")}.sqlite3'
        legacy.parent.mkdir();legacy.write_bytes(b'prior operator backup')
        command=[sys.executable,str(Path(__file__).with_name('reset-moons-analyses.py')),
                 '--root',str(self.store.root),'--plan',str(plan)]
        subprocess.run([*command,'--fresh'],check=True,capture_output=True)
        identifier=json.loads(plan.read_text())['id']
        subprocess.run([*command,'--apply'],check=True,capture_output=True)
        subprocess.run([*command,'--apply'],check=True,capture_output=True)
        backup=self.store.root.parent/'moons-operator-backups'/f'{identifier}.sqlite3'
        self.assertFalse(legacy.exists())
        self.assertEqual((backup.parent/legacy.name).read_bytes(),b'prior operator backup')
        with sqlite3.connect(backup) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM results').fetchone()[0],1)
        self.assertEqual(self.store.summary()['completed_contributions'],0)
        self.assertEqual(self.store.summary()['targets'],0)
        self.assertEqual(self.store.summary()['tasks'],{})
        with self.assertRaises(KeyError):self.manager.detail(self.target['id'],run=first['id'])
        self.assertEqual(self.manager.detail(self.target['id'])['previous_runs'],[])
        self.assertEqual(sentinel.read_bytes(),b'unrelated observation')


if __name__=='__main__':
    unittest.main(verbosity=2)
