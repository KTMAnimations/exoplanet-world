import { build } from "esbuild";
import { mkdir, cp, writeFile, readFile, rename, readdir, unlink } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { brotliCompressSync, brotliDecompressSync, constants } from "node:zlib";
import path from "node:path";

const directory = "public/browser";
await mkdir(directory, { recursive: true });
//only remove assets from earlier builds
for (const file of await readdir(directory)) if (/^(worker|workspace|runtime)-[a-f0-9]{16}\.(js|css|json)$/.test(file)) await unlink(path.join(directory, file));
const asset = async (prefix, extension, content) => {
  const hash = createHash("sha256").update(content).digest("hex").slice(0, 16);
  const name = `${prefix}-${hash}.${extension}`;
  await writeFile(path.join(directory, name), content);
  return `/browser/${name}`;
};
let manifestData;
if (!process.argv.includes("--assets-only")) {
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/package-browser-python.py"], { stdio: "inherit" });
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/generate-alignment-median.py", "--check"], { stdio: "inherit" });
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/generate-claret.py", "--check"], { stdio: "inherit" });
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/generate-claret.py", "--check", "--centroid"], { stdio: "inherit" });
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/generate-claret.py", "--check", "--trust"], { stdio: "inherit" });
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/generate-claret.py", "--check", "--prefixes"], { stdio: "inherit" });
  execFileSync(process.env.PYTHON ?? "python3", ["scripts/generate-frame-statistics.py", "--check"], { stdio: "inherit" });
  //self host interpreter and wheels
  const pyodide = path.resolve("node_modules/pyodide");
  const lock = JSON.parse(await readFile(path.join(pyodide, "pyodide-lock.json"), "utf8"));
  if (lock.info.version !== "0.26.4") throw new Error("Unexpected Pyodide runtime version");
  const packages = JSON.parse(await readFile("services/browser_runner/packages.json", "utf8"));
  const selected = new Set();
  function visit(name) {
    name = name.toLowerCase().replace(/[-_.]+/g, "-");
    if (selected.has(name)) return;
    if (!lock.packages[name]) throw new Error(`Unknown browser package: ${name}`);
    selected.add(name); for (const dependency of lock.packages[name].depends) visit(dependency);
  }
  packages.forEach(visit);
  const base = "public/browser/pyodide/0.26.4";
  const cache = ".browser-build/pyodide/0.26.4";
  await mkdir(base, { recursive: true }); await mkdir(cache, { recursive: true });
  for (const name of ["pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]) await cp(path.join(pyodide, name), path.join(base, name));
  const wanted = [...selected];
  for (let offset = 0; offset < wanted.length; offset += 4) await Promise.all(wanted.slice(offset, offset + 4).map(async name => {
    const record = lock.packages[name];
    const file = path.join(cache, record.file_name);
    let data = await readFile(file).catch(() => null);
    const matches = bytes => bytes && createHash("sha256").update(bytes).digest("hex") === record.sha256;
    if (!matches(data)) {
      const response = await fetch(`https://cdn.jsdelivr.net/pyodide/v0.26.4/full/${record.file_name}`);
      if (!response.ok) throw new Error(`Could not download browser package ${name}: ${response.status}`);
      data = Buffer.from(await response.arrayBuffer());
      if (!matches(data)) throw new Error(`Browser package checksum mismatch: ${name}`);
      await writeFile(file + ".partial", data); await rename(file + ".partial", file);
    }
    await cp(file, path.join(base, record.file_name));
  }));
  //reuse verified compressed bytes across builds
  const compressedCache = path.join(cache, "brotli", `node-${process.versions.node}-quality5`);
  await mkdir(compressedCache, { recursive: true });
  const runtimeFiles = {};
  for (const name of await readdir(base)) if (!/\.(gz|br)$/.test(name)) {
    const bytes = await readFile(path.join(base, name));
    const checksum = createHash("sha256").update(bytes).digest("hex");
    runtimeFiles[name] = checksum;
    const cached = path.join(compressedCache, `${checksum}.br`);
    let compressed = await readFile(cached).catch(() => null);
    try {
      if (compressed && createHash("sha256").update(brotliDecompressSync(compressed)).digest("hex") !== checksum) compressed = null;
    } catch { compressed = null; }
    if (!compressed) {
      compressed = brotliCompressSync(bytes, { params: { [constants.BROTLI_PARAM_QUALITY]: 5 } });
      const temporary = `${cached}.${process.pid}.partial`;
      await writeFile(temporary, compressed); await rename(temporary, cached);
    }
    await writeFile(path.join(base, name + ".br"), compressed);
    await unlink(path.join(base, name));
    await unlink(path.join(base, name + ".gz")).catch(error => { if (error.code !== "ENOENT") throw error; });
  }
  const manifest = JSON.parse(await readFile("public/browser/runtime.json", "utf8"));
  manifestData = JSON.stringify({ ...manifest, packages, runtimeFiles, indexURL: "/api/browser/runtime/0.26.4/" }, null, 2) + "\n";
  await writeFile("public/browser/runtime.json", manifestData);
  execFileSync(process.execPath, ["scripts/build-science-bytecode.mjs"], { stdio: "inherit" });
  const bytecodeSha256 = createHash("sha256").update(await readFile("public/browser/bytecode-index.json")).digest("hex");
  manifestData = JSON.stringify({ ...JSON.parse(manifestData), bytecodeSha256 }, null, 2) + "\n";
  await writeFile("public/browser/runtime.json", manifestData);
}
if (process.argv.includes("--science-only")) process.exit(0);
manifestData = await readFile("public/browser/runtime.json", "utf8");
const manifestUrl = await asset("runtime", "json", manifestData);
//storage only so interpreter stays the same
const diskBuild = await build({ entryPoints: ["services/browser_runner/disk-runtime.mjs"], bundle: true,
  minify: true, write: false, format: "esm", platform: "browser", target: ["es2022"], legalComments: "eof" });
const diskUrl = await asset("disk", "mjs", diskBuild.outputFiles[0].contents);
const diskWasmUrl = await asset("disk", "wasm", await readFile("node_modules/@sqlite.org/sqlite-wasm/dist/sqlite3.wasm"));
await mkdir(path.join(directory, 'licenses'), { recursive: true });
await cp('services/browser_runner/licenses/sqlite-wasm.txt', path.join(directory, 'licenses/sqlite-wasm-3.54.1.txt'));
await cp('node_modules/hash-wasm/LICENSE', path.join(directory, 'licenses/hash-wasm-4.12.0.txt'));
//pin whole bootstrap chain against stale cache
const archiveProviders = await build({ entryPoints: ["src/lib/archive-providers.ts"], bundle: true,
  minify: true, write: false, format: "iife", globalName: "ArchiveProviders", platform: "browser", target: ["es2022"] });
const workerData = `globalThis.browserRuntimeManifestURL = ${JSON.stringify(manifestUrl)};\nglobalThis.browserDiskRuntimeURL = ${JSON.stringify(diskUrl)};\nglobalThis.browserDiskWasmURL = ${JSON.stringify(diskWasmUrl)};\n`
  + new TextDecoder().decode(archiveProviders.outputFiles[0].contents) + await readFile("services/browser_runner/worker.js", "utf8");
const alignmentBuild = await build({ entryPoints: ["services/worker/app/exotic_alignment_kernel.mjs"], bundle: true,
  minify: true, write: false, format: "iife", globalName: "AlignmentMedianKernel", platform: "browser", target: ["es2022"] });
const fitBuild = await build({ entryPoints: ["services/browser_runner/candidate-fits.mjs"], bundle: true,
  minify: true, write: false, format: "iife", globalName: "CandidateFitWorkers", platform: "browser", target: ["es2022"] });
const workerWithKernel = workerData + "\n" + new TextDecoder().decode(alignmentBuild.outputFiles[0].contents)
  + "\n" + new TextDecoder().decode(fitBuild.outputFiles[0].contents);
const workerUrl = await asset("worker", "js", workerWithKernel);
await writeFile("public/browser/worker.js", workerWithKernel);
await writeFile("public/browser/bootstrap.json", JSON.stringify({ worker: workerUrl }) + "\n");
await build({ entryPoints: ["services/browser_runner/web.tsx"], bundle: true, minify: true,
  outfile: "public/browser/workspace.js", platform: "browser", target: ["es2022"], jsx: "automatic",
  alias: { "next/link": path.resolve("services/local_runner/link-shim.tsx"), "next/image": path.resolve("services/local_runner/image-shim.tsx") },
  define: { "process.env.NODE_ENV": '"production"', "process.env.EXOPLANET_WORLD_BUILD": JSON.stringify(process.env.EXOPLANET_WORLD_BUILD ?? null),
    __BROWSER_WORKER_URL__: JSON.stringify(workerUrl) }, legalComments: "eof" });
const scriptUrl = await asset("workspace", "js", await readFile("public/browser/workspace.js"));
const cssUrl = await asset("workspace", "css", await readFile("public/browser/workspace.css"));
await writeFile("public/browser/index.html", `<!doctype html><html lang="en" data-execution="browser"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>Browser workspace | Exoplanet World</title><link rel="icon" href="/icon.svg"><link rel="stylesheet" href="${cssUrl}"></head><body><div id="root"></div><script src="${scriptUrl}" defer></script></body></html>`);
