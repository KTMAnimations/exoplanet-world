import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { mkdtemp, rm, readFile, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createHash, randomUUID } from "node:crypto";
import vm from "node:vm";
import ts from "typescript";
import { PGlite } from "@electric-sql/pglite";
import * as discoverySecurity from "../src/lib/discovery-security.ts";
import * as browserSource from "../src/lib/browser-source.ts";

function load(path, mocks, globals = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, Request, URL, Buffer, Date,
    Uint8Array, console, ...globals });
  return exports;
}

test("discovery poll preserves exact worker JSON bytes and metadata checksums", async () => {
  const device = { id: randomUUID(), user_id: randomUUID(), name: "Paired computer" };
  // Python distinguishes integral floats and large integers; parsing this in
  // JavaScript would change both their spelling and, for the integer, its value.
  const snapshot = String.raw`{"id":9007199254740993,"label":"\u03b1 TESS","stellar":{"star":{"teff":3500.0,"teff_error":50.0}},"uncertainty":1e-07}`;
  const checksum = createHash("sha256").update(snapshot).digest("hex");
  const metadata = `${snapshot.slice(0, -1)},"sha256":"${checksum}"}`;
  const upstream = `{"enabled":true,"run":true,"assignment":{"attempt":"${randomUUID()}","job":{"archive_metadata":{"123":${metadata}}}}}`;
  assert.notEqual(JSON.stringify(JSON.parse(upstream)), upstream, "Fixture must expose JSON reserialization corruption");
  const discovery = load("../src/lib/discovery-computers.ts", {
    "@/lib/local-runner-server": { requireLocalDevice: async () => device, localJson: request => request.json() },
    "@/lib/discovery-access": { discoveryError: error => { throw error; } },
  }, { process: { env: { EXORELAY_LOCAL_EXECUTION_ENABLED: "true", EXORELAY_WORKER_TOKEN: "test-worker-token" } },
    Headers, AbortSignal,
    fetch: async (url, init) => {
      assert.ok(url.endsWith(`/discovery/${device.user_id}/computers/${device.id}/poll`));
      assert.equal(init.headers.get("Authorization"), "Bearer test-worker-token");
      assert.equal(JSON.parse(init.body).name, device.name);
      return new Response(upstream, { headers: { "Content-Type": "application/json" } });
    },
  });
  const response = await discovery.localDiscovery(new Request("https://example.test/api/local/discovery/poll", {
    method: "POST", body: JSON.stringify({ name: "Untrusted client name", protocol: {} }),
  }), ["poll"]);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Cache-Control"), "private, no-store");
  assert.match(response.headers.get("Content-Type"), /^application\/json\b/);
  const body = await response.text();
  assert.equal(body, upstream, "Scientific metadata must survive the web proxy byte-for-byte");
  assert.equal(JSON.parse(body).assignment.job.archive_metadata["123"].sha256, checksum);
});

