/* A dedicated worker owns the interpreter, input files and serial science jobs. */
let python;
let boot;
let initialized = false;
let fatalMessage;
let sourceReadFailure;
let chain = Promise.resolve();
const send = value => globalThis.postMessage(value);
const sourceError = error => `The browser could not read the saved observation file (${error.name}: ${error.message}). Restore the observation to retry, or reconnect the original file below. Your saved review choices are preserved.`;

async function download(url, timeout = 60_000) {
  for (let attempt = 0; ; attempt++) {
    try {
      const response = await fetch(url, { cache: "no-cache", signal: AbortSignal.timeout(timeout) });
      if (!response.ok) {
        await response.body?.cancel();
        const error = new Error(response.status === 404 ? "Scientific files unavailable. Reload this page."
          : `Science download returned HTTP ${response.status}. Retry loading the observation.`);
        error.retryable = response.status === 429 || response.status >= 500;
        throw error;
      }
      return new Uint8Array(await response.arrayBuffer());
    } catch (error) {
      if (attempt >= 1 || error.retryable === false) throw error;
      await new Promise(resolve => setTimeout(resolve, 500));
    }
  }
}

function protectSourceReads() {
  const fs = python.FS;
  const operations = fs.filesystems.WORKERFS.stream_ops;
  const read = operations.read;
  operations.read = function (...args) {
    try { return read.apply(this, args); }
    catch (error) {
      if (!(error instanceof DOMException)) throw error;
      // FileReaderSync can lose a File/Blob's backing object (notably in
      // Safari). Let Python handle an ordinary I/O error; a DOMException
      // escaping through the WASM syscall fatally poisons the interpreter.
      sourceReadFailure = sourceError(error);
      throw new fs.ErrnoError(29); // EIO, using the pinned Emscripten errno table.
    }
  };
}

async function initialize(origin) {
  send({ event: "progress", message: "Loading scientific libraries…" });
  const manifestURL = globalThis.browserRuntimeManifestURL ?? "/browser/runtime.json";
  // Older workers prune every other v1 entry. Keep the pinned manifest/source
  // pairs separate so an older open tab cannot erase a newer runtime's files.
  const cache = await globalThis.caches?.open("exoplanet-science-v2").catch(() => null);
  const pinnedManifest = /\/runtime-[a-f0-9]{16}\.json$/.test(manifestURL);
  let manifestBytes = pinnedManifest ? await cache?.match(manifestURL).then(response => response?.arrayBuffer()).catch(() => null) : null;
  if (!manifestBytes) {
    manifestBytes = await download(manifestURL, 20_000);
    if (pinnedManifest) await cache?.put(manifestURL, new Response(manifestBytes)).catch(() => {});
  }
  const manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
  const base = new URL(manifest.indexURL, origin).href;
  globalThis.importScripts(`${base}pyodide.js`);
  python = await globalThis.loadPyodide({ indexURL: base,
    stdout: text => send({ event: "progress", log: text }),
    stderr: text => send({ event: "progress", log: text }),
  });
  protectSourceReads();
  await python.loadPackage(manifest.packages, {
    messageCallback: () => send({ event: "progress", message: "Loading scientific libraries…" }), checkIntegrity: true,
  });
  send({ event: "progress", message: "Loading EXOTIC and comparison analysis…" });
  let data;
  const key = `/browser/python.zip?sha256=${manifest.pythonSha256}`;
  const saved = await cache?.match(key).catch(() => null);
  const checksum = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), value => value.toString(16).padStart(2, "0")).join("");
  data = saved ? await saved.arrayBuffer().then(bytes => new Uint8Array(bytes)).catch(() => null) : null;
  if (!data || await checksum(data) !== manifest.pythonSha256) {
    await cache?.delete(key).catch(() => {});
    data = await download(key);
    if (await checksum(data) !== manifest.pythonSha256) throw new Error("The browser science download failed its integrity check. Reload and try again.");
    await cache?.put(key, new Response(data)).catch(() => {});
  }
  if (cache) {
    // Other open observations may still need their pinned runtime after a
    // deployment. Keep four manifest/source pairs instead of erasing them.
    const current = new Set([new URL(key, origin).href, new URL(manifestURL, origin).href]);
    const previous = (await cache.keys().catch(() => [])).filter(request => !current.has(request.url));
    for (const request of previous.slice(0, -6)) await cache.delete(request).catch(() => {});
  }
  python.FS.mkdirTree("/science");
  python.unpackArchive(data, "zip", { extractDir: "/science" });
  python.globals.set("_origin", origin);
  python.globals.set("_runtime_digest", manifest.pythonSha256);
  python.globals.set("_emit", message => send({ event: "progress", ...JSON.parse(message) }));
  python.runPython(`
import sys, json
sys.path.insert(0, '/science')
from browser_support import initialize
initialize(_origin)
import engine
engine.emit_callback = _emit
engine.runtime_sha256 = _runtime_digest
`);
  initialized = true;
  send({ event: "ready", manifest });
}

