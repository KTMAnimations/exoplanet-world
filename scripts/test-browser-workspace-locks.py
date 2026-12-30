"""web locks and workers across tabs"""
import asyncio
import hashlib
import io
import subprocess
import zipfile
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
    "bundle:true,write:false,format:'iife',globalName:'Audit',platform:'browser',"
    "alias:{'next/link':process.cwd()+'/services/local_runner/link-shim.tsx'}});"
    "process.stdout.write(r.outputFiles[0].text);",
], cwd=ROOT).decode()
ORIGIN = "http://localhost:38991"
WORKER = """
onmessage=({data:r})=>{
  if(r.command==='reduce') { setInterval(()=>postMessage({event:'progress',progress:30,message:'Test computation'}),100); return; }
  let result={};
  if(r.command==='mount') self.sourceSha=r.expectedSha256;
  if(r.command==='inspect') result={metadata:{target:'Test',frame_count:45},sourceSha256:self.sourceSha||'a'.repeat(64),pixelScale:1.1};
  if(r.command==='snapshot') result=new Uint8Array([1,2,3]);
  postMessage({id:r.id,result});
};
"""

async def archive_recovery(page):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('science/frame.FITS', b'SIMPLE  =                    T')
    original = data.getvalue()
    result = await page.evaluate("""async ([bytes,checksum])=>{
      const id=crypto.randomUUID(),name='MicroObservatory-night.zip',original=new File([new Uint8Array(bytes)],name);
      const staged=await Audit.stageBrowserUpload(user,original,{id,receipt:'previous'});
      let workspace=new Audit.BrowserWorkspace(user,id);
      await workspace.initialize();
      const job=workspace.jobs.get(id),source=workspace.sources.get(id);
      const local=await (await navigator.storage.getDirectory()).getDirectoryHandle('exoplanet-local-v1');
      const folder=await (await local.getDirectoryHandle(source.key)).getDirectoryHandle('sources');
      Object.assign(job,{registered:true,checksumSha256:'a'.repeat(64),pixelScale:2.3,pixelScaleSource:'manual',target:'Original target'});
      workspace.snapshots.set(id,new Blob(['saved review']));
      await folder.removeEntry(source.file);
      await workspace.inspect(job);
      if(job.state!=='failed'||!job.sourceUnavailable||job.progress!==1)throw Error('Missing original went unrecognised');
      const requests=[];
      workspace.network=async(path,init)=>{
        requests.push([path,init.method]);
        const body=JSON.parse(init.body);
        if(body.execution!=='restore-archive'||body.workspace||body.attempt!==staged.attempt)throw Error('Unexpected handoff');
        return Response.json({job:{id,sourceName:name,state:'queued',progress:0}});
      };
      await workspace.recoverArchive(id,job.attempt);
      workspace.dispose();
      //keep a previous copy through rollback
      const old=await folder.getFileHandle(source.file,{create:true}),writer=await old.createWritable();
      await writer.write('previous bytes');await writer.close();
      await Audit.releaseSubmittedOriginals(user.id,[{id,state:'ready'}]);
      workspace=new Audit.BrowserWorkspace(user,id);
      await workspace.initialize();
      let mode='wrong';
      workspace.network=async(path,init)=>{
        if(path.includes('/browser-source')){
          if(path.includes('cached=')||path.includes('metadata='))throw Error('Used a missing original');
          return new Response(original,{headers:{'Content-Type':'application/zip','X-Observation-Name':name,
            'X-Observation-Size':String(original.size),'X-Browser-Source-Receipt':'fresh',
            'X-Browser-Source-Sha256':mode==='wrong'?'b'.repeat(64):checksum}});
        }
        if(path.endsWith('/execution'))return Response.json({busy:false,workspace:{version:1}});
        return Response.json({});
      };
      const db=await new Promise((resolve,reject)=>{
        const request=indexedDB.open('exoplanet-browser-workspace');
        request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);
      });
      const read=store=>new Promise((resolve,reject)=>{
        const request=db.transaction(store).objectStore(store).get(id);
        request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);
      });
      const errors=[];
      const put=IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put=function(row,...args){
        if(mode==='quota'&&row.id===id&&this.name==='observation-state')throw new DOMException('Storage full','QuotaExceededError');
        const request=put.call(this,row,...args);
        if(mode==='abort'&&row.id===id&&this.name==='observation-state')this.transaction.abort();
        return request;
      };
      for(mode of ['wrong','abort','quota']){
        try{await workspace.importObservation(id);}catch(error){errors.push(error.message);}
        const record=await read('observations'),state=await read('observation-state'),keys=[];
        for await(const key of folder.keys())keys.push(key);
        if(record.source.file!==source.file||!state.job.restoringArchive||await state.snapshot.text()!=='saved review'
          ||keys.length!==1||await (await old.getFile()).text()!=='previous bytes')throw Error('A failed replacement changed the saved original');
      }
      IDBObjectStore.prototype.put=put;
      mode='ok';
      const restored=await workspace.importObservation(id);
      const record=await read('observations'),state=await read('observation-state');
      if(record.source.file===source.file||record.source.sha256!==checksum||state.job.checksumSha256!==checksum
        ||record.job.attempt!==staged.attempt||state.job.recoveryKey!==staged.recoveryKey
        ||await state.snapshot.text()!=='saved review'||restored.handoff||restored.serverMode||restored.sourceUnavailable)
        throw Error('Restoration changed the saved workspace');
      await workspace.inspect(restored);
      await workspace.registering.get(id);
      workspace.dispose();db.close();
      return {errors,requests,state:restored.state,scale:restored.pixelScale,target:restored.target};
    }""", [list(original), hashlib.sha256(original).hexdigest()])
    assert len(result['errors']) == 3 and 'integrity' in result['errors'][0] and all('preserved' in error for error in result['errors'][1:]), result
    assert len(result['requests']) == 1 and result['requests'][0][1] == 'POST', result
    assert result['state'] == 'ready' and result['scale'] == 2.3 and result['target'] == 'Original target', result
    print('PASS: missing OPFS archive recovery preserves previous bytes, attempt, review and manual scale across interrupted IndexedDB replacement', flush=True)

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
            if path.startswith('/api/jobs/') and path.split('?')[0].endswith('/browser-source'):
                return await route.fulfill(status=413, json={'error': "This sequence contains 1.4 GiB of input files, exceeding the browser's 768 MiB limit."})
            raise AssertionError('Unexpected network request: ' + path)
        await context.route('**/*', route)
        async def tab(target_context=None):
            page = await (target_context or context).new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.goto(ORIGIN + '/audit')
            await page.add_script_tag(url=ORIGIN + '/client.js')
            await page.evaluate("window.user={id:'test-owner',observerCode:'TEST'}")
            return page
        try:
            storage_context = await browser.new_context()
            await storage_context.route('**/*', route)
            old_storage = await tab(storage_context)
            await old_storage.evaluate("""()=>new Promise((resolve,reject)=>{
              const request=indexedDB.open('exoplanet-browser-workspace',2);
              request.onupgradeneeded=()=>{const store=request.result.createObjectStore('observations',{keyPath:'id'});store.createIndex('userId','userId');};
              request.onsuccess=()=>{window.oldDatabase=request.result;oldDatabase.onversionchange=()=>{window.upgradeRequested=true;};resolve();};
              request.onerror=()=>reject(request.error);
            })""")
            new_storage = await tab(storage_context)
            await new_storage.evaluate("""()=>{
              window.staging=Audit.stageBrowserUpload(user,new File(['input'],'input.txt'))
                .then(job=>{window.staged=job;},error=>{window.storageError=error.message;});
            }""")
            await old_storage.wait_for_function('window.upgradeRequested')
            assert not await new_storage.evaluate('window.storageError')
            await old_storage.close()
            await new_storage.wait_for_function('window.staged')
            assert not await new_storage.evaluate('window.storageError')
            await storage_context.close()
            print('PASS: a blocked storage upgrade resumes automatically after the older tab closes', flush=True)
            recovery_context = await browser.new_context()
            await recovery_context.route('**/*', route)
            await archive_recovery(await tab(recovery_context))
            await recovery_context.close()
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
            await a.evaluate("""()=>{
              const readAll=IDBIndex.prototype.getAll;
              window.fullLists=0;
              IDBIndex.prototype.getAll=function(...args){
                if(this.objectStore.name==='observations') window.fullLists++;
                return readAll.apply(this,args)
              };
            }""")
            await asyncio.gather(start(a, ids[0]), start(b, ids[1]))
            assert await a.evaluate("window.fullLists") == 0, "Opening a job must use its generation-aware key"
            assert await a.evaluate("async id=>(await Audit.savedBrowserJobs(user.id,id)).map(j=>j.id)", ids[1]) == [ids[1]]
            assert await a.evaluate("async id=>await Audit.savedBrowserJobs('wrong-account',id)", ids[1]) == []
            assert await a.evaluate("window.fullLists") == 0, "A peer's checkpoint must not reload the whole inventory"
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
                  jobId:id,waitingForLock:hook.waitingForLock,openingMessage:hook.openingMessage,onRetry:()=>hook.open(id),onSynced:()=>{},
                  renderStage:()=>Audit.createElement('p',null,'Observation restored')});
              }));
            }""", ids[0])
            await c.wait_for_function('window.hook && hook.jobs.length===2')
            assert await c.evaluate("hook.jobs.every(job=>!job.controlledHere)"), "Stored copies cannot publish progress"
            await c.evaluate("""id=>{
              window.opening=hook.open(id).then(()=>{window.opened=true;},e=>{window.openError=e.message;});
            }""", ids[0])
            await c.wait_for_function('hook.error || hook.waitingForLock')
            assert not await c.evaluate('hook.error'), await c.evaluate('hook.error')
            assert not await c.evaluate('Boolean(window.opened || window.openError)')
            assert 'open in another tab' in await c.locator('.single-task').inner_text()
            await c.add_style_tag(content=(ROOT / 'src/app/globals.css').read_text())
            await c.set_viewport_size({'width': 320, 'height': 780})
            await c.evaluate("""()=>{
              const note=document.createElement('p');note.role='alert';note.id='long-error';
              note.textContent='Frame unavailable: '+('long_filename_'.repeat(25))+'.fits';
              document.querySelector('.single-task').append(note);
            }""")
            assert await c.evaluate('document.documentElement.scrollWidth <= innerWidth')
            await c.locator('#long-error').evaluate('(element)=>element.remove()')
            print('PASS: waiting messages and long FITS filenames fit a 320px viewport', flush=True)
            assert await a.evaluate("[...w.jobs.values()][0].state") == 'running'
            await c.evaluate('(id)=>hook.stop(id)', ids[0])
            assert await a.evaluate("[...w.jobs.values()][0].state") == 'cancelled'
            await c.wait_for_function("id=>hook.jobs.find(job=>job.id===id)?.state==='cancelled'", arg=ids[0])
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

            #closing workspace removes queued request
            await c.evaluate("""id=>{
              window.waiting=new Audit.BrowserWorkspace(user,id);
              window.pendingOpen=waiting.initialize().catch(e=>{window.waitError=e.message;});
            }""", ids[1])
            await c.wait_for_function('waiting.waitingForLock')
            await c.evaluate('waiting.dispose()')
            await c.wait_for_function('window.waitError')
            locks = await c.evaluate('async()=> (await navigator.locks.query())')
            assert not locks['pending'], locks
            assert await b.evaluate("[...w.jobs.values()][0].state") == 'cancelled'
            print('PASS: disposing a waiting workspace cancels its lock request without affecting the owner', flush=True)
            await b.evaluate('w.dispose()')
            #old tab owns the account gate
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
                        'transitDepthPercent': 1.44, 'transitDepthUncertaintyPercent': .48, 'comparisonStar': '#2', 'transitOutsideFrames': False}
            assert restored == {'listed': expected, 'opened': expected}, restored
            print('PASS: completed legacy browser results recover every metric from real IndexedDB without recomputation', flush=True)
            oversized = await tab()
            await oversized.evaluate("""()=>{
              const id='00000000-0000-4000-8000-000000000099';
              const container=document.createElement('div');document.body.append(container);
              const root=Audit.createRoot(container);
              root.render(Audit.createElement(function Harness(){
                window.largeHook=Audit.useBrowserWorkspace(user);
                return Audit.createElement(Audit.BrowserObservationWorkspace,{
                  workspace:largeHook.workspace,job:largeHook.jobs.find(j=>j.id===id),error:largeHook.error,
                  requiresServer:largeHook.requiresServer,onServer:()=>{window.serverChosen=true;},
                  onRetry:()=>largeHook.open(id),onSynced:()=>{},renderStage:()=>null});
              }));
            }""")
            await oversized.wait_for_function('window.largeHook')
            await oversized.evaluate("largeHook.open('00000000-0000-4000-8000-000000000099').catch(()=>{})")
            await oversized.get_by_role('alert').filter(has_text='Dataset too large for Local. Use Server.').wait_for()
            assert await oversized.get_by_role('button', name='Try again', exact=True).count() == 0
            await oversized.get_by_role('button', name='Use Server', exact=True).click()
            assert await oversized.evaluate('window.serverChosen')
            await oversized.close()
            print('PASS: an oversized local transfer offers Server instead of repeating the same failure', flush=True)
            outdated = await tab()
            await outdated.evaluate("""()=>{
              const container=document.createElement('div');document.body.append(container);
              const root=Audit.createRoot(container);
              root.render(Audit.createElement(Audit.BrowserObservationWorkspace,{
                workspace:null,job:undefined,error:'Scientific files unavailable. Reload this page.',
                onRetry:()=>{throw new Error('Must reload instead of retrying the retired runtime');},
                onSynced:()=>{},renderStage:()=>null}));
            }""")
            assert await outdated.get_by_role('button', name='Try again', exact=True).count() == 0
            async with outdated.expect_navigation():
                await outdated.get_by_role('button', name='Reload page', exact=True).click()
            await outdated.close()
            print('PASS: a retired runtime during opening reloads the page instead of repeating the failed worker', flush=True)
            assert not errors, errors
            print('PASS: legacy runs remain protected; failed opens and disposal leave no leaked locks', flush=True)
        finally:
            await browser.close()

asyncio.run(main())
