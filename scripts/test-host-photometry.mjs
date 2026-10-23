import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";
import { SharedWasmPhotometry } from "../services/worker/app/exotic_photometry.mjs";

// Exercise real pinned WASM kernels and the synchronous Python/worker boundary.
// Generated pixels stay in interpreter memory; no production observation exists.
const runtime = path.resolve(process.argv[2] || "public/browser");
const cache = process.argv[3] || await mkdtemp(path.join(os.tmpdir(), "host-photometry-test-"));
let pool;
try {
  const { python, manifest } = await loadRuntime(runtime, cache);
  pool = new SharedWasmPhotometry(runtime, cache, manifest.pythonSha256);
  pool.disabled = false; // This isolated regression explicitly exercises two workers.
  let batches = 0, reused = 0;
  python.globals.set("_batch", (...args) => {
    batches++;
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
from app.exotic_aperture_cache import cached_aperture_kernel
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
`);
  assert.equal(batches, 5);
  assert.equal(reused, 4);
  assert.equal(pool.workers.length, 2);
  await pool.close();
  assert.equal(pool.workers.length, 0);
  console.log("PASS: 1,140 trials per frame; native/big-endian pixels; warning fallback and recovery; bounded worker shutdown.");
} finally {
  if (pool) await pool.close();
  if (!process.argv[3]) await rm(cache, { recursive: true, force: true });
}
