"""Real Chromium/WASM science and browser recovery tests; no native job service.

Default tests are independent of live science catalogues. --live additionally
runs the full unmodified EXOTIC workflow against public NASA/PHOENIX data and
validates the generated result bundle with the native importer.
"""
import argparse
import asyncio
import base64
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import struct
from pathlib import Path
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import subprocess
import sys

import astropy_iers_data
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
import numpy as np
from photutils.aperture import CircularAperture

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services/worker"))
JOB = "11111111-1111-4111-8111-111111111111"
USER = "00000000-0000-4000-8000-000000000001"
parser = argparse.ArgumentParser()
parser.add_argument("--live", action="store_true")
parser.add_argument("--workspace-only", action="store_true", help="Run real upload/recovery UI flows without repeating the science benchmarks")
parser.add_argument("--science-only", action="store_true", help="Run the native/browser sampler comparison without UI recovery checks")
parser.add_argument("--browser", choices=("chromium", "webkit"), default="chromium")
parser.add_argument("--output", type=Path, help="Keep synthetic validation artifacts in this directory")
args = parser.parse_args() if __name__ == "__main__" else parser.parse_args([])


def fixture(destination, size=128):
    rng = np.random.default_rng(20261021)
    yy, xx = np.mgrid[:size, :size]
    center = 2459550.24314946 + 1000 * 1.0914186657
    stars = [(42, 42, 16000), (90, 42, 14500), (42, 90, 13000), (90, 90, 8000),
             (65, 65, 6000), (20, 20, 3000), (110, 110, 3500), (20, 110, 4000), (110, 20, 4500)]
    first = None
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, timestamp in enumerate(np.linspace(center - .12, center + .12, 45)):
            depth = 1 - .124**2 * np.exp(-((timestamp - center) / .045)**8)
            pixels = np.full((size, size), 300.)
            for star, (x, y, peak) in enumerate(stars):
                pixels += peak * (depth if star == 0 else 1) * np.exp(-(
                    (xx-x-.2*np.sin(index/9))**2 + (yy-y-.2*np.cos(index/9))**2) / (2*1.5**2))
            pixels = rng.poisson(pixels).astype(np.float32)
            if first is None:
                first = pixels
            header = fits.Header({"OBJECT": "WASP-12 b", "TELESCOP": "Synthetic browser validation",
                "BJD_TDB": timestamp, "DATE-OBS": Time(timestamp, format="jd", scale="tdb").utc.isot,
                "EXPTIME": 120., "AIRMASS": 1.15 + .1*(index/45)**2, "FILTER": "V", "PIXSCALE": 1.1,
                "SITELAT": 32., "SITELONG": -110., "SITEELEV": 2000., "XBINNING": 1, "YBINNING": 1, "SATURATE": 60000.})
            data = io.BytesIO()
            fits.writeto(data, pixels, header)
            archive.writestr(f"science/{index:04d}.fits", data.getvalue())
        for folder, kind, value, exposure in (("biases", "Bias Frame", 100., .001), ("darks", "Dark Frame", 110., 120.), ("flats", "Flat Field", 10000., 1.)):
            calibration_header = header.copy()
            calibration_header["IMAGETYP"] = kind
            calibration_header["EXPTIME"] = exposure
            data = io.BytesIO()
            fits.writeto(data, np.full((size, size), value, dtype=np.float32), calibration_header)
            archive.writestr(f"{folder}/raw.fits", data.getvalue())
    return float(CircularAperture((42.2, 41.8), r=4.3).do_photometry(first.astype(float))[0][0])


