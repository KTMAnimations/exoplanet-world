"""EXOTIC must import offline with identical timing tables on both hosts.

Also exercise Astropy's real download cache across two fresh server interpreters.
Only synthetic reference bytes are written, in the caller's temporary directory.
"""
import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('startup_fixtures', ROOT / 'scripts/test-browser-runtime.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)

PROBE = '''
import hashlib, json, runpy
from pathlib import Path
import numpy as np
from astropy.utils import iers
from astropy.coordinates import EarthLocation
from astropy.time import Time
from browser_support import install_host_transport

def no_network(_request):
    raise AssertionError('EXOTIC import unexpectedly requested reference data: ' + _request)
install_host_transport(no_network)
runpy.run_module('exotic.exotic', run_name='exotic.exotic')
from barycorrpy import PINT_erfautils as pint
assert pint.iers_b_file == iers.IERS_B_FILE
assert iers.conf.auto_download is False
assert iers.conf.auto_max_age is None
np.testing.assert_array_equal(pint.iers_tab['MJD'], iers.IERS_B.open(iers.IERS_B_FILE)['MJD'])
time = Time([2459000.25, 2459000.251], format='jd', scale='utc')
position, velocity = pint.gcrs_posvel_from_itrf(EarthLocation.from_geodetic(-110, 32, 2000), time, time.tt)
timing_result = dict(table_sha256=hashlib.sha256(Path(iers.IERS_B_FILE).read_bytes()).hexdigest(),
                     position=position.tolist(), velocity=velocity.tolist())
json.dumps(timing_result)
'''


async def test(directory, browser_name):
    harness = directory / 'host.mjs'
    harness.write_text('''import {loadRuntime} from ''' + json.dumps((ROOT/'services/worker/app/exotic_runtime.mjs').as_uri()) + ''';
import {readFile,writeFile} from 'node:fs/promises';
const {python}=await loadRuntime(process.argv[2],process.argv[3]);
python.runPython("import sys;sys.path.insert(0,'/science');from browser_support import initialize;initialize()");
const result=python.runPython(await readFile(process.argv[4],'utf8'));
await writeFile(process.argv[5],result);
''')
    cache_test = '''
from astropy.utils.data import download_file
from browser_support import install_host_transport
import base64
calls = []
def reference(request):
    calls.append(request)
    assert FIRST, 'A cached reference was downloaded again'
    return json.dumps(dict(status=200, headers={}, data=base64.b64encode(b'exact synthetic reference bytes').decode()))
install_host_transport(reference)
reference_path = download_file('https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de432s.bsp', cache=True)
assert Path(reference_path).read_bytes() == b'exact synthetic reference bytes'
assert len(calls) == (1 if FIRST else 0)
assert reference_path.startswith('/reference-cache/astropy/')
json.dumps(timing_result)
'''
    for first in (True, False):
        source = directory / 'probe.py'
        source.write_text(PROBE + '\n' + cache_test.replace('FIRST', str(first)))
        await asyncio.to_thread(subprocess.run, ['node', str(harness), str(ROOT/'public/browser'), str(directory/'cache'),
                               str(source), str(directory/'server.json')], check=True)
    expected = json.loads((directory/'server.json').read_text())
    print('PASS: fresh server interpreters import EXOTIC offline and reuse exact cached reference bytes.', flush=True)
    aperture = fixtures.fixture(directory/'fixture.zip')
    server, _ = fixtures.server_for(directory, aperture)
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            options = {'headless': True}
            if browser_name == 'chromium' and os.environ.get('EXOPLANET_TEST_CHROMIUM'):
                options['executable_path'] = os.environ['EXOPLANET_TEST_CHROMIUM']
            browser = await getattr(playwright, browser_name).launch(**options)
            try:
                page = await browser.new_page()
                await page.goto(f'http://127.0.0.1:{server.server_port}/')
                await page.evaluate('''async job => {
                    const worker = new Worker('/test-harness.js'); let id=0; const pending=new Map();
                    worker.onmessage=({data})=>{if(data.event)return;const item=pending.get(data.id);pending.delete(data.id);
                      if(data.error)item.reject(Error(data.error));else item.resolve(data.result);};
                    window.scienceRPC=(command,body={})=>new Promise((resolve,reject)=>{const key=++id;pending.set(key,{resolve,reject});
                      worker.postMessage({...body,id:key,command,jobId:job,origin:location.origin});});
                    await scienceRPC('mount',{file:new File([await(await fetch('/fixture.zip')).arrayBuffer()],'fixture.zip')});
                }''', fixtures.JOB)
                actual = json.loads(await page.evaluate("code=>scienceRPC('evaluate',{code})", PROBE))
                assert actual == expected, 'Bundled timing table or barycentric reference calculations differ'
                print(f'PASS: {browser_name} imports EXOTIC offline; pinned IERS bytes and timing calculations exactly match server.', flush=True)
            finally:
                await browser.close()
    finally:
        server.shutdown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=('chromium', 'webkit'), default='chromium')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='exoplanet-startup-test-') as directory:
        asyncio.run(test(Path(directory), args.browser))
