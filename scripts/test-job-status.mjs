import test from "node:test";
import { showsInputExpiry } from "../src/lib/observation-inputs.ts";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { jobStatusLabel } from "../src/lib/jobs.ts";

function load(path, mocks, extra = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], ...extra });
  return exports;
}

const { reductionProgress } = load("../src/lib/reduction-progress.ts", {});

function fixture({ unavailable = false, missing = false, concurrent = false } = {}) {
  const rows = [
    { id: "queued", state: "queued", progress: 1, updated_at: "before" },
    { id: "finished", state: "running", progress: 60, updated_at: "before" },
    { id: "failed", state: "running", progress: 40, updated_at: "before" },
    { id: "cancelled", state: "cancelled", updated_at: "before" },
  ];
  const checked = [];
  const worker = { getWorkerJob: async id => {
    checked.push(id);
    if (unavailable) throw Error("Worker restarting");
    if (missing) return null;
    return { state: id === "finished" ? "succeeded" : id === "failed" ? "failed" : "queued",
      progress: 100, message: "Worker status", artifacts: [{ path: "result.txt" }],
      quality: { radius_ratio: 0.1 }, error: id === "failed" ? "Reduction failed" : null, log_tail: `${id} EXOTIC output` };
  } };
  const db = { query: async (sql, values) => {
    if (sql.startsWith("UPDATE")) {
      const index = rows.findIndex(row => row.id === values[0]);
      if (concurrent) {
        rows[index] = { ...rows[index], state: "cancelled" };
        return { rows: [] };
      }
      rows[index] = { ...rows[index], state: values[1], progress: values[2], message: values[3],
        artifacts: JSON.parse(values[8]), quality: JSON.parse(values[9]), error: values[10] };
      return { rows: [rows[index]] };
    }
    return { rows: sql.includes("WHERE id") ? rows.filter(row => row.id === values[0]) : rows };
  } };
  const status = load("../src/lib/job-status.ts", { "@/lib/db": db, "@/lib/worker": worker });
  const route = load("../src/app/api/jobs/route.ts", {
    "@/lib/import-queue": { withImportQueuePosition: async row => row },
    "next/server": { NextResponse: { json: body => body } },
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    "@/lib/session": { requireUser: async () => ({ id: "owner" }) },
    "@/lib/db": db, "@/lib/job-status": status,
    "@/lib/jobs": { serializeJob: row => row },
    "@/lib/aavso-submission-state": { reconcileAavsoSubmission: async row => row },
    "@/lib/observation-inputs": { showsInputExpiry },
    "@/lib/worker": { observationInputStatuses: async () => ({}) },
  }, { Response, URL });
  return { route, status, rows, checked };
}

test("reloading observations refreshes every pending run, including one behind a queued run", async () => {
  const f = fixture();
  const { jobs } = await f.route.GET();
  assert.deepEqual(f.checked.sort(), ["failed", "finished", "queued"]);
  assert.equal(jobs[1].state, "succeeded");
  assert.equal(jobs[2].state, "failed");
  assert.equal(jobs[2].error, "Reduction failed");
  assert.equal(jobs[1].artifacts[0].path, "result.txt");
  assert.equal(jobs[1].quality.radius_ratio, 0.1);
  assert.equal(jobs[0].logTail, "queued EXOTIC output");
  assert.equal(jobs[1].logTail, "finished EXOTIC output");
  assert.equal(jobs[3].logTail, undefined);
});

test("worker restart or missing worker record preserves the saved status", async () => {
  for (const options of [{ unavailable: true }, { missing: true }]) {
    const f = fixture(options);
    assert.equal((await f.route.GET()).jobs[1].state, "running");
  }
});

test("a concurrent cancellation wins over a worker status response", async () => {
  const f = fixture({ concurrent: true });
  const result = await f.status.refreshWorkerJob(f.rows[1]);
  assert.equal(result.job.state, "cancelled");
});

