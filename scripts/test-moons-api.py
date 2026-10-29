"""Real HTTP streaming, range recovery, lease fencing and ordered controls."""
import importlib.util
from pathlib import Path
import unittest
import threading
import time
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient

spec=importlib.util.spec_from_file_location('workflow_fixture',Path(__file__).with_name('test-moons-workflow.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
from app.moons.api import router
from app.moons.engine import run


class MoonsAPI(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture.Workflow();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.manager=self.fixture.manager
        self.addCleanup(self.manager.stop)
        def authorize(authorization:str|None=Header(default=None)):
            if authorization!='Bearer test-only':raise HTTPException(401)
        app=FastAPI();app.include_router(router(self.manager,authorize))
        self.client=TestClient(app);self.addCleanup(self.client.close)
        self.headers={'Authorization':'Bearer test-only'}
        self.peer,self.instance=self.fixture.peers[0]
        self.base=f'/moons/contribute/{self.peer}'

    def assignment(self):
        response=self.client.post(self.base+'/poll',headers=self.headers,json={
            'action':'start','instance':self.instance,'sequence':1,'science':self.manager.science,'ready':True,
            'capacity':{'memory_bytes':1024**3,'input_bytes':64*1024**2}})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['assignment']

    def test_display_recovery_is_read_only_authenticated_and_reports_preparation(self):
        endpoint='/moons/runs/'+'a'*64+'/curves'
        self.assertEqual(self.client.get(endpoint).status_code,401)
        with patch.object(self.manager.plots,'request',return_value={'state':'preparing','retry_after':2}) as request:
            response=self.client.get(endpoint,headers=self.headers)
            self.assertEqual(response.status_code,202)
            self.assertEqual(response.headers['retry-after'],'2')
            self.assertIn('no-store',response.headers['cache-control'])
            request.assert_called_once_with('a'*64,None)
        with patch.object(self.manager.plots,'request',return_value={'state':'ready','review_curves':{'events':[]}}) as request:
            self.assertEqual(self.client.get(endpoint+'?cycle=460',headers=self.headers).status_code,200)
            request.assert_called_once_with('a'*64,460)
        self.assertEqual(self.client.get(endpoint+'?cycle=invalid',headers=self.headers).status_code,422)
        self.assertEqual(self.client.get(endpoint+'?cycle=10000001',headers=self.headers).status_code,422)
        self.assertEqual(self.client.post(endpoint,headers=self.headers).status_code,405)
        self.assertEqual(self.client.get('/moons/runs/invalid/curves',headers=self.headers).status_code,422)

    def test_input_stream_can_resume_with_verified_identity(self):
        assigned=self.assignment();task=assigned['id'];attempt=assigned['attempt']
        endpoint=self.base+f'/tasks/{task}/inputs/{self.fixture.input}'
        params={'instance':self.instance,'attempt':attempt}
        whole=self.client.get(endpoint,params=params,headers=self.headers)
        self.assertEqual(whole.status_code,200,whole.text[:200])
        self.assertEqual(whole.content,self.fixture.cache.path(self.fixture.input).read_bytes())
        self.assertEqual(int(whole.headers['content-length']),len(whole.content))
        left=self.client.get(endpoint,params=params,headers={**self.headers,'Range':'bytes=0-1023','If-Range':whole.headers['etag']})
        right=self.client.get(endpoint,params=params,headers={**self.headers,'Range':'bytes=1024-','If-Range':whole.headers['etag']})
        self.assertEqual(left.status_code,206)
        self.assertEqual(right.status_code,206)
        self.assertEqual(left.content+right.content,whole.content)
        changed=self.client.get(endpoint,params=params,headers={**self.headers,'Range':'bytes=1024-','If-Range':'"obsolete"'})
        self.assertEqual(changed.status_code,200)
        invalid=self.client.get(endpoint,params=params,headers={**self.headers,'Range':'bytes=99999999-'})
        self.assertEqual(invalid.status_code,416)
        with self.fixture.store.connection() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM cache_pins').fetchone()[0],0)
        self.fixture.store.pause(self.peer,self.instance,sequence=2)
        self.assertEqual(self.client.get(endpoint,params=params,headers=self.headers).status_code,409)

    def test_slow_archive_preparation_keeps_the_task_and_deduplicates_downloads(self):
        assignment=self.assignment();task=assignment['id']
        endpoint=self.base+f'/tasks/{task}/inputs/{self.fixture.input}'
        params={'instance':self.instance,'attempt':assignment['attempt'],'prepare':'async'}
        saved=self.fixture.cache.path(self.fixture.input).read_bytes()
        with self.fixture.store.connection(write=True) as db:
            self.fixture.cache._remove(db,db.execute('SELECT * FROM cache WHERE key=?',(self.fixture.input,)).fetchone())
        started=threading.Event();finish=threading.Event()
        def prepare(cache,product):
            started.set()
            if not finish.wait(10):raise TimeoutError('The HTTP request blocked on archive preparation')
            return cache.install(cache.reserve(self.fixture.input,1024**2),[saved])
        with patch('app.moons.inputs.archive.prepare_product',side_effect=prepare) as fetch:
            try:
                response=self.client.get(endpoint,params=params,headers=self.headers)
                self.assertEqual(response.status_code,202,response.text)
                self.assertEqual(response.headers['retry-after'],'2')
                self.assertTrue(started.wait(1))
                self.assertEqual(self.client.get(endpoint,params=params,headers=self.headers).status_code,202)
                self.assertEqual(fetch.call_count,1)
                self.assertEqual(self.client.get(endpoint,params={**params,'attempt':str(uuid4())},headers=self.headers).status_code,409)
                self.assertEqual(self.fixture.store.assignments(self.peer,self.instance)[0]['attempt'],assignment['attempt'])
            finally:finish.set()
            for _ in range(100):
                response=self.client.get(endpoint,params=params,headers=self.headers)
                if response.status_code!=202:break
                time.sleep(.01)
            self.assertEqual(response.status_code,200,response.text[:100])
            self.assertEqual(response.content,saved)
            self.assertEqual(fetch.call_count,1)
        self.fixture.store.pause(self.peer,self.instance,sequence=2)
        self.assertEqual(self.client.get(endpoint,params=params,headers=self.headers).status_code,409)

    def test_preparation_has_two_slots_and_no_waiting_job_queue(self):
        from app.moons.inputs import Inputs
        inputs=Inputs(self.fixture.cache);finish=threading.Event()
        products=[{**self.fixture.product,'product_key':str(index)*64} for index in range(1,4)]
        def prepare(*_):
            if not finish.wait(10):raise TimeoutError()
            return {'state':'waiting'}
        try:
            with patch('app.moons.inputs.archive.prepare_product',side_effect=prepare):
                for product in products:self.assertEqual(inputs.request(product)['state'],'preparing')
                self.assertEqual(len(inputs.jobs),2)
                self.assertEqual(inputs.request(products[0])['state'],'preparing')
                self.assertEqual(len(inputs.jobs),2)
        finally:
            finish.set();inputs.close()

    def test_authentication_start_pause_and_catalogue(self):
        self.assertEqual(self.client.get('/moons/summary').status_code,401)
        catalog=self.client.get('/moons/targets',headers=self.headers).json()
        self.assertEqual(catalog['total'],0,'Unchecked data must not enter the public catalogue')
        assignment=self.assignment()
        outdated=self.client.post(self.base+'/poll',headers=self.headers,json={
            'action':'heartbeat','instance':self.instance,'sequence':2,'ready':True,'science':'0'*64})
        self.assertEqual(outdated.status_code,409)
        status=self.client.get(self.base,headers=self.headers).json()
        self.assertNotIn('specification',status['assignments'][0])
        old=self.client.post(self.base+'/poll',headers=self.headers,json={
            'action':'pause','instance':self.instance,'sequence':0})
        self.assertEqual(old.status_code,409)
        stop=self.client.post(self.base+'/poll',headers=self.headers,json={
            'action':'pause','instance':self.instance,'sequence':2})
        self.assertEqual(stop.status_code,200)
        self.assertFalse(stop.json()['peer']['active'])
        self.assertEqual(self.fixture.store.task(assignment['id'])['state'],'queued')

    def test_corrupt_checkpoints_cannot_replace_a_valid_saved_cursor(self):
        task=self.assignment()
        endpoint=self.base+f'/tasks/{task["id"]}/checkpoint'
        fence={'instance':self.instance,'attempt':task['attempt'],'revision':1}
        self.assertEqual(self.client.post(endpoint,headers=self.headers,json={**fence,'data':{}}).status_code,422)
        checkpoints=[]
        def stop(value):
            if 'checkpoint' in value:
                checkpoints.append(value['checkpoint']);raise InterruptedError()
        with self.assertRaises(InterruptedError):
            run(task['specification'],{self.fixture.input:self.fixture.cache.path(self.fixture.input)},{},emit=stop)
        response=self.client.post(endpoint,headers=self.headers,json={**fence,'data':checkpoints[-1]})
        self.assertEqual(response.status_code,200,response.text)
        corrupted={**checkpoints[-1],'task':'0'*64}
        self.assertEqual(self.client.post(endpoint,headers=self.headers,json={**fence,'revision':2,'data':corrupted}).status_code,422)
        self.assertEqual(self.fixture.store.assignments(self.peer,self.instance)[0]['checkpoint']['revision'],1)

    def test_completed_runs_link_to_evidence_without_exposing_contributors(self):
        task=self.assignment();result,_=self.fixture.execute(task,self.peer,self.instance)
        self.manager.publish(task['id'],self.peer,self.instance,task['attempt'],result)
        status=self.client.get(self.base,headers=self.headers).json()
        self.assertEqual(status['peer']['submitted'],1)
        self.assertEqual(len(status['recent']),1)
        other=self.client.get('/moons/contribute/'+self.fixture.peers[1][0],headers=self.headers).json()
        self.assertEqual(other['recent'],[])
        page=self.client.get('/moons/runs',headers=self.headers).json()
        self.assertEqual(page['total'],1)
        self.assertEqual(page['runs'][0]['id'],task['id'])
        self.assertEqual(page['runs'][0]['target'],self.fixture.target['id'])
        catalog=self.client.get('/moons/targets',headers=self.headers).json()
        self.assertEqual(catalog['total'],1)
        self.assertGreaterEqual(catalog['targets'][0]['eligibility']['usable_transits'],10)
        self.assertNotIn('peer',page['runs'][0])
        self.assertNotIn('payload',page['runs'][0])
        self.assertEqual(self.client.get('/moons/runs?search=missing',headers=self.headers).json()['total'],0)


if __name__=='__main__':
    unittest.main(verbosity=2)
