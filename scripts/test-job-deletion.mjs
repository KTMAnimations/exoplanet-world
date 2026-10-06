import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { join } from "node:path";
const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
function route({ job = { id, state: "succeeded", progress: 100 }, claim = true, workerError = false } = {}) {
  const calls = [];
  const exports = {};
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => ({ body, ...options }) } },
    "node:fs/promises": { rm: async path => calls.push({ rm: path }) }, "node:path": { join },
    "@/lib/session": { assertSameOrigin: () => {}, requireUser: async () => ({ id: "owner" }) },
    "@/lib/jobs": { serializeJob: row => row },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: sql.startsWith("SELECT") ? (job ? [job] : []) : sql.includes("RETURNING") ? (claim ? [job] : []) : [] }; } },
    "@/lib/worker": { getWorkerJob: async () => ({ state: "succeeded", progress: 100 }), cancelWorkerJob: async () => {}, removeWorkerUpload: async jobId => { calls.push({ workerDelete: jobId }); if (workerError) throw new Response("Still running", { status: 409 }); } },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/jobs/[id]/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, process: { env: { EXORELAY_DATA_ROOT: "/test/data" } } });
  return { remove: () => exports.DELETE(new Request("https://example.test"), { params: Promise.resolve({ id }) }), calls };
}
test("completed deletion claims ownership, removes only the requested files, then deletes its record", async () => {
  const r = route(); const response = await r.remove(); assert.equal(response.body.removed, true);
  const claim = r.calls.findIndex(c => c.sql?.includes("RETURNING"));
  const worker = r.calls.findIndex(c => c.workerDelete); const files = r.calls.findIndex(c => c.rm); const deleted = r.calls.findIndex(c => c.sql?.startsWith("DELETE"));
  assert.ok(claim < worker && worker < files && files < deleted);
  assert.equal(r.calls[files].rm, `/test/data/${id}`);
  assert.deepEqual(Array.from(r.calls[deleted].values), [id, "owner"]);
});
test("missing ownership, active reductions and protected submissions never remove files", async () => {
  for (const job of [null, {id,state:"running",progress:30}, {id,state:"succeeded",submission:{state:"submitting"}}, {id,state:"succeeded",submission:{state:"submitted"}}, {id,state:"succeeded",submission:{state:"uncertain"}}]) {
    const r=route({job}); assert.ok((await r.remove()).status >= 400); assert.equal(r.calls.some(c=>c.workerDelete || c.rm),false);
  }
});
test("a concurrent submission winning the claim prevents deletion", async () => {
  const r=route({claim:false}); assert.equal((await r.remove()).status,409); assert.equal(r.calls.some(c=>c.workerDelete || c.rm),false);
});
test("worker rejection preserves files and restores the original job state", async () => {
  const r=route({workerError:true}); assert.equal((await r.remove()).status,409); assert.equal(r.calls.some(c=>c.rm || c.sql?.startsWith("DELETE")),false);
  assert.ok(r.calls.some(c=>c.sql?.includes("SET state = $3") && c.values[2]==="succeeded"));
});