test("the server sweep copies a finished run's worker status into the database with no page open", async () => {
  const quietSince = new Date("2026-12-18T17:56:50Z");
  const rows = [
    { id: "finished", state: "running", progress: 11, updated_at: quietSince, execution: null },
    { id: "lost", state: "queued", progress: 0, updated_at: quietSince, execution: null },
  ];
  const selects = [], warned = [];
  const db = { query: async (sql, values = []) => {
    if (sql.startsWith("UPDATE")) {
      const index = rows.findIndex(row => row.id === values[0]);
      rows[index] = { ...rows[index], state: values[1], progress: values[2], message: values[3], frame_count: values[7], updated_at: new Date() };
      return { rows: [rows[index]] };
    }
    if (sql.includes("WHERE id")) return { rows: rows.filter(row => row.id === values[0]) };
    selects.push(sql);
    return { rows: rows.filter(row => ["queued", "running"].includes(row.state)) };
  } };
  const worker = { getWorkerJob: async id => id === "finished"
    ? { state: "ready", progress: 18, message: "Data identified", frame_count: 100, artifacts: [], quality: null, error: null } : null };
  const status = load("../src/lib/job-status.ts", { "@/lib/db": db, "@/lib/worker": worker });
  const sync = load("../src/lib/job-sync.ts", { "@/lib/db": db, "@/lib/job-status": status },
    { console: { warn: (...args) => warned.push(args.join(" ")), error: () => {} } });
  const now = new Date("2026-12-18T18:30:00Z").getTime();
  assert.deepEqual({ ...await sync.syncServerJobs(now) }, { checked: 2, changed: 1 });
  assert.match(selects[0], /execution IS NULL AND state IN \('queued', 'running'\)/);
  assert.equal(rows[0].state, "ready");
  assert.equal(rows[0].frame_count, 100);
  // A run the worker has no record of keeps its saved state and is named in the log once.
  assert.equal(rows[1].state, "queued");
  assert.equal(warned.length, 1);
  assert.match(warned[0], /Server run unchanged.*"lost".*"minutes":33/);
  await sync.syncServerJobs(now + 60_000);
  assert.equal(warned.length, 1);
});

test("cancelled, deleting and input-uploading runs never query the worker", async () => {
  const f = fixture();
  for (const state of ["cancelled", "deleting", "uploading"]) {
    assert.equal((await f.status.refreshWorkerJob({ ...f.rows[0], state })).job.state, state);
  }
  assert.equal(f.checked.length, 0);
});

