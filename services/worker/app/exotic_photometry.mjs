import { Worker, isMainThread, parentPort, workerData } from "node:worker_threads";
import { availableParallelism, freemem } from "node:os";
import { readFileSync } from "node:fs";
import { loadRuntime } from "./exotic_runtime.mjs";

function availableMemory() {
  //use kernel estimate for available memory
  if (process.platform === "linux") {
    try {
      const match = readFileSync("/proc/meminfo", "utf8").match(/^MemAvailable:\s+(\d+) kB$/m);
      if (match) return Number(match[1]) * 1024;
    } catch { /*fall back conservatively on other hosts*/ }
  }
  return freemem();
}

function copy(value) {
  const view = value.getBuffer("u8");
  try {
    const shared = new SharedArrayBuffer(view.data.byteLength);
    new Uint8Array(shared).set(view.data);
    return shared;
  } finally { view.release(); }
}

function runWorkers(workers, message) {
  const buffers = [];
  for (const [index, { worker, startup }] of workers.entries()) {
    const signal = new SharedArrayBuffer(4);
    Atomics.store(new Int32Array(signal), 0, 1);
    worker.postMessage({ ...message, signal, index });
    buffers.push({ signal, startup });
  }
  //shared signals let threads finish during python
  const deadline = performance.now() + 300_000;
  for (const { signal, startup } of buffers) {
    const status = new Int32Array(signal);
    while (Atomics.load(status, 0) === 1 && Atomics.load(new Int32Array(startup), 0) !== -1 && performance.now() < deadline) {
      Atomics.wait(status, 0, 1, 1000);
    }
    if (Atomics.load(status, 0) === 1 || Atomics.load(new Int32Array(startup), 0) === -1) throw Error("Photometry worker stopped responding");
  }
  return buffers.every(({ signal }) => Atomics.load(new Int32Array(signal), 0) === 2);
}

//two kernels fit the two cpus
export class SharedWasmPhotometry {
  constructor(runtime, cache, sourceSha256, report = () => {}) {
    this.runtime = runtime; this.cache = cache; this.report = report;
    this.sourceSha256 = sourceSha256;
    this.workers = [];
    this.disabled = availableParallelism() < 2 || availableMemory() < 3 * 1024 ** 3;
    this.statistics = { attempted_frames: 0, parallel_frames: 0, batch_seconds: 0, parallel_candidates: 0, candidate_seconds: 0 };
  }

  measure(pixels, coordinates, pairs, specification) {
    if (this.disabled) return null;
    const started = performance.now();
    this.statistics.attempted_frames++;
    try {
      if (!this.workers.length) {
        this.report("Starting parallel photometry with the shared scientific engine");
        for (let index = 0; index < 2; index++) {
          const startup = new SharedArrayBuffer(4);
          const worker = new Worker(new URL(import.meta.url), { workerData: { runtime: this.runtime, cache: this.cache, sourceSha256: this.sourceSha256, startup } });
          worker.on("error", () => { Atomics.store(new Int32Array(startup), 0, -1); });
          worker.on("exit", () => { Atomics.store(new Int32Array(startup), 0, -1); });
          this.workers.push({ worker, startup });
        }
      }
      const image = copy(pixels), stars = copy(coordinates), grid = copy(pairs);
      const count = stars.byteLength / 24, trials = grid.byteLength / 16;
      if (!Number.isInteger(count) || count < 2 || count > 32 || trials !== 380 || image.byteLength > 128 * 1024 ** 2) return null;
      const result = new SharedArrayBuffer(count * trials * 16);
      const spec = JSON.parse(specification);
      //failed trials rerun on main interpreter
      if (!runWorkers(this.workers, { image, stars, grid, result, spec })) return null;
      const bytes = Uint8Array.from(new Uint8Array(result));
      this.statistics.parallel_frames++;
      return bytes;
    } catch {
      this.disabled = true;
      this.close();
      this.report("Continuing photometry with the shared scientific engine");
      return null;
    } finally {
      this.statistics.batch_seconds += (performance.now() - started) / 1000;
    }
  }

