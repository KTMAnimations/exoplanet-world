import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { join } from "node:path";
import { createRequire } from "node:module";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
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
    "@/lib/worker": { getWorkerJob: async () => ({ state: job?.state ?? "succeeded", progress: job?.progress ?? 100 }), cancelWorkerJob: async () => calls.push({ workerCancel: true }), removeWorkerUpload: async jobId => { calls.push({ workerDelete: jobId }); if (workerError) throw new Response("Still running", { status: 409 }); } },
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

test("inactive ready and failed runs delete directly at any progress without cancelling or requeueing", async () => {
  for (const state of ["ready", "failed"]) {
    for (const progress of [3, 18, 19, 65]) {
      const r = route({ job: { id, state, progress } });
      assert.equal((await r.remove()).body.removed, true);
      assert.ok(r.calls.some(call => call.workerDelete === id));
      assert.equal(r.calls.some(call => call.workerCancel), false);
    }
  }
});

// Render the actual workbench controls, with scientific child screens stubbed.
const require = createRequire(import.meta.url);
const noop = () => null;
const stubs = new Proxy({}, { get: () => noop });
const exports = {};
const workbenchSource = ts.transpileModule(readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
vm.runInNewContext(workbenchSource + "\nexports.testWorkbench = Workbench;", {
  exports,
  require: name => ["react", "react/jsx-runtime", "lucide-react"].includes(name) ? require(name) : stubs,
});
function workbench(job) {
  const calls = [];
  const tree = exports.testWorkbench({ user: { observerCode: "RVBA" }, job: { sourceName: "tres5.zip", ...job }, jobAction: null,
    onDelete: value => calls.push({ action: "delete", id: value.id }), onStop: () => calls.push({ action: "stop" }) });
  const buttons = [];
  const visit = node => {
    if (!React.isValidElement(node)) return;
    if (node.type === "button") buttons.push(node);
    React.Children.forEach(node.props.children, visit);
  };
  visit(tree);
  return { html: renderToStaticMarkup(tree), buttons, calls };
}

test("ready-to-edit at 19% exposes deletion, never the stop-and-edit loop", () => {
  for (const state of ["ready", "failed", "cancelled"]) {
    for (const progress of [18, 19, 65]) {
      const r = workbench({ id, state, progress });
      const button = r.buttons.find(button => button.props.className.includes("run-delete"));
      assert.ok(button, `${state} at ${progress}% must be removable`);
      assert.doesNotMatch(r.html, /Stop and edit/);
      button.props.onClick();
      assert.deepEqual(r.calls, [{ action: "delete", id }]);
    }
  }
});

test("active reductions keep stop-and-edit and protected submissions have no deletion control", () => {
  const active = workbench({ id, state: "running", progress: 60 });
  assert.match(active.html, /Stop and edit/);
  assert.equal(active.buttons.some(button => button.props.className.includes("run-delete")), false);
  for (const state of ["submitted", "submitting", "uncertain"]) {
    const protectedRun = workbench({ id, state: "ready", progress: 19, submission: { state } });
    assert.equal(protectedRun.buttons.some(button => button.props.className.includes("run-delete")), false);
    assert.doesNotMatch(protectedRun.html, /Stop and edit/);
  }
});
