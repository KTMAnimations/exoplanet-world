import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";

function route({ submission = { state: "submitted", receiptUrl: "https://apps.aavso.org/exosite/g/20243", submittedAt: "2026-11-28T08:00:00Z" },
  result = { status: "withdrawn", message: "Removed from AAVSO." }, session = "s".repeat(64), observerCode = "REAL", owned = true } = {}) {
  const calls = { withdraw: [], updates: [], worker: [] };
  const job = { id: "job", submission, artifacts: [{ kind: "report", path: "output/report.txt" }] };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/jobs/[id]/withdraw/route.ts", import.meta.url), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => Response.json(body, options) } },
    "@/lib/session": { assertSameOrigin() {}, requireUser: async () => ({ id: "owner", observerCode }) },
    "@/lib/db": { query: async (sql, values) => {
      if (/^UPDATE/.test(sql)) { calls.updates.push(JSON.parse(values[2])); return { rows: [{ ...job, submission: JSON.parse(values[2]) }] }; }
      return { rows: owned ? [job] : [] };
    } },
    "@/lib/aavso-submission-state": { receiptUrl: value => typeof value === "string" && /^https:\/\/apps\.aavso\.org\/exosite\/g\/\d+\/?$/.test(value) ? value : null },
    "@/lib/aavso-session": { aavsoSession: async () => session },
    "@/lib/jobs": { serializeJob: row => ({ id: row.id, submission: row.submission }) },
    "@/lib/submission": { withdrawAavso: async input => { calls.withdraw.push(input); if (result instanceof Error) throw result; return result; } },
    "@/lib/worker": { workerAction: async (...args) => { calls.worker.push(args); } },
  };
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, Request, URL, Number, JSON, Date });
  const post = (body = { confirm: true }) => exports.POST(new Request("https://exoplanet.world/api/jobs/job/withdraw",
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }), { params: Promise.resolve({ id: "job" }) });
  return { post, calls };
}

test("a confirmed withdrawal deletes this observation's own AAVSO record and marks it removed", async () => {
  const { post, calls } = route();
  const response = await post();
  assert.equal(response.status, 200);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.withdraw)), [{ jobId: "job", ownerId: "owner", browserSession: "s".repeat(64), observerCode: "REAL", record: 20243, reportPath: "output/report.txt" }]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.worker)), [["job", "submission-files", "POST", { receipt_check: true }]]);
  assert.equal(calls.updates[0].state, "removed");
  assert.equal(calls.updates[0].receiptUrl, "https://apps.aavso.org/exosite/g/20243");
  assert.equal((await response.json()).job.submission.state, "removed");
  const gone = route({ result: { status: "missing", message: "AAVSO has no record." } });
  assert.equal((await gone.post()).status, 200);
  assert.equal(gone.calls.updates[0].state, "removed");
});

test("nothing is sent to AAVSO without confirmation, ownership, a submitted record and a connected account", async () => {
  for (const [options, body, status] of [
    [{}, {}, 400], [{}, { confirm: "true" }, 400], [{ owned: false }, undefined, 404],
    [{ submission: { state: "failed" } }, undefined, 409], [{ submission: { state: "uncertain", receiptUrl: "https://apps.aavso.org/exosite/g/1" } }, undefined, 409],
    [{ submission: { state: "submitted", receiptUrl: "https://example.org/exosite/g/20243" } }, undefined, 409],
    [{ observerCode: null }, undefined, 428], [{ session: null }, undefined, 428],
  ]) {
    const { post, calls } = route(options);
    assert.equal((await post(body)).status, status, JSON.stringify(options));
    assert.deepEqual([calls.withdraw, calls.updates], [[], []]);
  }
});

test("a withdrawal AAVSO did not confirm leaves the observation submitted", async () => {
  for (const [status, code] of [["mismatch", 409], ["busy", 429], ["reconnect", 428], ["failed", 502], ["unconfirmed", 502]]) {
    const { post, calls } = route({ result: { status, message: "Nothing was deleted." } });
    const response = await post();
    assert.equal(response.status, code);
    assert.deepEqual(calls.updates, []);
    assert.equal((await response.json()).reconnect, status === "reconnect");
  }
  const failed = route({ result: new Error("service down") });
  assert.equal((await failed.post()).status, 502);
  assert.deepEqual(failed.calls.updates, []);
});
