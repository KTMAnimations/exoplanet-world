"""Compare complete reductions of identical supplied or generated FITS.

Uses the production Node host and browser worker, including calibration, star
tracking, every automatic photometry trial, clipping and the final posterior.
Public reference responses are cached once for both runs. No production jobs
or saved observations are changed.
"""
import argparse
import asyncio
import errno
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services/worker"))
spec = importlib.util.spec_from_file_location("browser_validation", ROOT / "scripts/test-browser-runtime.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)

CAPTURE = '''
import hashlib, json
from pathlib import Path
import numpy as np
from astropy.io import fits
def pixels(root):
    from app.lco_inputs import native_lco_inputs
    with native_lco_inputs(root):
        return [hashlib.sha256(np.asarray(fits.getdata(path), dtype='<f8').tobytes()).hexdigest()
                for path in sorted((Path(root)/'science-input').glob('*.fits'))]
def measurements(root):
    import runpy
    namespace = runpy.run_module('exotic.exotic', run_name='exotic.exotic')
    initialization = json.loads((Path(root)/'inits.json').read_text())
    coordinates = [initialization['user_info']['Target Star X & Y Pixel'], *initialization['user_info']['Comparison Star(s) X & Y Pixel']]
    paths = sorted((Path(root)/'science-input').glob('*.fits'))
    values = []
    for index in sorted({0, min(31, len(paths)-1), min(66, len(paths)-1)}):
        data = np.asarray(fits.getdata(paths[index]), dtype=float)
        positions = globals().get('measurement_positions', {}).get(str(index), coordinates)
        for star, position in enumerate(positions):
            fit = namespace['fit_centroid'](data, position, star)
            aperture = namespace['aperPhot'](data, star, *fit[:2], r=3.09, dr=13.7)
            values.append([index, star, np.asarray(fit).tolist(), list(aperture)])
    return values
def science(root):
    root = Path(root)
    protocol = json.loads((root/'sampling-protocol.json').read_text())
    output = root/'output/temp'
    files = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in output.iterdir()
             if path.name.startswith(('psf_data_', 'FinalLightCurve_', 'NormalizedFlux_')) and path.suffix in ('.txt', '.csv')}
    parameters = {path.name: json.loads(path.read_text()) for path in output.glob('FinalParams_*.json')}
    return dict(fits=protocol['fits'], files=files, parameters=parameters,
                photometry=json.loads((root/'photometry-review.json').read_text()))
'''


def server_pixels(root, directory):
    helpers = {}
    exec(CAPTURE, helpers)
    if not (root / 'science-input/lco-inputs.json').exists():
        return helpers['pixels'](root)
    # LCO placeholders contain headers only. Decode their hash-bound originals
    # with the same pinned WASM reader used by the reduction, never an alternate
    # native CFITSIO build or an empty placeholder mistaken for a science image.
    import subprocess
    output = directory / 'server-pixel-hashes.json'
    script = '''import {loadRuntime} from ''' + json.dumps((ROOT / 'services/worker/app/exotic_runtime.mjs').as_uri()) + ''';
import {writeFile} from 'node:fs/promises';
const [runtime,cache,root,output] = process.argv.slice(1);
const {python} = await loadRuntime(runtime,cache,()=>{},{photometryOnly:true});
python.FS.mkdirTree(root);python.FS.mount(python.FS.filesystems.NODEFS,{root},root);
python.globals.set('_capture_root',root);
const result = python.runPython(''' + json.dumps(CAPTURE + '\njson.dumps(pixels(_capture_root))') + ''');
await writeFile(output,result);
'''
    subprocess.run(['node', '--input-type=module', '-e', script, str(ROOT / 'public/browser'),
                    str(root.parent / 'science-runtime'), str(root), str(output)], check=True)
    return json.loads(output.read_text())


def stage_input(source, destination, *, link_inputs=False):
    """Optionally share immutable test ZIP bytes; extracted science stays private."""
    if link_inputs:
        try:
            os.link(source, destination)
            return
        except OSError as error:
            if error.errno not in {errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP}:
                raise
    shutil.copyfile(source, destination)


async def run(directory, browser_name, archive=None, selection_file=None, prepare_only=False, positions_file=None, server_reference=None, disk=False, save_server_reference=None, link_inputs=False):
    fixtures.args.live = True
    if archive:
        stage_input(archive, directory / "fixture.zip", link_inputs=link_inputs)
        expected = 0
    else:
        expected = fixtures.fixture(directory / "fixture.zip")
    server, handler = fixtures.server_for(directory, expected)
    origin = f"http://127.0.0.1:{server.server_port}"
    job = fixtures.JOB
    native_root = directory / "work" / job
    source = directory / "data" / job
    source.mkdir(parents=True, exist_ok=True)
    stage_input(directory / "fixture.zip", source / "input.zip", link_inputs=link_inputs)
    os.environ.update(EXOPLANET_WORLD_DATA_ROOT=str(source.parent), EXOPLANET_WORLD_WORK_ROOT=str(native_root.parent),
        EXOPLANET_WORLD_FIT_RUNTIME=str(ROOT / "public/browser"), EXOPLANET_WORLD_MIN_FREE_BYTES="0",
        LDTK_ROOT=str(native_root.parent / "science-runtime/reference-files/ldtk"),
        EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY=origin + "/api/browser/catalog")
    selection = dict(reference_frame="science/0000.fits", target=[42, 42], comparisons=[[90, 42], [42, 90]],
        excluded_frames=["science/0007.fits"], planet_name="WASP-12 b", pixel_binning="1x1", filter_name="V",
        latitude=32, longitude=-110, elevation=2000)
    if selection_file:
        from app.models import ReductionSelection
        selection = ReductionSelection.model_validate_json(selection_file.read_text()).model_dump(mode='json')
    capture_source = CAPTURE + '\nmeasurement_positions = ' + repr(json.loads(positions_file.read_text()) if positions_file else {}) + '\n'
    try:
        from app.models import ReductionRequest
        from app.runner import run_reduction
        request = ReductionRequest(job_id=job, archive_path=f"{job}/input.zip", observer_code="TEST", selection=selection)
        if prepare_only:
            from app.exotic_reduction import prepare
            await asyncio.to_thread(prepare, request,
                inspection_progress=lambda fraction, message: print(f"Server: {message}", flush=True))
        else:
            result = await asyncio.to_thread(run_reduction, request,
                lambda stage, message, metadata: print(f"Server {stage}: {message}", flush=True))
            print("Server completed:", result.quality.model_dump(), flush=True)
        helpers = {}
        exec(capture_source, helpers)
        native_pixels = server_pixels(native_root, directory)
        if prepare_only:
            # A test-only Node harness measures the prepared frames in the exact
            # production WASM bundle; no evaluate operation is exposed by the app.
            harness = directory/'measure.mjs'
            harness.write_text('''import { loadRuntime } from '''+json.dumps((ROOT/'services/worker/app/exotic_runtime.mjs').as_uri())+''';
import {writeFile} from 'node:fs/promises';
import {spawnSync} from 'node:child_process';
const {python}=await loadRuntime(process.argv[2],process.argv[3]);
python.FS.mkdirTree(process.argv[4]);python.FS.mount(python.FS.filesystems.NODEFS,{root:process.argv[4]},process.argv[4]);
python.globals.set('_reference_request',data=>{
const result=spawnSync(process.execPath,['''+json.dumps(str(ROOT/'services/worker/app/exotic_reference.mjs'))+'''],{input:data,encoding:'utf8',maxBuffer:180*1024**2,timeout:65000});
if(result.status!==0)throw Error(result.stderr);return result.stdout;});
python.runPython("import sys;sys.path.insert(0,'/science');from browser_support import initialize,install_host_transport;initialize();install_host_transport(_reference_request)");
const value=python.runPython('''+json.dumps(capture_source+f"\njson.dumps(measurements({str(native_root)!r}))")+''');
await writeFile(process.argv[5],value);
''')
            import subprocess
            subprocess.run(['node',str(harness),str(ROOT/'public/browser'),str(native_root.parent/'science-runtime'),
                            str(native_root),str(directory/'measurements.json')], check=True)
            native_science = json.loads((directory/'measurements.json').read_text())
        else:
            native_science = helpers['science'](native_root)
        (directory / "server-science.json").write_text(json.dumps(native_science, indent=2))
        if save_server_reference:
            save_server_reference.parent.mkdir(parents=True, exist_ok=True)
            save_server_reference.write_text(json.dumps({'pixels': native_pixels, 'science': native_science}, indent=2))
            print(f"Saved {len(native_pixels)} calibrated image hashes and complete server science for a later comparison.", flush=True)
            return
        if server_reference:
            reference = json.loads(server_reference.read_text())
            assert native_pixels == reference['pixels'], "Calibrated image pixels differ from the saved reference"
            assert native_science == reference['science'], "Scientific output differs from the saved reference"
            print(f"PASS: {len(native_pixels)} calibrated images and complete server science match the saved reference exactly.", flush=True)
            return
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            options = {"headless": True}
            if browser_name == "chromium" and os.environ.get("EXOPLANET_TEST_CHROMIUM"):
                options["executable_path"] = os.environ["EXOPLANET_TEST_CHROMIUM"]
            if browser_name == "webkit" and os.environ.get("EXOPLANET_TEST_WEBKIT"):
                options["executable_path"] = os.environ["EXOPLANET_TEST_WEBKIT"]
            if disk and browser_name == 'webkit':
                context = await playwright.webkit.launch_persistent_context(str(directory / 'webkit-profile'), **options)
                browser = context.browser
                page = await context.new_page()
            else:
                browser = await getattr(playwright, browser_name).launch(**options)
                page = await browser.new_page()
            page.on('console', lambda message: print('Browser:', message.text, flush=True) if message.type in ('error', 'warning') else None)
            await page.goto(origin + "/")
            await page.evaluate('''async ({job,disk}) => {
                const worker = new Worker('/test-harness.js');
                window.scienceLogs=[]; let id=0; const pending=new Map();
                worker.onerror=event=>{for(const item of pending.values())item.reject(Error(event.message));pending.clear();};
                worker.onmessage=({data})=>{
                    if(data.event){if(data.log)window.scienceLogs.push(data.log);return;}
                    const item=pending.get(data.id);pending.delete(data.id);
                    if(data.error)item.reject(Error(data.error+'\\n'+window.scienceLogs.slice(-30).join('\\n')));
                    else item.resolve(data.result);
                };
                window.scienceRPC=(command,body={})=>new Promise((resolve,reject)=>{
                    const key=++id;pending.set(key,{resolve,reject});
                    worker.postMessage({...body,id:key,command,jobId:job,origin:location.origin});
                });
                await scienceRPC('mount',{file:new File([await(await fetch('/fixture.zip')).arrayBuffer()],'fixture.zip'),
                    ...(disk ? {storageKey:'d'.repeat(64)} : {})});
                await scienceRPC('inspect',{observerCode:'TEST'});
            }''', {'job':job,'disk':disk})
            # Capture calibrated pixels before the browser releases its temporary
            # staged inputs. This changes no scientific function or parameter.
            capture = capture_source + '''
import app.runner
_original_inspect = app.runner.inspect_observation
def _inspect(*args, **kwargs):
    result = _original_inspect(*args, **kwargs)
    global prepared_pixels
    prepared_pixels = pixels(Path(result.initialization_path).parent)
    return result
app.runner.inspect_observation = _inspect
True
'''
            await page.evaluate("code=>scienceRPC('evaluate',{code})", capture)
            if prepare_only:
                code = f"""
from app.models import ReductionRequest
root = Path('/observations/{job}')
_inspect(ReductionRequest(job_id='{job}',archive_path='{job}/source/input.zip',observer_code='TEST',selection=json.loads({json.dumps(selection)!r})),build_initialization=True)
json.dumps(dict(pixels=prepared_pixels,measurements=measurements(root)))
"""
                actual = json.loads(await page.evaluate("code=>scienceRPC('evaluate',{code})", code))
                assert native_pixels == actual['pixels'], 'Calibrated pixels differ'
                assert native_science == actual['measurements'], 'Centroid or aperture measurements differ'
                (directory/f'{browser_name}-measurements.json').write_text(json.dumps(actual,indent=2))
                print(f'PASS: {len(native_pixels)} calibrated images and {len(native_science)} PSF/aperture measurements match exactly ({browser_name}/server).',flush=True)
                await browser.close()
                return
            task = asyncio.create_task(page.evaluate("selection=>scienceRPC('reduce',{observerCode:'TEST',selection})", selection))
            try:
                while not task.done():
                    done, _ = await asyncio.wait({task}, timeout=20)
                    if not done:
                        print("Browser:", await page.evaluate("window.scienceLogs.slice(-2).join(' ').slice(-350)"), flush=True)
                await task
                browser_science = json.loads(await page.evaluate("code=>scienceRPC('evaluate',{code})",
                    f"json.dumps(dict(pixels=prepared_pixels,science=science('/observations/{job}')))"))
                (directory / f"{browser_name}-science.json").write_text(json.dumps(browser_science, indent=2))
                assert native_pixels == browser_science['pixels'], "Calibrated image pixels differ"
                for part in ('fits', 'files', 'parameters', 'photometry'):
                    assert native_science[part] == browser_science['science'][part], f"Scientific output differs: {part}"
                print(f"PASS: {len(native_pixels)} calibrated images, PSF arrays, selected photometry, final fit inputs, light curve and posterior parameters match exactly ({browser_name}/server).", flush=True)
            finally:
                (directory / f"{browser_name}.log").write_text(await page.evaluate("window.scienceLogs.join('\\n')"))
                await browser.close()
    finally:
        server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--browser", choices=("chromium", "webkit"), default="chromium")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--link-inputs", action="store_true", help="Hard-link immutable test ZIPs when possible; do not edit the original archive during the test")
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--disk", action="store_true", help="Use the production OPFS filesystem for the browser run")
    parser.add_argument("--positions", type=Path, help="Optional frame-index to measured star positions for a private regression case")
    reference = parser.add_mutually_exclusive_group()
    reference.add_argument("--compare-server-to", type=Path, help="Compare a complete server run with saved browser or server science, without rerunning the browser")
    reference.add_argument("--save-server-reference", type=Path, help="Save a complete server reference for a later exact comparison, without running the browser")
    args = parser.parse_args()
    if (args.compare_server_to or args.save_server_reference) and args.prepare_only:
        parser.error("Server science references require a complete reduction")
    args.output.mkdir(parents=True, exist_ok=True)
    asyncio.run(run(args.output.resolve(), args.browser, args.archive, args.selection, args.prepare_only, args.positions, args.compare_server_to, args.disk, args.save_server_reference, args.link_inputs))