test("local protocol uses real PostgreSQL semantics for pairing, isolation, attempts and publication", async t => {
  const db = new PGlite();
  const root = await mkdtemp(join(tmpdir(), "exorelay-local-api-"));
  const owner = randomUUID(), other = randomUUID(); let currentUser = owner;
  const environment = { env: { EXORELAY_LOCAL_EXECUTION_ENABLED: "true", EXORELAY_DATA_ROOT: root,
    EXORELAY_SESSION_SECRET: "test-only-signing-key-".repeat(3),
    EXORELAY_DISCOVERY_PASSWORD_HASH: await discoverySecurity.hashDiscoveryPassword("test-only-password") }, cwd: () => root };
  await db.exec(`CREATE TABLE users (id uuid PRIMARY KEY);
    CREATE TABLE aavso_accounts (user_id uuid REFERENCES users(id), observer_code text);
    CREATE TABLE jobs (id uuid PRIMARY KEY, user_id uuid REFERENCES users(id), source_name text, source_size bigint,
      checksum_sha256 text, state text, progress integer, message text, target text, telescope text, observed_at timestamptz,
      frame_count integer, artifacts jsonb DEFAULT '[]', quality jsonb, submission jsonb, error text,
      created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now());`);
  await db.query("INSERT INTO users VALUES ($1), ($2)", [owner, other]);
  await db.query("INSERT INTO aavso_accounts VALUES ($1, 'TEST'), ($2, 'OTHER')", [owner, other]);
  const migration = readFileSync(new URL("../docs/migrations/local-execution.sql", import.meta.url), "utf8");
  await db.exec(migration); await db.exec(migration); // Reapplying the additive migration preserves data.
  const jobs = load("../src/lib/jobs.ts", {});
  const access = load("../src/lib/discovery-access.ts", {
    "node:crypto": await import("node:crypto"), "node:fs/promises": await import("node:fs/promises"), "node:path": await import("node:path"),
    "@/lib/discovery-security": discoverySecurity,
  }, { process: environment });
  const imports = [], solves = []; let importError;
  const handler = load("../src/lib/local-runner-server.ts", {
    "node:crypto": await import("node:crypto"), "node:fs/promises": await import("node:fs/promises"), "node:path": await import("node:path"),
    "next/server": { NextResponse: { json: (body, options) => Response.json(body, options) } },
    "@/lib/db": { query: (sql, values) => db.query(sql, values), transaction: callback => db.transaction(tx => callback(tx)) },
    "@/lib/session": { requireUser: async () => ({ id: currentUser, observerCode: currentUser === owner ? "TEST" : "OTHER" }),
      assertSameOrigin: request => { if (request.headers.get("origin") !== "https://example.test") throw new Response("Cross-origin", { status: 403 }); } },
    "@/lib/jobs": jobs, "@/lib/storage": { requireStorageSpace: async () => {} },
    "@/lib/discovery-access": access,
    "@/lib/browser-source": browserSource,
    "@/lib/reference-aids": load("../src/lib/reference-aids.ts", {}),
    "@/lib/worker": { browserPlateSolve: async (id, context, method, image) => {
      solves.push({ id, context, method, image }); return { state: method === "POST" ? "queued" : "idle" };
    }, importLocalResult: async (id, attempt, checksum, observer) => {
      if (importError) throw importError;
      const mode = (await stat(join(root, id, `local-${attempt}.zip`))).mode & 0o777;
      assert.equal(mode, 0o640, "The worker service must be able to read the private upload through its shared group");
      imports.push({ id, attempt, checksum, observer, content: await readFile(join(root, id, `local-${attempt}.zip`), "utf8") });
      return { metadata: { target: "WASP-12 b", telescope: "Cecilia", observed_at: "2026-10-20", frame_count: 30 },
        artifacts: [{ kind: "report", path: "output/AAVSO_test.txt", name: "AAVSO_test.txt", size: 42 }], quality: {
          radius_ratio: .12, radius_ratio_uncertainty: .02, residual_scatter_percent: 1.09,
          transit_depth_percent: 1.44, transit_depth_uncertainty_percent: .48, comparison_star: "#2" } };
    } },
  }, { process: environment });
  async function call(action, { method = "POST", body, token, raw, headers = {} } = {}) {
    const request = new Request(`https://example.test/api/local/${action}`, { method,
      headers: { ...(raw === undefined ? { "Content-Type": "application/json" } : {}), Origin: "https://example.test",
        ...(token ? { Authorization: `Bearer ${token}` } : {}), ...headers },
      ...(method === "GET" ? {} : { body: raw ?? JSON.stringify(body ?? {}) }) });
    const response = await handler.handleLocalRequest(request, action.split("/"));
    return { status: response.status, body: await response.json() };
  }
  const pair = async () => (await call("pair", { body: { name: "Test computer", port: 8765 } })).body;
  try {
    const device = await pair();
    assert.match(device.token, /^[\w-]{43}$/);
    const stored = (await db.query("SELECT * FROM local_devices WHERE id=$1", [device.id])).rows[0];
    assert.notEqual(stored.token_hash, device.token); assert.notEqual(stored.code_hash, device.code);
    assert.equal((await call("pair", { method: "GET", token: device.token })).body.connected, false);
    assert.equal((await call("jobs", { token: device.token })).status, 428);
    assert.equal((await call("devices", { body: { code: device.code }, headers: { Origin: "https://attacker.test" } })).status, 403);
    assert.equal((await call("devices", { body: { code: device.code.slice(0,5) + "–" + device.code.slice(5) } })).status, 200);
    assert.equal((await call("devices", { body: { code: device.code } })).status, 409);
    assert.equal((await call("pair", { method: "GET", token: device.token })).body.user.id, owner);
    await t.test("discovery devices require account unlock, owner control and authenticated uploads", async () => {
      const calls = []; let privateUnlocked = true;
      const discovery = load("../src/lib/discovery-computers.ts", {
        "@/lib/db": { query: (sql, values) => db.query(sql, values), transaction: callback => db.transaction(tx => callback(tx)) },
        "@/lib/session": { assertSameOrigin: request => { if (request.headers.get("origin") !== "https://example.test") throw new Response("Cross-origin", { status: 403 }); } },
        "@/lib/discovery-access": {
          requireDiscovery: async () => { if (!privateUnlocked) throw new Response("Locked", { status: 403 }); return { id: currentUser }; },
          discoveryError: async error => Response.json({ error: error instanceof Response ? await error.text() : "Failed" }, { status: error.status ?? 500 }),
        },
        "@/lib/local-runner-server": handler,
      }, { process: environment, Headers, AbortSignal, TransformStream,
        fetch: async (url, init) => {
          calls.push({ url, init, body: init.body instanceof ReadableStream ? await new Response(init.body).text() : init.body });
          return Response.json(init.method === "POST" ? { accepted: true } : { computers: [{ id: device.id, enabled: true, state: "running" }, { id: randomUUID(), name: "Hidden computer" }] });
        } });
      const site = (id, body = { enabled: true }, origin = "https://example.test") => discovery.discoveryComputers(new Request("https://example.test/api/discovery/computers", {
        method: id ? "POST" : "GET", headers: { Origin: origin, "Content-Type": "application/json" }, ...(id ? { body: JSON.stringify(body) } : {}),
      }), id);
      const local = (action, body = {}, token = device.token, headers = {}) => discovery.localDiscovery(new Request("https://example.test/api/local/discovery/poll", {
        method: "POST", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...headers }, body: typeof body === "string" ? body : JSON.stringify(body),
      }), action.split("/"));
      privateUnlocked = false;
      assert.equal((await site()).status, 403);
      privateUnlocked = true;
      assert.equal((await site(device.id, {}, "https://attacker.test")).status, 403);
      currentUser = other;
      assert.equal((await site(device.id)).status, 404);
      currentUser = owner;
      assert.equal((await site(device.id, { enabled: "yes" })).status, 422);
      assert.equal(calls.length, 0);
      assert.equal((await site(device.id)).status, 200);
      assert.equal(JSON.parse(calls.at(-1).body).enabled, true);
      const listing = await (await site()).json();
      assert.equal(listing.computers.length, 1, "Only this account’s live native devices are returned");
      assert.equal(listing.computers[0].name, "Test computer");
      assert.equal((await local("poll", {}, "wrong")).status, 401);
      assert.equal((await local("poll", { name: "Spoofed name", protocol: {} })).status, 200);
      assert.equal(JSON.parse(calls.at(-1).body).name, "Test computer");
      assert.ok(calls.at(-1).url.includes(`/discovery/${owner}/computers/${device.id}/poll`));
      const job = randomUUID(), attempt = randomUUID();
      const headers = { "Content-Type": "application/zip", "x-local-attempt": attempt, "x-content-sha256": "a".repeat(64) };
      assert.equal((await local(`jobs/${job}/results`, "evidence", device.token, headers)).status, 200);
      assert.equal(calls.at(-1).body, "evidence");
      assert.equal(calls.at(-1).init.headers.get("x-local-attempt"), attempt);
      await db.query("UPDATE local_devices SET revoked_at=now() WHERE id=$1", [device.id]);
      const before = calls.length;
      assert.equal((await local(`jobs/${job}/results`, "evidence", device.token, headers)).status, 401);
      assert.equal(calls.length, before, "Revoked devices cannot relay results");
      await db.query("UPDATE local_devices SET revoked_at=NULL WHERE id=$1", [device.id]);
    });
    assert.equal((await call("access", { method: "GET", token: device.token })).body.unlocked, false);
    assert.equal((await call("access", { token: device.token, body: { password: "incorrect" } })).status, 403);
    const unlocked = await call("access", { token: device.token, body: { password: "test-only-password" } });
    assert.equal(unlocked.status, 200);
    const accessHeaders = { "x-private-workspace-token": unlocked.body.token };
    assert.equal((await call("access", { method: "GET", token: device.token, headers: accessHeaders })).body.unlocked, true);
    const anotherComputer = await pair();
    await call("devices", { body: { code: anotherComputer.code } });
    assert.equal((await call("access", { method: "GET", token: anotherComputer.token, headers: accessHeaders })).body.unlocked, false,
      "A private workspace unlock cannot be transferred to another connected computer");
    const passwordHash = environment.env.EXORELAY_DISCOVERY_PASSWORD_HASH;
    environment.env.EXORELAY_DISCOVERY_PASSWORD_HASH = await discoverySecurity.hashDiscoveryPassword("rotated-password");
    assert.equal((await call("access", { method: "GET", token: device.token, headers: accessHeaders })).body.unlocked, false);
    environment.env.EXORELAY_DISCOVERY_PASSWORD_HASH = passwordHash;
    const id = randomUUID(), attempt = randomUUID(), checksum = "a".repeat(64);
    const source = { jobId: id, attempt, sourceName: "observation.zip", sourceSize: 123, checksumSha256: checksum, recoveryKey: "r".repeat(43) };
    assert.equal((await call("jobs", { token: device.token, body: source })).status, 202);
    assert.equal((await call("jobs", { token: device.token, body: source })).status, 202);
    const progress = { attempt, sequence: 1, state: "ready", progress: 18, message: "Select stars", target: "WASP-12 b", frameCount: 30 };
    assert.equal((await call(`jobs/${id}/status`, { token: device.token, body: progress })).body.accepted, true);
    assert.equal((await call(`jobs/${id}/status`, { token: device.token, body: { ...progress, sequence: 0, state: "failed" } })).body.accepted, false);
    assert.equal((await call(`jobs/${id}/status`, { token: device.token, body: { ...progress, attempt: randomUUID() } })).status, 409);
    assert.equal((await call(`jobs/${id}/status`, { token: device.token, body: { ...progress, sequence: 2, state: "succeeded", progress: 100 } })).status, 200);
    assert.equal((await db.query("SELECT state FROM jobs WHERE id=$1", [id])).rows[0].state, "running", "Unvalidated success cannot finish a job");
    await call(`jobs/${id}/status`, { token: device.token, body: { ...progress, sequence: 3,
      state: "succeeded", progress: 100, syncError: "Could not package the completed results." } });
    const packageFailure = (await db.query("SELECT * FROM jobs WHERE id=$1", [id])).rows[0];
    assert.equal(packageFailure.state, "failed"); assert.equal(packageFailure.error, "Could not package the completed results.");
    const foreign = await pair(); currentUser = other;
    await call("devices", { body: { code: foreign.code } });
    assert.equal((await call(`jobs/${id}/status`, { token: foreign.token, body: progress })).status, 404);
    assert.equal((await call("jobs", { token: foreign.token, body: source })).status, 409);
    currentUser = owner;
    const transfer = { token: device.token, raw: "verified-by-worker-fixture", headers: { "Content-Type": "application/zip", "x-local-attempt": attempt,
      "x-content-sha256": createHash("sha256").update("verified-by-worker-fixture").digest("hex") } };
    assert.equal((await call(`jobs/${id}/results`, { ...transfer, headers: { ...transfer.headers, "x-content-sha256": "0".repeat(64) } })).status, 422);
    assert.equal(imports.length, 0);
    importError = new Error("Private backend diagnostic");
    const unavailable = await call(`jobs/${id}/results`, transfer);
    assert.equal(unavailable.status, 503); assert.match(unavailable.body.error, /Retry saving from the browser where it finished/);
    assert.doesNotMatch(unavailable.body.error, /Private backend/);
    importError = new Response("Result format unavailable.", { status: 422 });
    const rejected = await call(`jobs/${id}/results`, transfer);
    assert.equal(rejected.status, 422); assert.equal(rejected.body.error, "Result format unavailable.");
    let pendingSave = (await db.query("SELECT * FROM jobs WHERE id=$1", [id])).rows[0];
    assert.equal(pendingSave.state, "failed"); assert.match(pendingSave.message, /reduction complete; account save failed/);
    assert.equal(pendingSave.execution.attempt, attempt); assert.deepEqual(pendingSave.artifacts, []);
    assert.equal(pendingSave.execution.syncError, "Result format unavailable.");
    // An older tab keeps reporting computation success after a rejected save.
    await call(`jobs/${id}/status`, { token: device.token, body: { ...progress, sequence: 4, state: "succeeded", progress: 100 } });
    pendingSave = (await db.query("SELECT * FROM jobs WHERE id=$1", [id])).rows[0];
    assert.equal(pendingSave.state, "failed", "Heartbeats must not resurrect a failed upload as active computation");
    assert.equal(pendingSave.error, "Result format unavailable.");
    importError = undefined;
    const previousMask = process.umask(0o077);
    let complete;
    try { complete = await call(`jobs/${id}/results`, transfer); }
    finally { process.umask(previousMask); }
    assert.equal(complete.status, 200, JSON.stringify(complete.body)); assert.equal(complete.body.job.state, "succeeded");
    assert.equal(complete.body.job.error, null); assert.equal(complete.body.job.execution.syncError, undefined);
    assert.deepEqual(complete.body.job.quality, {
      radiusRatio: .12, radiusRatioUncertainty: .02, residualScatterPercent: 1.09,
      transitDepthPercent: 1.44, transitDepthUncertaintyPercent: .48, comparisonStar: "#2" });
    assert.equal(imports[0].observer, "TEST"); assert.equal(imports[0].checksum, checksum);
    assert.equal((await call(`jobs/${id}/results`, transfer)).status, 200); assert.equal(imports.length, 1, "Publication retry is idempotent");
    assert.equal((await call(`jobs/${id}/status`, { token: device.token, body: { ...progress, sequence: 20, state: "running" } })).body.accepted, false);
    const next = randomUUID();
    assert.equal((await call("jobs", { token: device.token, body: { ...source, attempt: next } })).status, 409);
    await db.query("UPDATE jobs SET submission = '{\"state\":\"submitted\"}' WHERE id=$1", [id]);
    assert.equal((await call("jobs", { token: device.token, body: { ...source, attempt: next, previousAttempt: attempt } })).status, 409);
    await db.query("UPDATE jobs SET submission = NULL WHERE id=$1", [id]);
    assert.equal((await call("jobs", { token: device.token, body: { ...source, attempt: next, previousAttempt: attempt } })).status, 202);
    assert.equal((await call(`jobs/${id}/results`, transfer)).status, 409, "Late result cannot overwrite new attempt");
    await call("devices", { method: "DELETE", body: { id: device.id } });
    assert.equal((await call(`jobs/${id}/status`, { token: device.token, body: progress })).status, 401);
    assert.equal((await call("pair", { method: "GET", token: device.token })).status, 401);
    const reconnected = await pair();
    await call("devices", { body: { code: reconnected.code } });
    assert.equal((await call("jobs", { token: reconnected.token, body: { ...source, attempt: next, recoveryKey: "z".repeat(43) } })).status, 409);
    const recovered = await call("jobs", { token: reconnected.token, body: { ...source, attempt: next, previousAttempt: attempt } });
    assert.equal(recovered.status, 202, JSON.stringify(recovered.body));
    assert.equal(recovered.body.job.execution.deviceId, reconnected.id);
    assert.equal(recovered.body.job.execution.recoveryHash, undefined, "Recovery proof stays private");
    const expired = await pair();
    await db.query("UPDATE local_devices SET expires_at = now() - interval '1 second' WHERE id = $1", [expired.id]);
    assert.equal((await call("devices", { body: { code: expired.code } })).status, 409);
    await db.query("INSERT INTO local_job_tombstones (job_id,user_id) VALUES ($1,$2)", [id, owner]);
    await db.query("DELETE FROM jobs WHERE id=$1", [id]);
    assert.equal((await call("jobs", { token: reconnected.token, body: source })).status, 409, "Deleted synced observations cannot be resurrected by an offline helper");
    await t.test("browser synchronization uses the signed-in account with CSRF and device ownership checks", async browserTest => {
      const browserId = randomUUID(), browserJob = randomUUID(), browserAttempt = randomUUID();
      async function browserCall(action, body = {}, headers = {}) {
        const response = await handler.handleBrowserRequest(new Request(`https://example.test/api/browser/${action}`, {
          method: "POST", headers: { "Content-Type": "application/json", Origin: "https://example.test", "x-browser-device": browserId, ...headers },
          body: JSON.stringify(body),
        }), action.split("/"));
        return { status: response.status, body: await response.json() };
      }
      assert.equal((await browserCall("session", {}, { Origin: "https://attacker.test" })).status, 403);
      assert.equal((await browserCall("session")).status, 200);
      const registration = { ...source, jobId: browserJob, attempt: browserAttempt };
      const registered = await browserCall("jobs", registration);
      assert.equal(registered.status, 202, JSON.stringify(registered.body));
      assert.equal(registered.body.job.execution.runtime, "browser");
      assert.equal(registered.body.job.execution.recoveryHash, undefined);
      assert.ok(!(await call("devices", { method: "GET" })).body.devices.some(item => item.id === browserId), "Browser sessions are never shown as loopback helpers");
      await browserTest.test("reference solving requires owner, browser device, current attempt, ready state and explicit CSRF-protected POST", async () => {
        const context = { attempt: browserAttempt, reference_file: "science/frame.fits", revision: "a".repeat(64), planet_name: "WASP-12 b", calibrated: false, solver: "auto" };
        async function solveCall(method = "GET", changes = {}, extraHeaders = {}) {
          const search = new URLSearchParams({ context: JSON.stringify({ ...context, ...changes }) });
          const response = await handler.handleBrowserRequest(new Request(`https://example.test/api/browser/jobs/${browserJob}/solve?${search}`, {
            method, headers: { "Content-Type": "application/fits", "x-browser-device": browserId,
              ...(method !== "GET" ? { Origin: "https://example.test" } : {}), ...extraHeaders },
            ...(method === "POST" ? { body: "one reference image" } : {}),
          }), ["jobs", browserJob, "solve"]);
          return response;
        }
        assert.equal((await solveCall("POST")).status, 409, "Queued observations cannot use server assistance");
        await db.query("UPDATE jobs SET state='ready' WHERE id=$1", [browserJob]);
        assert.equal((await solveCall("POST", {}, { Origin: "https://attacker.test" })).status, 403);
        assert.equal((await solveCall("POST", { attempt: randomUUID() })).status, 409);
        assert.equal((await solveCall("POST", {}, { "Content-Type": "application/zip" })).status, 415);
        currentUser = other;
        assert.equal((await solveCall()).status, 401);
        currentUser = owner;
        assert.equal(solves.length, 0, "No rejected request reaches a native solver");
        const response = await solveCall();
        assert.equal(response.status, 200);
        assert.equal(response.headers.get("cache-control"), "private, no-store");
        assert.equal((await solveCall("POST")).status, 200);
        assert.equal(Buffer.from(solves.at(-1).image).toString(), "one reference image");
        assert.equal(solves.at(-1).context.attempt, browserAttempt);
        assert.equal((await solveCall("DELETE")).status, 200);
        const count = solves.length;
        await db.query("UPDATE jobs SET execution=jsonb_set(execution,'{runtime}','\"helper\"') WHERE id=$1", [browserJob]);
        assert.equal((await solveCall()).status, 404, "A helper-owned observation cannot invoke the browser solver");
        assert.equal(solves.length, count);
        await db.query("UPDATE jobs SET execution=jsonb_set(execution,'{runtime}','\"browser\"') WHERE id=$1", [browserJob]);
      });
      currentUser = other;
      assert.equal((await browserCall("session")).status, 401);
      assert.equal((await browserCall("jobs", registration)).status, 401);
      currentUser = owner;
      const importedId = randomUUID(), importAttempt = randomUUID();
      await db.query("INSERT INTO jobs (id,user_id,source_name,source_size,state,progress) VALUES ($1,$2,'LCO-night.zip',123,'ready',18)", [importedId,owner]);
      const receipt = browserSource.browserSourceReceipt({ owner, jobId: importedId, checksum, size: 123, name: "LCO-night.zip" }, environment.env.EXORELAY_SESSION_SECRET);
      const adoption = { ...source, jobId: importedId, attempt: importAttempt, sourceName: "LCO-night.zip", adoptReceipt: receipt };
      assert.equal((await browserCall("jobs", { ...adoption, checksumSha256: "b".repeat(64) })).status, 409);
      await db.query("UPDATE jobs SET state='running' WHERE id=$1", [importedId]);
      assert.equal((await browserCall("jobs", adoption)).status, 409);
      await db.query("UPDATE jobs SET state='ready' WHERE id=$1", [importedId]);
      await db.query("UPDATE jobs SET submission=$2::jsonb WHERE id=$1", [importedId, JSON.stringify({state:"submitted"})]);
      assert.equal((await browserCall("jobs", adoption)).status, 409);
      await db.query("UPDATE jobs SET submission=NULL WHERE id=$1", [importedId]);
      const adopted = await browserCall("jobs", adoption);
      assert.equal(adopted.status, 202, JSON.stringify(adopted.body));
      assert.equal(adopted.body.job.id, importedId);
      assert.equal(adopted.body.job.execution.runtime, "browser");
      assert.equal((await browserCall("jobs", adoption)).status, 202, "adoption retries are idempotent");
      assert.equal(Number((await db.query("SELECT count(*) AS count FROM jobs WHERE id=$1", [importedId])).rows[0].count), 1);
      const deletedId = randomUUID();
      const deletedReceipt = browserSource.browserSourceReceipt({ owner, jobId: deletedId, checksum, size: 123, name: "LCO-night.zip" }, environment.env.EXORELAY_SESSION_SECRET);
      assert.equal((await browserCall("jobs", {...adoption,jobId:deletedId,adoptReceipt:deletedReceipt})).status,409,"A transfer cannot recreate a deleted server observation");
      assert.equal((await browserCall(`jobs/${browserJob}/status`, { ...progress, attempt: browserAttempt })).body.accepted, true);
      await db.query("UPDATE local_devices SET revoked_at = now() WHERE id=$1", [browserId]);
      assert.equal((await browserCall(`jobs/${browserJob}/status`, { ...progress, attempt: browserAttempt, sequence: 2 })).status, 401);
    });
    environment.env.EXORELAY_LOCAL_EXECUTION_ENABLED = "false";
    assert.deepEqual((await call("devices", { method: "GET" })).body, { enabled: false, devices: [] });
    assert.equal((await call("pair", { body: {} })).status, 503);
    await t.test("bounded JSON rejects chunked oversized bodies", async () => {
      const request = new Request("https://example.test", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ too: "x".repeat(200) }) });
      await assert.rejects(handler.localJson(request, 64), error => error.status === 413);
    });
  } finally { await db.close(); await rm(root, { recursive: true, force: true }); }
});

