"""Real WASM parallel checks, exact preview parity, and lossless disk replay."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("runtime_test", ROOT / "scripts/test-browser-runtime.py")
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


async def run(directory, origin):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, executable_path=os.environ.get("EXOPLANET_TEST_CHROMIUM", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        context = await browser.new_context()
        if os.environ.get("EXOPLANET_FRAME_TEST_UI_ONLY"):
            await workspace(context, directory, origin)
            await browser.close()
            return
        page = await context.new_page()
        page.set_default_timeout(180_000)
        await page.goto(origin + "/frame-test")
        await page.add_script_tag(url=origin + "/frame-test.js")
        await page.evaluate("""async jobId => {
          window.events=[];
          window.workerErrors=[];
          const NativeWorker=Worker;
          let workerId=0;
          window.Worker=class extends NativeWorker {
            constructor(url) {super(url);const id=++workerId;
              this.addEventListener('message',({data})=>{if(data.error)workerErrors.push({worker:id,error:data.error});if(data.event==='frame-test')events.push({...data,worker:id,at:performance.now()});});}
          };
          window.worker=new Worker('/frame-test-worker.js');
          const pending=new Map();let serial=0;
          worker.onmessage=({data})=>{if(data.event)return;const task=pending.get(data.id);if(!task)return;pending.delete(data.id);
            if(data.error)task.reject(Error(data.error));else task.resolve(data.result);};
          window.rpc=(command,body={},transfer=[])=>new Promise((resolve,reject)=>{const id=++serial;pending.set(id,{resolve,reject});
            worker.postMessage({...body,id,command,jobId,origin:location.origin},transfer);});
          await rpc('mount',{file:new File([await(await fetch('/fixture.zip')).arrayBuffer()],'fixture.zip')});
          await rpc('inspect',{observerCode:'TEST'});
          window.review=await rpc('review');
        }""", runtime.JOB)
        print("Real WASM fixture inspected", flush=True)
        baseline = await page.evaluate("""async()=>{
          window.canonical=value=>JSON.stringify(value,(_key,item)=>item&&typeof item==='object'&&!Array.isArray(item)?Object.fromEntries(Object.entries(item).sort(([a],[b])=>a.localeCompare(b))):item);
          window.digest=async value=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(canonical(value)))),value=>value.toString(16).padStart(2,'0')).join('');
          const start=performance.now();let checks;
          do {checks=await rpc('review/preparation',{revision:review.revision});}while(checks.state==='preparing');
          if(checks.state!=='succeeded')throw Error(JSON.stringify(checks));
          window.referenceChecks=checks.frames;window.referencePreviews=[];
          for(let index=0;index<review.frames.length;index++)referencePreviews.push(await rpc('frame',{index,revision:review.revision,resolution:'preview',view:'calibrated'}));
          window.referenceDigest=await digest(referencePreviews);
          return {milliseconds:performance.now()-start,frames:review.frames.length,digest:referenceDigest};
        }""")
        print("Serial checks and full preview preparation:", baseline, flush=True)
        await page.evaluate("""job=>rpc('evaluate',{code:`
from pathlib import Path
import shutil
root=Path('/observations/${job}')
(root/'frame-preparation.json').unlink()
shutil.rmtree(root/'preview-calibration',ignore_errors=True)
shutil.rmtree(root/'previews',ignore_errors=True)
None
`})""", runtime.JOB)
        parallel = await page.evaluate("""async jobId=>{
          const start=performance.now();events.length=0;let latest;
          window.preparation=new FrameTest.BrowserFramePreparation({jobId,workerURL:'/frame-test-worker.js',rpc,current:()=>true,progress:status=>{latest=status;}});
          await preparation.run(review.revision);
          if(latest.state!=='succeeded'||canonical(latest.frames)!==canonical(referenceChecks))throw Error('Parallel scientific checks changed');
          window.previews=[];
          for(let index=0;index<review.frames.length;index++)previews.push(await rpc('frame',{index,revision:review.revision,resolution:'preview',view:'calibrated'}));
          if(await digest(previews)!==referenceDigest)throw Error('Parallel preview pixels changed');
          let active=0,peak=0;for(const event of events){active+=event.phase==='start'?1:-1;peak=Math.max(peak,active);}
          const lanes=Object.fromEntries([...new Set(events.map(event=>event.worker))].map(id=>[id,{frames:events.filter(event=>event.worker===id&&event.phase==='end').length,start:events.find(event=>event.worker===id).at-start}]));
          return {milliseconds:performance.now()-start,peak,workers:[...new Set(events.map(event=>event.worker))],lanes,frames:latest.completed,errors:workerErrors};
        }""", runtime.JOB)
        print("Parallel checks and identical previews:", parallel, flush=True)
        assert parallel["peak"] == 2 and len(parallel["workers"]) == 2, parallel
        cached = await page.evaluate("""async()=>{
          const disk=new FrameTest.FramePreviewDiskStorage();
          const cache=new FrameTest.FramePreviewCache(256*1024,disk);
          let loads=0;for(let index=0;index<previews.length;index++)await cache.load(String(index),async()=>{loads++;return previews[index];});
          if(cache.get('0'))throw Error('Memory eviction was not exercised');
          const replay=[];for(let index=0;index<previews.length;index++)replay.push(await cache.load(String(index),async()=>{throw Error('Replay recomputed a frame');}));
          if(await digest(replay)!==referenceDigest)throw Error('Disk replay changed pixels');
          const other=new FrameTest.FramePreviewDiskStorage();await other.put('kept',previews[0]);
          await disk.clear();if(await disk.get('0'))throw Error('Closed review retained its cache');
          if(!await other.get('kept'))throw Error('Cleanup removed another review');
          const pending=disk.put('late',previews[0]);await disk.clear();await pending;
          if(await disk.get('late'))throw Error('A late cache write survived clearing');
          await other.clear();
          const db=await new Promise((resolve,reject)=>{const request=indexedDB.open('exoplanet-frame-previews',1);request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);});
          const count=await new Promise((resolve,reject)=>{const request=db.transaction('frames').objectStore('frames').count();request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);});db.close();
          if(count!==0)throw Error('Disposable frame cache leaked records: '+count);
          worker.terminate();return {frames:loads,replayRequests:0,remainingRecords:count};
        }""")
        print("Lossless IndexedDB replay and isolated cleanup:", cached, flush=True)
        report = {"serial": baseline, "parallel": parallel, "speedup": baseline["milliseconds"] / parallel["milliseconds"], "cache": cached}
        (ROOT / "output/playwright/browser-frame-preparation.json").write_text(json.dumps(report, indent=2))
        await page.close()
        runtime.fixture(directory / "fixture.zip")
        await workspace(context, directory, origin)
        await browser.close()


async def workspace(context, directory, origin):
    page = await context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(origin + "/frame-test")
    await page.add_script_tag(url=origin + "/frame-test.js")
    job = await page.evaluate("""async user=>{
      const file=new File([await(await fetch('/fixture.zip',{cache:'no-store'})).arrayBuffer()],'fixture.zip');
      return (await FrameTest.stageBrowserUpload({id:user,observerCode:'TEST'},file)).id;
    }""", runtime.USER)
    await page.goto(origin + "/browser/index.html#job=" + job)
    play = page.get_by_role("button", name="Play frames", exact=True)
    for attempt in range(16):
        try:
            await play.wait_for(timeout=30_000)
            break
        except Exception:
            print("Workspace loading:", (await page.locator("body").inner_text())[-3000:], "Errors:", errors, flush=True)
            if attempt == 15:
                await page.screenshot(path=str(ROOT / "output/playwright/frame-preload-failed.png"), full_page=True)
                raise
    await page.wait_for_function("!document.querySelector('[aria-label=\"Play frames\"]').disabled", timeout=180_000)
    await page.wait_for_function("!document.body.innerText.includes('Preloading frames')", timeout=240_000)
    await page.screenshot(path=str(ROOT / "output/playwright/frame-preload-ready.png"), full_page=True)
    await page.evaluate("""()=>{window.frameRequests=[];const original=window.fetch;
      window.fetch=(input,...args)=>{if(String(input).match(/\\/frames\\/\\d/))frameRequests.push(String(input));return original(input,...args);};}""")
    await page.get_by_role("button", name="Fast", exact=True).click()
    await play.click()
    await page.wait_for_function("document.querySelector('[aria-label=\"Frame review timeline\"]').value==='44'", timeout=60_000)
    assert await page.evaluate("frameRequests") == [], await page.evaluate("frameRequests")
    assert not errors, errors
    assert not await page.locator('[role="alert"]').count(), await page.locator('[role="alert"]').all_text_contents()
    print("Real workspace: 45 frames prepared, fully preloaded and played with zero image requests: PASS", flush=True)
    await page.close()


def main():
    with tempfile.TemporaryDirectory(prefix="exoplanet-frame-test-") as temporary:
        directory = Path(temporary)
        subprocess.run(["node", "--input-type=module", "-e", """import {build} from 'esbuild';
