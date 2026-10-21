/* A dedicated worker owns the interpreter, input files and serial science jobs. */
let python;
let boot;
let chain = Promise.resolve();
const send = value => globalThis.postMessage(value);

async function initialize(origin) {
  send({ event: "progress", message: "Loading the browser science runtime…" });
  const manifest = await (await fetch(globalThis.browserRuntimeManifestURL ?? "/browser/runtime.json", { cache: "no-cache" })).json();
  const base = new URL(manifest.indexURL, origin).href;
  globalThis.importScripts(`${base}pyodide.js`);
  python = await globalThis.loadPyodide({ indexURL: base,
    stdout: text => send({ event: "progress", log: text }),
    stderr: text => send({ event: "progress", log: text }),
  });
  await python.loadPackage(manifest.packages, {
    messageCallback: () => send({ event: "progress", message: "Loading browser science libraries…" }), checkIntegrity: true,
  });
  send({ event: "progress", message: "Loading EXOTIC and comparison analysis…" });
  let data;
  const key = `/browser/python.zip?sha256=${manifest.pythonSha256}`;
  const cache = await globalThis.caches?.open("exoplanet-science-v1").catch(() => null);
  const saved = await cache?.match(key);
  const response = saved ?? await fetch(key, { cache: "no-cache" });
  if (!response.ok) throw new Error("The browser science bundle is unavailable. Reload and try again.");
  data = new Uint8Array(await response.arrayBuffer());
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)), value => value.toString(16).padStart(2, "0")).join("");
  if (digest !== manifest.pythonSha256) {
    await cache?.delete(key);
    throw new Error("The browser science download failed its integrity check. Reload and try again.");
  }
  if (!saved) await cache?.put(key, new Response(data)).catch(() => {});
  if (cache) for (const request of await cache.keys()) if (request.url !== new URL(key, origin).href) await cache.delete(request);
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
    const source = `${root}/source`;
    python.FS.mkdirTree(source);
    try { python.FS.unmount(source); } catch { /* First mount. */ }
    python.FS.mount(python.FS.filesystems.WORKERFS, { blobs: [{ name: message.report ? "input.txt" : "input.zip", data: message.file }] }, source);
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
  chain = chain.then(() => execute(message)).catch(error => send({ id: message.id,
    error: error?.message || String(error) }));
};
