"""opfs storage and worker recovery checks"""
import argparse
import asyncio
import http.server
import json
import os
from pathlib import Path
import threading
import tempfile

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent

HARNESS = r'''
importScripts('/pyodide/pyodide.js');
let python, store;
onmessage=async ({data})=>{
try {
  if(data.command==='open'){
    python=await loadPyodide({indexURL:'/pyodide/'});
    const {mountDisk}=await import(data.module);
    python.FS.mkdir('/disk');
    store=await mountDisk(python,'/disk',data.key,data.wasm,error=>{globalThis.diskError=error.message;});
    postMessage({result:true});return;
  }
  const value=python.runPython(data.code);
  if(data.checkpoint)store.checkpoint();
  postMessage({result:value, pythonBytes:python._module.HEAPU8.buffer.byteLength, sqliteBytes:store.memoryBytes()});
}catch(error){postMessage({error:error.message});}
};
'''


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / 'public'), **kwargs)

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == '/disk-harness.js':
            data = HARNESS.encode()
        elif self.path.startswith('/pyodide/'):
            name = self.path.removeprefix('/pyodide/')
            if '/' in name or '..' in name:
                return self.send_error(404)
            data = (ROOT / 'node_modules/pyodide' / name).read_bytes()
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Content-Type', 'application/wasm' if self.path.endswith('.wasm') else 'application/javascript')
        self.end_headers()
        self.wfile.write(data)


async def run(args):
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    worker = (ROOT / 'public/browser/worker.js').read_text()
    import re
    module = json.loads(re.search(r'browserDiskRuntimeURL = ("[^"]+")', worker)[1])
    wasm = json.loads(re.search(r'browserDiskWasmURL = ("[^"]+")', worker)[1])
    try:
        async with async_playwright() as playwright:
            options = {'headless': True}
            if args.browser == 'chromium' and os.environ.get('EXOPLANET_TEST_CHROMIUM'):
                options['executable_path'] = os.environ['EXOPLANET_TEST_CHROMIUM']
            elif os.environ.get('EXOPLANET_TEST_WEBKIT'):
                options['executable_path'] = os.environ['EXOPLANET_TEST_WEBKIT']
            profile = tempfile.TemporaryDirectory(prefix='exoplanet-disk-test-')
            context = await getattr(playwright, args.browser).launch_persistent_context(profile.name, **options)
            page = await context.new_page()
            page.on('console', lambda message: print('Browser:', message.text, flush=True))
            await page.goto(f'http://127.0.0.1:{server.server_port}/')
            print('Storage:', await page.evaluate('navigator.storage.estimate()'), flush=True)
            await page.evaluate('''() => {
              window.openDisk=()=>{
                window.diskWorker=new Worker('/disk-harness.js');
                window.diskRPC=body=>new Promise((resolve,reject)=>{
                  const timeout=setTimeout(()=>reject(Error('Disk worker timed out')),300000);
                  diskWorker.onmessage=({data})=>{clearTimeout(timeout);data.error?reject(Error(data.error)):resolve(data);};
                  diskWorker.onerror=event=>{clearTimeout(timeout);reject(Error(event.message));};
                  diskWorker.postMessage(body);
                });
              };openDisk();
            }''')
            opening = dict(command='open', module=module, wasm=wasm, key='f' * 64)
            await page.evaluate('body=>diskRPC(body)', opening)
            actual = await page.evaluate('body=>diskRPC(body)', dict(checkpoint=True, code=f'''
import hashlib, json, os
chunk = bytes(range(256)) * 4096
expected = hashlib.sha256(chunk * 16).hexdigest()
for index in range({args.mib // 16}):
    with open('/disk/frame-%04d.fits' % index, 'wb') as file:
        for _ in range(16): file.write(chunk)
    with open('/disk/frame-%04d.fits' % index, 'rb') as file:
        assert hashlib.file_digest(file, 'sha256').hexdigest() == expected
    if index % 8 == 0: print('Verified MiB:', (index + 1) * 16, flush=True)
with open('/disk/saved.txt', 'w') as file: file.write('committed')
with open('/disk/frame-preparation.json', 'wb') as file: file.write(json.dumps(dict(saved=1)).encode())
json.dumps(dict(frames={args.mib // 16}, bytes={args.mib // 16} * 16 * 1024**2))
'''))
            assert actual['pythonBytes'] < 160 * 1024**2, actual
            assert actual['sqliteBytes'] < 64 * 1024**2, actual
            print('PASS: real disk writes/reads and bounded memory:', actual, flush=True)
            await page.evaluate('body=>diskRPC(body)', dict(code='''
from pathlib import Path
from pyodide_js import FS
file = Path('/disk/frame-preparation.json')
inode = file.stat().st_ino
def append():
    with file.open("r+b") as output:
        output.seek(-2, 2)
        output.write(b"2")
    return True
def interrupted():
    append()
    raise OSError("interrupted snapshot")
assert not FS.updateFrameCheckpoint(str(file), inode + 1, append)
assert not FS.updateFrameCheckpoint('/disk/saved.txt', inode, append)
with file.open("rb") as reader:
    assert not FS.updateFrameCheckpoint(str(file), inode, append)
    assert json.loads(reader.read()) == dict(saved=1)
try:
    FS.updateFrameCheckpoint(str(file), inode, interrupted)
except Exception as error:
    assert "interrupted snapshot" in str(error)
else:
    raise AssertionError("Expected rollback after interrupted snapshot")
assert json.loads(file.read_text()) == dict(saved=1)
assert FS.updateFrameCheckpoint(str(file), inode, append)
assert json.loads(file.read_text()) == dict(saved=2)
Path('/disk/saved.txt').write_text('uncommitted')
True
'''))
            await page.evaluate('diskWorker.terminate();openDisk()')
            #terminate frees opfs handles
            for attempt in range(20):
                try:
                    await page.evaluate('body=>diskRPC(body)', opening)
                    break
                except Exception:
                    if attempt == 19:
                        raise
                    await asyncio.sleep(.25)
                    await page.evaluate('diskWorker.terminate();openDisk()')
            restored = await page.evaluate('body=>diskRPC(body)', dict(code="open('/disk/saved.txt').read()"))
            assert restored['result'] == 'committed', restored
            checkpoint = await page.evaluate('body=>diskRPC(body)', dict(code="open('/disk/frame-preparation.json').read()"))
            assert json.loads(checkpoint['result']) == dict(saved=1), checkpoint
            checked = await page.evaluate('body=>diskRPC(body)', dict(code=f'''
import hashlib
with open('/disk/frame-{args.mib // 16 - 1:04d}.fits','rb') as file:
    digest=hashlib.file_digest(file,'sha256').hexdigest()
digest
'''))
            import hashlib
            assert checked['result'] == hashlib.sha256(bytes(range(256)) * 65536).hexdigest()
            print('PASS: abrupt worker termination rolls back incomplete writes and preserves committed original bytes', flush=True)
            await context.close()
            profile.cleanup()
    finally:
        server.shutdown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=('chromium', 'webkit'), default='chromium')
    parser.add_argument('--mib', type=int, default=1024)
    args = parser.parse_args()
    if args.mib < 16 or args.mib % 16:
        parser.error('--mib must be a positive multiple of 16')
    asyncio.run(run(args))
