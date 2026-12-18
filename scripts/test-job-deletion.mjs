import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { join } from "node:path";
import { createRequire } from "node:module";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as archiveProviders from "../src/lib/archive-providers.ts";
// Compiled routes and components import the shared archive registry unmocked.
const archiveRegistry = name => /^(?:@\/lib\/|\.\/)archive-providers(?:\.ts)?$/.test(name) ? archiveProviders : undefined;
const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
function route({ job = { id, state: "succeeded", progress: 100 }, claim = true, workerError = false, workerSilent = false, workerHolds = true, dataset = { target: "WASP-52" }, flagError = false } = {}) {
  const calls = [];
  const exports = {};
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => ({ body, ...options }) } },
    "node:fs/promises": { rm: async path => calls.push({ rm: path }) }, "node:path": { join },
    "@/lib/session": { assertSameOrigin: () => {}, requireUser: async () => ({ id: "owner" }) },
    "@/lib/jobs": { serializeJob: row => row },
    "@/lib/archive-flags": {
      importedArchiveDataset: async (userId, jobId) => { calls.push({ datasetOwner: userId, jobId }); return dataset; },
      flagArchiveDataset: async (userId, run, bad) => { calls.push({ flagOwner: userId, run, bad }); if (flagError) throw Error("Disk unavailable"); },
      forgetArchiveImport: async (userId, jobId) => calls.push({ forgetOwner: userId, jobId }),
    },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: sql.startsWith("SELECT") ? (job ? [job] : []) : sql.includes("RETURNING") ? (claim ? [job] : []) : [] }; } },
    "@/lib/worker": { getWorkerJob: async () => { calls.push({ workerGet: true }); return workerHolds ? { state: job?.state ?? "succeeded", progress: job?.progress ?? 100 } : null; }, cancelWorkerJob: async () => calls.push({ workerCancel: true }), removeWorkerUpload: async jobId => { calls.push({ workerDelete: jobId }); if (workerError) throw new Response("Still running", { status: 409 }); if (workerSilent) throw new Error("The operation timed out."); } },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/jobs/[id]/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? archiveRegistry(name), Response, URL, process: { env: { EXORELAY_DATA_ROOT: "/test/data" } } });
  return { remove: (bad = false) => exports.DELETE(new Request(`https://example.test${bad ? "?badData=true" : ""}`), { params: Promise.resolve({ id }) }), calls };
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
test("a confirmed AAVSO removal is locally removable only after an explicit delete", async () => {
  const r = route({ job: { id, state: "succeeded", submission: { state: "removed" } } });
  assert.equal(r.calls.length, 0);
  assert.equal((await r.remove()).body.removed, true);
  assert.match(r.calls.find(call => call.sql?.includes("RETURNING")).sql, /'removed'/);
});
test("worker rejection preserves files and restores the original job state", async () => {
  const r=route({workerError:true}); assert.equal((await r.remove()).status,409); assert.equal(r.calls.some(c=>c.rm || c.sql?.startsWith("DELETE")),false);
  assert.ok(r.calls.some(c=>c.sql?.includes("SET state = $3") && c.values[2]==="succeeded"));
});

test("a deletion the worker never answered is finished when the worker no longer holds the observation, and kept when it does", async () => {
  // The worker deleted the files but its answer was lost: the record must go too, or its results can never open.
  const gone = route({ workerSilent: true, workerHolds: false });
  assert.equal((await gone.remove()).body.removed, true);
  assert.ok(gone.calls.some(c => c.rm) && gone.calls.some(c => c.sql?.startsWith("DELETE FROM jobs")));
  assert.equal(gone.calls.some(c => c.sql?.includes("SET state = $3")), false);
  // The worker still holds it: nothing was deleted, so the observation is kept for another try.
  const kept = route({ workerSilent: true });
  assert.equal((await kept.remove()).status, 502);
  assert.equal(kept.calls.some(c => c.rm || c.sql?.startsWith("DELETE")), false);
  assert.ok(kept.calls.some(c => c.sql?.includes("SET state = $3") && c.values[2] === "succeeded"));
  // A refusal is an answer: the worker is not asked again whether it still has the observation.
  const refused = route({ workerError: true, workerHolds: false, job: { id, state: "succeeded", progress: 100, execution: { kind: "local" } } });
  assert.equal((await refused.remove()).status, 409);
  assert.equal(refused.calls.some(c => c.workerGet || c.rm), false);
});

