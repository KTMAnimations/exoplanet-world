import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile, rename } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { gunzipSync, brotliDecompressSync } from "node:zlib";
import { fileSha256 } from "./file_integrity.mjs";
import { prepareBytecodeCache } from "./exotic_bytecode.mjs";
import { installAlignmentMedian } from "./exotic_alignment_kernel.mjs";

export async function readRuntimeAsset(runtime, name) {
  const asset = path.join(runtime, "pyodide/0.26.4", name);
  try { return brotliDecompressSync(await readFile(asset + ".br")); }
  catch (error) {
    if (error.code !== "ENOENT") throw error;
    return gunzipSync(await readFile(asset + ".gz"));
  }
}

export async function loadRuntime(runtime, cache, progress = () => {}, { photometryOnly = false, bytecodeCache = true } = {}) {
progress("Verifying scientific libraries");
const manifestBytes = await readFile(path.join(runtime, "runtime.json"));
const manifest = JSON.parse(manifestBytes);
if (manifest.pyodide !== "0.26.4" || manifest.sampler !== "ultranest 3.6.5") throw Error("Unexpected scientific runtime version");
const digest = bytes => createHash("sha256").update(bytes).digest("hex");
// Source updates do not duplicate hundreds of MB of unchanged scientific
// libraries. The source archive is independently verified and loaded per fit.
const base = path.join(cache, digest(JSON.stringify({ pyodide: manifest.pyodide,
  packages: manifest.packages, files: manifest.runtimeFiles })));
await mkdir(base, { recursive: true });
for (const [name, checksum] of Object.entries(manifest.runtimeFiles)) {
  if (!/^[\w.-]+$/.test(name) || !/^[a-f0-9]{64}$/.test(checksum)) throw Error("Invalid scientific asset manifest");
  const destination = path.join(base, name);
  let bytes = await readFile(destination).catch(() => null);
  if (!bytes || digest(bytes) !== checksum) {
    bytes = await readRuntimeAsset(runtime, name);
    if (digest(bytes) !== checksum) throw Error("Scientific asset checksum mismatch");
    const temporary = destination + `.${process.pid}.partial`;
    await writeFile(temporary, bytes);
    await rename(temporary, destination);
  }
}
const source = await readFile(path.join(runtime, "python.zip"));
if (digest(source) !== manifest.pythonSha256) throw Error("Scientific source checksum mismatch");
const { loadPyodide } = createRequire(import.meta.url)(path.join(base, "pyodide.js"));
progress("Starting the scientific interpreter");
const python = await loadPyodide({ indexURL: base + path.sep,
  stdout: text => process.stdout.write(text + "\n"), stderr: text => process.stderr.write(text + "\n") });
progress("Loading compiled scientific libraries");
// Private photometry workers never fit, plot or contact an archive. Initialize
// only their numerical dependencies; all asset hashes and the exact same source
// archive are still verified above. The reduction interpreter loads everything.
const packages = photometryOnly ? ["numpy", "scipy", "astropy"] : manifest.packages;
if (packages.some(name => !manifest.packages.includes(name))) throw Error("Scientific runtime is missing a required package");
await python.loadPackage(packages, { checkIntegrity: true, messageCallback: () => {} });
progress("Loading EXOTIC source and cached references");
python.FS.mkdirTree("/science");
python.unpackArchive(new Uint8Array(source), "zip", { extractDir: "/science" });
const bytecode = bytecodeCache ? await prepareBytecodeCache(python, runtime, cache, manifest, { photometryOnly })
  : { statistics: { enabled: false }, save: async () => {} };
// MEMFS disappears with each interpreter. Keep downloaded JPL ephemerides and
// Matplotlib's font index on disk, just as the original native worker did.
// Scientific inputs stay upstream bytes; IERS is pinned in the source bundle.
for (const name of ["astropy", "matplotlib"]) {
  const root = path.join(cache, "reference-files", name);
  await mkdir(root, { recursive: true });
  const destination = `/reference-cache/${name}`;
  python.FS.mkdirTree(destination);
  python.FS.mount(python.FS.filesystems.NODEFS, { root }, destination);
}
python.runPython(`
import os, sys
sys.path.insert(0, '/science')
os.environ['MPLCONFIGDIR'] = '/reference-cache/matplotlib'
from astropy.config.paths import set_temp_cache
_host_reference_cache = set_temp_cache('/reference-cache/astropy', delete=False)
_host_reference_cache.__enter__()
`);
python.globals.set("_host_file_sha256", (descriptor, offset) => fileSha256(python.FS, descriptor, offset));
python.runPython("from app import file_integrity; file_integrity.host_sha256 = _host_file_sha256");
if (!photometryOnly) await installAlignmentMedian(python);
return { python, manifest, bytecode };
}

// LDTk captures LDTK_ROOT at import time. Configure its mounted cache before
// initialize() imports ldtk.client, or every interpreter downloads into MEMFS.
export async function mountLimbDarkeningCache(python, root) {
  await mkdir(root, { recursive: true });
  python.FS.mkdirTree("/reference-cache/ldtk");
  python.FS.mount(python.FS.filesystems.NODEFS, { root }, "/reference-cache/ldtk");
  python.runPython("import os; os.environ['LDTK_ROOT'] = '/reference-cache/ldtk'");
}
