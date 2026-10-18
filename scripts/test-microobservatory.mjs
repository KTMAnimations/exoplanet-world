import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";

const run = { id: "a".repeat(64), target: "WASP-52", night: "2026-10-17", telescope: "Cecilia", frames: 78, darks: 2 };
function route({ signedIn = true, origin = true, active = false, workerError = false, runs = [run] } = {}) {
  const calls = [];
  const exports = {};
  const mocks = {
    "node:crypto": { randomUUID: () => "new-job-id" },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: 200, ...options }) } },
    "@/lib/session": {
      requireUser: async () => { if (!signedIn) throw new Response("Sign in", { status: 401 }); return { id: "owner", observerCode: "REAL" }; },
      assertSameOrigin: () => { if (!origin) throw new Response("Wrong origin", { status: 403 }); },
    },
    "@/lib/jobs": { serializeJob: row => row },
    "@/lib/db": { query: async (sql, values) => {
      calls.push({ sql, values });
      if (sql.includes("SELECT id")) return { rows: active ? [{ id: "other-job" }] : [] };
      return { rows: [{ id: "new-job-id", user_id: "owner", state: "queued" }] };
    } },
    "@/lib/worker": {
      browseMicroObservatory: async () => { calls.push({ listing: true }); return { runs }; },
      createWorkerJob: async input => { calls.push({ worker: input }); if (workerError) throw workerError instanceof Response ? workerError : new Error("offline"); },
    },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/microobservatory/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, console: { error() {} } });
  return { calls, get: () => exports.GET(), post: (body = { runId: run.id }) => exports.POST(new Request("https://example.test/api/microobservatory", { method: "POST", body: JSON.stringify(body) })) };
}

test("archive browsing and importing require sign-in; imports require a safe origin", async () => {
  for (const method of ["get", "post"]) {
    const r = route({ signedIn: false });
    assert.equal((await r[method]()).status, 401);
    assert.equal(r.calls.length, 0);
  }
  const r = route({ origin: false });
  assert.equal((await r.post()).status, 403);
  assert.equal(r.calls.length, 0);
});

test("archive imports accept only a current server-selected run and use the signed-in owner", async () => {
  const r = route();
  assert.equal((await r.post({ runId: run.id, userId: "someone-else", observerCode: "FAKE", url: "https://evil.test" })).status, 202);
  const insert = r.calls.find(call => call.sql?.startsWith("INSERT"));
  assert.equal(insert.values[1], "owner");
  assert.equal(insert.values[2], "MicroObservatory-WASP-52-2026-10-17.zip");
  const input = r.calls.find(call => call.worker).worker;
  assert.equal(input.observerCode, "REAL");
  assert.equal(input.microObservatoryRun, run.id);
  assert.equal(input.inspectOnly, true);
  assert.equal(input.archivePath, "new-job-id/input.zip");
  assert.equal(Object.hasOwn(input, "url"), false);
});

test("invalid, stale and overlapping requests never reach the import worker", async () => {
  for (const body of [{ runId: "https://example.test" }, {}, { runId: 12 }]) {
    const r = route();
    assert.equal((await r.post(body)).status, 422);
    assert.equal(r.calls.length, 0);
  }
  for (const [options, message] of [[{ runs: [] }, /changed or expired/], [{ active: true }, /current import/]]) {
    const r = route(options);
    const result = await r.post();
    assert.equal(result.status, 409);
    assert.match(result.body.error, message);
    assert.equal(r.calls.some(call => call.worker || call.sql?.startsWith("INSERT")), false);
  }
});

test("an unavailable worker leaves a visible failed job and browsing is private", async () => {
  const r = route({ workerError: true });
  assert.equal((await r.post()).status, 502);
  assert.ok(r.calls.some(call => call.sql?.startsWith("UPDATE jobs SET state = 'failed'")));
  assert.equal((await route().get()).headers["Cache-Control"], "private, no-store");
  const full = route({ workerError: new Response("The worker queue is full. Try importing in a moment.", { status: 409 }) });
  const result = await full.post();
  assert.equal(result.status, 409);
  assert.match(result.body.error, /worker queue is full/);
});