  fit(payload, offsets, errors) {
    //reuse existing photometry interpreters only
    if (this.disabled || this.workers.length !== 2) return null;
    const started = performance.now();
    try {
      const packed = copy(payload), positions = new Int32Array(copy(offsets)), count = positions.length - 1;
      if (count < 1 || count > 128 || packed.byteLength > 2 * 1024 ** 2
          || positions[0] !== 0 || positions[count] * 8 !== packed.byteLength
          || positions.some((v, i) => i && v <= positions[i - 1])) return null;
      const result = new SharedArrayBuffer(count * 80);
      const jobs = { packed, positions, errors, cursor: new Int32Array(new SharedArrayBuffer(4)) };
      if (!runWorkers(this.workers, { jobs, result })) return null;
      this.statistics.parallel_candidates += count;
      return Uint8Array.from(new Uint8Array(result));
    } catch {
      return null;
    } finally {
      this.statistics.candidate_seconds += (performance.now() - started) / 1000;
    }
  }

  async close() {
    const workers = this.workers.splice(0);
    await Promise.all(workers.map(({ worker }) => worker.terminate().catch(() => {})));
  }
}

if (!isMainThread) {
  const startup = new Int32Array(workerData.startup);
  try {
    const { python, manifest, bytecode } = await loadRuntime(workerData.runtime, workerData.cache, undefined, { photometryOnly: true });
    if (manifest.pythonSha256 !== workerData.sourceSha256) throw Error("Photometry engine differs from the active reduction");
    python.runPython(`
import json, warnings
import numpy as np
from app.exotic_host_photometry import worker_kernel
_measure, _events = worker_kernel()
`);
    await bytecode.save();
    console.log("SCIENCE_BYTECODE_WORKER:", JSON.stringify(bytecode.statistics));
    Atomics.store(startup, 0, 2);
    let fitReady = false;
    parentPort.on("message", ({ image, stars, grid, result, signal, index, spec, jobs }) => {
      const status = new Int32Array(signal);
      let values;
      try {
        if (jobs) {
          if (!fitReady) {
            python.runPython("from app.exotic_fit_batches import worker_kernel\n_solve = worker_kernel()");
            fitReady = true;
          }
          const { packed, positions, errors, cursor } = jobs;
          python.globals.set("_fit_errors", errors);
          //balance long fits across both workers
          for (;;) {
            const first = Atomics.add(cursor, 0, 4);
            if (first >= positions.length - 1) break;
            const end = Math.min(first + 4, positions.length - 1);
            const data = new Uint8Array(packed, positions[first] * 8, (positions[end] - positions[first]) * 8);
            python.globals.set("_fit_data", Uint8Array.from(data));
            python.globals.set("_fit_count", end - first);
            values = python.runPython("_solve(_fit_data.to_py(), _fit_count, json.loads(_fit_errors))");
            const output = values.getBuffer("u8");
            try {
              if (output.data.byteLength !== (end - first) * 80) throw Error("Unexpected fit results");
              new Uint8Array(result).set(output.data, first * 80);
            } finally { output.release(); }
            values.destroy();
            values = undefined;
          }
          Atomics.store(status, 0, 2);
          return;
        }
        for (const [name, buffer] of Object.entries({ image, stars, grid })) python.globals.set("_" + name, Uint8Array.from(new Uint8Array(buffer)));
        python.globals.set("_spec", JSON.stringify(spec));
        python.globals.set("_index", index);
        values = python.runPython(`
spec = json.loads(_spec)
np.seterr(**spec['errors'])
pixels = np.frombuffer(_image.to_py(), dtype=spec['dtype']).reshape(spec['shape'])
pixels.flags.writeable = False
coordinates = np.frombuffer(_stars.to_py(), dtype=np.float64).reshape(-1, 3)
pairs = np.frombuffer(_grid.to_py(), dtype=np.float64).reshape(-1, 2)
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always')
    frames = pixels[int(_index)::2] if pixels.ndim == 3 else pixels
    values = _measure(frames, coordinates[int(_index)::2], pairs)
None if caught or _events.emitted else values
`);
        if (values === undefined || values === null) { Atomics.store(status, 0, 3); return; }
        const view = values.getBuffer("u8");
        try {
          const destination = new Uint8Array(result), rowBytes = grid.byteLength / 16 * 16;
          for (let row = 0; row < view.data.byteLength / rowBytes; row++) {
            destination.set(view.data.subarray(row * rowBytes, (row + 1) * rowBytes), (row * 2 + index) * rowBytes);
          }
        } finally { view.release(); }
        Atomics.store(status, 0, 2);
      } catch {
        Atomics.store(status, 0, 3);
      } finally {
        values?.destroy?.();
        Atomics.notify(status, 0);
      }
    });
  } catch {
    Atomics.store(startup, 0, -1);
    Atomics.notify(startup, 0);
  }
}
