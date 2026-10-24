// Generate trusted digests with the same WASM compiler used in production.
// The compiled files stay out of the release; normal imports populate the cache.
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";
import { bytecodeRuntimeFingerprint, validateBytecodeIndex } from "../services/worker/app/exotic_bytecode.mjs";
import { writeFile } from "node:fs/promises";
import path from "node:path";

const runtime = path.resolve(process.argv[2] ?? "public/browser");
const cache = path.resolve(process.argv[3] ?? ".browser-build/bytecode-runtime");
const { python, manifest } = await loadRuntime(runtime, cache, undefined, { bytecodeCache: false, photometryOnly: true });
python.runPython(`
import hashlib, importlib.util, json, py_compile, sys
from pathlib import Path
def bytecode_sources():
    return {module.__file__ for module in list(sys.modules.values())
            if getattr(module, '__file__', None) and module.__file__.endswith('.py') and Path(module.__file__).is_file()
            and module.__file__.startswith(('/science/', '/lib/python3.12/site-packages/'))}
from app.exotic_host_photometry import worker_kernel
_measure, _events = worker_kernel()
photometry_sources = bytecode_sources()
`);
// Capture the smaller profile before loading packages used only by the parent.
await python.loadPackage(manifest.packages, { checkIntegrity: true, messageCallback: () => {} });
const index = JSON.parse(python.runPython(`
from browser_support import initialize, install_host_transport
initialize()
def no_network(request):
    raise AssertionError('Bytecode build unexpectedly requested a reference: ' + request)
install_host_transport(no_network)
import runpy
runpy.run_module('exotic.exotic', run_name='exotic.exotic')
import engine
sources = bytecode_sources()
sys.pycache_prefix = '/bytecode'
files = []
for source in sorted(sources):
    target = py_compile.compile(source, doraise=True, optimize=0,
                                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
    compiled, original = Path(target).read_bytes(), Path(source).read_bytes()
    files.append(dict(source=source, sha256=hashlib.sha256(compiled).hexdigest(), bytes=len(compiled),
                      sourceSha256=hashlib.sha256(original).hexdigest(), sourceBytes=len(original),
                      header=compiled[:16].hex(), photometry=source in photometry_sources))
json.dumps(dict(version=1, files=files, interpreter=dict(implementation=sys.implementation.name,
    version=list(sys.version_info[:3]), tag=sys.implementation.cache_tag,
    magic=importlib.util.MAGIC_NUMBER.hex(), optimize=sys.flags.optimize)))
`));
index.pythonSha256 = manifest.pythonSha256;
index.runtimeFingerprint = bytecodeRuntimeFingerprint(manifest);
validateBytecodeIndex(index, manifest, index.interpreter);
const bytes = JSON.stringify(index) + "\n";
await writeFile(path.join(runtime, "bytecode-index.json"), bytes);
console.log(`Scientific bytecode index: ${index.files.length} modules (${index.files.filter(record => record.photometry).length} photometry), ${Buffer.byteLength(bytes)} bytes`);
