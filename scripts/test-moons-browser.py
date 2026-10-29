"""Actual Chromium/Pyodide science parity and streamed task execution."""
import asyncio
import hashlib
import http.server
import importlib.util
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlparse,parse_qs

import numpy as np
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('workflow_fixture',Path(__file__).with_name('test-moons-workflow.py'))
fixture_module=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture_module)
from app.moons.engine import run
from app.moons.model import planet_flux,moon_flux


async def main():
    fixture=fixture_module.Workflow();fixture.setUp()
    peer,instance=fixture.peers[0]
    assignment=fixture.manager.claim(peer,instance)
    bootstrap=json.loads((ROOT/'public/browser/moons-bootstrap.json').read_text())
    # Other local work may rebuild content-addressed assets during this test.
    # Serve the captured worker/manifest pair for the lifetime of this browser.
    worker_source=(ROOT/'public'/bootstrap['worker'].lstrip('/')).read_bytes()
    manifest_url=json.loads(worker_source.decode().splitlines()[0].split('=',1)[1].strip().rstrip(';'))
    pinned={bootstrap['worker']:(worker_source,'text/javascript'),
            manifest_url:((ROOT/'public'/manifest_url.lstrip('/')).read_bytes(),'application/json'),
            '/browser/moons-python.zip':((ROOT/'public/browser/moons-python.zip').read_bytes(),'application/zip')}
    expected=run(assignment['specification'],{fixture.input:fixture.cache.path(fixture.input)},{})
    def checkpoint_on_native(assignment,context):
        saved=[]
        def pause(value):
            if 'checkpoint' in value:
                saved.append(value['checkpoint']);raise InterruptedError('Transfer work to the browser')
        try:run(assignment['specification'],{fixture.input:fixture.cache.path(fixture.input)},context,emit=pause)
        except InterruptedError:pass
        assert saved
        fixture.store.checkpoint(assignment['id'],peer,instance,assignment['attempt'],revision=1,data=saved[-1])
        return fixture.store.assignments(peer,instance)[0]
    assignment=checkpoint_on_native(assignment,{})
    errors=[];requests=[];interrupted_inputs=[];range_resumes=[];archive_waits=[]
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs):super().__init__(*args,directory=str(ROOT/'public'),**kwargs)
        def log_message(self,*_args):pass
        def reply(self,value,content_type='application/json',headers=None,status=200):
            data=value if isinstance(value,bytes) else json.dumps(value).encode()
            self.send_response(status);self.send_header('Content-Type',content_type)
            self.send_header('Content-Length',str(len(data)))
            for key,value in (headers or {}).items():self.send_header(key,value)
            self.end_headers()
            try:self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):pass
        def do_GET(self):
            url=urlparse(self.path);requests.append(url.path)
            if url.path in pinned:
                data,kind=pinned[url.path];return self.reply(data,content_type=kind)
            if url.path=='/':return self.reply(b'<!doctype html><title>Moons browser validation</title><p>Local isolated scientific validation.</p>',content_type='text/html')
            if url.path=='/test-worker.js':
                source=f"importScripts({json.dumps(bootstrap['worker'])});\n"+'''
const actual = self.onmessage;
self.onmessage = async event => {
  if (event.data.action !== 'test-evaluate') return actual(event);
  try { self.postMessage({event:'evaluated', value:python.runPython(event.data.code)}); }
  catch(error) { self.postMessage({event:'error',message:String(error)}); }
};
'''
                return self.reply(source.encode(),content_type='text/javascript')
            if url.path.startswith('/api/browser/runtime/0.26.4/'):
                name=url.path.rsplit('/',1)[-1]
                asset=ROOT/'public/browser/pyodide/0.26.4'/(name+'.br')
                if not asset.is_file():return self.reply({'error':'Missing runtime'},status=404)
                return self.reply(asset.read_bytes(),content_type='text/javascript' if name.endswith('.js') else 'application/wasm' if name.endswith('.wasm') else 'application/octet-stream',headers={'Content-Encoding':'br'})
            if url.path.startswith('/api/moons/contribute/tasks/'):
                parts=url.path.split('/');task,kind,identifier=parts[-3:];query=parse_qs(url.query)
                try:
                    if kind=='context':return self.reply(fixture.manager.context(task,peer,query['instance'][0],query['attempt'][0],identifier))
                    assert query.get('prepare')==['async']
                    if len(archive_waits)<2:
                        archive_waits.append(identifier)
                        return self.reply({'state':'preparing','retry_after':1},status=202,headers={'Retry-After':'1'})
                    fixture.manager.input(task,peer,query['instance'][0],query['attempt'][0],identifier)
                    data=fixture.cache.path(identifier).read_bytes();checksum=hashlib.sha256(data).hexdigest()
                    headers={'ETag':'"'+checksum+'"','X-Moons-SHA256':checksum}
                    requested=self.headers.get('Range')
                    if requested:
                        offset=int(requested.removeprefix('bytes=').removesuffix('-'))
                        assert self.headers.get('If-Range')=='"'+checksum+'"'
                        range_resumes.append(offset)
                        return self.reply(data[offset:],content_type='application/octet-stream',status=206,
                            headers={**headers,'Content-Range':f'bytes {offset}-{len(data)-1}/{len(data)}'})
                    if not interrupted_inputs:
                        interrupted_inputs.append(identifier)
                        self.send_response(200);self.send_header('Content-Type','application/octet-stream')
                        self.send_header('Content-Length',str(len(data)))
                        for name,value in headers.items():self.send_header(name,value)
                        self.end_headers();self.wfile.write(data[:len(data)//2]);self.wfile.flush()
                        time.sleep(.4)  # Let Chromium deliver the first chunk before the socket closes.
                        self.close_connection=True
                        return
                    return self.reply(data,content_type='application/octet-stream',headers={'ETag':'"'+checksum+'"','X-Moons-SHA256':checksum})
                except Exception as error:return self.reply({'error':str(error)},status=409)
            return super().do_GET()
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    stopped=threading.Event()
    def heartbeat():
        sequence=1
        while not stopped.wait(5):
            try:fixture.store.heartbeat(peer,instance,sequence=sequence,work=[{'id':assignment['id'],'attempt':assignment['attempt']}])
            except Exception:pass
            sequence+=1
    threading.Thread(target=heartbeat,daemon=True).start()
    report={}
    try:
        async with async_playwright() as playwright:
            browser=await playwright.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
            page=await browser.new_page();page.on('pageerror',lambda error:errors.append(str(error)))
            await page.goto(f'http://127.0.0.1:{server.server_port}')
            await page.evaluate("""() => { window.events=[]; window.runner=new Worker('/test-worker.js'); runner.onmessage=event=>events.push(event.data); runner.onerror=event=>events.push({event:'error',message:event.message}); runner.postMessage({action:'initialize'}); }""")
            await page.wait_for_function("events.some(e=>e.event==='ready'||e.event==='error')",timeout=180000)
            status=await page.evaluate('events');assert not [e for e in status if e['event']=='error'],status
            assert next(e['science'] for e in status if e['event']=='ready')==fixture.manager.science
            assert {'tools','python','libraries','code','verify'}.issubset({e.get('stage') for e in status}), status
            assert any(e.get('unit')=='libraries' and e.get('total')==3 for e in status),status
            print('Actual Chromium loaded the pinned portable Moons source',flush=True)
            planet=fixture_module.fixture.PLANET;moon=fixture_module.fixture.MOON
            times=np.linspace(99.8,100.2,601)
            native=moon_flux(times,planet,moon,120)
            code='import json,numpy as np\nfrom app.moons.model import moon_flux\njson.dumps(moon_flux(np.linspace(99.8,100.2,601),'+repr(planet)+','+repr(moon)+',120).tolist())'
            await page.evaluate('(code)=>runner.postMessage({action:"test-evaluate",code})',code)
            await page.wait_for_function("events.some(e=>e.event==='evaluated'||e.event==='error')",timeout=60000)
            events=await page.evaluate('events');assert not [e for e in events if e['event']=='error'],events
            wasm=np.asarray(json.loads(next(e['value'] for e in events if e['event']=='evaluated')))
            difference=float(np.max(np.abs(wasm-native)));assert difference<2e-10,difference
            report['maximum_model_difference_ppm']=difference*1e6
            start=time.perf_counter()
            await page.evaluate('(message)=>runner.postMessage(message)',{'action':'run','assignment':assignment,'instance':instance})
            await page.wait_for_function("events.some(e=>e.event==='result'||e.event==='error')",timeout=240000)
            events=await page.evaluate('events');assert not [e for e in events if e['event']=='error'],events
            actual=next(e['result'] for e in events if e['event']=='result')
            assert actual['execution']['resumed']
            receipt=fixture.manager.publish(assignment['id'],peer,instance,assignment['attempt'],actual)
            assert receipt['accepted']
            a=np.asarray([e['midpoint_btjd'] for e in actual['measurement']['events']])
            b=np.asarray([e['midpoint_btjd'] for e in expected['measurement']['events']])
            deviation=float(np.max(np.abs(a-b))*86400);assert deviation<1.,deviation
            assert range_resumes and range_resumes[0]>0,range_resumes
            assert len(archive_waits)==2
            assert len([event for event in events if event['event']=='ready'])==1,'Archive waits must not reload the scientific runtime'
            assert any(event.get('message','').startswith('Waiting for archive light curve') for event in events)
            report.update(measurement_seconds=time.perf_counter()-start,maximum_midpoint_difference_seconds=deviation,
                events=len(a),accepted_by_coordinator=True,scientific_source=fixture.manager.science,
                streamed_inputs=len([url for url in requests if '/inputs/' in url]),page_errors=errors,
                partial_transfer_resumed_at_bytes=range_resumes,archive_wait_responses=len(archive_waits),runtime_initializations=1)
            print('Browser resumed native measurement checkpoint and published its result',flush=True)
            assignment=fixture.manager.claim(peer,instance)
            assert assignment['specification']['stage']=='diagnostics'
            context={parent:fixture.store.result(parent) for parent in assignment['specification']['dependencies']}
            expected_diagnostics=run(assignment['specification'],{fixture.input:fixture.cache.path(fixture.input)},context)
            await page.evaluate('events=[]')
            await page.evaluate('(message)=>runner.postMessage(message)',{'action':'run','assignment':assignment,'instance':instance})
            await page.wait_for_function("events.some(e=>e.event==='result'||e.event==='error')",timeout=240000)
            events=await page.evaluate('events');assert not [e for e in events if e['event']=='error'],events
            actual_diagnostics=next(e['result'] for e in events if e['event']=='result')
            for name in ('timing','duration','depth'):
                native=np.asarray(expected_diagnostics['indicators'][name]['spectrum'])
                wasm=np.asarray(actual_diagnostics['indicators'][name]['spectrum'])
                assert np.allclose(native,wasm,rtol=2e-6,atol=.001),name
            assert actual_diagnostics['origami']['state']==expected_diagnostics['origami']['state']
            if expected_diagnostics['origami']['scan']:
                assert np.allclose(actual_diagnostics['origami']['scan'],expected_diagnostics['origami']['scan'],rtol=2e-6,atol=.001)
            assert fixture.manager.publish(assignment['id'],peer,instance,assignment['attempt'],actual_diagnostics)['accepted']
            report['complementary_search_native_browser_parity']=True
            print('Browser period searches and Transit Origami match native results',flush=True)
            assignment=fixture.manager.claim(peer,instance)
            assert assignment['specification']['stage']=='joint'
            context={parent:fixture.store.result(parent) for parent in assignment['specification']['dependencies']}
            expected_joint=run(assignment['specification'],{fixture.input:fixture.cache.path(fixture.input)},context)
            assignment=checkpoint_on_native(assignment,context)
            await page.evaluate('events=[]')
            start=time.perf_counter()
            await page.evaluate('(message)=>runner.postMessage(message)',{'action':'run','assignment':assignment,'instance':instance})
            await page.wait_for_function("events.some(e=>e.event==='result'||e.event==='error')",timeout=240000)
            events=await page.evaluate('events');assert not [e for e in events if e['event']=='error'],events
            actual_joint=next(e['result'] for e in events if e['event']=='result')
            assert actual_joint['execution']['resumed']
            receipt=fixture.manager.publish(assignment['id'],peer,instance,assignment['attempt'],actual_joint)
            assert receipt['accepted']
            difference=abs(actual_joint['fit']['chi2']-expected_joint['fit']['chi2'])
            assert difference<.05,difference
            # A matching best fit alone can hide a rounded/randomized RNG state.
            # Compare the entire continuation, including unelected proposals.
            actual_state=actual_joint['continuation']['search'];expected_state=expected_joint['continuation']['search']
            assert actual_state['rng']==expected_state['rng']
            population_difference=float(np.max(np.abs(np.asarray(actual_state['population'])-np.asarray(expected_state['population']))))
            assert population_difference<1e-10,population_difference
            report.update(joint_seconds=time.perf_counter()-start,joint_chi2_difference=difference,
                native_to_browser_checkpoint_recovery=True,joint_evaluations=actual_joint['fit']['evaluations'],
                maximum_continued_population_difference=population_difference,random_state_identical=True)
            assert not errors,errors
            await page.evaluate('runner.terminate()');await browser.close()
        output=ROOT/'runtime/moons-validation/browser-science.json';output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2),flush=True)
    finally:
        stopped.set();server.shutdown();server.server_close();fixture.doCleanups()


if __name__=='__main__':asyncio.run(main())
