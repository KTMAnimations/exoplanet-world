import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";

function compile(path, mocks, globals = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, Request, URL, ...globals });
  return exports;
}

function route({ submission = null, result = { status: "submitted", message: "Accepted" }, insertFails = false, owned = true } = {}) {
  const calls = [];
  const job = { id: "job", state: "succeeded", quality: {}, telescope: "Cecilia", submission,
    artifacts: [{ kind: "report", path: "output/report.txt" }, { kind: "plot", path: "output/plot.png" }] };
  let sent = 0;
  const mocks = {
    "node:crypto": { randomUUID: () => "attempt-123" },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: options.status ?? 200 }) } },
    "@/lib/session": { assertSameOrigin() {}, requireUser: async () => ({ id: "owner", observerCode: "REAL" }) },
    "@/lib/aavso-session": { aavsoSession: async () => "session" },
    "@/lib/jobs": { serializeJob: value => value, submissionAttemptExpired: value => value.expired },
    "@/lib/submission": { submitAavso: async () => { sent++; if (result instanceof Error) throw result; return result; } },
    "@/lib/db": { query: async (sql, values) => {
      calls.push({ sql, values });
      if (sql.includes("count(*)")) return { rows: [{ count: "0" }] };
      if (sql.includes("INSERT INTO submission_attempts") && insertFails) throw Error("Insert failed");
      if (sql.includes("UPDATE jobs SET submission")) job.submission = JSON.parse(values[2]);
      return { rows: owned ? [job] : [] };
    } },
  };
  const exports = compile("../src/app/api/jobs/[id]/submit/route.ts", mocks);
  return { calls, job, sent: () => sent, post: consent => exports.POST(new Request("https://example.test/api/jobs/job/submit", {
    method: "POST", body: JSON.stringify({ consent }),
  }), { params: Promise.resolve({ id: "job" }) }) };
}

test("submission requires consent and ownership before sending artifacts", async () => {
  for (const [options, consent, status] of [[{}, false, 400], [{ owned: false }, true, 404]]) {
    const r = route(options); assert.equal((await r.post(consent)).status, status); assert.equal(r.sent(), 0);
  }
});
test("submitted and unconfirmed observations cannot be uploaded again", async () => {
  for (const state of ["submitted", "uncertain", "submitting"]) {
    const r = route({ submission: { state } });
    assert.equal((await r.post(true)).status, 409); assert.equal(r.sent(), 0);
  }
});
test("failed setup remains retryable and final updates are bound to their attempt", async () => {
  const r = route({ result: { status: "setup_mismatch", message: "Site did not load" } });
  assert.equal((await r.post(true)).status, 409); assert.equal(r.job.submission.state, "failed");
  const update = r.calls.find(c => c.sql.includes("submission->>'attemptId' = $4"));
  assert.equal(update.values[3], "attempt-123");
});
test("transport failure after dispatch becomes uncertain and cannot overwrite another attempt", async () => {
  const r = route({ result: Error("Connection ended") });
  assert.equal((await r.post(true)).status, 502); assert.equal(r.job.submission.state, "uncertain");
  const update = r.calls.find(c => c.sql.includes("submission->>'attemptId' = $4"));
  assert.equal(update.values[3], "attempt-123");
});
test("failure recording an attempt releases its claim without implying an upload", async () => {
  const r = route({ insertFails: true });
  const response = await r.post(true);
  assert.equal(response.status, 502); assert.equal(r.sent(), 0); assert.equal(r.job.submission.state, "failed");
  assert.equal(response.body.error, "The submission could not start. Try again.");
});
test("expiry recovery compares the previous state instead of overwriting a receipt", async () => {
  const previous = { state: "submitting", expired: true, attemptedAt: "2026-10-06T00:00:00Z" };
  const r = route({ submission: previous }); await r.post(true);
  const update = r.calls.find(c => c.sql.includes("submission = $4::jsonb"));
  assert.equal(update.values[3], JSON.stringify(previous)); assert.equal(r.sent(), 0);
});

function transport(response) {
  return compile("../src/lib/submission.ts", { "server-only": {} }, {
    process: { env: { EXORELAY_SUBMISSION_TOKEN: "test-token" } },
    AbortSignal, fetch: async () => response,
  }).submitAavso({ jobId: "job", ownerId: "owner", browserSession: "session", observerCode: "REAL",
    telescope: "Cecilia", observatory: "MicroObservatory", reportPath: "report.txt", imagePaths: ["plot.png"] });
}
test("busy service and request-validation rejection are safe to retry", async () => {
  for (const status of [429, 422]) {
    assert.equal((await transport(new Response("{}", { status }))).status, "rejected");
  }
});
test("unrecognized service results cannot make an upload retryable", async () => {
  await assert.rejects(transport(new Response(JSON.stringify({ status: "unknown", message: "Bad response" }))));
});