// Exercise the actual polling effect with a held queued response. Other runs
// must still refresh, including when the selected run has already completed.
test("live polling updates all pending pills independently and preserves local actions", async () => {
  const source = readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8");
  const start = source.indexOf("  // Poll every pending run");
  const end = source.indexOf("\n  useEffect(() => {\n    if (!pendingSubmissionId)", start);
  const effect = ts.transpileModule(source.slice(start, end), {}).outputText;
  let jobs = [{ id: "queued", state: "queued" }, { id: "finished", state: "running" }, { id: "edited", state: "running" }];
  const latestJobs = { current: jobs };
  const calls = [];
  let cleanup;
  let releaseQueue;
  let releaseEdit;
  vm.runInNewContext(effect, {
    jobs, latestJobs, useRef: current => ({ current }), activeJob: { id: "selected", state: "succeeded" }, reloadCheckJobId: null,
    submissionBusy: false, submissionProgress: null,
    mutatingJob: { current: null }, removingJobs: { current: new Set() }, AbortController,
    useEffect: callback => { cleanup = callback(); },
    setJobs: update => { jobs = update(jobs); latestJobs.current = jobs; },
    fetch: async url => {
      calls.push(url);
      if (url.endsWith("queued")) await new Promise(resolve => { releaseQueue = resolve; });
      if (url.endsWith("edited")) await new Promise(resolve => { releaseEdit = resolve; });
      return { ok: true, json: async () => ({ job: { id: url.split("/").at(-1), state: "succeeded" } }) };
    },
    window: { setInterval: () => 1, clearInterval: () => {} },
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 3);
  assert.equal(jobs.find(job => job.id === "finished").state, "succeeded");
  jobs = jobs.map(job => job.id === "edited" ? { ...job, state: "cancelled" } : job);
  releaseEdit();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(jobs.find(job => job.id === "edited").state, "cancelled");
  cleanup();
  releaseQueue();
});

test("inspection bars use download, extraction, verification and header counts", async () => {
  const { createRequire } = await import("node:module");
  const require = createRequire(import.meta.url);
  const source = readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8");
  const start = source.indexOf("function InspectStep(");
  const end = source.indexOf("\nfunction RunStep", start);
  const compiled = ts.transpileModule(source.slice(start, end) + "\nexports.InspectStep = InspectStep;", {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require, LoaderCircle: () => null, reductionProgress,
    ExecutionContext: { value: "server" }, useContext: context => context.value,
    isArchiveSource: () => false, latestFrameIndex: () => null, LatestFrame: () => null });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === "object"
    ? [tree, ...nodes(tree.props?.children)] : [];
  const meter = message => nodes(exports.InspectStep({ job: { message, progress: 11, sourceName: "archive.zip" } }))
    .find(node => node.props?.role === "progressbar");
  for (const prefix of ["Downloading FITS", "Downloading LCO FITS", "Downloading Liverpool FITS", "Downloading ESO FITS", "Downloading NOIRLab FITS",
    "Checking saved LCO FITS", "Checking saved ESO FITS", "Retrying NOIRLab FITS", "Retrying LCO FITS", "Extracting files", "Verifying imported FITS", "Reading FITS headers"]) {
    for (const [count, percent] of [[0, 0], [22, 25], [66, 75], [88, 100]]) {
      const bar = meter(`${prefix} ${count} of 88`);
      assert.equal(bar.props["aria-valuenow"], percent);
      assert.equal(bar.props.children.props.style.width, `${percent}%`);
    }
  }
  for (const message of ["Queued for inspection", "Inspecting imported FITS", "Downloading FITS 0 of 0"]) {
    const bar = meter(message);
    assert.equal(bar, undefined, "Unmeasured inspections only show their status");
  }
  for (const message of ['Preparing Local · 3 of 9 steps · Opening analysis files',
    'Loading scientific libraries · 1 of 3 packages','Downloading analysis files · 100 of 300 bytes']) {
    const bar=meter(message);
    assert.equal(bar.props['aria-valuenow'],33.3);
    assert.equal(bar.props.children.props.style.width,'33.3%');
    assert.equal(bar.props['aria-valuetext'],message);
  }
});

test("reduction bars and log only show measured phase progress", async () => {
  const { createRequire } = await import("node:module");
  const require = createRequire(import.meta.url);
  const source = readFileSync(new URL("../src/components/reduction-run.tsx", import.meta.url), "utf8");
  const start = source.indexOf("export function ReductionRun(");
  const end = source.length;
  const compiled = ts.transpileModule(source.slice(start, end).replace("export function ReductionRun", "function RunStep") + "\nexports.RunStep = RunStep;", {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  const executionContext = { value: "server" };
  const KeepRunningNote = () => null;
  vm.runInNewContext(compiled, { exports, require, LoaderCircle: () => null, ActivityElapsed: () => null, reductionProgress, KeepRunningNote,
    ExecutionContext: executionContext, useContext: context => context.value,
    useRef: () => ({ current: null }), useEffect: () => {} });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === "object"
    ? [tree, ...nodes(tree.props?.children)] : [];
  const render = (message, overall = 31) => exports.RunStep({ job: { id: "local", message, progress: overall, sourceName: "archive.zip" } });
  const note = tree => nodes(tree).find(node => node.type === "small").props.children;
  executionContext.value = "browser";
  const browserTree = render("Registered 283 of 566 frames");
  assert.deepEqual({ ...nodes(browserTree).find(node => node.type === KeepRunningNote).props.activity },
    { id: "observation:local", title: "archive.zip", message: "Registered 283 of 566 frames", percent: 50 }, "Local runs offer the background progress window");
  assert.ok(!nodes(browserTree).some(node => node.type === "small"), "Local runs never say the page can be left");
  executionContext.value = "server";
  assert.match(note(render("Starting EXOTIC")), /You can leave this page/);
  // Startup phases have their own denominators, regardless of the overall estimate.
  for (const [prefix, label] of [["Verifying imported FITS", "FITS verification"],
    ["Reading FITS headers", "FITS headers"], ["Preparing EXOTIC images", "Image preparation"],
    ["Checking EXOTIC FITS", "EXOTIC input checks"], ["Reading EXOTIC timestamps", "Exposure timestamps"]]) {
    for (const [count, percent] of [[0, 0], [20, 25], [80, 100]]) {
      const tree = render(`${prefix} ${count} of 80`, 19);
      const bar = nodes(tree).find(node => node.props?.role === "progressbar");
      assert.equal(bar.props["aria-label"], label);
      assert.equal(bar.props["aria-valuenow"], percent);
      assert.equal(bar.props.children.props.style.width, `${percent}%`);
    }
  }
  for (const [count, percent] of [[0, 0], [1, 0.2], [13, 2.3], [283, 50], [566, 100]]) {
    const tree = render(`Registered ${count} of 566 frames`);
    const bar = nodes(tree).find(node => node.props?.role === "progressbar");
    assert.equal(bar.props["aria-label"], "Frame registration");
    assert.equal(bar.props["aria-valuenow"], percent);
    assert.equal(bar.props.children.props.style.width, `${percent}%`);
    const label = nodes(tree).find(node => node.props?.className === "run-progress__label");
    assert.equal(label.props.children[1].props.children.join(""), `${percent}%`);
    const logHead = nodes(tree).find(node => node.props?.className === "run-log__head");
    assert.doesNotMatch(JSON.stringify(logHead), /estimate|31%/);
  }
  // A later posterior-fitting pass can restart while the overall estimate stays high.
  for (const [count, percent] of [[0, 0], [761, 50], [1523, 100]]) {
    const tree = render(`Testing photometry · ${count} of 1523 combinations`, 83);
    const bar = nodes(tree).find(node => node.props?.role === "progressbar");
    assert.equal(bar.props["aria-label"], "Photometry combinations");
    assert.equal(bar.props["aria-valuenow"], percent);
    assert.equal(bar.props.children.props.style.width, `${percent}%`);
  }
  for (const percent of [80, 12, 100]) {
    const tree = render(`EXOTIC posterior fit · current pass ${percent}%`, 90);
    const bar = nodes(tree).find(node => node.props?.role === "progressbar");
    assert.equal(bar.props["aria-label"], "Current fit pass");
    assert.equal(bar.props["aria-valuenow"], percent);
    assert.equal(bar.props.children.props.style.width, `${percent}%`);
  }
  for (const message of ["Queued for EXOTIC", "Calculating limb darkening", "Loading planet parameters",
    "Checking calibration frames", "Calibrating science frames", "Registering frame 0 of 0", "Packaging EXOTIC results"]) {
    const tree = render(message, 96);
    const bar = nodes(tree).find(node => node.props?.role === "progressbar");
    assert.equal(bar, undefined);
    assert.equal(nodes(tree).some(node => node.props?.children === message), true);
    assert.equal(nodes(tree).find(node => node.props?.className === "run-progress__label"), undefined);
  }
});

test("registration and long grids only reach 100% after the final item", () => {
  assert.equal(reductionProgress("Registered 0 of 1 frames").percent, 0);
  assert.equal(reductionProgress("Registered 1 of 1 frames").percent, 100);
  assert.equal(reductionProgress("Registering frame 1 of 1").percent, 0);
  assert.equal(reductionProgress("Registering frame 2 of 2").percent, 50);
  assert.equal(reductionProgress("Registering frame 3 of 2"), null);
  assert.equal(reductionProgress("Testing photometry · 4189 of 4190 combinations").percent, 99.9);
  assert.equal(reductionProgress("Testing photometry · 4190 of 4190 combinations").percent, 100);
});

test("invalid phase counts never produce a fabricated percentage", () => {
  for (const message of ["Preparing EXOTIC images 9 of 8", "Reading FITS headers 1 of 0",
    "Checking EXOTIC FITS -1 of 8", "Reading FITS headers 1 of 999999999999999999999",
    "EXOTIC posterior fit · current pass 101%", "Loading planet parameters"]) {
    assert.equal(reductionProgress(message), null, message);
  }
});

test('Local startup percentages measure steps, packages or bytes within their labelled phase',()=>{
  for(const [message,label,percent] of [
    ['Preparing Local · 2 of 6 steps · Loading scientific libraries','Local startup steps',33.3],
    ['Loading scientific libraries · 3 of 12 packages','Scientific libraries',25],
    ['Downloading analysis files · 123 of 492 bytes','Analysis file download',25],
  ]) assert.deepEqual(JSON.parse(JSON.stringify(reductionProgress(message))),{label,percent});
  for(const message of ['Preparing Local · 7 of 6 steps · Ready','Loading scientific libraries · 0 of 0 packages',
    'Downloading analysis files · 11 of 10 bytes'])assert.equal(reductionProgress(message),null);
});

test("storage admission preserves headroom and rejects before accepting more bytes", async () => {
  const { dirname, resolve } = await import("node:path");
  let free = 2000n;
  const storage = load("../src/lib/storage.ts", {
    "node:path": { dirname, resolve },
    "node:fs/promises": { statfs: async () => ({bavail: free, bsize:1n}) },
  }, { Response, process:{env:{EXORELAY_MIN_FREE_BYTES:"1000"}} });
  await storage.requireStorageSpace("/data",1000);
  await assert.rejects(storage.requireStorageSpace("/data",1001), error => error instanceof Response && error.status===507);
  free=0n;
  await assert.rejects(storage.requireStorageSpace("/data"), error => error.status===507);
});

test("a low-space upload returns 507 before creating a directory, job or worker task", async () => {
  const path = await import("node:path");
  let writes=0;
  const unexpected=()=>{writes++;throw new Error("No write is allowed");};
  const route=load("../src/app/api/jobs/route.ts",{
    "node:crypto":{randomUUID:unexpected,createHash:unexpected},"node:path":path,
    "node:fs/promises":{mkdir:unexpected,open:unexpected,rename:unexpected,rm:unexpected},
    "next/server":{NextResponse:{json:(body,options={})=>({body,status:options.status??200})}},
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    "@/lib/session":{assertSameOrigin(){},requireUser:async()=>({id:"owner"})},
    "@/lib/db":{query:unexpected},"@/lib/worker":{createWorkerJob:unexpected},
    "@/lib/job-status":{},"@/lib/aavso-submission-state":{},
    "@/lib/storage":{requireStorageSpace:async()=>{throw new Response("Storage is low",{status:507});}},
  },{Response,process:{env:{EXORELAY_DATA_ROOT:"/data"}},console});
  const response=await route.POST(new Request("https://example.test/api/jobs",{method:"POST",headers:{"x-file-name":"frames.zip","content-length":"5"},body:"bytes"}));
  assert.equal(response.status,507);
  assert.equal(writes,0);
});

test("a ZIP upload is refused while the account holds more unreduced data than its allowance, and a report is not", async () => {
  const path = await import("node:path");
  const asked = [];
  let writes = 0;
  const unexpected = () => { writes++; throw new Error("No write is allowed"); };
  const route = load("../src/app/api/jobs/route.ts", {
    "node:crypto": { randomUUID: unexpected, createHash: unexpected }, "node:path": path,
    "node:fs/promises": { mkdir: unexpected, open: unexpected, rename: unexpected, rm: unexpected },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: options.status ?? 200 }) } },
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async owner => { asked.push(owner); return "Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more."; } },
    "@/lib/session": { assertSameOrigin() {}, requireUser: async () => ({ id: "owner" }) },
    "@/lib/db": { query: unexpected }, "@/lib/worker": { createWorkerJob: unexpected },
    "@/lib/job-status": {}, "@/lib/aavso-submission-state": {},
    "@/lib/storage": { requireStorageSpace: async () => { throw new Response("Storage is low", { status: 507 }); } },
  }, { Response, process: { env: { EXORELAY_DATA_ROOT: "/data" } }, console });
  const upload = name => route.POST(new Request("https://example.test/api/jobs", { method: "POST", headers: { "x-file-name": name, "content-length": "5" }, body: "bytes" }));
  const refused = await upload("frames.zip");
  assert.equal(refused.status, 409);
  assert.deepEqual({ ...refused.body }, { error: "Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more.", storageLimit: true });
  assert.deepEqual(asked, ["owner"]);
  assert.equal((await upload("report.txt")).status, 507, "A report reaches the next check");
  assert.deepEqual(asked, ["owner"]);
  assert.equal(writes, 0);
});

