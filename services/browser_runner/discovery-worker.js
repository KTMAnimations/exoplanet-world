/* This worker receives public TESS inputs only. It never receives account files. */
let python;
let initialized;
const send = message => globalThis.postMessage(message);

async function bytes(url) {
  let response;
  try { response = await fetch(url, { cache: "no-store", credentials: "same-origin", signal: AbortSignal.timeout(90_000) }); }
  catch { throw Object.assign(new Error("The search download is unavailable."), { retryable: true }); }
  if (!response.ok) throw Object.assign(new Error("The search download is unavailable."), { status: response.status, retryable: response.status === 429 || response.status >= 500 });
  return new Uint8Array(await response.arrayBuffer());
}
async function digest(data) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)), value => value.toString(16).padStart(2, "0")).join("");
}

async function initialize() {
  const manifest = JSON.parse(new TextDecoder().decode(await bytes(globalThis.discoveryRuntimeManifestURL)));
  const base = new URL(manifest.indexURL, self.location.origin).href;
  globalThis.importScripts(`${base}pyodide.js`);
  python = await globalThis.loadPyodide({ indexURL: base, stdout: () => {}, stderr: () => {} });
  send({ event: "loading", message: "Loading analysis tools…" });
  await python.loadPackage(["numpy", "scipy", "astropy", "matplotlib", "requests", "ssl"], { checkIntegrity: true, messageCallback: () => {} });
  const key = `/browser/discovery-python.zip?sha256=${manifest.discoveryPythonSha256}`;
  const cache = await globalThis.caches?.open("exoplanet-science-v1").catch(() => null);
  const saved = await cache?.match(key).catch(() => null);
  let data = saved ? new Uint8Array(await saved.arrayBuffer()) : null;
  if (!data || await digest(data) !== manifest.discoveryPythonSha256) {
    data = await bytes(key);
    if (await digest(data) !== manifest.discoveryPythonSha256) throw new Error("Analysis tools failed their integrity check. Reload to retry.");
    await cache?.put(key, new Response(data)).catch(() => {});
  }
  python.FS.mkdirTree("/science");
  python.FS.mkdirTree("/contribution");
  python.unpackArchive(data, "zip", { extractDir: "/science" });
  python.runPython("import os,sys; sys.path.insert(0,'/science'); os.environ['MPLBACKEND']='Agg'; os.environ['EXOPLANET_WORLD_WORK_ROOT']='/contribution'");
  python.globals.set("_contribution_emit", value => send({ event: "progress", ...JSON.parse(value) }));
  python.runPython("from discovery_engine import search_assignment; from lightkurve import LightCurve");
  send({ event: "ready", protocol: manifest.discoverySourceSha256 });
}

self.onmessage = async ({ data: message }) => {
  try {
    if (!initialized) initialized = initialize();
    await initialized;
    if (message.action === "initialize") return;
    if (message.action !== "search" || !/^\/api\/discovery\/contribute\/inputs\/[a-f0-9-]{36}\?/.test(message.url)) throw new Error("Invalid search assignment.");
    send({ event: "loading", stage: "input" });
    const data = await bytes(message.url);
    if (data.length > 64 * 1024 ** 2 || await digest(data) !== message.sha256) throw new Error("The search input failed its integrity check.");
    python.FS.writeFile("/contribution/inputs.npz", data);
    try {
      const result = python.runPython("search_assignment('/contribution/inputs.npz', _contribution_emit)");
      send({ event: "result", result: JSON.parse(result) });
    } finally {
      python.FS.unlink("/contribution/inputs.npz");
      python.runPython("import gc; gc.collect()");
    }
  } catch (error) {
    send({ event: "error", status: error.status, retryable: error.retryable || self.navigator?.onLine === false,
      message: error.status === 409 ? "This search was reassigned." : "This browser could not finish the search. Retry to continue." });
  }
};
