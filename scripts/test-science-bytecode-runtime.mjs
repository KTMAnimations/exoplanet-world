// Fresh pinned interpreters on real FITS; never creates an application job.
// REAL_FRAME_ROOT contains frame-0.fits.fz and the original reduction-selection.json.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { openSync, closeSync } from "node:fs";
import { readFile, writeFile, mkdir, mkdtemp, cp, symlink } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import assert from "node:assert/strict";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const digest = value => createHash("sha256").update(value).digest("hex");
if (process.argv[2] === "--child") {
  try {
    const request = JSON.parse(await readFile(process.argv[3], "utf8"));
    const cpu = process.cpuUsage(), start = performance.now();
    const { python, bytecode } = await loadRuntime(request.runtime, request.cache, undefined,
      { photometryOnly: request.photometryOnly, bytecodeCache: request.enabled });
    if (!request.photometryOnly) python.runPython(`
from browser_support import initialize, install_host_transport
initialize()
def no_network(request):
    raise AssertionError('Offline import requested a reference: ' + request)
install_host_transport(no_network)
import runpy
runpy.run_module('exotic.exotic', run_name='exotic.exotic')
import engine
`);
    python.runPython("from app.exotic_host_photometry import worker_kernel; _measure, _events = worker_kernel()");
    await bytecode.save();
    const used = process.cpuUsage(cpu);
    const startup = { cpuSeconds: (used.user + used.system) / 1e6, seconds: (performance.now() - start) / 1000,
      rss: process.memoryUsage().rss, bytecode: bytecode.statistics };
    const root = request.realRoot;
    python.FS.mkdirTree(root); python.FS.mount(python.FS.filesystems.NODEFS, { root }, root);
    python.globals.set("PROFILE_ROOT", root);
    const science = JSON.parse(python.runPython(`
import ast, hashlib, importlib.util, json, logging, warnings
from pathlib import Path
import numpy as np
from astropy.io import fits
from scipy.optimize import least_squares
from app.lco_pixels import banzai_pixels
from app.exotic_centroids import guarded_centroid
class Status:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None
source = Path(importlib.util.find_spec('exotic.exotic').origin)
names = {'mesh_box', 'gaussian_psf', 'fit_centroid'}
body = [node for node in ast.parse(source.read_text()).body if isinstance(node, ast.FunctionDef) and node.name in names]
assert {node.name for node in body} == names
namespace = dict(np=np, least_squares=least_squares, log=logging.getLogger('bytecode-test'), plateStatus=Status())
exec(compile(ast.Module(body=body, type_ignores=[]), str(source), 'exec'), namespace)
root = Path(PROFILE_ROOT)
selection = json.loads((root/'reduction-selection.json').read_text())
positions = [selection['target'], *selection['comparisons']]
with fits.open(root/'frame-0.fits.fz', memmap=False) as hdus:
    pixels, *_ = banzai_pixels(hdus)
centroid = guarded_centroid(namespace['fit_centroid'], namespace['mesh_box'], namespace['plateStatus'])
centers = [centroid(pixels, position, index) for index, position in enumerate(positions)]
sigma = float((centers[0][3] + centers[0][4]) * .5)
apers, annuli = np.linspace(1.5, 6, 20) * sigma, np.linspace(6, 15, 19) * sigma
coordinates = np.asarray([[index, *center[:2]] for index, center in enumerate(centers)])
pairs = np.asarray([[r, dr] for r in apers for dr in annuli])
state_before = np.random.get_state()
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always')
    values = _measure(pixels, coordinates, pairs)
state_after = np.random.get_state()
assert state_before[0] == state_after[0] and np.array_equal(state_before[1], state_after[1]) and state_before[2:] == state_after[2:]
json.dumps(dict(sha256=hashlib.sha256(values.tobytes()).hexdigest(),
               warnings=[(type(w.message).__name__, str(w.message)) for w in caught],
               events=_events.emitted, trials=values.size//2))
`));
    await writeFile(request.result, JSON.stringify({ startup, science }, null, 2));
  } catch (error) { console.error(String(error.stack ?? error).slice(-6000)); process.exitCode = 1; }
} else {
  const [sourceRuntime, assetCache, realRoot, output] = process.argv.slice(2).map(value => path.resolve(value));
  if (!output) throw Error("Usage: test-science-bytecode-runtime.mjs RUNTIME ASSET_CACHE REAL_FRAME_ROOT OUTPUT");
  await mkdir(output, { recursive: true });
  const root = await mkdtemp(path.join(output, "bytecode-run-")), runtime = path.join(root, "runtime"), cache = path.join(root, "cache");
  await mkdir(runtime); await mkdir(cache);
  for (const name of ["runtime.json", "python.zip", "bytecode-index.json"]) await cp(path.join(sourceRuntime, name), path.join(runtime, name));
  await symlink(path.join(sourceRuntime, "pyodide"), path.join(runtime, "pyodide"));
  const manifest = JSON.parse(await readFile(path.join(runtime, "runtime.json"), "utf8"));
  const index = JSON.parse(await readFile(path.join(runtime, "bytecode-index.json"), "utf8"));
  const base = digest(JSON.stringify({ pyodide: manifest.pyodide, packages: manifest.packages, files: manifest.runtimeFiles }));
  await symlink(path.join(assetCache, base), path.join(cache, base));
  const modes = ["baseline", "cold", "photometry", "warm", "corrupt", "invalid-index"];
  const results = [];
  for (const mode of modes) {
    if (mode === "corrupt") {
      const record = [...index.files].sort((a, b) => b.bytes - a.bytes)[0];
      const file = path.join(cache, "bytecode-v1", manifest.bytecodeSha256, record.sha256 + ".pyc");
      const bytes = await readFile(file); bytes[32] ^= 1; await writeFile(file, bytes);
    }
    if (mode === "invalid-index") await writeFile(path.join(runtime, "bytecode-index.json"), "tampered index");
    const result = path.join(root, mode + ".json"), request = path.join(root, mode + "-request.json");
    await writeFile(request, JSON.stringify({ runtime, cache, realRoot, result,
      enabled: mode !== "baseline", photometryOnly: mode === "photometry" }));
    const log = openSync(path.join(root, mode + ".log"), "w");
    let child;
    try { child = spawnSync(process.execPath, [fileURLToPath(import.meta.url), "--child", request], { stdio: ["ignore", log, log], timeout: 300_000 }); }
    finally { closeSync(log); }
    assert.equal(child.status, 0, `${mode} failed; inspect ${root}/${mode}.log (${child.error ?? child.signal ?? "exit"})`);
    const actual = JSON.parse(await readFile(result, "utf8"));
    if (results.length) assert.deepEqual(actual.science, results[0].science, `${mode}: real photometry/warnings/RNG changed`);
    const stats = actual.startup.bytecode;
    if (["baseline", "invalid-index"].includes(mode)) assert.equal(stats.enabled, false);
    else {
      assert.equal(stats.enabled, true);
      if (mode === "cold") { assert.equal(stats.restored, 0); assert.ok(stats.stored > 1500); }
      else assert.ok(stats.restored > (mode === "photometry" ? 500 : 1500));
      if (mode === "photometry") assert.equal(stats.eligible, index.files.filter(record => record.photometry).length);
      if (mode === "corrupt") { assert.equal(stats.rejected, 1); assert.equal(stats.stored, 1); }
    }
    results.push({ mode, ...actual });
    await writeFile(path.join(output, "results.json"), JSON.stringify({ root, results }, null, 2));
    console.log("PASS", mode, JSON.stringify(actual.startup));
  }
  console.log("PASS: fresh full/photometry interpreters, exact real trials, corrupted-body and invalid-index source recovery");
}