test("deleting an imported run can keep a personal bad-data flag before removing its source", async () => {
  for (const provider of ["MicroObservatory", "LCO", "Liverpool"]) {
    for (const execution of [undefined, { kind: "local", runtime: "browser" }]) {
      const job = { id, state: "failed", progress: 60, source_name: `${provider}-WASP-52-2026-10-17.zip`, execution };
      const r = route({ job });
      assert.equal((await r.remove(true)).body.removed, true);
      const read = r.calls.findIndex(call => call.datasetOwner), flag = r.calls.findIndex(call => call.flagOwner), removed = r.calls.findIndex(call => call.workerDelete);
      assert.ok(read > r.calls.findIndex(call => call.sql?.includes("RETURNING")));
      assert.ok(flag > read && flag < removed);
      assert.equal(r.calls[flag].flagOwner, "owner");
      assert.equal(r.calls[flag].bad, true);
      assert.ok(r.calls.some(call => call.forgetOwner === "owner"));
      const plain = route({ job }); await plain.remove();
      assert.equal(plain.calls.some(call => call.flagOwner || call.datasetOwner), false, "Normal deletion never flags anything");
    }
  }
});

test("flagged deletion cannot bypass ownership, active-run, or submission protections", async () => {
  for (const fields of [null, { state: "running", progress: 30 }, { state: "succeeded", submission: { state: "submitted" } }, { state: "ready", submission: { state: "uncertain" } }]) {
    const r = route({ job: fields && { id, source_name: "MicroObservatory-test.zip", ...fields } });
    assert.ok((await r.remove(true)).status >= 400);
    assert.equal(r.calls.some(call => call.flagOwner || call.datasetOwner || call.workerDelete), false);
  }
  const upload = route();
  assert.equal((await upload.remove(true)).status, 422);
  assert.equal(upload.calls.some(call => call.flagOwner || call.workerDelete), false);
});

test("a missing dataset or failed flag write preserves the run for retrying", async () => {
  for (const options of [{ dataset: null }, { flagError: true }]) {
    const r = route({ job: { id, state: "failed", progress: 18, source_name: "MicroObservatory-test.zip" }, ...options });
    assert.ok((await r.remove(true)).status >= 400);
    assert.equal(r.calls.some(call => call.workerDelete || call.rm || call.sql?.startsWith("DELETE")), false);
    assert.ok(r.calls.some(call => call.sql?.includes("SET state = $3")));
  }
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
  require: name => ["react", "react/jsx-runtime", "lucide-react"].includes(name) ? require(name) : archiveRegistry(name) ?? stubs,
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
test("AAVSO removal exposes the local delete control without deleting anything automatically", () => {
  const r = workbench({ id, state: "ready", progress: 100, artifacts: [], submission: { state: "removed" } });
  assert.ok(r.buttons.some(button => button.props.className.includes("run-delete")));
  assert.deepEqual(r.calls, []);
});

test('deletion errors appear inside the confirmation dialog with an enabled retry',()=>{
  const components={};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/delete-observation-options.tsx',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX},
  }).outputText,{exports:components,require:name=>archiveRegistry(name)??require(name)});
  const html=renderToStaticMarkup(React.createElement(components.DeleteObservationOptions,{job:{id,progress:18,sourceName:'LCO-test.zip',createdAt:'2026-10-21'},
    busy:false,error:'Browser storage is blocked. Close other Exoplanet World tabs and retry.',onDelete(){},onCancel(){}}));
  assert.match(html,/role="alert"/);assert.match(html,/Browser storage is blocked/);
  assert.doesNotMatch(html,/disabled|Deleting/);assert.match(html,/Remove upload/);
});

test('archive deletion dialogs pass the chosen flag through to deletion, including Liverpool', async () => {
  for (const provider of ['MicroObservatory', 'LCO', 'Liverpool', 'ESO', 'NOIRLab']) {
    for (const progress of [3, 100]) {
      let checked = false;
      const components = {}, calls = [];
      vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/delete-observation-options.tsx', import.meta.url), 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
      }).outputText, { exports: components, require: name => name === 'react' ? { useState: () => [checked, value => { checked = value; }] } : archiveRegistry(name) ?? require(name) });
      const props = { job: { id, progress, sourceName: `${provider}-test.zip`, createdAt: '2026-10-30' }, busy: false,
        onDelete: bad => calls.push(bad), onCancel() {} };
      const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : React.isValidElement(node) ? [node, ...nodes(node.props.children)] : [];
      const render = () => nodes(components.DeleteObservationOptions(props));
      const checkbox = () => render().find(node => node.type === 'input' && node.props.type === 'checkbox');
      assert.ok(checkbox(), `${provider} imports must offer flagging during deletion`);
      assert.equal(checkbox().props.checked, false, 'Deleting does not imply bad data');
      checkbox().props.onChange({ target: { checked: true } });
      render().find(node => node.type === 'button' && node.props.className.includes('danger-button')).props.onClick();
      assert.deepEqual(calls, [true]);
      const r = route({ job: { id, state: 'failed', progress, source_name: props.job.sourceName } });
      assert.equal((await r.remove(calls[0])).body.removed, true);
      assert.equal(r.calls.find(call => call.flagOwner).bad, true);
      props.job.sourceName = 'my-upload.zip';
      assert.equal(checkbox(), undefined);
    }
  }
});
