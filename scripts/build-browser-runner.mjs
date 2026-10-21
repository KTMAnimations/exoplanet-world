import { build } from "esbuild";
import { mkdir, cp, writeFile, readFile, rename, readdir, unlink } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { gzipSync } from "node:zlib";
import path from "node:path";

await mkdir("public/browser", { recursive: true });
execFileSync(process.env.PYTHON ?? "python3", ["scripts/package-browser-python.py"], { stdio: "inherit" });
// Self-host the pinned interpreter and every required scientific wheel. The
// browser needs no third-party JavaScript CDN or package installer at runtime.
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
// Pyodide distributes uncompressed wheels to avoid double compression on CDNs.
// Precompress once in CI; the runtime asset route serves these exact bytes.
for (const name of await readdir(base)) if (!name.endsWith(".gz")) {
  await writeFile(path.join(base, name + ".gz"), gzipSync(await readFile(path.join(base, name)), { level: 9 }));
  await unlink(path.join(base, name));
}
const manifest = JSON.parse(await readFile("public/browser/runtime.json", "utf8"));
await writeFile("public/browser/runtime.json", JSON.stringify({ ...manifest, packages, indexURL: "/api/browser/runtime/0.26.4/" }, null, 2) + "\n");
await build({ entryPoints: ["services/browser_runner/web.tsx"], bundle: true, minify: true,
  outfile: "public/browser/workspace.js", platform: "browser", target: ["es2022"], jsx: "automatic",
  alias: { "next/link": path.resolve("services/local_runner/link-shim.tsx"), "next/image": path.resolve("services/local_runner/image-shim.tsx") },
  define: { "process.env.NODE_ENV": '"production"' }, legalComments: "eof" });
await cp("services/browser_runner/worker.js", "public/browser/worker.js");
await writeFile("public/browser/index.html", `<!doctype html><html lang="en" data-execution="browser"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>Browser workspace | Exoplanet World</title><link rel="icon" href="/icon.svg"><link rel="stylesheet" href="/browser/workspace.css"></head><body><div id="root"></div><script src="/browser/workspace.js" defer></script></body></html>`);