test("local workspace links permit only validated loopback ports and UUIDs", () => {
  const { localWorkspaceUrl } = load("../src/lib/local-execution.ts", {});
  for (const port of [0, -1, 65536, "8765", NaN]) assert.equal(localWorkspaceUrl({ kind: "local", port }), null);
  assert.equal(localWorkspaceUrl({ kind: "local", port: 8765 }, "https://evil.test"), "http://127.0.0.1:8765/");
  const id = randomUUID(); assert.equal(localWorkspaceUrl({ kind: "local", port: 8765 }, id), `http://127.0.0.1:8765/#job=${id}`);
});

test("device authentication proceeds when publication locks its best-effort heartbeat", async () => {
  const device = { id: randomUUID(), user_id: randomUUID(), observer_code: "TEST" };
  let heartbeatSkipped = false;
  const handler = load("../src/lib/local-runner-server.ts", {
    "node:crypto": await import("node:crypto"),
    "@/lib/db": { query: async sql => {
      if (sql.includes("SELECT d.*")) return { rows: [device] };
      assert.match(sql, /FOR UPDATE SKIP LOCKED/, "Presence updates cannot wait behind a publication lock");
      heartbeatSkipped = true;
      return { rows: [], rowCount: 0 };
    } },
  });
  const request = new Request("https://example.test", { headers: { Authorization: `Bearer ${"a".repeat(43)}` } });
  assert.equal(await handler.requireLocalDevice(request), device);
  assert.equal(heartbeatSkipped, true, "A skipped presence update must not revoke an authenticated computer");
});