await build({stdin:{contents:'export {BrowserFramePreparation} from "./services/browser_runner/frame-preparation.ts"; export {stageBrowserUpload} from "./services/browser_runner/client.ts"; export {FramePreviewCache} from "./src/lib/frame-preview-cache.ts"; export {FramePreviewDiskStorage} from "./src/lib/frame-preview-storage.ts";',resolveDir:process.cwd(),loader:'ts'},bundle:true,platform:'browser',format:'iife',globalName:'FrameTest',outfile:process.argv[1]});""", str(directory / "frame-test.js")], cwd=ROOT, check=True)
        expected = runtime.fixture(directory / "fixture.zip", size=128 if os.environ.get("EXOPLANET_FRAME_TEST_UI_ONLY") else 1024)
        server, handler = runtime.server_for(directory, expected)
        original = handler.do_GET
        worker = (ROOT / "public" / json.loads((ROOT / "public/browser/bootstrap.json").read_text())["worker"].lstrip("/")).read_text()
        worker += """
const originalExecute=execute;
execute=async message=>{const tracked=['preparation-local','preparation-measure'].includes(message.command);
if(tracked)send({event:'frame-test',phase:'start',index:message.index});
try{return await originalExecute(message);}finally{if(tracked)send({event:'frame-test',phase:'end',index:message.index});}};
const originalMessage=onmessage;
onmessage=event=>{if(event.data.command==='evaluate'){try{postMessage({id:event.data.id,result:python.runPython(event.data.code)});}catch(error){postMessage({id:event.data.id,error:String(error)});}}else originalMessage(event);};
"""

        def get(self):
            if self.path == "/frame-test":
                return self.reply(b"<!doctype html><title>Frame preparation validation</title>", content_type="text/html")
            if self.path == "/frame-test.js":
                return self.reply((directory / "frame-test.js").read_bytes(), content_type="text/javascript")
            if self.path == "/frame-test-worker.js":
                return self.reply(worker.encode(), content_type="text/javascript")
            return original(self)
        handler.do_GET = get
        (ROOT / "output/playwright").mkdir(parents=True, exist_ok=True)
        try:
            asyncio.run(asyncio.wait_for(run(directory, f"http://127.0.0.1:{server.server_address[1]}"), 1200))
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