def server_for(directory, native_aperture, *, port=0):
    class Handler(http.server.SimpleHTTPRequestHandler):
        jobs = {}
        native_job_calls = []
        published = []
        solves = {}
        plate_uploads = []
        plate_reads = 0
        installed_solver = False
        legacy_worker_reads = 0
        versioned_worker_reads = 0
        fail_next_source_read = False
        server_review = None

        def __init__(self, *arguments, **options):
            super().__init__(*arguments, directory=str(ROOT / "public"), **options)

        def log_message(self, *_args):
            pass

        def reply(self, body, status=200, content_type="application/json", headers=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path == "/browser/worker.js":
                type(self).legacy_worker_reads += 1
                # Reproduce an older worker cached under the former stable URL.
                # Its generic JSON reply lacks solve-export's binary image.
                source = (ROOT / "public/browser/worker.js").read_text()
                source, removed = re.subn(r'  if \(command === "solve-export"(?: \|\| command === "solve-copy")?\) \{.*?\n  \}\n', "", source, count=1, flags=re.S)
                assert removed == 1
                return self.reply(source.encode(), content_type="text/javascript", headers={"Cache-Control": "public, max-age=14400"})
            if re.fullmatch(r"/browser/worker-[a-f0-9]{16}\.js", url.path):
                type(self).versioned_worker_reads += 1
                source = (ROOT / "public" / url.path.lstrip("/")).read_text()
                if type(self).fail_next_source_read:
                    type(self).fail_next_source_read = False
                    source += """
const initializeForTest=initialize;
initialize=async(...args)=>{await initializeForTest(...args);
python.FS.filesystems.WORKERFS.reader={readAsArrayBuffer(){throw new DOMException('The object can not be found here.','NotFoundError');}};};
"""
                return self.reply(source.encode(), content_type="text/javascript", headers={"Cache-Control": "no-store"})
            if url.path.startswith("/api/browser/jobs/") and url.path.endswith("/solve"):
                type(self).plate_reads += 1
                context = json.loads(urllib.parse.parse_qs(url.query)["context"][0])
                job = url.path.split("/")[-2]
                result = self.solves.get(job, {**context, "state": "idle", "frame_review_revision": context["revision"], "message": "Ready"})
                return self.reply({**result, "configured": True, "local_astrometry_configured": self.installed_solver, "astap_configured": False, "nova_configured": False})
            if url.path.startswith("/api/browser/runtime/0.26.4/"):
                name = url.path.rsplit("/", 1)[-1]
                asset = ROOT / "public/browser/pyodide/0.26.4" / (name + ".br")
                if not asset.is_file():
                    return self.reply({"error": "Missing runtime asset"}, 404)
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript" if name.endswith(".js") else "application/wasm" if name.endswith(".wasm") else "application/octet-stream")
                self.send_header("Content-Encoding", "br")
                self.send_header("Content-Length", str(asset.stat().st_size))
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                self.end_headers()
                try:
                    self.wfile.write(asset.read_bytes())
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Cancellation deliberately terminates in-flight workers.
                return
            if url.path == "/api/finder-chart":
                if urllib.parse.parse_qs(url.query).get("format") == ["metadata"]:
                    return self.reply({"host":"WASP-12", "chart_id":"TEST", "image_url":"/api/finder-chart?planet_name=WASP-12+b"})
                return self.reply(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aOz8AAAAASUVORK5CYII="), content_type="image/png")
            if url.path == "/fixture.zip":
                return self.reply((directory / "fixture.zip").read_bytes(), content_type="application/zip")
            if url.path == "/stage-browser.js":
                return self.reply((directory / "stage-browser.js").read_bytes(), content_type="text/javascript")
            if url.path.endswith("/browser-source"):
                if "/33333333-3333-4333-8333-333333333333/" in url.path:
                    return self.reply({"error": "The observation transfer could not be verified."}, 413)
                return self.reply((directory / "fixture.zip").read_bytes(), content_type="application/zip", headers={
                    "X-Observation-Name": "fixture.zip", "X-Browser-Source-Receipt": "synthetic-owner-bound-transfer"})
            if url.path == "/test-harness.js":
                # Test-only access to the initialized interpreter; never packaged
                # in production. The production worker exposes JSON commands only.
                return self.reply(b"""importScripts('/browser/worker.js');
const original=globalThis.onmessage;
globalThis.onmessage=async event=>{if(event.data.command==='source-read-failure'){
const fs=python.FS.filesystems.WORKERFS;
if(event.data.enabled){globalThis.originalTestReader=fs.reader;fs.reader={readAsArrayBuffer(){throw new DOMException('The requested file could not be found.','NotFoundError');}};}
else fs.reader=globalThis.originalTestReader;
globalThis.postMessage({id:event.data.id,result:true});}
else if(event.data.command==='evaluate'){
try{
if(event.data.fit){await python.loadPackage(['bokeh'],{checkIntegrity:true});
python.runPython("from browser_support import install_reduction_adapters, install_phoenix_transport; install_reduction_adapters(); install_phoenix_transport()");}
globalThis.postMessage({id:event.data.id,result:python.runPython(event.data.code)});}
catch(error){globalThis.postMessage({id:event.data.id,error:String(error)});}}
else original(event);};""", content_type="text/javascript")
            if url.path == "/api/auth/session":
                return self.reply({"user": {"id": USER, "observerCode": "TEST"}})
            if url.path.endswith("/execution"):
                review = type(self).server_review
                workspace = None if not review else {"version": 1, "revision": review["revision"],
                    "frames": [{key: frame.get(key) for key in ("path", "width", "height", "observed_at")} for frame in review["frames"]],
                    "excluded_frames": review.get("excluded_frames", []), "solutions": []}
                return self.reply({"busy": False, "source_available": True, "workspace": workspace})
            if url.path.endswith("/review") and type(self).server_review:
                return self.reply(type(self).server_review)
            if url.path.startswith("/api/jobs"):
                self.native_job_calls.append(self.path)
                return self.reply({"error": "No native job service exists in this test"}, 500)
            if url.path == "/api/browser/catalog":
                address = urllib.parse.parse_qs(url.query)["url"][0]
                name = address.rsplit("/", 1)[-1]
                if name in {"Leap_Second.dat", "eopc04.1962-now", "finals2000A.all"}:
                    data = Path(astropy_iers_data.__file__).parent / "data" / name
                    return self.reply(data.read_bytes(), content_type="application/octet-stream")
                if not args.live:
                    return self.reply({"error": "Live catalogue access disabled in the hermetic test"}, 503)
                cache = directory / "catalogue-cache"
                cache.mkdir(exist_ok=True)
                target = cache / hashlib.sha256(address.encode()).hexdigest()
                try:
                    if not target.exists():
                        with urllib.request.urlopen(address, timeout=60) as response:
                            target.write_bytes(response.read())
                    return self.reply(target.read_bytes(), content_type="application/octet-stream")
                except (OSError, urllib.error.URLError):
                    return self.reply({"error": "Live public reference download failed"}, 502)
            return super().do_GET()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            if length > 64 * 1024**2:
                return self.reply({"error": "Oversized test request"}, 413)
            data = self.rfile.read(length)
            url = urllib.parse.urlparse(self.path)
            if url.path == "/api/planet-transit-window":
                # Public ephemeris lookup is allowed during Local frame review.
                return self.reply({"planet": None, "candidates": [], "reason": "No published timing in this fixture."})
            if url.path.startswith("/api/browser/jobs/") and url.path.endswith("/solve"):
                context = json.loads(urllib.parse.parse_qs(url.query)["context"][0])
                from app.browser_plate_solve import _image
                try:
                    _image(data)
                except ValueError as error:
                    return self.reply({"error": str(error)}, 422)
                with fits.open(io.BytesIO(data)) as hdul:
                    assert hdul[0].data.shape == (128, 128)
                    assert not {"OBSERVER", "SITELAT", "OBJECT", "TELESCOP"}.intersection(hdul[0].header)
                self.plate_uploads.append(context)
                wcs = WCS(naxis=2)
                wcs.wcs.crpix = [64.5, 64.5]
                wcs.wcs.cdelt = [-.001, .001]
                wcs.wcs.crval = [15., 20.]
                wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
                header = wcs.to_header()
                header["IMAGEW"], header["IMAGEH"] = 128, 128
                text = header.tostring()
                self.solves[url.path.split("/")[-2]] = {**context, "state": "succeeded", "frame_review_revision": context["revision"],
                    "width": 128, "height": 128, "solver": "local-astrometry.net", "execution_location": "server", "message": "Plate solved",
                    "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}
                return self.reply({**context, "state": "queued", "frame_review_revision": context["revision"], "configured": True, "message": "Plate solving on server"})
            if self.path == "/api/browser/jobs":
                body = json.loads(data)
                self.jobs[body["jobId"]] = body
            elif self.path.endswith("/results"):
                job_id = self.path.split("/")[-2]
                expected = self.jobs[job_id]
                from app.local_results import validate_bundle
                package = directory / "browser-result.zip"
                package.write_bytes(data)
                staging = directory / "validated-result"
                staging.mkdir(exist_ok=True)
                result = validate_bundle(package, staging, job_id=job_id,
                    attempt=self.headers["x-local-attempt"], source_sha256=expected["checksumSha256"], observer_code="TEST")
                self.published.append(result["metadata"].model_dump(mode="json"))
            elif not self.path.startswith("/api/browser/"):
                self.native_job_calls.append(self.path)
                return self.reply({"error": "Unexpected server request"}, 500)
            return self.reply({"connected": True, "accepted": True})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, Handler


SCIENCE = """
from pathlib import Path
import hashlib
import json
import numpy as np
from app.calibration import read_image
from photutils.aperture import CircularAperture
import ccdproc
from astropy.nddata import CCDData
import astropy.units as u
from exotic.api.elca import lc_fitter, transit
from app.exotic_sampling import reproducible_sampling
data, _ = read_image(Path('/observations/JOB/dataset/science/0000.fits'))
aperture = float(CircularAperture((42.2, 41.8), r=4.3).do_photometry(data)[0][0])
assert abs(aperture - EXPECTED_APERTURE) < 1e-7, (aperture, EXPECTED_APERTURE)
science = CCDData(np.arange(16.).reshape(4,4)+100, unit=u.adu)
bias = CCDData(np.full((4,4),20.), unit=u.adu)
flat = CCDData(np.full((4,4),5000.), unit=u.adu)
calibrated = ccdproc.flat_correct(ccdproc.subtract_bias(science,bias),flat)
np.testing.assert_allclose(calibrated.data,science.data-20,rtol=0,atol=1e-12)
reference = json.loads(NATIVE_REFERENCE)
def sample():
    import copy, random
    values = copy.deepcopy(reference['inputs'])
    # Stand in for EXOTIC's own seed, as in the native reference.
    np.random.seed(20261021)
    random.seed(20261021)
    with reproducible_sampling(portable=True) as protocol:
        result = lc_fitter(*(np.asarray(value) for value in values[:4]), *values[4:], mode='ns', verbose=False)
    assert protocol['fits'][0]['input_sha256'] == reference['input_sha256']
    return result
fit = sample()
assert fit.ns_type=='ultranest'
np.testing.assert_allclose(np.median(fit.detrended/fit.transit), 1., rtol=0, atol=1e-12)
np.testing.assert_allclose(fit.chi2, -2*fit.results['maximum_likelihood']['logl'], rtol=1e-9, atol=1e-9)
assert abs(fit.parameters['rprs']-.1)<.002, fit.parameters
assert abs(fit.parameters['tmid']-2460641.5)<.0005, fit.parameters
assert np.isfinite(list(fit.errors.values())).all()
assert fit.parameters == reference['parameters']
assert fit.errors == reference['errors']
assert hashlib.sha256(np.asarray(fit.results['weighted_samples']['points'], dtype='<f8').tobytes()).hexdigest() == reference['points_sha256']
np.random.uniform(size=8192)
repeated = sample()
assert fit.parameters == repeated.parameters
assert fit.errors == repeated.errors
np.testing.assert_array_equal(fit.results['weighted_samples']['points'], repeated.results['weighted_samples']['points'])
figure,_ = fit.plot_bestfit()
figure.savefig('/observations/JOB/synthetic-fit.png')
from PIL import Image
with Image.open('/observations/JOB/synthetic-fit.png') as image:
    assert image.format=='PNG'
    image.verify()
json.dumps(dict(aperture=aperture,sampler=fit.ns_type,rprs=fit.parameters['rprs'],tmid=fit.parameters['tmid'],errors=fit.errors,
    native_parameter_deltas={key:fit.parameters[key]-reference['parameters'][key] for key in reference['errors']},
    native_error_deltas={key:fit.errors[key]-reference['errors'][key] for key in reference['errors']}))
"""


def sampler_reference(extended=False):
    import copy
    from exotic.api.elca import lc_fitter, transit
    from app.exotic_sampling import reproducible_sampling
    prior = dict(rprs=.1, per=3., ars=12., ecc=0., inc=88.5, omega=90., tmid=2460641.5,
                 u0=.4,u1=.2,u2=.1,u3=.05,a1=1.,a2=0.)
    times = np.linspace(prior['tmid']-.08,prior['tmid']+.08,60)
    airmass = np.linspace(1.,1.8,len(times)) if extended else np.ones(len(times))
    flux = transit(times,prior)*np.exp((.015 if extended else 0)*airmass)+np.sin(np.arange(len(times)))*2e-5
    bounds = dict(rprs=[.07,.13],tmid=[prior['tmid']-.005,prior['tmid']+.005])
    if extended:
        bounds.update(rprs=[0.,.125],inc=[83.5,90.],a2=[-3.,3.])
    inputs = [times,flux,np.full(len(times),.0002),airmass,prior,bounds]
    import random
    np.random.seed(20261021)
    random.seed(20261021)
    with reproducible_sampling(portable=True) as protocol:
        fit = lc_fitter(*copy.deepcopy(inputs),mode='ns',verbose=False)
    return json.dumps({'inputs':[value.tolist() if isinstance(value,np.ndarray) else value for value in inputs],
                       'parameters':fit.parameters,'errors':fit.errors,
                       'points_sha256':hashlib.sha256(np.asarray(fit.results['weighted_samples']['points'],dtype='<f8').tobytes()).hexdigest(),
                       'input_sha256':protocol['fits'][0]['input_sha256']},allow_nan=False)


async def tests(directory, handler, origin, expected):
    from playwright.async_api import async_playwright
    reference = None if args.workspace_only else sampler_reference()
    async with async_playwright() as playwright:
        options = {"headless": True}
        if args.browser == "chromium" and os.environ.get("EXOPLANET_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["EXOPLANET_TEST_CHROMIUM"]
        if args.browser == "webkit" and os.environ.get("EXOPLANET_TEST_WEBKIT"):
            options["executable_path"] = os.environ["EXOPLANET_TEST_WEBKIT"]
        if args.browser == "webkit":
            # WebKit's ephemeral Playwright sessions cannot persist File/Blob
            # values. Use an isolated disk profile, as a normal Safari window does.
            context = await playwright.webkit.launch_persistent_context(str(directory / "webkit-profile"), **options)
            browser = context.browser
        else:
            browser = await playwright.chromium.launch(**options)
            context = await browser.new_context()
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        # Start with a real pre-upgrade record. Opening the new workspace must
        # retain its source without trying to copy/rewrite it during upgrade.
        legacy_id = "44444444-4444-4444-8444-444444444444"
        await page.goto(origin + "/")
        await page.evaluate("""async ({id,user})=>{
          const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',2);
            r.onupgradeneeded=()=>{r.result.createObjectStore('observations',{keyPath:'id'}).createIndex('userId','userId');};
            r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
          const file=new File([await(await fetch('/fixture.zip')).arrayBuffer()],'legacy-fixture.zip');
          const now=new Date().toISOString();
          const job={id,attempt:crypto.randomUUID(),recoveryKey:'a'.repeat(43),sourceName:file.name,sourceSize:file.size,checksumSha256:null,
            state:'failed',progress:0,message:'Legacy browser run interrupted',error:'Original file-read error',createdAt:now,updatedAt:now,
            target:null,telescope:null,observedAt:null,frameCount:null,artifacts:[],synced:false,registered:false,syncError:'',sequence:0};
          await new Promise((resolve,reject)=>{const t=db.transaction('observations','readwrite');t.objectStore('observations').add({id,userId:user,job,file});t.oncomplete=resolve;t.onerror=()=>reject(t.error);});db.close();
        }""", {"id": legacy_id, "user": USER})
        await page.goto(origin + "/browser/index.html")
        await page.get_by_text("Choose a ZIP or EXOTIC report", exact=True).wait_for()
        assert await page.get_by_role("radio", name="Local", exact=True).is_checked()
        assert await page.get_by_role("link", name="Run on the server").get_attribute("href") == "/observations/new?execution=server"
        if not args.workspace_only:
            # Use the real shipped worker and exact source bundle in a test wrapper.
            await page.evaluate("""async ({job,fileUrl})=>{
              const worker=new Worker('/test-harness.js');window.scienceWorker=worker;
              let id=0;const pending=new Map();window.scienceLogs=[];
              worker.onmessage=({data})=>{if(data.event){if(data.log)window.scienceLogs.push(data.log);return;}
                const next=pending.get(data.id);pending.delete(data.id);
                if(data.error)next.reject(Error(data.error+'\\n'+window.scienceLogs.slice(-40).join('\\n')));else next.resolve(data.result);};
              window.scienceRPC=(command,body={})=>new Promise((resolve,reject)=>{const key=++id;pending.set(key,{resolve,reject});
                worker.postMessage({...body,id:key,command,jobId:job,origin:location.origin});});
              await window.scienceRPC('mount',{file:new File([await(await fetch(fileUrl)).arrayBuffer()],'fixture.zip')});
              await window.scienceRPC('inspect',{observerCode:'TEST'});
            }""", {"job": JOB, "fileUrl": origin + "/fixture.zip"})
            alignment = json.loads(await page.evaluate("code=>window.scienceRPC('evaluate',{code})",
                (ROOT / "scripts/fixtures/alignment-memory.py").read_text()))
            assert alignment['exact'] and alignment['fallback_calls'] == 4
            print("Large-image browser alignment: PASS", alignment, flush=True)
            science = SCIENCE.replace("JOB", JOB).replace("EXPECTED_APERTURE", repr(expected)).replace("NATIVE_REFERENCE", repr(reference))
            result = json.loads(await page.evaluate("code=>window.scienceRPC('evaluate',{code,fit:true})", science))
            print("WASM aperture/native parity, CCDProc calibration, UltraNest native/browser fit parity, repeatability and PNG: PASS", result, flush=True)
            reference_full = sampler_reference(extended=True)
            science_full = SCIENCE.replace("JOB", JOB).replace("EXPECTED_APERTURE", repr(expected)).replace("NATIVE_REFERENCE", repr(reference_full))
            result_full = json.loads(await page.evaluate("code=>window.scienceRPC('evaluate',{code})", science_full))
            print("Four-parameter EXOTIC fit (radius, timing, inclination, airmass): native/browser parity and exact browser repeatability: PASS", result_full, flush=True)
            guided_test = (ROOT / "services/worker/tests/test_guided_astrometry.py").read_text()
            guided_test = guided_test[:guided_test.index("@pytest.mark.parametrize")]
            guided_test += "\nfor mirrored in (False, True):\n    image, header, hints, catalog, points, coordinates = field(mirrored)\n    result, metrics = solve(image, header, '', hints=hints, catalog=catalog)\n    predicted = np.column_stack(WCS(result).world_to_pixel(coordinates))\n    assert np.max(np.linalg.norm(predicted-points, axis=1)) < .03\n    assert metrics['matched_stars'] >= 25\nTrue"
            guided_test = guided_test.replace("import pytest\n", "")
            assert await page.evaluate("code=>window.scienceRPC('evaluate',{code})", guided_test)
            print("Real WASM plate solving of rotated and mirrored fields, independently validated against catalog positions: PASS", flush=True)
            target_measurements = json.loads(await page.evaluate("code=>window.scienceRPC('evaluate',{code})", '''
    from pathlib import Path
    import base64, json
    import numpy as np
    from astropy.io import fits
    from app.target_check import check_reference_target
    from app.reference_context import review_revision
    target_root = Path('/tmp/target-check-validation')
    target_dataset = target_root / 'dataset'
    target_dataset.mkdir(parents=True, exist_ok=True)
    target_file = target_dataset / 'reference.fits.fz'
    target_y, target_x = np.mgrid[:64,:64]
    target_pixels = (100 + 800*np.exp(-((target_x-16.2)**2+(target_y-16.4)**2)/6)
                    + 1000*np.exp(-((target_x-48.3)**2+(target_y-48.1)**2)/6)).astype(np.float32)
    target_mask = np.zeros((64,64), dtype=np.uint8)
    target_mask[16,16] = 2
    target_header = fits.Header({'ORIGIN':'LCOGT','RLEVEL':91,'L1IDBIAS':'bias.fits','L1IDFLAT':'flat.fits'})
    fits.HDUList([fits.PrimaryHDU(),fits.CompImageHDU(target_pixels,target_header,name='SCI'),
                  fits.CompImageHDU(target_mask,name='BPM')]).writeto(target_file, overwrite=True)
    target_review = {'color_review_version':1,'frames':[{'path':target_file.name,'width':64,'height':64,'error':None}]}
    (target_root/'observation-review.json').write_text(json.dumps(target_review))
    target_original = target_file.read_bytes()
    target_result = check_reference_target(target_dataset,target_file.name,[16,16],review_revision(target_review))
    assert target_result['state'] == 'warning' and target_result['reason'] == 'saturated'
    assert target_result['blocking'] is False
    assert target_result['measurement']['runtime'] == 'wasm' and target_result['measurement']['available'] is False
    assert target_result['saturated_pixels'] == 1
    target_healthy = check_reference_target(target_dataset,target_file.name,[48,48])
    assert target_healthy['state'] == 'clear' and target_healthy['measurement']['available'] is True
    assert target_file.read_bytes() == target_original
    json.dumps({'masked':target_result,'healthy':target_healthy,'review':target_review,
                'source':base64.b64encode(target_original).decode()},allow_nan=False)
    '''))
            # Feed those exact browser-written FITS bytes through the native host's
            # production entry point, which must use WASM rather than native SciPy.
            from unittest.mock import patch
            from app.exotic_reduction import TargetCheckBusy, reference_target_check
            target_host = directory / "target-host"
            (target_host / "dataset").mkdir(parents=True)
            (target_host / "dataset/reference.fits.fz").write_bytes(base64.b64decode(target_measurements["source"]))
            (target_host / "observation-review.json").write_text(json.dumps(target_measurements["review"]))
            with patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": str(directory / "target-runtime")}):
                for label, pixel in (("masked", (16, 16)), ("healthy", (48, 48))):
                    # Checks run in the background; callers poll the same task until it completes.
                    for _ in range(1200):
                        try:
                            portable = reference_target_check(target_host / "dataset", "reference.fits.fz", pixel, target_measurements[label]["revision"])
                            break
                        except TargetCheckBusy:
                            await asyncio.sleep(0.25)
                    else:
                        raise AssertionError(f"The {label} target check did not finish")
                    assert portable == target_measurements[label], (portable, target_measurements[label])
            print("Real browser/server WASM target initialization: exact parameter parity, saturation advisory and unchanged pixels: PASS", flush=True)
            if args.science_only:
                await browser.close()
                return
            analysis = await page.evaluate("""async()=>{
              const review=await scienceRPC('review');const reference_file=review.frames[0].path,revision=review.revision;
              const suggestions=await scienceRPC('suggestions',{reference_file,revision,planet_name:'WASP-12 b',target:[42,42],filter_name:'V',method:'hybrid',calibrated:false});
              const diagnostics=await scienceRPC('diagnostics',{reference_file,revision,target:[42,42],comparisons:[[90,42],[42,90]],excluded_frames:[]});
              return {suggestions:suggestions.stars.length,measured:diagnostics.stars.map(star=>star.measured_frames),failures:diagnostics.alignment_failures};
            }""")
            assert analysis["suggestions"] >= 2 and analysis["measured"] == [45, 45] and analysis["failures"] == 0, analysis
            print("Browser comparison detection and 45-frame tracking: PASS", analysis, flush=True)
            # Import a completed plate solution and exclusions into the real WASM
            # filesystem, then export them through the same handoff used by the UI.
            handoff_review = await page.evaluate("scienceRPC('review')")
            wcs = WCS(naxis=2)
            wcs.wcs.crpix = [64.5, 64.5]; wcs.wcs.cdelt = [-.001, .001]
            wcs.wcs.crval = [15., 20.]; wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
            text = wcs.to_header().tostring()
            portable = {"version": 1, "revision": handoff_review["revision"],
                "frames": [{key: frame.get(key) for key in ("path", "width", "height", "observed_at")} for frame in handoff_review["frames"]],
                "excluded_frames": [handoff_review["frames"][2]["path"]], "solutions": [{
                    "state": "succeeded", "reference_file": handoff_review["frames"][0]["path"],
                    "frame_review_revision": handoff_review["revision"], "planet_name": "WASP-12 b",
                    "width": 128, "height": 128, "calibrated": False, "geometry_preserved": True,
                    "solver": "local-astrometry.net", "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}]}
            await page.evaluate("workspace=>scienceRPC('workspace-import',{workspace})", portable)
            exported = await page.evaluate("scienceRPC('workspace-export')")
            assert exported["excluded_frames"] == portable["excluded_frames"]
            assert len(exported["solutions"]) == 2
            assert all(solution["wcs_sha256"] == portable["solutions"][0]["wcs_sha256"] for solution in exported["solutions"])
            assert await page.evaluate("scienceRPC('source-checksum')") == hashlib.sha256((directory / "fixture.zip").read_bytes()).hexdigest()
            print("Real WASM handoff preserves solved WCS in raw/calibrated views, exclusions and original checksum: PASS", flush=True)
            await page.evaluate("scienceRPC('source-read-failure',{enabled:true})")
            missing = await page.evaluate("""async()=>{
              try {await scienceRPC('inspect',{observerCode:'TEST'});return '';}
              catch(error){return String(error);}
            }""")
            assert "NotFoundError" in missing and "saved observation file" in missing, missing
            assert "fatally" not in missing, missing
            assert await page.evaluate("scienceRPC('evaluate',{code:'6*7'})") == 42
            await page.evaluate("scienceRPC('source-read-failure',{enabled:false})")
            print("Missing source surfaces as a file error without fatally poisoning Pyodide: PASS", flush=True)
            await page.evaluate("window.scienceWorker.terminate()")
        # Exercise the actual UI's local fetch adapter and IndexedDB, not mocks
        # of those components. The test host has no /api/jobs service at all.
        # The website's default intake streams originals to OPFS, then opens
        # a separate document. Exercise that exact helper and fresh-page recovery.
        await page.add_script_tag(url=origin + "/stage-browser.js")
        # Use an actual disk File, as the upload picker does. WebKit cannot
        # reliably read a large synthetic Blob assembled from repeated buffers.
        original = (directory / "fixture.zip").read_bytes()
        end = bytearray(original[-22:])
        offset = struct.unpack_from('<I', end, 16)[0]
        padding = 257 * 1024**2 - len(original)
        struct.pack_into('<I', end, 16, offset + padding)
        with (directory / "large.zip").open('wb') as large:
            large.write(original[:offset])
            large.seek(padding, 1)
            large.write(original[offset:-22])
            large.write(end)
        await page.evaluate("document.body.insertAdjacentHTML('beforeend','<input id=large-file-test type=file hidden>')")
        await page.locator('#large-file-test').set_input_files(directory / "large.zip")
        large_size = await page.evaluate("""async()=>{
            const file=document.getElementById('large-file-test').files[0];
            const job=await BrowserStageTest.stageBrowserUpload({id:USER,observerCode:'TEST'},file);
            const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',3);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
            const record=await new Promise((resolve,reject)=>{const r=db.transaction('observations').objectStore('observations').get(job.id);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
            await new Promise((resolve,reject)=>{const t=db.transaction('observations','readwrite');t.objectStore('observations').delete(job.id);t.oncomplete=resolve;t.onerror=()=>reject(t.error);});
            db.close();
            if(record.file)throw Error('New originals must not be duplicated in IndexedDB');
            const local=await(await navigator.storage.getDirectory()).getDirectoryHandle('exoplanet-local-v1');
            const observation=await local.getDirectoryHandle(record.source.key);
            const handle=await(await observation.getDirectoryHandle('sources')).getFileHandle(record.source.file);
            const size=(await handle.getFile()).size;
            await local.removeEntry(record.source.key,{recursive:true});
            return {declared:job.sourceSize,saved:size};
        }""".replace("USER", json.dumps(USER)))
        assert large_size == {"declared": 257 * 1024**2, "saved": 257 * 1024**2}, large_size
        assert not handler.native_job_calls, handler.native_job_calls
        print("Browser streams inputs above 256 MiB to OPFS with small IndexedDB references and no server upload: PASS", flush=True)
        # The standalone workspace holds the account gate; an isolated profile has no open observation.
        release_context = await playwright.webkit.launch_persistent_context(str(directory / "webkit-release-profile"), **options) if args.browser == "webkit" else await browser.new_context()
        release_page = await release_context.new_page()
        await release_page.goto(origin + "/")
        await release_page.add_script_tag(url=origin + "/stage-browser.js")
        released = await release_page.evaluate("""async user=>{
            const open=()=>new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',3);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
            const get=async(name,id)=>{const db=await open();try{return await new Promise((resolve,reject)=>{const r=db.transaction(name).objectStore(name).get(id);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});}finally{db.close();}};
            const sources=async key=>{try{await(await(await(await navigator.storage.getDirectory()).getDirectoryHandle('exoplanet-local-v1')).getDirectoryHandle(key)).getDirectoryHandle('sources');return true;}
              catch(error){if(error.name==='NotFoundError')return false;throw error;}};
            const file=new File([await(await fetch('/fixture.zip')).arrayBuffer()],'fixture.zip');
            const ids=[];
            for(let i=0;i<2;i++){
              const job=await BrowserStageTest.stageBrowserUpload({id:user,observerCode:'TEST'},file);
              const db=await open();
              await new Promise((resolve,reject)=>{const t=db.transaction('observation-state','readwrite');
                t.objectStore('observation-state').put({id:job.id,userId:user,job:{...job,state:i===0?'succeeded':'ready',pendingInspection:false}});t.oncomplete=resolve;t.onerror=()=>reject(t.error);});
              db.close();ids.push(job.id);
            }
            await BrowserStageTest.releaseSubmittedOriginals(user,[{id:ids[0],state:'succeeded'},
              {id:ids[1],state:'ready',execution:{kind:'local',runtime:'browser'}}]);
            const [released,kept]=await Promise.all(ids.map(id=>get('observations',id)));
            const state=await get('observation-state',ids[0]);
            return {releasedSource:Boolean(released.source),releasedFiles:await sources(released.job.storageKey),releasedAt:Boolean(state.job.originalsReleased),
              keptSource:Boolean(kept.source),keptFiles:await sources(kept.job.storageKey)};
        }""", USER)
        assert released == {"releasedSource": False, "releasedFiles": False, "releasedAt": True, "keptSource": True, "keptFiles": True}, released
        await release_context.close()
        print("Browser cleanup releases finished originals in OPFS and preserves an active review: PASS", flush=True)
        staged_id = await page.evaluate("""async()=>{
            const file=new File([await(await fetch('/fixture.zip')).arrayBuffer()],'fixture.zip');
            return (await BrowserStageTest.stageBrowserUpload({id:USER,observerCode:'TEST'},file)).id;
        }""".replace("USER", json.dumps(USER)))
        await page.goto(origin + "/browser/index.html#job=" + staged_id)
        await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
        job_id = await page.evaluate("new URLSearchParams(location.hash.slice(1)).get('job')")
        review = await page.evaluate("async id=>(await fetch('/api/jobs/'+id+'/review')).json()", job_id)
        assert "frames" in review, (job_id, review, await page.locator("body").inner_text())
        assert len(review["frames"]) == 45 and review["on_demand_calibration"], review
        # Opening a review does not wait for all frame checks. The same checks
        # proceed independently of polling, yielding to foreground actions.
        preparation = review["frame_preparation"]
        assert preparation["completed"] < 45, preparation
        for _ in range(900):
            preparation = await page.evaluate("async ({id,revision})=>(await fetch('/api/jobs/'+id+'/review/preparation?revision='+revision)).json()", {"id": job_id, "revision": review["revision"]})
            if preparation["state"] == "succeeded":
                break
            assert preparation["state"] != "failed", preparation
            await asyncio.sleep(.2)
        assert preparation["state"] == "succeeded", preparation
        assert preparation["frames"][review["frames"][0]["path"]]["calibration"]["applied"] == ["bias", "dark", "flat"]
        print("Review opens before optional checks; incremental preparation preserves native calibration and sequence screening: PASS", flush=True)
        storage = await page.evaluate("""async id=>{
          const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',3);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
          const get=name=>new Promise((resolve,reject)=>{const r=db.transaction(name).objectStore(name).get(id);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
          const source=await get('observations'),state=await get('observation-state');db.close();
          return {sourceState:source.job.state,sourcePending:source.job.pendingInspection,state:state.job.state,snapshot:state.snapshot.size};
        }""", job_id)
        assert storage["sourceState"] == "queued" and storage["sourcePending"] is True, storage
        assert storage["state"] == "ready" and storage["snapshot"] > 0, storage
        await page.evaluate("""async ({id,review})=>{const r=await fetch('/api/jobs/'+id+'/review',{method:'PATCH',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({revision:review.revision,excluded_frames:[review.frames[1].path]})});if(!r.ok)throw Error(await r.text());}""", {"id": job_id, "review": review})
        await page.reload()
        await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for()
        recovered = await page.evaluate("async id=>(await fetch('/api/jobs/'+id+'/review')).json()", job_id)
        assert recovered["excluded_frames"] == [review["frames"][1]["path"]]
        await page.get_by_role("img", name="Review frame 1", exact=True).wait_for(timeout=180000)
        assert not errors, errors
        # Frame browsing intentionally preempts optional analysis. Drain the
        # viewer's overview preloads before testing the analysis lifecycle.
        await page.evaluate("""async id=>{
          for(const index of [0,1,2,3,4,5,6,7,8,42,43,44]){
            const response=await fetch('/api/jobs/'+id+'/frames/'+index+'?view=calibrated&resolution=preview');
            if(!response.ok)throw Error(await response.text());
            await response.json();
          }
        }""", job_id)
        client_analysis = await page.evaluate("""async ({id,review})=>{
          const post=async(path,body)=>(await fetch('/api/jobs/'+id+'/'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
          const reference_file=review.frames[0].path,revision=review.revision;
          const choice={reference_file,revision,planet_name:'WASP-12 b',target:[42,42],filter_name:'V',calibrated:false,method:'hybrid'};
          let suggestions=await post('selection/suggestions',choice);
          const query=new URLSearchParams({method:'hybrid',calibrated:'false',filter_name:'V',target_y:'42',target_x:'42',planet_name:'WASP-12 b',revision,reference_file});
          for(let i=0;i<300&&['queued','solving'].includes(suggestions.state);i++){await new Promise(r=>setTimeout(r,100));suggestions=await(await fetch('/api/jobs/'+id+'/selection/suggestions?'+query)).json();}
          const selection={reference_file,revision,target:[42,42],comparisons:[[90,42],[42,90]],excluded_frames:review.excluded_frames};
          let diagnostics=await post('diagnostics',selection);
          for(let i=0;i<600&&['queued','running','solving'].includes(diagnostics.state);i++){await new Promise(r=>setTimeout(r,100));diagnostics=await post('diagnostics?status=true',selection);}
          return {suggestions,diagnostics};
        }""", {"id": job_id, "review": recovered})
        assert client_analysis["suggestions"]["state"] == "succeeded", client_analysis["suggestions"]
        assert client_analysis["diagnostics"]["state"] == "succeeded", client_analysis["diagnostics"]
        assert client_analysis["diagnostics"]["completed_frames"] == client_analysis["diagnostics"]["total_frames"] == 44
        filtered = await page.evaluate("""async ({id,review})=>{
          const request=async(path,method,body)=>{
            const response=await fetch('/api/jobs/'+id+'/'+path,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
            if(!response.ok)throw Error(await response.text());
            return response.json();
          };
          const revision=review.revision, excluded_frames=[...review.excluded_frames,review.frames[10].path];
          await request('review','PATCH',{revision,excluded_frames});
          const saved=await request('diagnostics?status=true','POST',{reference_file:review.frames[0].path,revision,
            target:[42,42],comparisons:[[90,42],[42,90]],excluded_frames});
          await request('review','PATCH',{revision,excluded_frames:review.excluded_frames});
          return saved;
        }""", {"id": job_id, "review": recovered})
        assert filtered["state"] == "succeeded" and filtered["total_frames"] == filtered["completed_frames"] == 43, filtered["state"]
        assert filtered["points"] == [point for point in client_analysis["diagnostics"]["points"] if point["file"] != recovered["frames"][10]["path"]]
        print("Exclusion reuses the 43 remaining measurements without starting a scan: PASS", flush=True)
        await page.screenshot(path=str(directory / "browser-workspace.png"), full_page=True)
        print("Browser upload, calibrated review, IndexedDB recovery, exclusions and analysis lifecycle: PASS", flush=True)
        if not args.live:
            assert not handler.plate_uploads, "Review without an installed solver must stay local"
            handler.installed_solver = True
            applied = await page.evaluate("""async ({id,review})=>{
              // Request a different comparison set so this is an in-flight check, not the just-saved result.
              const optional={reference_file:review.frames[0].path,revision:review.revision,target:[42,42],comparisons:[[43,91]],excluded_frames:review.excluded_frames};
              const check=await(await fetch('/api/jobs/'+id+'/diagnostics',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(optional)})).json();
              if(check.state!=='queued')throw Error(JSON.stringify(check));
              const choice={reference_file:review.frames[0].path,revision:review.revision,planet_name:'WASP-12 b',calibrated:false,solver:'auto',force:true};
              let result=await(await fetch('/api/jobs/'+id+'/selection/solve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(choice)})).json();
              if(result.state!=='queued')throw Error(JSON.stringify(result));
              const stopped=await(await fetch('/api/jobs/'+id+'/diagnostics?status=true',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(optional)})).json();
              if(stopped.state!=='cancelled')throw Error('Comparison check blocked plate solving: '+JSON.stringify(stopped));
              const preserved=await(await fetch('/api/jobs/'+id+'/review')).json();
              if(JSON.stringify(preserved.excluded_frames)!==JSON.stringify(review.excluded_frames))throw Error('Frame exclusions lost on priority change');
              const search=new URLSearchParams({...choice,calibrated:'false'});
              for(let i=0;i<100&&result.state!=='succeeded';i++)result=await(await fetch('/api/jobs/'+id+'/selection/solve?'+search)).json();
              return result;
            }""", {"id": job_id, "review": recovered})
            assert applied["state"] == "succeeded" and applied["solver"] == "local-astrometry.net", applied
            assert applied["execution_location"] == "server" and applied["chart_projection_version"] == 4, applied
            assert len(handler.plate_uploads) == 1
            reads = handler.plate_reads
            retained = await page.evaluate("""async ({id,review})=>{
              const save=async excluded_frames=>{
                const r=await fetch('/api/jobs/'+id+'/review',{method:'PATCH',headers:{'Content-Type':'application/json'},
                  body:JSON.stringify({revision:review.revision,excluded_frames})});
                if(!r.ok)throw Error(await r.text());
              };
              await save([...review.excluded_frames,review.frames[12].path]);
              const search=new URLSearchParams({reference_file:review.frames[0].path,revision:review.revision,planet_name:'WASP-12 b',calibrated:'false'});
              const status=await(await fetch('/api/jobs/'+id+'/selection/solve?'+search)).json();
              await save(review.excluded_frames);
              return status;
            }""", {"id": job_id, "review": recovered})
            assert retained == applied and handler.plate_reads == reads and len(handler.plate_uploads) == 1
            print("Excluding a later frame keeps the solved reference without contacting the solver: PASS", flush=True)
            calibrated = await page.evaluate("""async ({id,review})=>{
              const choice={reference_file:review.frames[0].path,revision:review.revision,planet_name:'WASP-12 b',calibrated:true,solver:'auto',force:true};
              let result=await(await fetch('/api/jobs/'+id+'/selection/solve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(choice)})).json();
              if(result.state!=='queued')throw Error(JSON.stringify(result));
              const search=new URLSearchParams({...choice,calibrated:'true'});
              for(let i=0;i<100&&result.state!=='succeeded';i++)result=await(await fetch('/api/jobs/'+id+'/selection/solve?'+search)).json();
              return result;
            }""", {"id": job_id, "review": recovered})
            assert calibrated["state"] == "succeeded" and calibrated["calibrated"] is True, calibrated
            assert len(handler.plate_uploads) == 2
            assert handler.versioned_worker_reads and (args.workspace_only or handler.legacy_worker_reads)
            handler.solves.pop(job_id)
            await page.reload()
            await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
            restored = await page.evaluate("""async ({id,review})=>{
              const search=new URLSearchParams({reference_file:review.frames[0].path,revision:review.revision,planet_name:'WASP-12 b',calibrated:'false'});
              return (await fetch('/api/jobs/'+id+'/selection/solve?'+search)).json();
            }""", {"id": job_id, "review": recovered})
            assert restored["state"] == "succeeded" and restored["wcs_sha256"] == applied["wcs_sha256"], restored
            assert len(handler.plate_uploads) == 2, [(item["calibrated"], item.get("force")) for item in handler.plate_uploads]
            assert not handler.native_job_calls, handler.native_job_calls
            print("Foreground plate solving interrupts comparison checks; raw/calibrated exports pass native FITS validation; saved WCS recovers: PASS", flush=True)
            before_failure = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id)
            await page.evaluate("async id=>fetch('/api/jobs/'+id+'/cancel',{method:'POST'})", job_id)
            handler.fail_next_source_read = True
            worker_count = handler.versioned_worker_reads
            await page.get_by_role("button", name="Restore observation and edit").click()
            try:
                await page.get_by_role("alert").filter(has_text="Original file unavailable. Reconnect it.").wait_for(timeout=60000)
            except Exception:
                print("Source failure diagnostic:", (await page.locator('body').inner_text())[:7000], flush=True)
                print("Source failure job:", await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id), flush=True)
                raise
            failed = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id)
            assert failed['error'] == 'Original file unavailable. Reconnect it.' and 'fatally' not in failed['logTail'], failed
            assert 'NotFoundError' in failed['logTail']
            assert "The object can not be found here." in failed["logTail"], failed["logTail"]
            # UI updates precede the queued IndexedDB commit. Wait for its
            # durable state rather than racing the earlier raw-error record.
            await page.wait_for_function("""async ({id,expected})=>{
              const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('exoplanet-browser-workspace',3);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
              const record=await new Promise((resolve,reject)=>{const r=db.transaction('observation-state').objectStore('observation-state').get(id);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});db.close();return record.job.error===expected;
            }""", arg={"id": job_id, "expected": failed["error"]}, timeout=20000)
            await page.get_by_role("button", name="Restore observation and edit").click()
            await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
            assert handler.versioned_worker_reads >= worker_count + 2
            after_failure = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id)
            assert (after_failure["attempt"], after_failure["checksumSha256"]) == (before_failure["attempt"], before_failure["checksumSha256"])
            failure_review = await page.evaluate("async id=>(await fetch('/api/jobs/'+id+'/review')).json()", job_id)
            assert failure_review["excluded_frames"] == recovered["excluded_frames"]
            print("Safari missing-object error stays recoverable; Restore remounts the saved source with its original review and attempt: PASS", flush=True)
            await page.evaluate("async id=>fetch('/api/jobs/'+id+'/cancel',{method:'POST'})", job_id)
            # Reconnection is offered for unreadable input, not healthy Stop.
            handler.fail_next_source_read = True
            await page.get_by_role("button", name="Restore observation and edit").click()
            try:
                await page.get_by_role("alert").filter(has_text="Original file unavailable. Reconnect it.").wait_for(timeout=60000)
            except Exception:
                print("Source failure diagnostic:", (await page.locator('body').inner_text())[:7000], flush=True)
                print("Source failure job:", await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id), flush=True)
                raise
            wrong_source = bytearray((directory / "fixture.zip").read_bytes())
            wrong_source[0] ^= 1
            await page.get_by_label("Reconnect original file").set_input_files({"name": "wrong.zip", "mimeType": "application/zip", "buffer": bytes(wrong_source)})
            try:
                await page.get_by_role("alert").filter(has_text="This file does not match the original observation").wait_for(timeout=60000)
            except Exception:
                print("Source reconnection failure state:", (await page.locator("body").inner_text())[:5000], flush=True)
                raise
            await page.get_by_label("Reconnect original file").set_input_files(directory / "fixture.zip")
            await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
            await page.reload()
            await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
            reconnected_review = await page.evaluate("async id=>(await fetch('/api/jobs/'+id+'/review')).json()", job_id)
            assert reconnected_review["excluded_frames"] == recovered["excluded_frames"]
            reconnected_solve = await page.evaluate("""async ({id,review})=>{
              const search=new URLSearchParams({reference_file:review.frames[0].path,revision:review.revision,planet_name:'WASP-12 b',calibrated:'false'});
              return (await fetch('/api/jobs/'+id+'/selection/solve?'+search)).json();
            }""", {"id": job_id, "review": recovered})
            assert reconnected_solve["wcs_sha256"] == applied["wcs_sha256"], reconnected_solve
            reconnected_job = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id)
            assert (reconnected_job["id"], reconnected_job["attempt"], reconnected_job["checksumSha256"]) == (job_id, before_failure["attempt"], before_failure["checksumSha256"])
            assert len(handler.plate_uploads) == 2, [(item["calibrated"], item.get("force")) for item in handler.plate_uploads]
            assert not handler.native_job_calls, handler.native_job_calls
            print("Reconnecting rejects different bytes and durably restores the original ZIP, exclusions and WCS without replacing the observation: PASS", flush=True)
        selection = {"reference_frame": review["frames"][0]["path"], "target": [42, 42], "comparisons": [[90, 42], [42, 90]],
            "excluded_frames": recovered["excluded_frames"], "planet_name": "WASP-12 b", "pixel_binning": "1x1", "filter_name": "V",
            "latitude": 32, "longitude": -110, "elevation": 2000, "filter_min_nm": None, "filter_max_nm": None}
        await page.evaluate("""async({id,selection})=>{const r=await fetch('/api/jobs/'+id+'/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({selection})});
          if(!r.ok)throw Error(await r.text());}""", {"id": job_id, "selection": selection})
        await page.locator('.run-log__head').get_by_text('EXOTIC 4.3.1', exact=True).wait_for()
        # The first render can precede the worker's first measured phase.
        status, bars = await page.locator('.single-task--run').evaluate("""section => [
          section.querySelector('h2').textContent,
          [...section.querySelectorAll('[role="progressbar"]')].map(bar => bar.getAttribute('aria-valuenow'))
        ]""")
        assert status.strip() and len(bars) <= 1
        assert all(value and 0 <= float(value) <= 100 for value in bars)
        if status.startswith("Registered "):
            assert len(bars) == 1
        await page.get_by_role('button', name='Stop', exact=True).click()
        stopped = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id)
        assert stopped['state'] == 'cancelled' and not stopped.get('pendingInspection'), stopped
        await page.wait_for_timeout(500)
        assert (await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id))['state'] == 'cancelled'
        print('Real browser EXOTIC uses the server running UI; Stop cancels computation and remains stopped: PASS', flush=True)
        await page.get_by_role("button", name="Restore observation and edit").wait_for()
        await page.get_by_role("button", name="Restore observation and edit").click()
        await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for()
        assert not handler.native_job_calls, handler.native_job_calls
        print("Browser cancellation and restoration; no server science calls: PASS", flush=True)
        handler.server_review = review
        imported_id = "22222222-2222-4222-8222-222222222222"
        imported_context = await playwright.webkit.launch_persistent_context(str(directory / "webkit-import-profile"), **options) if args.browser == "webkit" else await browser.new_context()
        imported_page = await imported_context.new_page()
        await imported_page.goto(origin + "/browser/index.html#import=" + imported_id)
        await imported_page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
        assert await imported_page.evaluate("new URLSearchParams(location.hash.slice(1)).get('job')") == imported_id
        for _ in range(100):
            if imported_id in handler.jobs:
                break
            await imported_page.wait_for_timeout(100)
        assert handler.jobs[imported_id]["adoptReceipt"] == "synthetic-owner-bound-transfer"
        assert handler.jobs[imported_id]["checksumSha256"] == hashlib.sha256((directory / "fixture.zip").read_bytes()).hexdigest()
        await imported_page.goto(origin + "/browser/index.html#import=33333333-3333-4333-8333-333333333333")
        await imported_page.get_by_text("The observation transfer could not be verified.", exact=True).wait_for()
        assert imported_page.url == origin + "/browser/index.html#import=33333333-3333-4333-8333-333333333333"
        assert "33333333-3333-4333-8333-333333333333" not in handler.jobs
        assert not handler.native_job_calls, handler.native_job_calls
        await imported_context.close()
        print("Archive handoff preserves the observation ID; transfer errors stay in browser mode without server science: PASS", flush=True)
        if not args.live:
            await page.goto(origin + "/browser/index.html#job=" + legacy_id)
            await page.get_by_text("Legacy browser run interrupted", exact=True).first.wait_for()
            await page.get_by_role("button", name="Restore observation and edit").click()
            await page.get_by_text("Image scale (arcseconds per pixel)", exact=False).wait_for(timeout=180000)
            legacy = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", legacy_id)
            assert legacy["sourceName"] == "legacy-fixture.zip" and legacy["id"] == legacy_id
            assert legacy["checksumSha256"] == hashlib.sha256((directory / "fixture.zip").read_bytes()).hexdigest()
            assert "Original file-read error" not in (legacy.get("error") or "")
            print("Version-2 workspace input survives storage upgrade and restores in the same observation: PASS", flush=True)
        if args.live:
            await page.evaluate("""async({id,selection})=>{const r=await fetch('/api/jobs/'+id+'/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({selection})});if(!r.ok)throw Error(await r.text());}""", {"id": job_id, "selection": selection})
            await page.wait_for_function("""()=>[...document.querySelectorAll('h2,button')].some(element=>
                ['Review browser results','Restore observation and edit'].includes(element.textContent))
            """, timeout=900000, polling=500)
            completed = await page.evaluate("async id=>(await(await fetch('/api/jobs/'+id)).json()).job", job_id)
            assert completed["state"] == "succeeded", completed
            await page.get_by_text("Review browser results", exact=True).wait_for()
            await page.get_by_text("Review your results before submitting to AAVSO.", exact=False).wait_for(timeout=120000)
            assert handler.published and not handler.native_job_calls
            protocol = json.loads((directory / 'validated-result/sampling-protocol.json').read_text())
            assert protocol['sampler'] == 'UltraNest 3.6.5' and protocol['seed'] == 'EXOTIC'
            assert protocol['max_ncalls'] == 200000
            assert protocol['fits'] and all(fit['state'] == 'succeeded' for fit in protocol['fits'])
            print("Full live EXOTIC browser reduction, outputs and native bundle validation: PASS", handler.published, flush=True)
            # Exercise the publication path as well as ZIP validation. Finished
            # browser fits must expose the same metrics the server saves, and
            # publication must preserve scientific files byte for byte.
            from app.local_results import import_bundle
            imported_root = directory / 'imported-result'
            imported = import_bundle(directory / 'browser-result.zip', imported_root,
                job_id=job_id, attempt=completed['attempt'], source_sha256=completed['checksumSha256'], observer_code='TEST')
            metric_names = {'radius_ratio': 'radiusRatio', 'radius_ratio_uncertainty': 'radiusRatioUncertainty',
                'transit_depth_percent': 'transitDepthPercent', 'transit_depth_uncertainty_percent': 'transitDepthUncertaintyPercent',
                'residual_scatter_percent': 'residualScatterPercent', 'comparison_star': 'comparisonStar'}
            expected_quality = {metric_names[key]: value for key, value in imported.quality.model_dump().items()}
            assert completed['quality'] == expected_quality, (completed['quality'], expected_quality)
            assert expected_quality['radiusRatioUncertainty'] > 0
            with zipfile.ZipFile(directory / 'browser-result.zip') as archive:
                scientific = [name for name in archive.namelist()
                              if name.startswith('output/') or name == 'sampling-protocol.json']
                assert scientific
                for name in scientific:
                    assert (imported_root / name).read_bytes() == archive.read(name), name
            print('Browser/server metric parity and native publication preserve all scientific files: PASS',
                  {'files': len(scientific), 'quality': expected_quality}, flush=True)
        await browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="exoplanet-browser-test-") as temporary:
        directory = Path(temporary)
        subprocess.run(["node", "--input-type=module", "-e", """import {build} from 'esbuild';
    await build({stdin:{contents:'export {stageBrowserUpload, releaseSubmittedOriginals} from "./services/browser_runner/client.ts";',resolveDir:process.cwd(),loader:'ts'},
    bundle:true,platform:'browser',format:'iife',globalName:'BrowserStageTest',outfile:process.argv[1]});""", str(directory / "stage-browser.js")], cwd=ROOT, check=True)
        expected = fixture(directory / "fixture.zip")
        server, handler = server_for(directory, expected)
        try:
            asyncio.run(tests(directory, handler, f"http://127.0.0.1:{server.server_address[1]}", expected))
        finally:
            server.shutdown()
            if args.output:
                args.output.mkdir(parents=True, exist_ok=True)
                for name in ("browser-workspace.png", "browser-result.zip"):
                    if (directory / name).is_file():
                        shutil.copy2(directory / name, args.output / name)
