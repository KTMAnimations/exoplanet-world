import test from "node:test";
import assert from "node:assert/strict";
import { downloadReference, SAVED_NASA_URL } from "../services/worker/app/exotic_reference.mjs";
import { mkdtempSync, symlinkSync, rmSync, mkdirSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFile, spawnSync } from "node:child_process";
import { createServer } from "node:http";
import { promisify } from "node:util";

const request = { url: "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp", method: "GET" };
const sleep = async () => {};

test("only public JPL kernels cross the host bridge as raw bytes and partial files fail", async () => {
  const bytes = Buffer.alloc(65537);
  for (let i = 0; i < bytes.length; i++) bytes[i] = i % 256;
  const seen = [];
  const upstream = createServer((req, res) => {
    const address = new URL(req.url, "http://localhost").searchParams.get("url");
    seen.push(address);
    res.writeHead(address.endsWith("de432s.bsp") ? 206 : 200, { "Content-Length": bytes.length, "X-Source": "test" });
    res.end(bytes);
  });
  await new Promise(resolve => upstream.listen(0, "127.0.0.1", resolve));
  try {
    const source = new URL("../services/worker/app/exotic_reference.mjs", import.meta.url);
    const kernel = request.url, partial = kernel.replace("de430", "de432s"), other = kernel + "?query=1";
    const script = `import { hostReference } from ${JSON.stringify(source.href)};
      import { createHash } from "node:crypto";
      import assert from "node:assert/strict";
      const read = url => hostReference(JSON.stringify({url,method:"GET"}));
      const kernel = read(${JSON.stringify(kernel)});
      assert.ok(kernel.data instanceof Uint8Array);
      assert.throws(() => read(${JSON.stringify(partial)}), /Incomplete kernel/);
      const json = JSON.parse(read(${JSON.stringify(other)}));
      assert.deepEqual(Buffer.from(json.data,"base64"),Buffer.from(kernel.data));
      console.log(JSON.stringify({ ...JSON.parse(kernel.metadata), digest: createHash("sha256").update(kernel.data).digest("hex") }));`;
    const { stdout } = await promisify(execFile)(process.execPath, ["--input-type=module", "-e", script],
      { env: { ...process.env, EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY: "http://127.0.0.1:" + upstream.address().port } });
    const result = JSON.parse(stdout);
    assert.equal(result.status, 200);
    assert.equal(result.headers["x-source"], "test");
    assert.equal(result.size, bytes.length);
    assert.equal(result.digest, createHash("sha256").update(bytes).digest("hex"));
    assert.deepEqual(seen, [kernel, partial, other]);
  } finally {
    await new Promise(resolve => upstream.close(resolve));
  }
});

const phoenixLibrary = "https://ftp.gwdg.de/pub/misc/phoenix/SpecInt50FITS/PHOENIX-ACES-AGSS-COND-SPECINT-2011/";
const spectrum = temperature => phoenixLibrary + "Z-0.0/lte0" + temperature + "-4.50-0.0.PHOENIX-ACES-AGSS-COND-SPECINT-2011.fits";
function spectrumBytes(temperature) {
  const bytes = Buffer.alloc(334080, " ");
  bytes.write(["SIMPLE  =                    T", "NAXIS1  =                  510", "NAXIS2  =                   78",
    "PHXTEFF =               " + temperature + ".0", "PHXLOGG =                  4.5", "PHXM_H  =                 -0.0"]
    .map(card => card.padEnd(80)).join(""));
  return bytes;
}

test("three selected PHOENIX spectra overlap and arrive in requested order with individual retry", async () => {
  const models = [6400, 6100, 6300];
  const calls = [], gates = [];
  const batch = downloadReference({ method: "GET", url: spectrum(models[0]), phoenix: models.slice(1).map(spectrum) }, {
    sleep, fetchImpl: async (url, options) => {
      const i = models.map(spectrum).indexOf(url.href);
      calls.push(i);
      assert.equal(options.redirect, "error");
      if (calls.length <= 3) await new Promise(resolve => { gates[i] = resolve; });
      if (i === 1 && calls.filter(index => index === i).length === 1) return new Response("", { status: 503 });
      return new Response(spectrumBytes(models[i]), { headers: { "content-length": "334080" } });
    },
  });
  assert.deepEqual(calls, [0, 1, 2]);
  for (const release of gates.reverse()) release();
  const result = await batch;
  assert.deepEqual(calls, [0, 1, 2, 1]);
  assert.equal(result.headers["x-phoenix-files"], "3");
  assert.equal(result.headers["cache-control"], "private, max-age=31536000, immutable");
  const data = Buffer.from(result.data, "base64");
  for (const [index, temperature] of models.entries()) {
    const offset = index * 334084;
    assert.equal(data.readUInt32BE(offset), 334080);
    assert.deepEqual(data.subarray(offset + 4, offset + 334084), spectrumBytes(temperature));
  }
});

test("only small, matching PHOENIX requests reach the network and every reply must match", async () => {
  const pair = { method: "GET", url: spectrum(6000), phoenix: [spectrum(6200)] };
  let calls = 0;
  for (const changed of [
    { method: "POST" }, { body: "model=1" }, { phoenix: [request.url] }, { phoenix: [pair.url] },
    { phoenix: [spectrum(6200).replace("Z-0.0", "Z+0.5")] }, { phoenix: [phoenixLibrary + "Z-0.0/"] },
    { phoenix: [6100, 6200, 6300].map(spectrum) }, { url: pair.url + "?query=x" },
  ]) await assert.rejects(downloadReference({ ...pair, ...changed }, { fetchImpl: async () => { calls++; } }), /Invalid PHOENIX/);
  assert.equal(calls, 0);
  for (const wrong of [
    () => new Response(spectrumBytes(6000)), () => new Response("Not found"), () => new Response(spectrumBytes(6200), { status: 206 }),
    () => new Response(spectrumBytes(6200), { headers: { "content-range": "bytes 1-2/3" } }),
    () => new Response(spectrumBytes(6200), { headers: { "content-length": "1" } }),
    () => new Response(new Uint8Array(512001)),
  ]) {
    await assert.rejects(downloadReference(pair, { sleep, fetchImpl: async url =>
      url.href === pair.url ? new Response(spectrumBytes(6000)) : wrong() }), /PHOENIX|exceeds/);
  }
});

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