test("discovery uploads leave capacity for polls and release admission on success, failure and revocation", async () => {
  const device = { id: randomUUID(), user_id: randomUUID(), name: "Test computer" };
  const pending = []; let waiter, transactions = 0, active = 0, maximum = 0, revoked = false;
  const access = load("../src/lib/discovery-access.ts", {
    "next/server": { NextResponse: { json: (body, options) => Response.json(body, options) } },
  }, { console: { error() {} } });
  const discovery = load("../src/lib/discovery-computers.ts", {
    "@/lib/db": { transaction: async callback => {
      transactions++; active++; maximum = Math.max(maximum, active);
      try { return await callback({ query: async () => ({ rows: revoked ? [] : [device] }) }); }
      finally { active--; }
    } },
    "@/lib/discovery-access": access,
    "@/lib/local-runner-server": { requireLocalDevice: async () => device, localJson: request => request.json() },
  }, { process: { env: { EXORELAY_LOCAL_EXECUTION_ENABLED: "true" } }, Headers, AbortSignal, TransformStream,
    fetch: async url => {
      if (url.endsWith("/poll")) return Response.json({ heartbeat: true });
      return new Promise((resolve, reject) => {
        pending.push({ resolve, reject });
        if (waiter && pending.length >= waiter.count) { waiter.resolve(); waiter = undefined; }
      });
    }, console: { error() {} },
  });
  const waitForStarts = count => pending.length >= count ? Promise.resolve() : new Promise(resolve => { waiter = { count, resolve }; });
  const upload = () => discovery.localDiscovery(new Request("https://example.test", { method: "POST", body: "evidence",
    headers: { "Content-Type": "application/zip", "x-local-attempt": randomUUID(), "x-content-sha256": "a".repeat(64) },
  }), ["jobs", randomUUID(), "results"]);
  try {
    const first = upload(), second = upload(), third = upload(), fourth = upload();
    await waitForStarts(4);
    const busy = await upload();
    assert.equal(busy.status, 503);
    assert.equal(busy.headers.get("Retry-After"), "10");
    assert.equal(transactions, 4, "Excess uploads cannot occupy a database connection while waiting");
    const poll = await discovery.localDiscovery(new Request("https://example.test", { method: "POST", body: "{}" }), ["poll"]);
    assert.equal(poll.status, 200, "Slots can renew leases while the upload limit is full");
    assert.equal(transactions, 4);
    pending[0].resolve(Response.json({ accepted: true }));
    assert.equal((await first).status, 200);
    const failed = upload(); await waitForStarts(5);
    pending[4].reject(new Error("Worker connection interrupted"));
    assert.equal((await failed).status, 502);
    revoked = true;
    assert.equal((await upload()).status, 401, "Revocation is rechecked inside the publication transaction");
    revoked = false;
    const replacement = upload(); await waitForStarts(6);
    pending[5].resolve(Response.json({ accepted: true }));
    pending[1].resolve(Response.json({ accepted: true }));
    pending[2].resolve(Response.json({ accepted: true }));
    pending[3].resolve(Response.json({ accepted: true }));
    assert.equal((await replacement).status, 200, "Failed and revoked uploads release their admission slot");
    assert.equal((await second).status, 200);
    assert.equal((await third).status, 200);
    assert.equal((await fourth).status, 200);
    assert.equal(maximum, 4);
    assert.equal(active, 0);
  } finally { for (const entry of pending) entry.resolve(Response.json({ accepted: true })); }
});