test("initial snapshot returns owned saved jobs without waiting for the worker", async () => {
 const f=fixture({unavailable:true});
 const result=await f.route.GET(new Request("https://example.test/api/jobs?snapshot=1"));
 assert.equal(result.jobs.length,4);
 assert.equal(result.jobs[1].state,"running");
 assert.equal(f.checked.length,0);
 await f.route.GET();
 assert.equal(f.checked.length,3,"The regular refresh still checks live state");
});

test('Local opening progress uses transferred frames and bytes instead of an unbounded animation',()=>{
  assert.deepEqual(JSON.parse(JSON.stringify(reductionProgress('Downloaded 3 of 12 original frames…'))),{label:'Original frame transfer',percent:25});
  assert.deepEqual(JSON.parse(JSON.stringify(reductionProgress('Downloaded 1475 of 5900 MB · 40 of 162 original frames'))),{label:'Original frame transfer',percent:25});
  assert.equal(reductionProgress('Copying original input · 0%').percent,0);
  assert.equal(reductionProgress('Copying original input · 64%').percent,64);
  assert.equal(reductionProgress('Copying original input · 100%').percent,100);
  for(const message of ['Copying original input · 101%','Copying original input · -5%','Downloaded 13 of 12 original frames…','Downloaded 0 of 0 original frames…'])
    assert.equal(reductionProgress(message),null);
});

