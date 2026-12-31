import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";
import { SharedWasmPhotometry } from "../services/worker/app/exotic_photometry.mjs";

//real pinned wasm kernels and worker boundary
const runtime = path.resolve(process.argv[2] || "public/browser");
const cache = process.argv[3] || await mkdtemp(path.join(os.tmpdir(), "host-photometry-test-"));
let pool;
try {
  const { python, manifest } = await loadRuntime(runtime, cache);
  pool = new SharedWasmPhotometry(runtime, cache, manifest.pythonSha256);
  pool.disabled = false; //explicitly exercises two workers in this test
  let batches = 0, reused = 0, packed = 0;
  python.globals.set("_batch", (...args) => {
    batches++;
    if (JSON.parse(args[3]).shape.length === 3) packed++;
    const result = pool.measure(...args);
    if (result) reused++;
    return result;
  });
  python.runPython(`
import ast, importlib.util, warnings
from pathlib import Path
import numpy as np
from scipy.stats import mode
from photutils.aperture import CircularAperture
from app import exotic_host_photometry as host
from app.exotic_aperture_cache import cached_aperture_kernel, measure_frame
host.host_measure = _batch
source = Path(importlib.util.find_spec('exotic.exotic').origin)
names = {'mesh_box', 'aperPhot', 'skybg_phot'}
body = [node for node in ast.parse(source.read_text()).body if isinstance(node, ast.FunctionDef) and node.name in names]
namespace = dict(np=np, mode=mode, CircularAperture=CircularAperture, plateStatus=host._Events(), log=host._Events())
exec(compile(ast.Module(body=body, type_ignores=[]), str(source), 'exec'), namespace)
def grid(kernel, pixels):
    i = 0
    psf_data = {'target': np.array([[200.125, 200.75]]), 'comp1': np.array([[340.125, 300.75]]), 'comp2': np.array([[120.125, 370.75]])}
    exotic_infoDict = {'comp_stars': [1, 2]}
    apers, annuli = np.linspace(1.5, 6, 20), np.linspace(6, 15, 19)
    rows=[]
    for r in apers:
        for dr in annuli:
            for star, name in enumerate(('target', 'comp1', 'comp2')):
                rows.append(kernel(pixels, star, *psf_data[name][0], r, dr))
    return np.asarray(rows)
serial = cached_aperture_kernel(namespace['aperPhot'], caller_code=grid.__code__)
parallel = host.HostPhotometry(namespace['aperPhot'], grid.__code__)
pixels = np.random.default_rng(39).normal(1000, 5, (512, 512))
for data in (pixels, (pixels+20).astype('>f8'), pixels+40):
    actual, expected = grid(parallel, data), grid(serial, data)
    assert actual.tobytes() == expected.tobytes(), 'Parallel values differ'
assert len(parallel.results) == 1140
# A warning must cause serial evaluation, preserving the original warnings.
data = np.full_like(pixels, np.nan)
with warnings.catch_warnings(record=True) as actual_warnings:
    warnings.simplefilter('always')
    actual = grid(parallel, data)
with warnings.catch_warnings(record=True) as expected_warnings:
    warnings.simplefilter('always')
    expected = grid(serial, data)
assert actual.tobytes() == expected.tobytes()
assert [(type(w.message), str(w.message)) for w in actual_warnings] == [(type(w.message), str(w.message)) for w in expected_warnings]
# A warned frame cannot poison the next valid frame or disable normal reuse.
assert grid(parallel, pixels.copy()).tobytes() == grid(serial, pixels).tobytes()
for dtype in ('<f8', '>f8'):
    large = np.random.default_rng(509).normal(901, 15, (1024, 1120)).astype(dtype)
    large[180, 200] = np.nan
    assert grid(parallel, large).tobytes() == grid(serial, large).tobytes()
    assert len(parallel.results) == 1140

def frame(kernel, pixels):
    i = 1
    names = ('target', 'comp1', 'comp2')
    centers = ((200.125, 200.75), (340.125, 300.75), (120.125, 370.75))
    psf_data = {name: np.zeros((2, 7)) for name in names}
    aper_data = {name + suffix: np.full((2, 20, 19), -1.) for name in names for suffix in ('', '_bg')}
    exotic_infoDict = {'comp_stars': [1, 2]}
    apers, annuli = np.linspace(1.5, 6, 20), np.linspace(6, 15, 19)
    for name, xy in zip(names, centers):
        psf_data[name][i, :2] = xy
    filled = measure_frame(kernel, pixels, i, psf_data, aper_data, 2)
    assert all(np.all(out[0] == -1) for out in aper_data.values())
    if not filled:
        assert all(np.all(out[i] == -1) for out in aper_data.values())
        return False, np.asarray([kernel(pixels, star, *center, r, dr)
                                  for r in apers for dr in annuli for star, center in enumerate(centers)])
    assert not kernel.results
    return True, np.stack([aper_data[name + suffix][i] for name in names for suffix in ('', '_bg')], axis=2).reshape(-1, 2)

direct = host.HostPhotometry(namespace['aperPhot'], frame.__code__)
for sample in (pixels, large):
    filled, actual = frame(direct, sample)
    assert filled and '_frame_grid' not in vars(direct)
    assert actual.tobytes() == grid(serial, sample).tobytes()
with warnings.catch_warnings(record=True) as retried:
    warnings.simplefilter('always')
    filled, actual = frame(direct, data)
assert not filled and actual.tobytes() == expected.tobytes()
assert [(type(w.message), str(w.message)) for w in retried] == [(type(w.message), str(w.message)) for w in expected_warnings]
host.host_measure = lambda *args: None
filled, actual = frame(direct, pixels)
assert filled and actual.tobytes() == grid(serial, pixels).tobytes()
`);
  assert.equal(batches, 10);
  assert.equal(reused, 8);
  assert.equal(packed, 3);
  assert.equal(pool.workers.length, 2);
  python.globals.set("_fit_batch", (...args) => pool.fit(...args));
  python.runPython(`
import json
from app.exotic_fit_batches import _packet, _pack, worker_kernel
def pack_trial(index):
    times = 2460717.074 + np.linspace(-.06, .08, 75 + index)
    airmass = np.linspace(1.1, 1.55, len(times))
    prior = dict(rprs=.13, ars=5.5, per=1.354, inc=87., u0=.45, u1=-.1, u2=.35, u3=-.08,
                 ecc=.12 if index % 2 else 0., omega=26., tmid=np.float64(2460717.074), a1=np.float64(1.), a2=0)
    bounds = dict(rprs=[0., .16], tmid=[2460717.070, 2460717.078], inc=[82., 90.], a1=[.5, 2.], a2=[-1, 1])
    values = 1. - .013 * np.exp(-((times - 2460717.074) / .04) ** 2) + .0001 * np.sin(np.arange(len(times)))
    return _pack(dict(time=times, data=values, dataerr=np.full(len(times), .003),
                      airmass=airmass, prior=prior, bounds=bounds))
rows = [pack_trial(i) for i in range(17)]
payload, offsets = _packet(rows)
expected = worker_kernel()(payload, len(rows), np.geterr())
actual = _fit_batch(payload, offsets, json.dumps(np.geterr()))
assert np.isfinite(expected).all() and bytes(actual.to_py()) == expected.tobytes()
`);
  assert.equal(pool.statistics.parallel_candidates, 17);
  assert.equal(pool.workers.length, 2);
  await pool.close();
  assert.equal(pool.workers.length, 0);
  assert.equal(pool.fit(null, null, "{}"), null);
  console.log("PASS: 1,140 trials per frame; native/big-endian pixels; warning fallback and recovery; bounded worker shutdown.");
} finally {
  if (pool) await pool.close();
  if (!process.argv[3]) await rm(cache, { recursive: true, force: true });
}