test("helper management shows only for people who already connected a helper and never offers a download", () => {
  const render = (path, states, props = {}) => {
    const exports = {}; let index = 0;
    const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText;
    const mocks = {
      react: { useState: value => [index in states ? states[index++] : (index++, value), () => {}], useEffect() {}, useCallback: callback => callback, useRef: current => ({ current }) },
      "react/jsx-runtime": { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }), Fragment: "Fragment" },
      "next/link": { default: "a" },
      "./discovery.module.css": { default: {} },
    };
    vm.runInNewContext(source, { exports, require: name => mocks[name] ?? {}, window: { location: { search: "" } } });
    const tree = Object.values(exports).find(value => typeof value === "function" && value.name !== "LocalRunPanel")(props);
    const nodes = node => !node || typeof node !== "object" ? [] : Array.isArray(node) ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
    return nodes(tree);
  };
  const device = { id: "device", name: "Lab computer", port: 8765, last_seen_at: "2026-11-01T00:00:00Z" };
  const settings = "../src/components/local-computers.tsx";
  assert.deepEqual(render(settings, { 0: true, 1: [], 2: "" }), [], "No section without a connected helper or connection code");
  for (const states of [{ 0: true, 1: [device], 2: "" }, { 0: true, 1: [], 2: "ABCDE12345" }]) {
    const nodes = render(settings, states);
    assert.ok(nodes.some(node => node.props?.id === "local-computers"));
    assert.ok(nodes.some(node => node.type === "button" && node.props.children === "Approve this computer"));
    assert.ok(!nodes.some(node => /download/i.test(String(node.props?.href ?? "")) || "download" in (node.props ?? {})));
  }
  const panel = "../src/components/discovery-computers.tsx";
  const frame = child => ({ type: "Disclosure", props: { children: child } });
  assert.deepEqual(render(panel, { 0: [], 1: true }, { frame }), [], "No Connected computers panel without a helper");
  const listed = render(panel, { 0: [{ ...device, enabled: false, online: true, state: "update_required", job: null }], 1: true }, { frame });
  assert.equal(listed[0].type, "Disclosure");
  assert.ok(listed.some(node => node.type === "button" && node.props.children === "Enable discovery"));
  assert.ok(!listed.some(node => /download/i.test(String(node.props?.href ?? "")) || "download" in (node.props ?? {})));
});