test("waiting import status preserves log changes without writing an identical job", async () => {
  const row = { id: "import", state: "queued", progress: 1, message: "Waiting", target: null,
    telescope: null, observed_at: null, frame_count: null, error: null, artifacts: [], quality: null };
  let updates = 0;
  const status = load("../src/lib/job-status.ts", {
    "@/lib/db": { query: async () => { updates++; return { rows: [{ ...row, progress: 2 }] }; } },
    "@/lib/worker": { getWorkerJob: async () => ({ ...row, log_tail: "New log" }) },
  });
  const same = await status.refreshWorkerJob(row);
  assert.equal(same.logTail, "New log");
  assert.equal(updates, 0);
  assert.equal((await status.refreshWorkerJob({ ...row, progress: 0 })).refreshed, true);
  assert.equal(updates, 1);
});

test("every archive import is labelled importing until EXOTIC starts", () => {
  for (const prefix of ["MicroObservatory", "LCO", "Liverpool", "ESO", "NOIRLab"]) {
    const job = { state: "running", progress: 5, sourceName: `${prefix}-WASP-18-2025-03-04.zip` };
    assert.equal(jobStatusLabel(job), "importing", prefix);
    assert.equal(jobStatusLabel({ ...job, progress: 19 }), "running");
  }
  for (const sourceName of ["frames.zip", "ESO.zip", "eso-WASP-18.zip", "NOIRLAB-WASP-18.zip"]) {
    assert.equal(jobStatusLabel({ state: "running", progress: 5, sourceName }), "inspecting", sourceName);
  }
});
