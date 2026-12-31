//two helpers share the optimizer work
export function eligible(message, environment = globalThis) {
  const { navigator, WebAssembly, Worker } = environment;
  const cores = navigator?.hardwareConcurrency;
  const shared = cores >= 8 && navigator.deviceMemory >= 16 && message.fitCores >= cores / 2;
  return !message.report && navigator?.hardwareConcurrency >= 6 && navigator.deviceMemory >= 8
    && (message.fitCores >= cores || shared) && typeof navigator.locks?.request === "function"
    && typeof Worker === "function" && typeof WebAssembly?.promising === "function"
    && typeof WebAssembly.Suspending === "function";
}

function claim() {
  return new Promise(resolve => {
    void navigator.locks.request("exoplanet-fit-helpers-v1", { mode: "exclusive", ifAvailable: true }, lock => {
      if (!lock) { resolve(null); return; }
      return new Promise(release => resolve(release));
    }).catch(() => resolve(null));
  });
}

function bytes(value) {
  const view = value.getBuffer("u8");
  try { return Uint8Array.from(view.data); }
  finally { view.release(); }
}

export class Helpers {
  constructor(jobId, digest, release) {
    this.jobId = jobId;
    this.digest = digest;
    this.release = release;
    this.workers = [];
    this.sequence = 0;
  }

  close() {
    for (const item of this.workers.splice(0)) {
      item.cancel?.();
      item.worker.terminate();
    }
    this.release?.();
    this.release = null;
  }

  send(item, count, data, errors) {
    return new Promise((resolve, reject) => {
      const { worker } = item;
      const id = ++this.sequence;
      const finish = result => {
        clearTimeout(timer);
        worker.onmessage = worker.onerror = worker.onmessageerror = item.cancel = null;
        if (result instanceof Uint8Array && result.length === count * 80) resolve(result);
        else reject(new Error("Fit helper unavailable"));
      };
      const timer = setTimeout(() => finish(null), 300_000);
      worker.onerror = worker.onmessageerror = item.cancel = () => finish(null);
      worker.onmessage = ({data}) => {
        if (data?.id === id) finish(data.result);
      };
      worker.postMessage({ id, command: "fit-candidates", jobId: this.jobId, origin: location.origin,
        digest: this.digest, data, count, errors }, [data.buffer]);
    });
  }

  async submit(payload, offsets, errors) {
    if (!this.release) return null;
    try {
      //borrowed buffers expire on return
      const input = bytes(payload);
      const cut = new Int32Array(bytes(offsets).buffer);
      const n = cut.length - 1;
      if (n < 2 || n > 128 || input.length > 2 * 1024 ** 2 || cut[0] !== 0 || cut[n] * 8 !== input.length
          || cut.some((v, i) => i && v <= cut[i - 1])) return null;
      while (this.workers.length < 2) this.workers.push({ worker: new Worker(location.href) });
      const results = await Promise.all(this.workers.map((item, k) => {
        const first = Math.floor(k * n / 2), end = Math.floor((k + 1) * n / 2);
        return this.send(item, end - first, input.slice(8 * cut[first], 8 * cut[end]), errors);
      }));
      const out = new Uint8Array(n * 80);
      out.set(results[0]);
      out.set(results[1], results[0].length);
      return out;
    } catch {
      this.close();
      return null;
    }
  }
}

export async function dispatch(python, message, code) {
  const spare = () => python._module?.HEAP8?.byteLength <= 1024 ** 3;
  if (!eligible(message) || !spare()) return python.runPython(code);
  let helpers, probe, run, attached = false, closed = false;
  const close = () => { closed = true; helpers?.close(); };
  const start = async () => {
    if (closed || !spare()) return false;
    if (helpers) return true;
    const release = await claim();
    if (!release) return false;
    try {
      if (closed || !spare()) return false;
      helpers = new Helpers(message.jobId, python.globals.get("_runtime_digest"), release);
      return true;
    } finally {
      if (!helpers) release();
    }
  };
  try {
    try {
      probe = python.runPython("from pyodide.ffi import can_run_sync\nlambda: can_run_sync()");
      if (await probe.callPromising()) {
        //reserve helpers only during long searches
        attached = true;
        python.globals.set("_start_fits", start);
        python.globals.set("_dispatch_fits", (...args) => helpers && spare() ? helpers.submit(...args) : null);
        python.globals.set("_finish_fits", close);
        run = python.runPython("lambda: " + code);
        python.runPython(`
from app import exotic_fit_batches
exotic_fit_batches.host_start = _start_fits
exotic_fit_batches.host_submit = _dispatch_fits
exotic_fit_batches.host_close = _finish_fits
exotic_fit_batches.share_owner = True
`);
      }
    } catch {
      close();
      run?.destroy?.();
      run = null;
    }
    //never retry an already started reduction
    return run ? await run.callPromising() : python.runPython(code);
  } finally {
    probe?.destroy?.();
    run?.destroy?.();
    close();
    if (attached) {
      try {
        python.runPython("if 'exotic_fit_batches' in globals():\n    exotic_fit_batches.host_start = exotic_fit_batches.host_submit = exotic_fit_batches.host_close = None\n    exotic_fit_batches.share_owner = False");
        python.globals.delete("_start_fits");
        python.globals.delete("_dispatch_fits");
        python.globals.delete("_finish_fits");
      } catch { /*preserve any original interpreter failure*/ }
    }
  }
}

export function initialize(python, data) {
  python.FS.writeFile("/fit-source.zip", data);
  python.runPython(`
import json, os, sys, zipfile
with zipfile.ZipFile("/fit-source.zip") as source:
    source.extractall("/science", (
        "app/__init__.py", "app/exotic_claret.py", "app/exotic_claret_data.py", "app/exotic_transit_cache.py",
        "app/exotic_trust.py", "app/exotic_trust_data.py",
        "app/exotic_fit_batches.py", "app/exotic_fit_reuse.py", "app/exotic_fit_validation.py", "exotic/api/elca.py",
        "pylightcurve/__init__.py", "pylightcurve/analysis/numerical_integration.py", "pylightcurve/models/exoplanet_lc.py"))
os.unlink("/fit-source.zip")
sys.path.insert(0, "/science")
from app.exotic_fit_batches import worker_kernel
_fit = worker_kernel()
`);
}

export function fit(python, { data, count, errors }) {
  if (!(data instanceof Uint8Array) || data.length > 2 * 1024 ** 2
      || !Number.isInteger(count) || count < 1 || count > 128) throw Error("Invalid fit batch");
  python.globals.set("_input", data);
  python.globals.set("_count", count);
  python.globals.set("_errors", errors);
  const result = python.runPython("_fit(_input.to_py(), _count, json.loads(_errors))");
  try { return bytes(result); }
  finally { result.destroy(); }
}
