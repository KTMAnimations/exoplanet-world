/* Public survey data only. Account observations never enter this worker. */
let python, initialized, running = false;
let lastProgress = 0, lastCheckpoint = 0, lastStage = null;
const send = message => globalThis.postMessage(message);
const hash = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), value => value.toString(16).padStart(2, "0")).join("");
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function response(url, options = {}) {
  let result;
  try { result = await fetch(url, { credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(90_000), ...options }); }
  catch { throw Object.assign(new Error("Download interrupted."), { retryable: true }); }
  if (!result.ok) {
    const detail = result.headers.get("content-type")?.includes("json") ? await result.json().catch(() => ({})) : {};
    throw Object.assign(new Error(detail.error || detail.detail || "This input is temporarily unavailable."), {
      status: result.status, retryable: result.status === 429 || result.status >= 500,
    });
  }
  return result;
}

async function initialize() {
  send({ event: "loading", stage: "tools", message: "Checking analysis tools…" });
  const manifest = await (await response(globalThis.moonsRuntimeManifestURL)).json();
  const base = new URL(manifest.indexURL, self.location.origin).href;
  send({ event: "loading", stage: "python", message: "Loading Python runtime…" });
  globalThis.importScripts(`${base}pyodide.js`);
  python = await globalThis.loadPyodide({ indexURL: base, stdout: () => {}, stderr: () => {} });
  const libraries = ["numpy", "scipy", "astropy"], loaded = new Set();
  send({ event: "loading", stage: "libraries", message: "Loading analysis libraries…", completed: 0, total: libraries.length, unit: "libraries" });
  await python.loadPackage(libraries, { checkIntegrity: true, messageCallback: text => {
    if (!/^Loaded\b/.test(text)) return;
    for (const name of libraries) if (new RegExp(`\\b${name}\\b`).test(text)) loaded.add(name);
    send({ event: "loading", stage: "libraries", message: "Loading analysis libraries…", completed: loaded.size, total: libraries.length, unit: "libraries" });
  } });
  send({ event: "loading", stage: "code", message: "Loading exomoon analysis…" });
  const url = `/browser/moons-python.zip?sha256=${manifest.moonsPythonSha256}`;
  const cache = await globalThis.caches?.open("exoplanet-moons-science-v1").catch(() => null);
  const saved = await cache?.match(url).catch(() => null);
  let bytes = saved ? new Uint8Array(await saved.arrayBuffer()) : null;
  if (!bytes || await hash(bytes) !== manifest.moonsPythonSha256) {
    send({ event: "loading", stage: "code", message: "Downloading exomoon analysis…" });
    bytes = new Uint8Array(await (await response(url)).arrayBuffer());
    if (await hash(bytes) !== manifest.moonsPythonSha256) throw new Error("The analysis tools failed their integrity check. Reload to retry.");
    if (cache) {
      for (const request of await cache.keys()) if (request.url !== new URL(url, self.location.origin).href) await cache.delete(request);
      await cache.put(url, new Response(bytes)).catch(() => {});
    }
  }
  send({ event: "loading", stage: "verify", message: "Checking analysis files…" });
  python.FS.mkdirTree("/moons-science"); python.FS.mkdirTree("/moons-inputs");
  python.unpackArchive(bytes, "zip", { extractDir: "/moons-science" });
  python.runPython("import sys,os; sys.path.insert(0,'/moons-science'); os.environ['EXOPLANET_WORLD_MOONS_PORTABLE']='1'");
  python.globals.set("_moons_emit", encoded => {
    const value = JSON.parse(encoded), now = performance.now();
    const checkpoint = value.checkpoint; delete value.checkpoint;
    if (value.stage !== lastStage || now - lastProgress > 250 || value.progress === 100) { lastStage = value.stage; lastProgress = now; send({ event: "progress", ...value }); }
    if (checkpoint && now - lastCheckpoint > 2000) { lastCheckpoint = now; send({ event: "checkpoint", checkpoint }); }
  });
  python.runPython(`
import json
from app.moons.engine import run, science_identity
def _moons_run(specification, paths, context, checkpoint):
    return json.dumps(run(json.loads(specification), json.loads(paths), json.loads(context),
        checkpoint=json.loads(checkpoint), emit=lambda value: _moons_emit(json.dumps(value, allow_nan=False))), allow_nan=False)
`);
  const protocol = python.runPython("science_identity()");
  if (protocol !== manifest.moonsSourceSha256) throw new Error("The browser's scientific source version does not match its manifest.");
  send({ event: "ready", science: protocol });
}

