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
assert iers.IERS.iers_table is None, "Barycorrpy overwrote Astropy's global timing table"
# Include a recent date after the historical B table ends, while still inside
# the bundled A predictions. Do not suppress out-of-range accuracy errors.
time = Time([2459000.25, 2461335.5], format='jd', scale='utc')
combined = iers.earth_orientation_table.get()
assert type(combined) is iers.IERS_A
assert combined['MJD'][0].value < time.mjd[-1] < combined['MJD'][-1].value
np.testing.assert_array_equal(time.delta_ut1_utc, combined.ut1_utc(time).value)
try:
    Time(combined['MJD'][-1].value + 100, format='mjd', scale='utc').ut1
except iers.IERSRangeError:
    pass
else:
    raise AssertionError('Dates outside the bundled predictions were silently extrapolated')
position, velocity = pint.gcrs_posvel_from_itrf(EarthLocation.from_geodetic(-110, 32, 2000), time, time.tt)
timing_result = dict(table_sha256=hashlib.sha256(Path(iers.IERS_B_FILE).read_bytes()).hexdigest(),
                     predictions_sha256=hashlib.sha256(Path(iers.IERS_A_FILE).read_bytes()).hexdigest(),
                     position=position.tolist(), velocity=velocity.tolist())
if Path('/test-reference.bsp').is_file():
    from astropy.utils.data import import_file_to_cache, is_url_in_cache
    from barycorrpy.utc_tdb import JDUTC_to_BJDTDB
    url = 'https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp'
    if not is_url_in_cache(url):
        import_file_to_cache(url, '/test-reference.bsp')
    Path('/test-reference.bsp').unlink()
    bjd, warnings, status = JDUTC_to_BJDTDB(time.jd, ra=31.04275, dec=46.68785, lat=32, longi=-110, alt=2000)
    assert np.all(np.isfinite(bjd)) and np.max(np.abs(bjd-time.jd)) < .02
    timing_result['bjd'] = bjd.tolist()
json.dumps(timing_result)
'''


async def test(directory, browser_name, ephemeris=None):
    harness = directory / 'host.mjs'
    harness.write_text('''import {loadRuntime,mountLimbDarkeningCache} from ''' + json.dumps((ROOT/'services/worker/app/exotic_runtime.mjs').as_uri()) + ''';
import {readFile,writeFile} from 'node:fs/promises';
const {python}=await loadRuntime(process.argv[2],process.argv[3]);
await mountLimbDarkeningCache(python,process.argv[3]+'/ldtk');
python.runPython("import sys;sys.path.insert(0,'/science');from browser_support import initialize;initialize()");
if(process.argv[6])python.FS.writeFile('/test-reference.bsp',new Uint8Array(await readFile(process.argv[6])));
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
# The real LDTk client captures its root at import time, during initialize().
# A second interpreter must use its saved inventory and FITS bytes without FTP.
import io
from astropy.io import fits
import ldtk.client
assert ldtk.client.ldtk_root == '/reference-cache/ldtk'
model_name = 'lte06000-4.00+0.5.PHOENIX-ACES-AGSS-COND-SPECINT-2011.fits'
model = io.BytesIO()
fits.PrimaryHDU(np.array([[1., 2.], [3., 4.]])).writeto(model)
model_bytes = model.getvalue()
model_calls = []
class ModelFTP:
    def __init__(self, host):
        assert FIRST, 'LDTk opened a connection despite its cached model and inventory'
        model_calls.append('connection')
        self.directory = ''
    def login(self): pass
    def close(self): pass
    def cwd(self, directory): self.directory = directory
    def nlst(self): return [model_name] if self.directory == 'Z+0.5' else ['Z+0.5']
    def retrbinary(self, command, callback):
        assert command == 'RETR ' + model_name
        model_calls.append('download')
        callback(model_bytes)
ldtk.client.FTP = ModelFTP
client = ldtk.client.Client(limits=((6000, 6000), (4., 4.), (.5, .5)))
assert client.not_cached == (1 if FIRST else 0)
client.download_uncached_files()
assert len(client.local_filenames) == 1
saved = Path(client.local_filenames[0])
assert str(saved).startswith('/reference-cache/ldtk/')
assert saved.read_bytes() == model_bytes
np.testing.assert_array_equal(fits.getdata(saved), [[1., 2.], [3., 4.]])
assert model_calls.count('download') == (1 if FIRST else 0)
json.dumps(timing_result)
'''
    for first in (True, False):
        source = directory / 'probe.py'
        source.write_text(PROBE + '\n' + cache_test.replace('FIRST', str(first)))
        await asyncio.to_thread(subprocess.run, ['node', str(harness), str(ROOT/'public/browser'), str(directory/'cache'),
                               str(source), str(directory/'server.json'), *([str(ephemeris)] if ephemeris else [])], check=True)
    expected = json.loads((directory/'server.json').read_text())
    print('PASS: fresh server interpreters import EXOTIC offline and reuse exact Astropy and LDTk cached reference bytes.', flush=True)
    aperture = fixtures.fixture(directory/'fixture.zip')
    server, handler = fixtures.server_for(directory, aperture)
    previous_get = handler.do_GET
    def reference_get(self):
        if ephemeris and self.path == '/test-reference.bsp':
            return self.reply(ephemeris.read_bytes(), content_type='application/octet-stream')
        return previous_get(self)
    handler.do_GET = reference_get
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
                if ephemeris:
                    await page.evaluate("code=>scienceRPC('evaluate',{code})", '''
import js
from pathlib import Path
request = js.XMLHttpRequest.new()
request.open('GET', '/test-reference.bsp', False)
request.responseType = 'arraybuffer'
request.send()
assert request.status == 200
Path('/test-reference.bsp').write_bytes(bytes(js.Uint8Array.new(request.response).to_py()))
True
''')
                actual = json.loads(await page.evaluate("code=>scienceRPC('evaluate',{code})", PROBE))
                assert actual == expected, 'Bundled timing table or barycentric reference calculations differ'
                print(f'PASS: {browser_name} imports EXOTIC offline; pinned IERS bytes and timing calculations exactly match server.', flush=True)
                if ephemeris:
                    print(f'PASS: complete historical/recent BJD conversions from cached DE430 match exactly ({browser_name}/server).', flush=True)
            finally:
                await browser.close()
    finally:
        server.shutdown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=('chromium', 'webkit'), default='chromium')
    parser.add_argument('--ephemeris', type=Path, help='Optional existing public DE430 kernel for complete offline BJD validation')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='exoplanet-startup-test-') as directory:
        asyncio.run(test(Path(directory), args.browser, args.ephemeris))
