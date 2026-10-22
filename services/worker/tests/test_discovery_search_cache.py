import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery.archive import atomic_json, root
from app.discovery import search_cache, ledger
from app.discovery.background_followup import run
from app.discovery.manager import DiscoveryManager


class EnhancedCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.env=patch.dict('os.environ',{'EXORELAY_WORK_ROOT':self.tmp.name})
        self.env.start()
        self.curves=[{'time':np.arange(8,dtype=np.float64),'raw':np.ones(8),'flux':np.ones(8),
                      'error':np.full(8,.01),'sector':np.ones(8),'metadata':{'sha256':'fixture','input_cadences':8,'retained_cadences':8}}]
        self.known={'signals':[{'period':3.,'epoch':2457001.,'duration_hours':2.}], 'checks':[{'status':'checked','checked_at':100}]}
        self.options={'period_min':.5,'period_max':15,'trend_days':2,'mask_known':False,'star':{'radius':.5},'reference_sectors':[1],'sectors':[1]}
        self.calls=[]
        def compute(curves,known,options,progress):
            self.calls.append(True)
            return {'columns':['time','flux'],'candidates':[{'rank':1,'period_days':3.,'depth_ppm':1000}],
                    'csv_data':zip(curves[0]['time'],curves[0]['flux'])}
        self.compute=compute

    def tearDown(self): self.env.stop(); self.tmp.cleanup()

    def search(self,**overrides):
        return search_cache.cached_enhanced_search(overrides.get('curves',self.curves),overrides.get('known',self.known),
            overrides.get('options',self.options),lambda *args:None,self.compute)

    def test_other_seed_reuses_exact_enhanced_values_but_sensitive_inputs_invalidate(self):
        first=self.search(); rows=np.asarray(first.pop('csv_data'))
        second=self.search(options={**self.options,'reference_sectors':[2],'sectors':[2],'id':'other-job'})
        self.assertEqual(len(self.calls),1)
        self.assertEqual(second['enhanced_cache']['status'],'hit')
        np.testing.assert_array_equal(rows,np.asarray(second.pop('csv_data')))
        first.pop('enhanced_cache'); second.pop('enhanced_cache'); self.assertEqual(first,second)
        self.search(options={**self.options,'star':{'radius':.6}})
        self.search(options={**self.options,'trend_days':3})
        self.search(known={**self.known,'signals':[{'period':3.1}]})
        changed=[{**self.curves[0],'error':np.full(8,.02)}]; self.search(curves=changed)
        self.assertEqual(len(self.calls),5)
        self.search(known={**self.known,'checks':[{'status':'checked','checked_at':999}]})
        self.assertEqual(len(self.calls),5)

    def test_corrupt_or_partial_cache_recomputes_without_losing_rows(self):
        first=self.search(); folder=root()/'artifacts'/'search-cache'/first['enhanced_cache']['key']
        (folder/'rows.npz').write_bytes(b'broken')
        second=self.search()
        self.assertEqual(len(self.calls),2); self.assertEqual(len(list(second['csv_data'])),8)
        (folder/'complete.json').unlink()
        self.search(); self.assertEqual(len(self.calls),3)

    def test_optional_cache_write_and_lock_failures_do_not_fail_science(self):
        with patch.object(search_cache,'_publish',side_effect=OSError('read only')):
            with self.assertLogs(level='WARNING'): result=self.search()
        self.assertEqual(len(list(result['csv_data'])),8); self.assertEqual(len(self.calls),1)
        with patch('app.discovery.network.file_lock',side_effect=OSError('locked')):
            result=self.search()
        self.assertEqual(len(list(result['csv_data'])),8); self.assertEqual(len(self.calls),2)

    def test_cache_accounting_is_bounded_and_does_not_remove_job_evidence(self):
        evidence=root()/'shared'/'jobs'/'keep'/'result.json'; atomic_json(evidence,{'keep':True})
        with patch.dict('os.environ',{'EXORELAY_DISCOVERY_SEARCH_CACHE_BYTES':'1'}):
            result=self.search()
        self.assertEqual(result['enhanced_cache']['status'],'computed')
        self.assertEqual(list((root()/'artifacts'/'search-cache').glob('*/complete.json')),[])
        self.assertEqual(json.loads(evidence.read_text()),{'keep':True})
        self.assertEqual(ledger.reserved_bytes(),0)

    def test_multi_target_followup_failure_still_schedules_source_checks(self):
        from uuid import uuid4
        manager=DiscoveryManager(); owner=str(uuid4())
        parent=manager.create(owner,{'targets':['123','456','789'],'sectors':[1],'source':'auto','period_min':.5,'period_max':15,'trend_days':2,'mask_known':False})
        folder=manager.directory(owner,parent['id'])
        for target in parent['targets']:
            atomic_json(folder/f'result-{target}.json',{'tic':target,'products':[{'sector':1}],
                'candidates':[{'rank':1,'period_days':3,'matches':[],'vetting':{'status':'clear'}}]})
            (folder/f'curve-{target}.csv').write_text('time,flux\n0,1\n')
        parent.update(state='complete'); atomic_json(folder/'job.json',parent)
        child=manager.enqueue_stage(owner,parent['id'],'followup',initial_followup=True,parent_key='manual')
        child_folder=manager.directory(owner,child['id']); targets=[]
        def fail(directory,request,progress): targets.append(request['targets'][0]); raise OSError('archive offline')
        with patch('app.discovery.background_followup._run_target',side_effect=fail), self.assertLogs(level='ERROR'):
            run(child_folder,child,lambda *args:None)
        self.assertEqual(targets,['123','456','789'])
        self.assertEqual(len(list(child_folder.glob('result-*.json'))),3)
        child.update(json.loads((child_folder/'outcome.json').read_text())); atomic_json(child_folder/'job.json',child)
        self.assertEqual(child['state'],'failed')
        manager.completed_stages(child)
        source=ledger.jobs(parent=child['id'],operation='source')[0]['data']
        self.assertEqual(source['targets'],['123','456','789'])
        self.assertEqual(len(list(child_folder.glob('curve-*.csv'))),3)

    def test_restart_recovers_source_stage_after_failed_followup(self):
        from uuid import uuid4
        manager=DiscoveryManager(); owner=str(uuid4())
        parent=manager.create(owner,{'targets':['123'],'sectors':[1],'source':'auto','operation':'followup'})
        folder=manager.directory(owner,parent['id'])
        atomic_json(folder/'result-123.json',{'tic':'123','products':[{'sector':1}],
            'followup':{'status':'unavailable'},'candidates':[{'rank':1,'period_days':3,'matches':[],'vetting':{'status':'clear'}}]})
        parent.update(state='failed'); atomic_json(folder/'job.json',parent)
        with patch.object(manager,'_loop'):
            manager.start()
            try:
                child=ledger.jobs(parent=parent['id'],operation='source')[0]['data']
                self.assertEqual(child['state'],'queued')
                self.assertTrue(manager.read(owner,parent['id'])['stages_queued'])
            finally: manager.stop()


if __name__=='__main__': unittest.main()