async function execute(message) {
  if (!boot) boot = initialize(message.origin);
  await boot;
  const { id, command, jobId } = message;
  if (!/^[a-f0-9-]{36}$/.test(jobId)) throw new Error("Invalid browser observation");
  const root = `/observations/${jobId}`;
  python.FS.mkdirTree(root);
  if (command === "mount") {
    if (!(message.file instanceof Blob) || !message.file.size) {
      sourceReadFailure = "The saved observation file is unavailable. Reconnect the original file below; your saved review choices are preserved.";
      throw new Error(sourceReadFailure);
    }
    try { await message.file.slice(0, 1).arrayBuffer(); }
    catch (error) { sourceReadFailure = sourceError(error); throw new Error(sourceReadFailure); }
    const source = `${root}/source`;
    python.FS.mkdirTree(source);
    try { python.FS.unmount(source); } catch { /* First mount. */ }
    python.FS.mount(python.FS.filesystems.WORKERFS, { blobs: [{ name: message.report ? "input.txt" : "input.zip", data: message.file }] }, source);
    if (message.expectedSha256) {
      if (!/^[a-f0-9]{64}$/.test(message.expectedSha256)) throw new Error("Invalid saved observation checksum");
      python.globals.set("_source_path", `${source}/${message.report ? "input.txt" : "input.zip"}`);
      const checksum = python.runPython(`
import hashlib
with open(_source_path, 'rb') as _source_stream:
    _source_checksum = hashlib.file_digest(_source_stream, 'sha256').hexdigest()
_source_checksum
`);
      if (checksum !== message.expectedSha256) throw new Error("This file does not match the original observation. Choose the original ZIP or report; the saved observation has not been replaced.");
    }
    if (message.snapshot) {
      // Snapshots originate only from this app; never load arbitrary user ZIPs
      // as interpreter source or as a persisted session.
      python.unpackArchive(new Uint8Array(await message.snapshot.arrayBuffer()), "zip", { extractDir: root });
    }
    return send({ id, result: true });
  }
  if (command === "file") {
    const path = message.path;
    if (typeof path !== "string" || path.startsWith("/") || path.split("/").some(part => ["", ".", ".."].includes(part))) throw new Error("Invalid result path");
    const data = python.FS.readFile(`${root}/${path}`);
    return globalThis.postMessage({ id, result: data }, [data.buffer]);
  }
  python.globals.set("_request_json", JSON.stringify(message));
  const result = JSON.parse(python.runPython("json.dumps(engine.dispatch(json.loads(_request_json)), allow_nan=False)"));
  if (sourceReadFailure) throw new Error(sourceReadFailure);
  if (command === "solve-export") {
    const image = python.FS.readFile(result.path);
    python.FS.unlink(result.path);
    return globalThis.postMessage({ id, result: { image, hints: result.hints } }, [image.buffer]);
  }
  if (["snapshot", "bundle"].includes(command)) {
    const data = python.FS.readFile(result);
    python.FS.unlink(result);
    return globalThis.postMessage({ id, result: data }, [data.buffer]);
  }
  send({ id, result });
}

globalThis.onmessage = event => {
  const message = event.data;
  chain = chain.then(() => {
    if (fatalMessage) return send({ id: message.id, error: fatalMessage, fatal: true });
    sourceReadFailure = null;
    return execute(message);
  }).catch(error => {
    const description = sourceReadFailure || error?.message || String(error);
    const fatal = !initialized || error?.pyodide_fatal_error === true || error instanceof WebAssembly.RuntimeError
      || /Pyodide already .*can no longer be used/.test(description);
    if (fatal) fatalMessage = description;
    send({ id: message.id, error: description, fatal, sourceUnavailable: Boolean(sourceReadFailure) });
  });
};
