import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile, rename } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { gunzipSync } from "node:zlib";

try {
const [runtime, cache, input, output] = process.argv.slice(2);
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
    bytes = gunzipSync(await readFile(path.join(runtime, "pyodide/0.26.4", name + ".gz")));
    if (digest(bytes) !== checksum) throw Error("Scientific asset checksum mismatch");
    const temporary = destination + `.${process.pid}.partial`;
    await writeFile(temporary, bytes);
    await rename(temporary, destination);
  }
}
const source = await readFile(path.join(runtime, "python.zip"));
if (digest(source) !== manifest.pythonSha256) throw Error("Scientific source checksum mismatch");
const { loadPyodide } = createRequire(import.meta.url)(path.join(base, "pyodide.js"));
const python = await loadPyodide({ indexURL: base + path.sep,
  stdout: text => process.stdout.write(text + "\n"), stderr: text => process.stderr.write(text + "\n") });
await python.loadPackage(manifest.packages, { checkIntegrity: true, messageCallback: () => {} });
python.FS.mkdirTree("/science");
python.unpackArchive(new Uint8Array(source), "zip", { extractDir: "/science" });
python.globals.set("_fit_request", await readFile(input, "utf8"));
const result = python.runPython(`
import sys
sys.path.insert(0, '/science')
from browser_support import initialize
initialize()
from app.exotic_portable import execute_request
execute_request(_fit_request)
`);
await writeFile(output, result);
} catch (error) {
  process.stderr.write(String(error.stack ?? error) + "\n");
  process.exitCode = 1;
}
