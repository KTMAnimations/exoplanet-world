import assert from "node:assert/strict";
import { test } from "node:test";
import { dispatch, eligible, fit, Helpers } from "../services/browser_runner/candidate-fits.mjs";

const job = { jobId: "11111111-1111-4111-8111-111111111111", fitCores: 8 };
function browser() {
  return {
    navigator: { hardwareConcurrency: 8, deviceMemory: 8, locks: { request: async () => {} } },
    Worker: class {},
    location: new URL("https://example.org/browser/worker-0123456789abcdef.js"),
    WebAssembly: { promising() {}, Suspending() {} },
  };
}

test("extra interpreters require available cores and memory", () => {
  assert.equal(eligible(job, browser()), true);
  for (const settings of [{ fitCores: 4 }, { report: true }, { fitCores: undefined }]) {
    assert.equal(eligible({ ...job, ...settings }, browser()), false);
  }
  for (const settings of [{ hardwareConcurrency: 4 }, { deviceMemory: 4 }, { deviceMemory: undefined }, { locks: null }]) {
    const environment = browser();
    Object.assign(environment.navigator, settings);
    assert.equal(eligible(job, environment), false);
  }
  for (const missing of [{ Worker: undefined }, { WebAssembly: {} }]) {
    assert.equal(eligible(job, { ...browser(), ...missing }), false);
  }
  const large = browser();
  large.navigator.deviceMemory = 16;
  assert.equal(eligible({ ...job, fitCores: 4 }, large), true);
  assert.equal(eligible({ ...job, fitCores: 3 }, large), false);
  assert.equal(eligible({ ...job, fitCores: 4, report: true }, large), false);
  large.navigator.hardwareConcurrency = 12;
  assert.equal(eligible({ ...job, fitCores: 4 }, large), false);
  assert.equal(eligible({ ...job, fitCores: 6 }, large), true);
  large.navigator.hardwareConcurrency = 6;
  assert.equal(eligible({ ...job, fitCores: 3 }, large), false);
});

function install(t, values) {
  for (const [name, value] of Object.entries(values)) {
    const original = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, value });
    t.after(() => {
      if (original) Object.defineProperty(globalThis, name, original);
      else delete globalThis[name];
    });
  }
}

function view(array) {
  return {
    getBuffer(type) {
      assert.equal(type, "u8");
      const data = new Uint8Array(array.buffer.slice(0));
      return { data, release() { data.fill(0); } };
    },
  };
}

test("two workers share copied buffers and restore row order", async t => {
  const environment = browser();
  let created = 0, closed = 0, released = 0;
  environment.Worker = class {
    constructor(url) { assert.equal(url, environment.location.href); created++; }
    terminate() { closed++; }
    postMessage(message, transfers) {
      const { id, command, jobId, digest, data, count, errors } = message;
      assert.equal(command, "fit-candidates");
      assert.equal(jobId, job.jobId);
      assert.equal(digest, "matching-science");
      assert.equal(errors, "{}");
      assert.equal(data.buffer, transfers[0]);
      const result = new Float64Array(10 * count);
      const values = new Float64Array(data.buffer);
      assert.equal(values.length, count);
      for (const [i, value] of values.entries()) result.fill(value, i * 10, (i + 1) * 10);
      this.onmessage({ data: { id: id - 1, result: null } });
      queueMicrotask(() => this.onmessage({ data: { id, result: new Uint8Array(result.buffer) } }));
    }
  };
  install(t, environment);
  const helpers = new Helpers(job.jobId, "matching-science", () => released++);
  const input = view(new Float64Array([11, 1, 27, 5, 18]));
  for (const cuts of [[0, 5], [0, 2, 4], [0, 3, 3, 5], [0, 4, 2, 5]]) {
    assert.equal(await helpers.submit(input, view(new Int32Array(cuts)), "{}"), null);
  }
  assert.equal(created, 0);
  for (let batch = 0; batch < 2; batch++) {
    const result = await helpers.submit(input, view(new Int32Array([0, 1, 2, 3, 4, 5])), "{}");
    assert.deepEqual([...new Float64Array(result.buffer)], [11, 1, 27, 5, 18].flatMap(value => Array(10).fill(value)));
  }
  assert.equal(created, 2);
  helpers.close();
  helpers.close();
  assert.equal(closed, 2);
  assert.equal(released, 1);
});

test("worker loss or malformed output cancels outstanding work", async t => {
  let status, created, closed;
  const environment = browser();
  environment.Worker = class {
    constructor() { this.index = created++; }
    terminate() { closed++; }
    postMessage({ id }) {
      if (this.index) return;
      if (status === "dropped") throw Error("lost worker");
      if (status === "short") this.onmessage({ data: { id, result: new Uint8Array(1) } });
      if (status === "error") this.onerror();
    }
  };
  install(t, environment);
  for (status of ["dropped", "short", "error", "cancelled"]) {
    let released = 0;
    created = closed = 0;
    const helpers = new Helpers(job.jobId, "matching-science", () => released++);
    const result = helpers.submit(view(new Float64Array(2)), view(new Int32Array([0, 1, 2])), "{}");
    if (status === "cancelled") helpers.close();
    assert.equal(await result, null);
    assert.equal(closed, 2);
    assert.equal(released, 1);
  }
  assert.throws(() => fit(null, { data: new Uint8Array(1), count: 129 }), /Invalid fit batch/);
});

test("unavailable helpers use serial dispatch, started reductions never restart", async t => {
  const environment = browser();
  install(t, environment);
  for (const mode of ["low memory", "no suspension", "busy", "short", "heap grew", "setup failed", "science failed", "ok"]) {
    let claimed = 0, released = 0, direct = 0, suspended = 0;
    environment.navigator.locks.request = async (name, options, run) => {
      assert.equal(options.ifAvailable, true);
      if (mode === "busy") return run(null);
      claimed++;
      await run({});
      released++;
    };
    const python = {
      _module: { HEAP8: { byteLength: mode === "low memory" ? 2 ** 31 : 2 ** 29 } },
      globals: new Map([["_runtime_digest", "science"]]),
      runPython(code) {
        if (code === "reduce()") { direct++; return "serial"; }
        if (code.includes("can_run_sync")) return { callPromising: async () => mode !== "no suspension" };
        if (code === "lambda: reduce()") return { callPromising: async () => {
          suspended++;
          assert.equal(typeof python.globals.get("_dispatch_fits"), "function");
          assert.equal(claimed, 0);
          if (mode === "short") return "serial";
          if (mode === "heap grew") python._module.HEAP8.byteLength = 2 ** 31;
          const start = python.globals.get("_start_fits");
          if (!await start()) return "serial";
          assert.equal(await start(), true);
          assert.equal(claimed, 1);
          if (mode === "science failed") throw Error("science failed");
          python.globals.get("_finish_fits")();
          assert.equal(await start(), false);
          return "shared";
        } };
        if (mode === "setup failed" && code.includes("from app import")) throw Error("missing callbacks");
      },
    };
    const result = dispatch(python, job, "reduce()");
    if (mode === "science failed") await assert.rejects(result, /science failed/);
    else assert.equal(await result, mode === "ok" ? "shared" : "serial");
    assert.equal(direct + suspended, 1);
    assert.equal(claimed, Number(mode === "ok" || mode === "science failed"));
    assert.equal(released, claimed);
    assert.equal(python.globals.size, 1);
  }
});