async function download(url, path, allowance, fileIndex, fileCount) {
  let received = 0, etag = null, checksum = null, total = null;
  const preparationDeadline = performance.now() + 10 * 60_000;
  let file = python.FS.open(path, "w+");
  try {
    for (let retry = 0; retry < 5; retry++) {
      let reader;
      try {
        const res = await response(url, { headers: received ? { Range: `bytes=${received}-`, "If-Range": etag } : {} });
        if (res.status === 202) {
          await res.body?.cancel();
          if (performance.now() > preparationDeadline) throw Object.assign(new Error("The archive is taking too long. Retrying this light curve."), { retryable: true });
          send({ event: "loading", stage: "download", message: `Waiting for archive light curve ${fileIndex}/${fileCount}…` });
          const seconds = Math.max(1, Math.min(10, Number(res.headers.get("retry-after")) || 2));
          await sleep(seconds * 1000);
          retry--;
          continue;
        }
        const length = Number(res.headers.get("content-length"));
        const nextChecksum = res.headers.get("x-moons-sha256"), nextTag = res.headers.get("etag");
        if (!Number.isSafeInteger(length) || length < 1 || !/^[a-f0-9]{64}$/.test(nextChecksum || "") || !nextTag) throw new Error("The input is missing its size or integrity information.");
        if (res.status === 200) { received = 0; python.FS.ftruncate(file.fd, 0); }
        else if (res.status !== 206 || nextTag !== etag || !res.headers.get("content-range")?.startsWith(`bytes ${received}-`)) throw new Error("The resumed input changed. Restart the contribution.");
        total = received + length; checksum = nextChecksum; etag = nextTag;
        if (total > Math.min(16 * 1024 ** 2, allowance)) throw new Error("This input exceeds the selected download allowance.");
        reader = res.body.getReader();
        for (;;) {
          const part = await reader.read(); if (part.done) break;
          if (received + part.value.length > total) throw new Error("The input exceeded its recorded size.");
          python.FS.write(file, part.value, 0, part.value.length, received); received += part.value.length;
          send({ event: "download", received, total, file: fileIndex, files: fileCount });
        }
        if (received !== total) throw Object.assign(new Error("The input transfer ended early."), { retryable: true });
        break;
      } catch (error) {
        await reader?.cancel().catch(() => {});
        if (error.status === 409 || error.status === 422 || retry === 4 || !(error.retryable || error instanceof TypeError)) throw error;
        send({ event: "loading", stage: "download", message: "Resuming download…" });
        await sleep(Math.min(10_000, 1000 * 2 ** retry));
      }
    }
  } finally { python.FS.close(file); }
  if (await hash(python.FS.readFile(path)) !== checksum) throw new Error("The light curve failed its integrity check.");
  return received;
}

self.onmessage = async ({ data: message }) => {
  if (running) return;
  running = true;
  const files = [];
  try {
    if (!initialized) initialized = initialize();
    await initialized;
    if (message.action === "initialize") return;
    const assignment = message.assignment;
    if (message.action !== "run" || !/^[a-f0-9]{64}$/.test(assignment?.id) || !/^[a-f0-9-]{36}$/.test(message.instance) || !/^[a-f0-9-]{36}$/.test(assignment.attempt)) throw new Error("Invalid Moons assignment.");
    const base = `/api/moons/contribute/tasks/${assignment.id}`;
    const query = `?instance=${encodeURIComponent(message.instance)}&attempt=${encodeURIComponent(assignment.attempt)}`;
    const context = {}, paths = {};
    let parents = 0;
    for (const parent of assignment.specification.dependencies) {
      if (!/^[a-f0-9]{64}$/.test(parent)) throw new Error("Invalid prerequisite identity.");
      send({ event: "loading", stage: "context", message: "Loading previous results…", completed: parents, total: assignment.specification.dependencies.length, unit: "results" });
      context[parent] = await (await response(`${base}/context/${parent}${query}`)).json();
      parents++;
      send({ event: "loading", stage: "context", message: "Loading previous results…", completed: parents, total: assignment.specification.dependencies.length, unit: "results" });
    }
    let used = 0;
    for (const identifier of assignment.specification.inputs) {
      if (!/^[a-f0-9]{64}$/.test(identifier)) throw new Error("Invalid input identity.");
      const path = `/moons-inputs/${identifier}.npz`; files.push(path);
      send({ event: "loading", stage: "download", message: `Downloading light curve ${files.length}/${assignment.specification.inputs.length}` });
      used += await download(`${base}/inputs/${identifier}${query}&prepare=async`, path, assignment.input_bytes - used, files.length, assignment.specification.inputs.length); paths[identifier] = path;
    }
    send({ event: "loading", stage: "compute", message: "Preparing analysis…" });
    lastProgress = lastCheckpoint = 0; lastStage = null;
    const execute = python.globals.get("_moons_run");
    try {
      const result = JSON.parse(execute(JSON.stringify(assignment.specification), JSON.stringify(paths), JSON.stringify(context), JSON.stringify(assignment.checkpoint?.data ?? null)));
      send({ event: "result", result });
    } finally { execute.destroy(); }
  } catch (error) {
    send({ event: "error", message: String(error.message || (error.errno ? `Browser storage error ${error.errno}. Restart this contribution.` : error)).trim().split("\n").slice(-2).join("\n").slice(-500), status: error.status,
      retryable: !!error.retryable || self.navigator?.onLine === false });
  } finally {
    if (python) {
      for (const path of files) { try { python.FS.unlink(path); } catch {} }
      python.runPython("import gc; gc.collect()");
    }
    running = false;
  }
};
