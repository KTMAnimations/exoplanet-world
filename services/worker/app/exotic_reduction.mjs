import { hostReference } from "./exotic_reference.mjs";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import { loadRuntime, mountLimbDarkeningCache } from "./exotic_runtime.mjs";
import { configureFileIntegrityCache, flushFileIntegrityCache } from "./file_integrity.mjs";
import { SharedWasmPhotometry } from "./exotic_photometry.mjs";

let integrityFS;
let photometry;
let bytecodeCache;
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
  const { python, manifest, bytecode } = await loadRuntime(runtime, cache, progress);
  bytecodeCache = bytecode;
  if (request.operation === "reduce") {
    photometry = new SharedWasmPhotometry(runtime, cache, manifest.pythonSha256, message => process.stdout.write(`EXOPLANET_WORLD_STAGE: 30\t${message}\n`));
    python.globals.set("_host_photometry", (...args) => photometry.measure(...args));
    python.runPython("from app import exotic_host_photometry; exotic_host_photometry.host_measure = _host_photometry");
    if (!photometry.disabled) {
      python.globals.set("_host_candidates", (...args) => photometry.fit(...args));
      python.globals.set("_close_candidates", () => { void photometry.close(); });
      python.runPython("from app import exotic_fit_batches\nexotic_fit_batches.host_submit = _host_candidates\nexotic_fit_batches.host_close = _close_candidates");
    }
  }
  const mount = directory => {
    python.FS.mkdirTree(directory);
    python.FS.mount(python.FS.filesystems.NODEFS, { root: directory }, directory);
  };
  mount(request.root);
  //private receipts survive retries and splits
  const integrityDirectory = path.join(request.root, "preview-calibration");
  await mkdir(integrityDirectory, { recursive: true });
  configureFileIntegrityCache(python.FS, path.join(integrityDirectory, "verified-inputs.json"));
  integrityFS = python.FS;
  //mount only the selected source directory
  if (request.archive && !request.archive.startsWith(request.root + path.sep)) mount(path.dirname(request.archive));
  //share model cache with native supervisor
  const references = path.resolve(process.env.LDTK_ROOT || path.join(os.homedir(), ".ldtk"));
  await mountLimbDarkeningCache(python, references);
  python.globals.set("_request_json", JSON.stringify(request));
  python.globals.set("_runtime_digest", manifest.pythonSha256);
  //only the isolated comparison workspace
  python.globals.set("_compare_science", process.env.EXOPLANET_WORLD_TEST_PARITY_ROOT === request.root);
  python.globals.set("_reference_request", hostReference);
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
    if _compare_science:
        from app.science_protocol import configure_comparison
        configure_comparison()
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
  await bytecodeCache?.save();
  if (bytecodeCache) process.stdout.write(`SCIENCE_BYTECODE: ${JSON.stringify(bytecodeCache.statistics)}\n`);
  if (integrityFS) flushFileIntegrityCache(integrityFS);
  if (photometry) {
    await photometry.close();
    process.stdout.write(`SCIENCE_PHOTOMETRY: ${JSON.stringify(photometry.statistics)}\n`);
  }
}
