import { spawnSync } from "node:child_process";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";
import { loadRuntime } from "./exotic_runtime.mjs";
import { configureFileIntegrityCache, flushFileIntegrityCache } from "./file_integrity.mjs";
import { SharedWasmPhotometry } from "./exotic_photometry.mjs";

let integrityFS;
let photometry;
try {
  const [runtime, cache, input, output] = process.argv.slice(2);
  const request = JSON.parse(await readFile(input, "utf8"));
  if (!["prepare", "reduce", "target-check"].includes(request.operation) || !path.isAbsolute(request.root)) throw Error("Invalid science operation");
  const started = performance.now();
  const progress = message => {
    process.stdout.write(`SCIENCE_TIMING: ${JSON.stringify({ stage: message, elapsed_seconds: (performance.now() - started) / 1000 })}\n`);
    if (request.operation === "prepare") process.stdout.write(`SCIENCE_PREPARATION: ${JSON.stringify([0, message])}\n`);
    else if (request.operation === "reduce") process.stdout.write(`EXOPLANET_WORLD_STAGE: 20\t${message}\n`);
  };
  const { python, manifest } = await loadRuntime(runtime, cache, progress);
  if (request.operation === "reduce") {
    photometry = new SharedWasmPhotometry(runtime, cache, manifest.pythonSha256, message => process.stdout.write(`EXOPLANET_WORLD_STAGE: 30\t${message}\n`));
    python.globals.set("_host_photometry", (...args) => photometry.measure(...args));
    python.runPython("from app import exotic_host_photometry; exotic_host_photometry.host_measure = _host_photometry");
  }
  const mount = directory => {
    python.FS.mkdirTree(directory);
    python.FS.mount(python.FS.filesystems.NODEFS, { root: directory }, directory);
  };
  mount(request.root);
  // Private receipts survive retries and the prepare/reduce interpreter split.
  // This directory is excluded from uploaded inputs and result bundles.
  const integrityDirectory = path.join(request.root, "preview-calibration");
  await mkdir(integrityDirectory, { recursive: true });
  configureFileIntegrityCache(python.FS, path.join(integrityDirectory, "verified-inputs.json"));
  integrityFS = python.FS;
  // Imported archives may already live under the job; uploaded archives live
  // in the separate data tree. Mount only the selected source's directory.
  if (request.archive && !request.archive.startsWith(request.root + path.sep)) mount(path.dirname(request.archive));
  // Use the same model cache as the native supervisor's corrupt-reference
  // recovery. Files contain upstream PHOENIX bytes, never fitted pixel data.
  const references = path.resolve(process.env.LDTK_ROOT || path.join(os.homedir(), ".ldtk"));
  await mkdir(references, { recursive: true });
  python.FS.mkdirTree("/reference-cache/ldtk");
  python.FS.mount(python.FS.filesystems.NODEFS, { root: references }, "/reference-cache/ldtk");
  python.globals.set("_request_json", JSON.stringify(request));
  python.globals.set("_runtime_digest", manifest.pythonSha256);
  python.globals.set("_reference_request", data => {
    const result = spawnSync(process.execPath, [fileURLToPath(new URL("./exotic_reference.mjs", import.meta.url))],
      { input: data, encoding: "utf8", maxBuffer: 180 * 1024 ** 2, timeout: 65_000 });
    if (result.error || result.status !== 0) throw Error(result.error?.message || result.stderr || "Public reference download failed");
    return result.stdout;
  });
  progress("Initializing EXOTIC and observation adapters");
  const result = python.runPython(`
import sys, os, json
sys.path.insert(0, '/science')
from browser_support import initialize, install_host_transport
initialize()
install_host_transport(_reference_request)
from app.science_protocol import configure, record
configure()
request = json.loads(_request_json)
os.environ['EXOPLANET_WORLD_JOB_ROOT'] = request['root']
os.environ['LDTK_ROOT'] = '/reference-cache/ldtk'
os.makedirs('/reference-cache/ldtk', exist_ok=True)
os.chdir(request['root'])
if request['operation'] == 'target-check':
    from pathlib import Path
    from app.target_check import check_reference_target
    selection = request['selection']
    result_json = json.dumps(check_reference_target(Path(request['root']) / 'dataset',
        selection['reference_file'], selection['target'], selection['revision']), allow_nan=False)
elif request['operation'] == 'prepare':
    os.environ['EXOPLANET_WORLD_DATA_ROOT'] = request['data_root']
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = request['work_root']
    from app.runner import inspect_observation
    from app.models import ReductionRequest
    result = inspect_observation(ReductionRequest.model_validate(request['request']), build_initialization=True,
        inspection_progress=lambda fraction, message: print('SCIENCE_PREPARATION: ' + json.dumps([fraction, message]), flush=True))
    result_json = result.model_dump_json()
else:
    from app.exotic_process import main
    record(request['root'], str(_runtime_digest))
    sys.argv = ['exotic', *request['argv']]
    import builtins
    def missing_input(prompt=''):
        raise ValueError('EXOTIC needs additional observation metadata: ' + str(prompt))
    builtins.input = missing_input
    status = main()
    if status:
        raise RuntimeError('The shared EXOTIC engine could not complete this reduction. See the preceding EXOTIC error.')
    result_json = json.dumps({'state': 'succeeded'})
result_json
`);
  await writeFile(output, result);
  process.stdout.write(`SCIENCE_TIMING: ${JSON.stringify({ stage: request.operation + " complete", elapsed_seconds: (performance.now() - started) / 1000 })}\n`);
} catch (error) {
  process.stderr.write(`${error.stack ?? error}\n`);
  const lines = String(error.message).trim().split("\n");
  process.stderr.write(`SCIENCE_ERROR: ${lines.at(-1)}\n`);
  process.exitCode = 1;
} finally {
  if (integrityFS) flushFileIntegrityCache(integrityFS);
  if (photometry) {
    await photometry.close();
    process.stdout.write(`SCIENCE_PHOTOMETRY: ${JSON.stringify(photometry.statistics)}\n`);
  }
}
