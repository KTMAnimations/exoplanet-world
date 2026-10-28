"""Stream a real native sequence through the actual browser client and worker.

Inputs are a read-only local copy of an imported sequence. Exercises interrupted
download recovery, complete-file integrity, inspection, mask/timing parity with
the server WASM host, bounded heaps, and reopen without additional downloads.
"""
import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.parse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'services/worker'))
from app.browser_lco_inputs import directory_source, source_checksum

spec = importlib.util.spec_from_file_location('large_browser_fixtures', ROOT / 'scripts/test-browser-runtime.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)

CAPTURE = '''
import hashlib, json
from pathlib import Path
import numpy as np
from astropy.io import fits
from app.lco_pixels import banzai_pixels
from app.inspector import _frame_time
from app.calibration import read_image
from app.preview import _image_preview
from app.target_check import check_reference_target
def capture(root, paths):
    positions=globals().get('science_positions', [])
    if positions:
        import runpy
        namespace=runpy.run_module('exotic.exotic',run_name='exotic.exotic')
    values=[]
    for relative in paths:
        file=Path(root)/relative
        # Exercise production readers on WORKERFS, not just a test-only FITS
        # open: default mmap fails there even though inspection can succeed.
        pixels,preview_header=read_image(file,calibrated=True)
        preview=_image_preview(file,calibrated=True,max_size=512)
        uploaded=_image_preview(file,max_size=512)
        assert preview==uploaded, 'BANZAI viewer modes must preserve the same masked pixels'
        with fits.open(Path(root)/relative,memmap=False) as hdus:
            data,header,steps,masked=banzai_pixels(hdus)
            np.testing.assert_array_equal(pixels,data)
            assert preview_header==header
            y,x=np.unravel_index(np.nanargmax(data),data.shape)
            checked=check_reference_target(Path(root),relative,(int(x),int(y)))
            measured=[]
            for star,position in enumerate(positions):
                try:
                    fit=np.asarray(namespace['fit_centroid'](data,position,star),dtype=float)
                    aperture=np.asarray(namespace['aperPhot'](data,star,*fit[:2],r=3.09,dr=13.7),dtype=float)
                    if not np.isfinite(fit).all() or not np.isfinite(aperture).all():
                        raise ValueError('Non-finite stellar measurement')
                    measured.append(dict(star=star,fit=fit.tolist(),aperture=aperture.tolist()))
                except Exception as error:
                    measured.append(dict(star=star,error=type(error).__name__,message=str(error)))
            values.append(dict(path=relative, pixels=hashlib.sha256(np.asarray(data,dtype='<f8').tobytes()).hexdigest(),
                mask=hashlib.sha256(np.isnan(data).tobytes()).hexdigest(), masked=masked, shape=list(data.shape),
                jd=_frame_time(header), exposure=float(header['EXPTIME']), calibration=steps,measurements=measured,
                preview=hashlib.sha256(json.dumps(preview,sort_keys=True).encode()).hexdigest(),
                target_check={key:checked.get(key) for key in ('state','measurement','masked_pixels','saturated_pixels','nonfinite_pixels')}))
    return values
'''


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    descriptor = directory_source(args.input)
    # Bundle the real client with its real OPFS and streaming SHA256 transports.
    build = """import {build} from 'esbuild';await build({entryPoints:['services/browser_runner/client.ts'],bundle:true,
format:'esm',platform:'browser',outfile:process.argv[1],legalComments:'eof'});"""
    subprocess.run(['node', '--input-type=module', '-e', build, str(args.output / 'large-client.mjs')], cwd=ROOT, check=True)
    state_file = args.output / 'test-origin.json'
    port = json.loads(state_file.read_text())['port'] if state_file.is_file() else 0
    server, handler = fixtures.server_for(args.output, 0, port=port)
    state_file.write_text(json.dumps({'port': server.server_port}))
    original_get = handler.do_GET
    original_post = handler.do_POST
    response_descriptor = descriptor
    recorded_checksum = descriptor['source_sha256']
    worker_unavailable = False
    handoffs = []
    requests = {}
    injected = False

    def get(self):
        nonlocal injected
        url = urllib.parse.urlparse(self.path)
        if url.path == '/large-harness.js':
            worker = json.loads((ROOT / 'public/browser/bootstrap.json').read_text())['worker']
            source = 'importScripts(' + json.dumps(worker) + ');\n' + '''
const dispatch=globalThis.onmessage;
globalThis.onmessage=event=>{
 if(event.data.command==='evaluate'){
  try{postMessage({id:event.data.id,result:python.runPython(event.data.code)});}
  catch(error){postMessage({id:event.data.id,error:String(error)});}
 }else dispatch(event);
};'''
            return self.reply(source.encode(), content_type='text/javascript', headers={'Cache-Control': 'no-store'})
        if url.path == '/large-client.mjs':
            return self.reply((args.output / 'large-client.mjs').read_bytes(), content_type='text/javascript')
        if url.path.endswith('/execution') and worker_unavailable:
            return self.reply({'error': 'Worker unavailable in this test'}, 503)
        if url.path == f'/api/jobs/{fixtures.JOB}/review':
            return self.reply({'error': 'This test has no pre-existing review'}, 409)
        if url.path == f'/api/jobs/{fixtures.JOB}/browser-source':
            params = urllib.parse.parse_qs(url.query)
            assert params.get('disk') == ['true']
            if 'cached' in params:
                if params['cached'] != [recorded_checksum] or params.get('size') != [str(descriptor['source_size'])]:
                    return self.reply({'cacheMiss': True}, 409)
                return self.reply({'cached': True}, headers={'X-Browser-Source-Cached': 'true', 'X-Observation-Name': 'large-sequence.zip',
                    'X-Observation-Size': str(descriptor['source_size']), 'X-Browser-Source-Receipt': 'test-cached-original-transfer'})
            if 'frame' not in params:
                return self.reply(response_descriptor, headers={'X-Observation-Name': 'large-sequence.zip',
                    'X-Browser-Source-Receipt': 'test-owner-bound-transfer', 'X-Observation-Size': str(response_descriptor['source_size'])})
            index = int(params['frame'][0])
            assert params['source'] == [response_descriptor['source_sha256']]
            requests[index] = requests.get(index, 0) + 1
            if index == 2 and not injected:
                injected = True
                return self.reply({'error': 'Injected transfer interruption'}, 503)
            frame = descriptor['files'][index]
            self.send_response(200)
            self.send_header('Content-Length', str(frame['bytes']))
            self.send_header('Content-Type', 'application/fits')
            self.end_headers()
            with (args.input / 'dataset' / frame['path']).open('rb') as file:
                while chunk := file.read(1024**2):
                    self.wfile.write(chunk)
            return
        return original_get(self)

    handler.do_GET = get
    def post(self):
        if self.path == f'/api/jobs/{fixtures.JOB}/execution':
            handoffs.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            return self.reply({'job': {'id': fixtures.JOB, 'state': 'ready', 'execution': None}})
        return original_post(self)
    handler.do_POST = post
    origin = f'http://127.0.0.1:{server.server_port}'
    profile = args.output / 'browser-profile'
    succeeded = False
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            options = {'headless': True}
            if args.browser == 'chromium' and os.environ.get('EXOPLANET_TEST_CHROMIUM'):
                options['executable_path'] = os.environ['EXOPLANET_TEST_CHROMIUM']
            elif os.environ.get('EXOPLANET_TEST_WEBKIT'):
                options['executable_path'] = os.environ['EXOPLANET_TEST_WEBKIT']
            context = await getattr(playwright, args.browser).launch_persistent_context(str(profile), **options)
            page = await context.new_page()
            page.on('console', lambda message: print('Browser:', message.text, flush=True) if message.type == 'error' else None)
            await page.goto(origin + '/')
            resuming = await page.evaluate('''async ({id,user})=>{
              const {BrowserWorkspace}=await import('/large-client.mjs');
              window.openWorkspace=async()=>{
                window.workspace=new BrowserWorkspace({id:user,observerCode:'TEST'},id);
                await workspace.initialize();
                const bootstrap=await(await fetch('/browser/bootstrap.json',{cache:'no-store'})).json();
                workspace.workerURL='/large-harness.js?worker='+encodeURIComponent(bootstrap.worker);
              };await openWorkspace();
              if(workspace.jobs.has(id))return true;
              try{await workspace.importObservation(id);throw Error('Expected a transfer interruption');}
              catch(error){if(!error.message.includes('Injected transfer interruption'))throw error;}
              workspace.dispose();await openWorkspace();
              return false;
            }''', {'id': fixtures.JOB, 'user': fixtures.USER})
            if not resuming:
                assert requests.get(2) == 1, requests
                print('PASS: completed, hash-verified original files survive an interrupted download', flush=True)
            preserved = await page.evaluate('''async ({id,user})=>{
              const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',3);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
              try{return await new Promise((resolve,reject)=>{const tx=db.transaction('observation-state');const r=tx.objectStore('observation-state').get(`download:${user}:${id}`);
                r.onsuccess=()=>resolve((r.result?.files??[]).flatMap((file,index)=>file?[index]:[]));r.onerror=()=>reject(r.error);});}finally{db.close();}
            }''', {'id': fixtures.JOB, 'user': fixtures.USER})
            before_resume = dict(requests)
            if args.transfer_only:
                hashes = await page.evaluate('''async id=>{
                  const job=await workspace.importObservation(id),directory=workspace.directories.get(id);
                  const root=await navigator.storage.getDirectory();const local=await root.getDirectoryHandle('exoplanet-local-v1');
                  const observation=await local.getDirectoryHandle(directory.key),sources=await observation.getDirectoryHandle('sources');
                  const hashes=[];
                  for(const source of directory.files){const file=await(await sources.getFileHandle(source.file)).getFile();
                    const digest=await crypto.subtle.digest('SHA-256',await file.arrayBuffer());
                    hashes.push(Array.from(new Uint8Array(digest),v=>v.toString(16).padStart(2,'0')).join(''));}
                  workspace.dispose();return hashes;
                }''', fixtures.JOB)
                assert hashes == [frame['sha256'] for frame in descriptor['files']], 'Transferred original bytes changed'
                assert all(requests.get(index, 0) == before_resume.get(index, 0) for index in preserved), 'Resume downloaded saved originals again'
                print('PASS: concurrent real-client downloads, OPFS hashes, interrupted transfer and resume', flush=True)
                await context.close()
                succeeded = True
                return
            importing = asyncio.create_task(page.evaluate('''async id=>{
              const job=await workspace.importObservation(id);
              if(['failed','cancelled'].includes(job.state))await workspace.fetch('/api/jobs/'+id+'/retry',{method:'POST'});
              else if(job.pendingInspection)workspace.startStaged(job);
              else await workspace.mount(job);
              while(['queued','running'].includes(job.state))await new Promise(resolve=>setTimeout(resolve,250));
              if(job.state!=='ready')throw Error([job.error||job.message,job.logTail||''].join('\\n'));
              return {frames:job.frameCount,bytes:job.sourceSize,checksum:job.checksumSha256};
            }''', fixtures.JOB))
            while not importing.done():
                done, _ = await asyncio.wait({importing}, timeout=20)
                if not done:
                    print('Browser:', await page.evaluate('workspace.message'), flush=True)
            result = await importing
            assert result == dict(frames=len(descriptor['files']), bytes=descriptor['source_size'], checksum=descriptor['source_sha256']), result
            if not resuming:
                assert set(requests) == set(range(len(descriptor['files']))), requests
                assert all(requests.get(index, 0) == before_resume.get(index, 0) for index in preserved), requests
            else:
                assert not requests, 'Reopened originals must not be downloaded again'
            print('PASS: complete original sequence streamed, SHA256 verified and inspected:', result, flush=True)
            paths = [descriptor['files'][index]['path'] for index in sorted({0, len(descriptor['files'])//2, len(descriptor['files'])-1})]
            positions = []
            if args.selection:
                choice = json.loads(args.selection.read_text())
                positions = [choice['target'], *choice['comparisons'][:2]]
            capture = 'science_positions=' + repr(positions) + '\n' + CAPTURE
            code = capture + f"\njson.dumps(capture('/observations/{fixtures.JOB}/dataset', {paths!r}))"
            actual = json.loads(await page.evaluate('''({id,code})=>workspace.rpc('evaluate',workspace.jobs.get(id),{code})''', {'id': fixtures.JOB, 'code': code}))
            harness = args.output / 'server-samples.mjs'
            harness.write_text("import {loadRuntime} from " + json.dumps((ROOT / 'services/worker/app/exotic_runtime.mjs').as_uri()) + ";\n" +
                "import {writeFile} from 'node:fs/promises';\nconst {python}=await loadRuntime(process.argv[2],process.argv[3]);\n" +
                "python.FS.mkdir('/inputs');python.FS.mount(python.FS.filesystems.NODEFS,{root:process.argv[4]},'/inputs');\n" +
                "python.runPython(\"from browser_support import initialize;initialize()\");\n" +
                "const value=python.runPython(" + json.dumps(capture + f"\njson.dumps(capture('/inputs', {paths!r}))") + ");\nawait writeFile(process.argv[5],value);\n")
            subprocess.run(['node', str(harness), str(ROOT / 'public/browser'), str(args.output / 'science-cache'),
                str(args.input / 'dataset'), str(args.output / 'server-samples.json')], check=True)
            expected = json.loads((args.output / 'server-samples.json').read_text())
            assert actual == expected, 'Real compressed pixels, masks or midpoint timestamps differ between browser and server'
            if positions:
                assert any('fit' in measured for frame in actual for measured in frame['measurements']), 'No finite stellar measurements were tested'
                print('PASS: real selected-star centroids and aperture/background measurements match exactly', flush=True)
            (args.output / 'browser-samples.json').write_text(json.dumps(actual, indent=2))
            print('PASS: original compressed image pixels, masks and midpoint timing match the server WASM host exactly', flush=True)
            print('PASS: production raw/calibrated previews read WORKERFS originals and match the server exactly', flush=True)
            resources = json.loads(await page.evaluate('''({id,code})=>workspace.rpc('evaluate',workspace.jobs.get(id),{code})''',
                {'id': fixtures.JOB, 'code': "__import__('js').eval(\"JSON.stringify({pythonBytes:python._module.HEAPU8.buffer.byteLength,sqliteBytes:diskStore.memoryBytes()})\")"}))
            (args.output / 'resources.json').write_text(json.dumps(resources, indent=2))
            assert resources['pythonBytes'] < 1536 * 1024**2, resources
            assert resources['sqliteBytes'] < 64 * 1024**2, resources
            print('PASS: bounded working heaps for the complete sequence:', resources, flush=True)
            count_before_reopen = sum(requests.values())
            recovery = f"/observations/{fixtures.JOB}/storage-recovery-test.json"
            await page.evaluate('''async ({id,code})=>{
              await workspace.rpc('evaluate',workspace.jobs.get(id),{code});
              await workspace.checkpoint(workspace.jobs.get(id));
            }''', {'id': fixtures.JOB, 'code': f"__import__('pathlib').Path({recovery!r}).write_text('saved-snapshot')"})
            await page.evaluate('''async ({id,code})=>{
              await workspace.rpc('evaluate',workspace.jobs.get(id),{code});
              await workspace.rpc('workspace-export',workspace.jobs.get(id));
            }''', {'id': fixtures.JOB, 'code': f"__import__('pathlib').Path({recovery!r}).write_text('newer-committed-disk-state')"})
            await page.evaluate('''async id=>{workspace.dispose();await openWorkspace();
              const response=await workspace.fetch('/api/jobs/'+id+'/review');if(!response.ok)throw Error(await response.text());
            }''', fixtures.JOB)
            assert sum(requests.values()) == count_before_reopen
            recovered = await page.evaluate("({id,code})=>workspace.rpc('evaluate',workspace.jobs.get(id),{code})",
                {'id': fixtures.JOB, 'code': f"__import__('pathlib').Path({recovery!r}).read_text()"})
            assert recovered == 'newer-committed-disk-state', recovered
            print('PASS: an older recovery snapshot cannot overwrite newer committed disk state', flush=True)
            print('PASS: reopened the complete sequence using persisted originals, without another download', flush=True)
            if args.handoff:
                await page.evaluate('id=>workspace.returnToServer(workspace.jobs.get(id))', fixtures.JOB)
                worker_unavailable = True
                cached = await page.evaluate('''async id=>{
                  const job=await workspace.importObservation(id);return job.checksumSha256;
                }''', fixtures.JOB)
                assert cached == recorded_checksum
                assert sum(requests.values()) == count_before_reopen
                print('PASS: cached originals can return to local execution while the worker service is unavailable', flush=True)
                worker_unavailable = False
                await page.evaluate('id=>workspace.returnToServer(workspace.jobs.get(id))', fixtures.JOB)
                # Simulate one evicted original. Healthy cached files must stay
                # in place, and original identity/review must survive the refill.
                await page.evaluate('''async id=>{
                  const file=workspace.directories.get(id).files[0];
                  const local=await(await navigator.storage.getDirectory()).getDirectoryHandle('exoplanet-local-v1');
                  const directory=await(await local.getDirectoryHandle(file.key)).getDirectoryHandle('sources');
                  await directory.removeEntry(file.file);
                  workspace.jobs.get(id).sequence=57;
                }''', fixtures.JOB)
                response_descriptor = {**descriptor, 'provenance_json': descriptor['provenance_json'] + '\n'}
                response_descriptor['source_sha256'] = source_checksum(response_descriptor['manifest_json'].encode(), response_descriptor['provenance_json'].encode())
                recorded_checksum = response_descriptor['source_sha256']
                rebound = await page.evaluate('''async id=>{
                  const job=await workspace.importObservation(id);
                  workspace.startStaged(job);
                  while(['queued','running'].includes(job.state))await new Promise(resolve=>setTimeout(resolve,100));
                  if(job.state!=='ready')throw Error(job.error+'\\n'+job.logTail);
                  if(job.sequence<57)throw Error('Status sequence was reset during source recovery');
                  return {checksum:job.checksumSha256,attempt:job.attempt};
                }''', fixtures.JOB)
                assert rebound['checksum'] == response_descriptor['source_sha256']
                assert sum(requests.values()) == count_before_reopen + 1
                repeated = json.loads(await page.evaluate("({id,code})=>workspace.rpc('evaluate',workspace.jobs.get(id),{code})", {'id': fixtures.JOB, 'code': code}))
                assert repeated == expected
                await page.evaluate('id=>workspace.returnToServer(workspace.jobs.get(id))', fixtures.JOB)
                import copy
                changed = copy.deepcopy(response_descriptor)
                changed['files'][0]['sha256'] = 'b'*64
                recorded_checksum = 'b'*64
                response_descriptor = changed
                rejection = await page.evaluate('''async id=>{
                  try{await workspace.importObservation(id);return false;}
                  catch(error){return error.message;}
                }''', fixtures.JOB)
                assert rejection and 'different original frames' in rejection, rejection
                unchanged = await page.evaluate('id=>({checksum:workspace.jobs.get(id).checksumSha256,attempt:workspace.jobs.get(id).attempt})', fixtures.JOB)
                assert unchanged == rebound
                assert sum(requests.values()) == count_before_reopen + 1
                assert len(handoffs) == 3
                print('PASS: server/local handoff reuses identical original FITS after metadata refresh and refuses changed frame hashes', flush=True)
            await page.evaluate('workspace.dispose()')
            await context.close()
            succeeded = True
    finally:
        server.shutdown()
        # Keep a failed test's isolated originals for a retry on the same origin.
        if succeeded and not args.keep_profile:
            import shutil
            shutil.rmtree(profile)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', choices=('chromium', 'webkit'), default='chromium')
    parser.add_argument('--keep-profile', action='store_true')
    parser.add_argument('--transfer-only', action='store_true', help='Check concurrent transfer, original hashes and resume without running science')
    parser.add_argument('--handoff', action='store_true', help='Exercise restored-source metadata rebinding and changed-frame rejection')
    parser.add_argument('--selection', type=Path, help='Optionally compare real selected-star PSF and aperture measurements')
    args = parser.parse_args()
    args.input = args.input.resolve(); args.output = args.output.resolve()
    asyncio.run(run(args))
