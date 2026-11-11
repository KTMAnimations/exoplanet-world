import test from "node:test";
import assert from "node:assert/strict";
import { downloadReference, SAVED_NASA_URL } from "../services/worker/app/exotic_reference.mjs";
import { mkdtempSync, symlinkSync, rmSync, mkdirSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const request = { url: "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp", method: "GET" };
const sleep = async () => {};

test("a transient reference connection failure retries and returns the exact upstream bytes", async () => {
  let calls = 0;
  const bytes = new Uint8Array([0, 255, 4, 127]);
  const result = await downloadReference(request, { sleep, fetchImpl: async () => {
    if (++calls === 1) throw new TypeError("fetch failed", { cause: { code: "ECONNRESET" } });
    return new Response(bytes);
  } });
  assert.equal(calls, 2);
  assert.deepEqual(Buffer.from(result.data, "base64"), Buffer.from(bytes));
});

test("reference failures preserve their host and network cause without printing queries", async () => {
  let calls = 0;
  await assert.rejects(downloadReference({ ...request, url: request.url + "?private=query" }, { sleep, fetchImpl: async () => {
    calls++;
    throw new TypeError("fetch failed", { cause: { code: "UND_ERR_CONNECT_TIMEOUT" } });
  } }), error => {
    assert.match(error.message, /naif\.jpl\.nasa\.gov.*UND_ERR_CONNECT_TIMEOUT/);
    assert.doesNotMatch(error.message, /private|query/);
    return true;
  });
  assert.equal(calls, 2);
});

test("transient HTTP responses retry; missing files and POST requests do not", async () => {
  for (const [status, method, expected] of [[503, "GET", 2], [429, "GET", 2], [404, "GET", 1], [503, "POST", 1]]) {
    let calls = 0;
    const result = await downloadReference({ ...request, method }, { sleep, fetchImpl: async () => {
      calls++; return new Response("upstream", { status });
    } });
    assert.equal(result.status, status);
    assert.equal(calls, expected);
  }
});

test("oversized bodies cancel before reading and never retry", async () => {
  let calls = 0, cancelled = false;
  await assert.rejects(downloadReference(request, { sleep, fetchImpl: async () => {
    calls++;
    return new Response(new ReadableStream({ cancel() { cancelled = true; } }), {
      headers: { "content-length": String(129 * 1024 ** 2) },
    });
  } }), /exceeds its limit/);
  assert.equal(calls, 1);
  assert.equal(cancelled, true);
});

test("both attempts share one deadline", async () => {
  const signals = [];
  await downloadReference(request, { sleep, fetchImpl: async (_url, options) => {
    signals.push(options.signal);
    if (signals.length === 1) throw Error("temporary");
    return new Response("ok");
  } });
  assert.equal(signals[0], signals[1]);
});

test("the reference CLI executes through a symlinked release path", () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'reference-cli-'));
  try {
    const script = path.join(directory, 'reference.mjs');
    symlinkSync(fileURLToPath(new URL('../services/worker/app/exotic_reference.mjs', import.meta.url)), script);
    const result = spawnSync(process.execPath, [script], {
      input: JSON.stringify({ url: 'file:///invalid-reference', method: 'GET' }), encoding: 'utf8',
    });
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Invalid public reference request/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("the server reads NASA's saved table from the worker's disk, never the network", async () => {
  const root = mkdtempSync(path.join(tmpdir(), "saved-nasa-"));
  const previous = process.env.EXOPLANET_WORLD_WORK_ROOT;
  process.env.EXOPLANET_WORLD_WORK_ROOT = root;
  try {
    const fetchImpl = async () => assert.fail("The saved table was requested from the network");
    assert.equal((await downloadReference({ url: SAVED_NASA_URL, method: "GET" }, { fetchImpl })).status, 404);
    const csv = "pl_name,tran_flag\nTrES-5 b,1\n", sha256 = createHash("sha256").update(csv).digest("hex");
    mkdirSync(path.join(root, "nasa-ps"));
    writeFileSync(path.join(root, "nasa-ps", `ps-${sha256.slice(0, 16)}.csv`), csv);
    writeFileSync(path.join(root, "nasa-ps", "ps.json"), JSON.stringify({ sha256, file: `ps-${sha256.slice(0, 16)}.csv`, retrieved_at: 1762900000.5 }));
    const saved = await downloadReference({ url: SAVED_NASA_URL, method: "GET" }, { fetchImpl });
    assert.equal(saved.status, 200);
    assert.equal(Buffer.from(saved.data, "base64").toString(), csv);
    assert.equal(saved.headers["x-exoplanet-world-sha256"], sha256);
    assert.equal(saved.headers["x-exoplanet-world-retrieved-at"], "1762900000.5");
    writeFileSync(path.join(root, "nasa-ps", "ps.json"), JSON.stringify({ sha256, file: "../../etc/passwd", retrieved_at: 1 }));
    assert.equal((await downloadReference({ url: SAVED_NASA_URL, method: "GET" }, { fetchImpl })).status, 404);
  } finally {
    if (previous === undefined) delete process.env.EXOPLANET_WORLD_WORK_ROOT; else process.env.EXOPLANET_WORLD_WORK_ROOT = previous;
    rmSync(root, { recursive: true, force: true });
  }
});
