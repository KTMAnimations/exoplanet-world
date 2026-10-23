"""Exercise real Web Locks, IndexedDB and workers in concurrent Chromium tabs.

Science replies are stubbed: this test checks ownership and cancellation, not fits.
All HTTP requests stay inside a synthetic origin; no account data is touched.
"""
import asyncio
import subprocess
from pathlib import Path
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = subprocess.check_output([
    "node", "--input-type=module", "-e",
    "import {build} from 'esbuild'; const r=await build({stdin:{contents:"
    "\"export * from './services/browser_runner/client';"
    " export {useBrowserWorkspace,BrowserObservationWorkspace} from './src/components/browser-observation-workspace';"
    " export {createElement} from 'react';export {createRoot} from 'react-dom/client';\","
    "resolveDir:process.cwd(),loader:'tsx'},"
    "bundle:true,write:false,format:'iife',globalName:'Audit',platform:'browser'});"
    "process.stdout.write(r.outputFiles[0].text);",
], cwd=ROOT).decode()
ORIGIN = "http://localhost:38991"
WORKER = """
onmessage=({data:r})=>{
  if(r.command==='reduce') { setInterval(()=>postMessage({event:'progress',progress:30,message:'Test computation'}),100); return; }
  let result={};
  if(r.command==='inspect') result={metadata:{target:'Test',frame_count:45},sourceSha256:'a'.repeat(64),pixelScale:1.1};
  if(r.command==='snapshot') result=new Uint8Array([1,2,3]);
  postMessage({id:r.id,result});
};
"""

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
        context = await browser.new_context()
        errors = []
        async def route(route):
            path = route.request.url.removeprefix(ORIGIN)
            if path == '/audit': return await route.fulfill(content_type='text/html', body='<title>Workspace lock test</title>')
            if path == '/client.js': return await route.fulfill(content_type='text/javascript', body=BUNDLE)
            if path == '/browser/bootstrap.json': return await route.fulfill(json={'worker':'/browser/worker-0123456789abcdef.js'})
            if path.startswith('/browser/worker-'): return await route.fulfill(content_type='text/javascript', body=WORKER)
            if path.startswith('/api/browser/'): return await route.fulfill(json={})
            raise AssertionError('Unexpected network request: ' + path)
        await context.route('**/*', route)
        async def tab():
            page = await context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.goto(ORIGIN + '/audit')
            await page.add_script_tag(url=ORIGIN + '/client.js')
            await page.evaluate("window.user={id:'test-owner',observerCode:'TEST'}")
            return page
        try:
            a, b, c = await tab(), await tab(), await tab()
            ids = await a.evaluate("""async()=>{
              const ids=[];for(let i=0;i<2;i++)ids.push((await Audit.stageBrowserUpload(user,new File(['input'],'input.txt'))).id);
              return ids;
            }""")
            async def start(page, id):
                await page.evaluate("""async id=>{
                  window.w=new Audit.BrowserWorkspace(user,id);await w.initialize();
                  const job=await w.importObservation(id);w.startStaged(job);
                }""", id)
                await page.wait_for_function("[...w.jobs.values()][0]?.state==='ready'")
                await page.evaluate("async()=>await w.run([...w.jobs.values()][0],{})")
                await page.wait_for_function("[...w.jobs.values()][0]?.progress===30")
            await asyncio.gather(start(a, ids[0]), start(b, ids[1]))
            assert await a.evaluate("[...w.jobs.values()].map(j=>j.state)") == ['running']
            assert await b.evaluate("[...w.jobs.keys()]") == [ids[1]]
            assert await a.evaluate('w.deviceId') == await b.evaluate('w.deviceId')
            print('PASS: two tabs compute different observations with isolated workers and one device identity', flush=True)
            duplicate = await c.evaluate("""async id=>{
              const duplicate=new Audit.BrowserWorkspace(user,id);
              try{await duplicate.initialize({waitForLock:false});return 'unexpected success';}catch(e){return e.message;}finally{duplicate.dispose();}
            }""", ids[0])
            assert 'This observation is already open' in duplicate, duplicate
            assert await a.evaluate("[...w.jobs.values()][0].state") == 'running'
            print('PASS: duplicate observation is blocked without changing either active run', flush=True)
            assert await c.evaluate('(id)=>Audit.requestBrowserStop(user.id,id)', ids[1])
            assert await b.evaluate("[...w.jobs.values()][0].state") == 'cancelled'
            assert await a.evaluate("[...w.jobs.values()][0].state") == 'running'
            persisted = await c.evaluate('async()=> (await Audit.savedBrowserJobs(user.id)).map(j=>[j.id,j.state])')
            assert dict(persisted) == {ids[0]: 'running', ids[1]: 'cancelled'}, persisted
            print('PASS: cross-tab Stop affects only its observation; other persisted run remains running', flush=True)
            await c.evaluate("""id=>{
              const container=document.createElement('div');document.body.append(container);
              window.root=Audit.createRoot(container);
              root.render(Audit.createElement(function Harness(){
                window.hook=Audit.useBrowserWorkspace(user);
                return Audit.createElement(Audit.BrowserObservationWorkspace,{
                  workspace:hook.workspace,job:hook.jobs.find(j=>j.id===id),error:hook.error,
                  openingMessage:hook.openingMessage,onRetry:()=>hook.open(id),onSynced:()=>{},
                  renderStage:()=>Audit.createElement('p',null,'Observation restored')});
              }));
            }""", ids[0])
            await c.wait_for_function('window.hook')
            await c.evaluate("""id=>{
              window.opening=hook.open(id).then(()=>{window.opened=true;},e=>{window.openError=e.message;});
            }""", ids[0])
            await c.wait_for_function('hook.error || hook.openingMessage?.includes("Waiting")')
            assert not await c.evaluate('hook.error'), await c.evaluate('hook.error')
            assert not await c.evaluate('Boolean(window.opened || window.openError)')
            assert 'Waiting' in await c.locator('.single-task').inner_text()
            assert await a.evaluate("[...w.jobs.values()][0].state") == 'running'
            await c.evaluate('(id)=>hook.stop(id)', ids[0])
            assert await a.evaluate("[...w.jobs.values()][0].state") == 'cancelled'
            assert not await c.evaluate('Boolean(window.opened || window.openError)')
            await a.evaluate('async id=>{await w.fetch(`/api/jobs/${id}/retry`,{method:"POST"});}', ids[0])
            await a.wait_for_function("[...w.jobs.values()][0].state==='ready'")
            await a.evaluate('async()=>{await w.run([...w.jobs.values()][0],{});}')
            await a.wait_for_function("[...w.jobs.values()][0].state==='running'")
            print('PASS: Stop from a waiting tab reaches the owner without waiting for its lock', flush=True)
            await a.close()
            await c.wait_for_function('window.opened')
            await c.wait_for_function('document.body.textContent.includes("Observation restored")')
            assert await c.evaluate('(id)=>hook.workspace.jobs.get(id).message', ids[0]) == 'Browser run interrupted'
            assert not await c.evaluate('hook.error')
            assert await b.evaluate("[...w.jobs.values()][0].state") == 'cancelled'
            await c.evaluate('root.unmount()')
            print('PASS: waiting tab opens automatically when the computing tab closes, preserving its saved observation', flush=True)

            # Closing an opening workspace must remove its queued request too.
            await c.evaluate("""id=>{
              window.waiting=new Audit.BrowserWorkspace(user,id);
              window.pendingOpen=waiting.initialize().catch(e=>{window.waitError=e.message;});
            }""", ids[1])
            await c.wait_for_function('waiting.message.includes("Waiting")')
            await c.evaluate('waiting.dispose()')
            await c.wait_for_function('window.waitError')
            locks = await c.evaluate('async()=> (await navigator.locks.query())')
            assert not locks['pending'], locks
            assert await b.evaluate("[...w.jobs.values()][0].state") == 'cancelled'
            print('PASS: disposing a waiting workspace cancels its lock request without affecting the owner', flush=True)
            await b.evaluate('w.dispose()')
            # A pre-update tab owns the old exclusive account gate. Never steal it.
            await b.evaluate("""()=>new Promise(resolve=>{
              navigator.locks.request('exoplanet-browser:test-owner',async()=>{
                await new Promise(release=>{window.releaseOld=release;resolve();});
              });
            })""")
            legacy = await c.evaluate("""async id=>{
              const next=new Audit.BrowserWorkspace(user,id);
              try{await next.initialize({waitForLock:false});return 'unexpected success';}catch(e){return e.message;}finally{next.dispose();}
            }""", ids[1])
            assert 'older browser workspace' in legacy, legacy
            await b.evaluate('releaseOld()')
            await c.evaluate('async id=>{window.w=new Audit.BrowserWorkspace(user,id);await w.initialize();w.dispose();}', ids[1])
            held = await c.evaluate('async()=> (await navigator.locks.query()).held')
            assert not held, held
            await c.evaluate("""()=>{
              const container=document.createElement('div');document.body.append(container);
              window.root=Audit.createRoot(container);
              root.render(Audit.createElement(function Harness(){window.hook=Audit.useBrowserWorkspace(user);return null;}));
            }""")
            await c.wait_for_function('window.hook')
            for id in ids:
                await c.evaluate('async id=>{await hook.open(id);}', id)
                await c.wait_for_function('(id)=>hook.workspace?.observationId===id', arg=id)
                await c.evaluate('async id=>{await hook.workspace.fetch(`/api/jobs/${id}/retry`,{method:"POST"});}', id)
                await c.wait_for_function('(id)=>hook.jobs.find(j=>j.id===id)?.state==="ready"', arg=id)
                await c.evaluate('async id=>{await hook.workspace.run(hook.workspace.jobs.get(id),{});}', id)
            await c.wait_for_function('hook.jobs.length===2 && hook.jobs.every(j=>j.state==="running")')
            await c.evaluate('(id)=>hook.stop(id)', ids[1])
            assert await c.evaluate('(id)=>hook.jobs.find(j=>j.id===id).state', ids[0]) == 'running'
            await c.evaluate('(id)=>hook.open(id)', ids[0])
            await c.wait_for_function('(id)=>hook.workspace?.observationId===id', arg=ids[0])
            assert await c.evaluate('(id)=>hook.jobs.find(j=>j.id===id).state', ids[0]) == 'running'
            await c.evaluate('(id)=>hook.stop(id)', ids[0])
            await c.evaluate('root.unmount()')
            assert not await c.evaluate('async()=> (await navigator.locks.query()).held')
            print('PASS: dashboard navigation keeps independent workers; Stop and reopen select the correct observation', flush=True)
            restored = await c.evaluate("""async()=>{
              const staged=await Audit.stageBrowserUpload(user,new File(['completed input'],'completed.txt'));
              const quality={radius_ratio:.12,radius_ratio_uncertainty:.02,residual_scatter_percent:1.09,
                transit_depth_percent:1.44,transit_depth_uncertainty_percent:.48,comparison_star:'#2'};
              const legacy={...staged,state:'succeeded',pendingInspection:false,registered:true,synced:true,quality};
              const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',3);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
              await new Promise((resolve,reject)=>{const t=db.transaction('observation-state','readwrite');
                t.objectStore('observation-state').put({id:staged.id,userId:user.id,job:legacy});t.oncomplete=resolve;t.onerror=()=>reject(t.error);});
              db.close();
              const listed=(await Audit.savedBrowserJobs(user.id)).find(j=>j.id===staged.id);
              const workspace=new Audit.BrowserWorkspace(user,staged.id);
              try{await workspace.initialize();return {listed:listed.quality,opened:workspace.jobs.get(staged.id).quality};}
              finally{workspace.dispose();}
            }""")
            expected = {'radiusRatio': .12, 'radiusRatioUncertainty': .02, 'residualScatterPercent': 1.09,
                        'transitDepthPercent': 1.44, 'transitDepthUncertaintyPercent': .48, 'comparisonStar': '#2'}
            assert restored == {'listed': expected, 'opened': expected}, restored
            print('PASS: completed legacy browser results recover every metric from real IndexedDB without recomputation', flush=True)
            assert not errors, errors
            print('PASS: legacy runs remain protected; failed opens and disposal leave no leaked locks', flush=True)
        finally:
            await browser.close()

asyncio.run(main())
