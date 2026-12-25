import { ArchiveTiming } from "../src/lib/archive-timing.ts";
import { archiveJsx, lcoSessionMocks } from "./fixtures/lco-session-ui.mjs";
import { archiveTiming } from "../src/lib/archive-candidates.ts";
import { archivePriority } from "../src/lib/microobservatory.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { jobStatusLabel } from "../src/lib/jobs.ts";
import { readFileSync } from "node:fs";
import * as fs from "node:fs/promises";
import * as path from "node:path";
import { tmpdir } from "node:os";
import vm from "node:vm";
import * as archiveProviders from "../src/lib/archive-providers.ts";
// Compiled routes and components import the shared archive registry unmocked.
const archiveRegistry = name => /^(?:@\/lib\/|\.\/)archive-providers(?:\.ts)?$/.test(name) ? archiveProviders : undefined;
import ts from "typescript";
import * as crypto from "node:crypto";
import { matchingAavsoObservations } from "../src/lib/aavso-observations.ts";
import { archiveHistory, originalFrameName } from "../src/lib/microobservatory.ts";
import { archiveImportNeedsServer } from "../src/lib/reduction-execution.ts";
import { apiErrorMessage, readApiResponse } from "../src/lib/api-response.ts";

const run = { id: "a".repeat(64), target: "WASP-52", night: "2026-10-17", telescope: "Cecilia", site: "Whipple", camera: "Cecilia", exposure: 60, filter: "Clear", frames: 78, darks: 2 };

test("Retry import keeps the observation ID, uses the server and prevents duplicate pending requests", async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx',import.meta.url),'utf8');
  const start = source.indexOf('  const retryObservation = async');
  const code = ts.transpileModule(source.slice(start,source.indexOf('\n  const prepareDataUpload',start)),{}).outputText;
  const job={id:'saved-observation',sourceName:'MicroObservatory-WASP-10-2026-11-11.zip',sourceSize:0,state:'failed',progress:9};
  let jobs=[job],release;
  const pending=new Promise(resolve=>{release=resolve;}),calls=[],actions=[],errors=[];
  const context={jobActionBusy:false,mutatingJob:{current:null},setJobAction:value=>actions.push(value),archiveImportNeedsServer,
    browserView:true,browser:{workspace:{fetch(){assert.fail('An incomplete archive cannot retry in the browser');}}},
    fetch:async(url,init)=>{calls.push({url,init});return pending;},readApiResponse,apiErrorMessage,
    setJobs:update=>{jobs=update(jobs);},setToast:message=>errors.push(message)};
  vm.runInNewContext(code+'\nthis.retry=retryObservation;',context);
  const first=context.retry(job);
  await context.retry(job);
  assert.equal(calls.length,1);assert.equal(context.mutatingJob.current,job.id);
  assert.equal(calls[0].url,'/api/jobs/saved-observation/retry');assert.equal(calls[0].init.method,'POST');
  release(Response.json({job:{...job,state:'queued',progress:0}}));await first;
  assert.equal(jobs[0].id,job.id);assert.equal(jobs[0].state,'queued');
  assert.deepEqual(actions,['retrying',null]);assert.equal(context.mutatingJob.current,null);assert.deepEqual(errors,[]);
  context.fetch=async()=>Response.json({error:'The worker queue is full. Retry in a moment.'},{status:409});
  await context.retry({...job,state:'failed'});
  assert.match(errors[0],/queue is full/);assert.equal(context.mutatingJob.current,null);assert.equal(actions.at(-1),null);
});

test("archive retry authorizes the owner and resumes inspection under the existing observation ID", async () => {
  const source=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/retry/route.ts',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  const night={target:'WASP-10',night:'2026-11-11',telescope:'Cecilia',site:'AZ',camera:'Main',exposure:60,filter:'Clear'};
  for (const options of [{},{signedIn:false},{sameOrigin:false},{owned:false},{state:'running'},{local:true},{workerFailure:true},
    {unstarted:night,run:'a'.repeat(64)},{unstarted:night,gone:true},{unstarted:night,down:true},{unstarted:{...night,provider:'lco',dataset_scope:'night'},gone:true}]) {
    const exports={},calls=[],job={id:'saved-observation',user_id:'owner',source_name:'MicroObservatory-WASP-10-2026-11-11.zip',
      state:options.state??'failed',progress:9,...(options.local?{execution:{kind:'local'}}:{})};
    const mocks={
      'next/server':{NextResponse:{json:(body,init)=>Response.json(body,init)}},
      "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
      '@/lib/session':{assertSameOrigin(){if(options.sameOrigin===false)throw new Response('Wrong origin',{status:403});},
        async requireUser(){if(options.signedIn===false)throw new Response('Sign in',{status:401});return {id:'owner',observerCode:'TEST'};}},
      '@/lib/jobs':{serializeJob:row=>row},
      '@/lib/db':{async query(sql,values){calls.push({sql,values});
        if(sql.startsWith('SELECT'))return {rows:options.owned===false?[]:[{...job}]};
        Object.assign(job,{state:values[1],progress:values[2],message:values[3],error:null});return {rows:[]};}},
      '@/lib/archive-flags':{archiveDatasetKey,async unstartedArchiveImport(owner,id){calls.push({receipt:[owner,id]});return options.unstarted??null;}},
      '@/lib/worker':{async browseMicroObservatory(){calls.push({listing:true});return {...(options.down?{available:false}:{}),runs:options.run?[{...night,night:'2026-11-12',id:'b'.repeat(64)},{...night,id:options.run}]:[]};},
        async createWorkerJob(body){calls.push({worker:body});
        if(options.workerFailure)throw new Response('Worker queue is full',{status:409});return {state:'queued',progress:0,message:'Queued for inspection'};}},
    };
    vm.runInNewContext(source,{exports,require:name=>mocks[name],Response,console:{error(){}}});
    const response=await exports.POST(new Request('https://example.test/api/jobs/saved-observation/retry',{method:'POST'}),
      {params:Promise.resolve({id:job.id})});
    const expected=options.signedIn===false?401:options.sameOrigin===false?403:options.owned===false?404:options.down?503:options.state||options.local||options.workerFailure||options.gone?409:202;
    assert.equal(response.status,expected);
    if(expected===202){
      assert.equal((await response.json()).job.id,job.id);
      const worker=calls.find(call=>call.worker).worker;
      // An import the worker never received is asked for again by its night; any other retry resumes what the worker has.
      assert.deepEqual(JSON.parse(JSON.stringify(worker)),{jobId:job.id,archivePath:`${job.id}/input.zip`,observerCode:'TEST',account:'owner',inspectOnly:true,...(options.run?{microObservatoryRun:options.run}:{})});
      assert.deepEqual(calls.find(call=>call.receipt).receipt,['owner',job.id]);assert.equal(calls.some(call=>call.listing),Boolean(options.run));
      assert.ok(calls.filter(call=>call.sql?.startsWith('SELECT')).every(call=>call.values[0]===job.id&&call.values[1]==='owner'));
      assert.equal(calls.some(call=>call.sql?.startsWith('INSERT')),false);
    }else if(!options.workerFailure)assert.equal(calls.some(call=>call.worker),false);
    if(options.workerFailure)assert.equal(calls.some(call=>call.sql?.startsWith('UPDATE')),false);
  }
});
function flagModule(dataRoot, workRoot) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/lib/archive-flags.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: name => ({ "node:fs/promises": fs, "node:path": path, "node:crypto": crypto })[name] ?? archiveRegistry(name),
    process: { env: { EXORELAY_DATA_ROOT: dataRoot, EXORELAY_WORK_ROOT: workRoot }, cwd: () => process.cwd() } });
  return exports;
}
const { archiveDatasetKey } = flagModule();
// The routes' own rule for what an import knows of earlier submissions, run as written.
const { knownSubmissionMatches } = (() => {
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/archive-submission-matches.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
    { exports, require: name => ({ "@/lib/aavso-observations": { matchingAavsoObservations }, "@/lib/planet-identity": { planetIdentities: async () => [] }, "@/lib/archive-flags": { archiveDatasetKey } })[name] });
  return exports;
})();
function route({ signedIn = true, origin = true, active = false, updating = false, workerError = false, receiptError = null, runs = [run], history = [], submissions = [], aavsoError = false, bad = [], flagsError = null, unavailable = false } = {}) {
  const calls = [], known = new Map();
  const exports = {};
  const mocks = {
    "@/lib/archive-timing": { ArchiveTiming },
    "node:crypto": { randomUUID: () => "new-job-id" },
    "@/lib/archive-candidates": { archiveTiming },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: 200, ...options }) } },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => updating },
    "@/lib/session": {
      requireUser: async () => { if (!signedIn) throw new Response("Sign in", { status: 401 }); return { id: "owner", observerCode: "REAL" }; },
      assertSameOrigin: () => { if (!origin) throw new Response("Wrong origin", { status: 403 }); },
    },
    "@/lib/jobs": { serializeJob: row => row },
    "@/lib/observation-history": { archiveImportHistory: async () => { const found = new Map(); for (const item of history.filter(item => item.dataset)) { const key = archiveDatasetKey(item.dataset); found.set(key, [...found.get(key) ?? [], { id: item.id, submitted: false, overlap: 0, sameFrames: false, datasetKey: key, receiptId: item.receiptId }]); } return found; }, observationHistory: async userId => { calls.push({ historyOwner: userId }); return history; } },
    "@/lib/microobservatory": { archiveHistory, archivePriority },
    "@/lib/archive-submission-matches": { archiveSubmissionMatches: async (run, records) => ({ matches: matchingAavsoObservations(run, records), error: null }), knownSubmissionMatches },
    "@/lib/archive-flags": { knownSubmittedDatasets: async () => known, rememberSubmittedDatasets: async (owner, results) => { for (const [key, records] of results) { if (records.length) known.set(key, records); else known.delete(key); } }, 
      archiveDatasetKey,
      badArchiveDatasets: async userId => { calls.push({ flagsOwner: userId }); if (flagsError) throw flagsError; return new Set(bad); },
      rememberArchiveImport: async (userId, jobId, dataset) => { calls.push({ importOwner: userId, jobId, dataset }); if (receiptError) throw receiptError; },
      forgetArchiveImport: async (userId, jobId) => { calls.push({ forgotOwner: userId, jobId }); },
      flagArchiveDataset: async (userId, dataset, bad) => calls.push({ flagOwner: userId, dataset, bad }),
    },
    "@/lib/aavso-observations": { matchingAavsoObservations, recentAavsoObservations: () => undefined, aavsoObservations: async code => { calls.push({aavsoCode:code}); if(aavsoError)throw Error("Offline"); return submissions; } },
    "@/lib/db": { query: async (sql, values) => {
      calls.push({ sql, values });
      if (sql.includes("SELECT id")) return { rows: active ? Array.from({ length: 10 }, (_, i) => ({ id: String(i) })) : [] };
      return { rows: [{ id: "new-job-id", user_id: "owner", state: "queued" }] };
    } },
    "@/lib/worker": {
      browseMicroObservatory: async () => { calls.push({ listing: true }); return unavailable
        ? { available: false, runs: [], fetched_at: null, source_url: 'https://waps.cfa.harvard.edu/microobservatory/', unavailable_reason: 'The source directory is unavailable.', private_field: 'must stay private' } : { runs }; },
      createWorkerJob: async input => { calls.push({ worker: input }); if (workerError) throw workerError instanceof Response ? workerError : new Error("offline"); },
    },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/microobservatory/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, URL, console: { error() {} } });
  const flags = {};
  const flagsSource = ts.transpileModule(readFileSync(new URL("../src/app/api/microobservatory/flags/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(flagsSource, { exports: flags, require: name => mocks[name], Response });
  return { calls, get: (checks = true) => exports.GET(new Request("https://example.test/api/microobservatory" + (checks ? "?checks=1" : ""))), post: (body = { runId: run.id }) => exports.POST(new Request("https://example.test/api/microobservatory", { method: "POST", body: JSON.stringify(body) })),
    flag: body => flags.PUT(new Request("https://example.test/api/microobservatory/flags", { method: "PUT", body: JSON.stringify(body) })) };
}

test("observation pills distinguish archive imports and file inspection from reductions", () => {
  const job = { state: "running", progress: 3, sourceName: "MicroObservatory-WASP-52-2026-10-17.zip" };
  for (const progress of [0, 3, 15, 16, 18]) {
    assert.equal(jobStatusLabel({ ...job, progress }), "importing");
    assert.equal(jobStatusLabel({ ...job, progress, sourceName: "observation.zip" }), "inspecting");
    assert.equal(jobStatusLabel({ ...job, progress, sourceName: "report.txt" }), "inspecting");
  }
  for (const progress of [19, 20, 60, 94]) assert.equal(jobStatusLabel({ ...job, progress }), "running");
  for (const state of ["queued", "ready", "failed", "cancelled", "succeeded", "uploading", "deleting"]) {
    assert.equal(jobStatusLabel({ ...job, state }), state);
  }
});

test("MicroObservatory renders ranked rows before reading frame history or contacting AAVSO", async () => {
  const r = route({ aavsoError: true });
  const first = await r.get(false);
  assert.equal(first.status, 200);
  assert.equal(first.body.historyPending, true);
  assert.equal(first.body.runs[0].id, run.id);
  assert.ok(first.body.runs[0].timing.label);
  assert.equal(r.calls.some(call => call.aavsoCode || call.historyOwner), false);
  assert.match((await r.get()).body.submissionCheckError, /Could not check/);
});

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

test("unreadable archive flags report the account problem and never allow an unchecked import", async () => {
  const r = route({ flagsError: Object.assign(new Error("private filesystem path"), { code: "EACCES" }) });
  const response = await r.get();
  assert.equal(response.status, 503);
  assert.match(response.body.error, /saved archive flags/);
  assert.doesNotMatch(JSON.stringify(response.body), /private filesystem path/);
  assert.equal((await r.post()).status, 502);
  assert.equal(r.calls.some(call => call.worker), false);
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
  const receipt = r.calls.findIndex(call => call.importOwner);
  assert.equal(r.calls[receipt].importOwner, "owner");
  assert.equal(r.calls[receipt].dataset.id, run.id);
  assert.ok(receipt < r.calls.findIndex(call => call.worker), "Keep dataset identity even when the worker rejects importing");
});

test("an unwritable import receipt reports the storage problem and never queues missing inputs", async () => {
  const r = route({ receiptError: Object.assign(new Error("private filesystem path"), { code: "EACCES" }) });
  const response = await r.post();
  assert.equal(response.status, 503);
  assert.equal(response.body.error, "Could not save this import. Contact support.");
  assert.equal(r.calls.some(call => call.worker), false);
  const stopped = r.calls.find(call => call.sql?.startsWith("UPDATE jobs"));
  assert.equal(stopped.values[1], response.body.error);
  assert.doesNotMatch(JSON.stringify(response.body), /private filesystem path/);
});

test("bad-data flags belong to the signed-in account and cannot be bypassed by import confirmation", async () => {
  const r = route({ bad: [archiveDatasetKey(run)] });
  const listing = await r.get();
  assert.equal(listing.body.runs[0].badData, true);
  assert.ok(r.calls.some(call => call.flagsOwner === "owner"));
  for (const confirmImport of [false, true]) {
    const result = await r.post({ runId: run.id, confirmImport });
    assert.equal(result.status, 409);
    assert.equal(result.body.badData, true);
  }
  assert.equal(r.calls.some(call => call.worker || call.sql?.startsWith("INSERT")), false);
  assert.equal((await route().get()).body.runs[0].badData, false);
});

test("flag and undo accept only current server-selected datasets and the signed-in owner", async () => {
  const r = route();
  for (const bad of [true, false]) {
    assert.equal((await r.flag({ runId: run.id, bad, userId: "someone-else", target: "FAKE" })).status, 200);
    const saved = r.calls.filter(call => call.flagOwner).at(-1);
    assert.equal(saved.flagOwner, "owner");
    assert.equal(saved.dataset.target, run.target);
    assert.equal(saved.bad, bad);
  }
  assert.equal((await route({ signedIn: false }).flag({ runId: run.id, bad: true })).status, 401);
  assert.equal((await route({ origin: false }).flag({ runId: run.id, bad: true })).status, 403);
  for (const body of [{}, { runId: "../bad", bad: true }, { runId: run.id, bad: "true" }]) {
    const invalid = route();
    assert.equal((await invalid.flag(body)).status, 422);
    assert.equal(invalid.calls.some(call => call.flagOwner), false);
  }
  const stale = route({ runs: [] });
  assert.equal((await stale.flag({ runId: run.id, bad: true })).status, 409);
  assert.equal(stale.calls.some(call => call.flagOwner), false);
});

test("dataset identity survives listing changes without affecting other nights or instrument setups", () => {
  const key = archiveDatasetKey(run);
  assert.equal(archiveDatasetKey({ ...run, id: "b".repeat(64), frames: 90, darks: 4, telescope: " CECILIA " }), key);
  const lco = { ...run, provider: "lco", dataset_scope: "123" };
  assert.notEqual(archiveDatasetKey(lco), key);
  assert.notEqual(archiveDatasetKey({ ...lco, dataset_scope: "124" }), archiveDatasetKey(lco));
  for (const change of [{ night: "2026-10-18" }, { target: "WASP-2" }, { telescope: "Donald" }, { site: "Other" }, { camera: "Other" }, { exposure: 30 }, { filter: "Red" }]) {
    assert.notEqual(archiveDatasetKey({ ...run, ...change }), key);
  }
});

for (const imported of [run, { ...run, provider: "lco", dataset_scope: "123" },
  { ...run, provider: "liverpool", telescope: "Liverpool Telescope", site: "ORM", camera: "IO:O", filter: "clear,sdss-i", dataset_scope: "PL19A22:44" }]) {
test(`${imported.provider ?? "mobs"} flags survive deleted import receipts and stay personal and reversible`, async t => {
  const run = imported;
  const root = await fs.mkdtemp(path.join(tmpdir(), "exoplanet-archive-flags-"));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const owner = "3ac16b2d-5d61-4475-a507-bb07f62a1663", other = "94f5e121-7272-4157-bdf7-206dd2d89c26", jobId = "07591728-0621-4f26-a5d0-955cefb0cb30";
  const flags = flagModule(root, path.join(root, "work"));
  const next = { ...run, night: "2026-10-18" };
  await Promise.all([flags.flagArchiveDataset(owner, run, true), flags.flagArchiveDataset(owner, next, true)]);
  assert.equal((await flagModule(root).badArchiveDatasets(owner)).size, 2, "Flags survive a service restart");
  assert.equal((await flags.badArchiveDatasets(other)).size, 0);
  const savedFlags = await flags.badArchiveDatasets(owner);
  assert.equal(savedFlags.has(archiveDatasetKey({ ...run, filter: "Different filter" })), false);
  if (run.provider) assert.equal(savedFlags.has(archiveDatasetKey({ ...run, dataset_scope: "Different sequence" })), false);
  await flags.rememberArchiveImport(owner, jobId, run);
  assert.equal((await flags.importedArchiveDataset(owner, jobId)).target, run.target);
  assert.equal(await flags.importedArchiveDataset(other, jobId), null);
  assert.equal((await flags.unstartedArchiveImport(owner, jobId)).night, run.night, "A receipt with no worker manifest is an import that never started");
  assert.equal(await flags.unstartedArchiveImport(other, jobId), null);
  await fs.mkdir(path.join(root, "work", jobId), { recursive: true });
  await fs.writeFile(path.join(root, "work", jobId, "microobservatory-source.json"), "{}");
  assert.equal(await flags.unstartedArchiveImport(owner, jobId), null, "The worker has this import's selection");
  await fs.rm(path.join(root, "work", jobId), { recursive: true });
  await flags.forgetArchiveImport(owner, jobId);
  assert.equal(await flags.unstartedArchiveImport(owner, jobId), null);
  assert.equal((await flags.badArchiveDatasets(owner)).size, 2, "Deleting a run must retain its flag");
  await flags.flagArchiveDataset(owner, run, false);
  assert.deepEqual([...(await flags.badArchiveDatasets(owner))], [archiveDatasetKey(next)]);
  await assert.rejects(flags.flagArchiveDataset("../other", run, true));
  await assert.rejects(flags.importedArchiveDataset(owner, "../other"));
});
}

test("older imported runs can be flagged using their manifest, without following paths outside the job", async t => {
  const root = await fs.mkdtemp(path.join(tmpdir(), "exoplanet-archive-legacy-"));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const owner = "3ac16b2d-5d61-4475-a507-bb07f62a1663", jobId = "07591728-0621-4f26-a5d0-955cefb0cb30";
  const work = path.join(root, "work"), directory = path.join(work, jobId);
  const flags = flagModule(root, work);
  await fs.mkdir(directory, { recursive: true });
  const manifest = path.join(directory, "microobservatory-source.json");
  await fs.writeFile(manifest, JSON.stringify(run));
  assert.equal(archiveDatasetKey(await flags.importedArchiveDataset(owner, jobId)), archiveDatasetKey(run));
  await fs.rm(manifest);
  const lco = { ...run, provider: "lco", dataset_scope: "123" };
  const lcoManifest = path.join(directory, "lco-source.json");
  await fs.writeFile(lcoManifest, JSON.stringify(lco));
  assert.equal(archiveDatasetKey(await flags.importedArchiveDataset(owner, jobId)), archiveDatasetKey(lco));
  await fs.rm(lcoManifest);
  const liverpool = { ...run, provider: "liverpool", dataset_scope: "PL19A22:44" };
  const liverpoolManifest = path.join(directory, "liverpool-source.json");
  await fs.writeFile(liverpoolManifest, JSON.stringify(liverpool));
  assert.equal(archiveDatasetKey(await flags.importedArchiveDataset(owner, jobId)), archiveDatasetKey(liverpool));
  await fs.rm(liverpoolManifest);
  const outside = path.join(root, "other.json");
  await fs.writeFile(outside, JSON.stringify(run));
  await fs.symlink(outside, manifest);
  assert.equal(await flags.importedArchiveDataset(owner, jobId), null);
});

test("invalid, stale and overlapping requests never reach the import worker", async () => {
  for (const body of [{ runId: "https://example.test" }, {}, { runId: 12 }]) {
    const r = route();
    assert.equal((await r.post(body)).status, 422);
    assert.equal(r.calls.length, 0);
  }
  for (const [options, message] of [[{ runs: [] }, /changed or expired/], [{ active: true }, /still opening/]]) {
    const r = route(options);
    const result = await r.post();
    assert.equal(result.status, 409);
    assert.match(result.body.error, message);
    assert.equal(r.calls.some(call => call.worker || call.sql?.startsWith("INSERT")), false);
  }
});

test("an import asked for while a deployment waits is refused before anything is recorded", async () => {
  const r = route({ updating: true }), result = await r.post();
  assert.equal(result.status, 503);
  assert.deepEqual({ ...result.body }, { error: "The site is updating. Try again in a few minutes.", updating: true });
  assert.equal(r.calls.some(call => call.sql?.startsWith("INSERT") || call.worker || call.listing || call.importOwner), false);
  assert.equal((await route({ updating: true }).get()).status, 200, "Browsing the archive is not held back");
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
  assert.equal(result.body.busy, true);
  assert.equal(full.calls.find(call => call.worker).worker.account, "owner");
  // Nothing started: no failed observation or import record stays to make the next attempt "already in your workspace".
  assert.deepEqual([...full.calls.find(call => call.sql?.startsWith("DELETE FROM jobs")).values], ["new-job-id", "owner"]);
  assert.deepEqual(full.calls.find(call => call.forgotOwner), { forgotOwner: "owner", jobId: "new-job-id" });
  assert.equal(full.calls.some(call => call.sql?.startsWith("UPDATE jobs SET state = 'failed'")), false);
});

test('a source outage returns a private availability notice without gateway errors, empty results or unrelated history checks', async () => {
  const r=route({unavailable:true}),result=await r.get();
  assert.equal(result.status,200);assert.equal(result.body.available,false);assert.equal(result.body.fetched_at,null);
  assert.match(result.body.unavailable_reason,/source directory/);assert.equal(result.body.private_field,undefined);
  assert.equal(result.headers['Cache-Control'],'private, no-store');
  assert.equal(r.calls.some(call=>call.aavsoCode||call.historyOwner||call.flagsOwner),false);
  for(const action of [()=>r.post(),()=>r.flag({runId:run.id,bad:true})])assert.equal((await action()).status,503);
  assert.equal(r.calls.some(call=>call.worker||call.sql?.startsWith('INSERT')||call.flagOwner),false);
  const empty=await route({runs:[]}).get();assert.equal(empty.status,200);assert.equal(empty.body.available,undefined);
  assert.equal((await route({signedIn:false,unavailable:true}).get()).status,401);
});


test("archive history recognizes NASA gzip prefixes and partial overlaps across changing listing IDs", async () => {
  const filename = "WASP-52261017034618.FITS";
  assert.equal(originalFrameName(`folder/MOBS_Cecilia_WASP-52_2026-10-16T20_46_18.000-0700_${"a".repeat(32)}_${filename}.gz`), filename.toLowerCase());
  const previous = [{ id: "mine", submitted: true, telescope: "Cecilia", files: [`MOBS_Cecilia_WASP-52_stamp_${"b".repeat(32)}_${filename}.gz`] }];
  const r = route({ runs: [{ ...run, science_files: [filename, "WASP-52261017034816.FITS"] }], history: previous });
  const result = await r.get();
  assert.equal(r.calls.find(call => call.historyOwner).historyOwner, "owner");
  assert.deepEqual(JSON.parse(JSON.stringify(result.body.runs[0].history)), [{ id: "mine", submitted: false, overlap: 1, sameFrames: false }]);
  assert.equal(Object.hasOwn(result.body.runs[0], "science_files"), false);
  assert.equal(archiveHistory({ ...run, science_files: [filename] }, previous)[0].sameFrames, true);
  assert.deepEqual(archiveHistory({ ...run, telescope: "Donald", science_files: [filename] }, previous), []);
  assert.deepEqual(archiveHistory({ ...run, science_files: ["different.FITS"] }, previous), []);
});

test("an import that failed before its frames were listed still marks its dataset as in the workspace after the history check", async () => {
  const night = { ...run, science_files: ["a.FITS"] };
  // No frame list was ever written for it: only its import record names the dataset.
  const r = route({ runs: [night], history: [{ id: "failed-import", submitted: false, telescope: "Cecilia", dataset: night }, { id: "inspected", submitted: false, telescope: "Cecilia", files: ["a.FITS"], dataset: night }] });
  for (const checks of [false, true]) {
    const listed = Array.from((await r.get(checks)).body.runs[0].history, item => item.id).sort();
    assert.deepEqual(listed, ["failed-import", "inspected"], checks ? "after the check" : "first listing");
  }
});

test("a repeated archive import requires confirmation even after the owner sees their history", async () => {
  const r = route({ runs: [{ ...run, science_files: ["a.FITS"] }], history: [{ id: "mine", submitted: true, telescope: "Cecilia", files: ["a.FITS"] }] });
  const result = await r.post();
  assert.equal(result.status, 409);
  assert.equal(result.body.confirmationRequired, true);
  assert.equal(result.body.history[0].id, "mine");
  assert.equal(r.calls.some(call => call.worker || call.sql?.startsWith("INSERT")), false);
  assert.equal((await r.post({ runId: run.id, confirmImport: true })).status, 202);
});

test('an AAVSO submission the list check found requires confirmation at import, without asking AAVSO again',async()=>{
  const submissions=[{id:'18915',target:'WASP-52 b',star:'WASP-52',observedAt:run.night,observerCode:'REAL',url:'https://apps.aavso.org/exosite/g/18915/'}];
  const r=route({submissions});
  await r.get();
  const asked=r.calls.length;
  let result=await r.post();assert.equal(result.status,409);assert.equal(result.body.confirmationRequired,true);
  assert.deepEqual(Array.from(result.body.matches,match=>match.id),['18915']);
  assert.equal(r.calls.slice(asked).some(call=>call.worker||call.sql?.startsWith('INSERT')||call.aavsoCode),false);
  result=await r.post({runId:run.id,confirmImport:true});assert.equal(result.status,202);
  submissions.length=0;await r.get();
  assert.equal((await r.post()).status,202,'The next list check clears a record deleted from AAVSO');
});

test('this account\'s own receipt marks a night as submitted at import before any list check',async()=>{
  const r=route({history:[{id:'mine',dataset:run,receiptId:'18915'}]});
  const result=await r.post();assert.equal(result.status,409);
  assert.deepEqual(Array.from(result.body.matches,match=>match.url),['https://apps.aavso.org/exosite/g/18915/']);
  assert.equal(result.body.error,'You already submitted an observation of this planet on this date. Import it again?');
  assert.equal(r.calls.some(call=>call.aavsoCode),false);
});

test('an import goes ahead at once while AAVSO does not answer, and the list says it could not check',async()=>{
  const r=route({aavsoError:true});
  assert.equal((await r.post()).status,202);
  assert.equal(r.calls.some(call=>call.aavsoCode),false);
  assert.match((await r.get()).body.submissionCheckError,/Could not check/);
});


test("observation history reads only owned reviews and the summary route never returns filenames", async t => {
  const root=await fs.mkdtemp(path.join(tmpdir(),"exoplanet-history-"));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const id="3ac16b2d-5d61-4475-a507-bb07f62a1663";
  const outside="94f5e121-7272-4157-bdf7-206dd2d89c26";
  for(const value of [id,outside]) {
    await fs.mkdir(path.join(root,value));
    await fs.writeFile(path.join(root,value,"observation-review.json"),JSON.stringify({frames:[{name:value+".FITS"}]}));
  }
  const calls=[];const exports={};
  const row={id,target:"WASP-2 b",telescope:"Cecilia",observed_at:"2026-10-17",state:"succeeded",submitted:true};
  const source=ts.transpileModule(readFileSync(new URL("../src/lib/observation-history.ts",import.meta.url),"utf8"),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>({"node:fs/promises":fs,"node:path":path,"@/lib/db":{query:async(sql,values)=>{
    calls.push({sql,values});return {rows:[row]};
  }}})[name],process:{env:{EXORELAY_WORK_ROOT:root}}});
  const result=await exports.observationHistory("owner");
  assert.match(calls[0].sql,/WHERE user_id = \$1/);
  assert.deepEqual(Array.from(calls[0].values),["owner"]);
  assert.deepEqual(Array.from(result[0].files),[id+".FITS"]);
  assert.equal(JSON.stringify(result).includes(outside),false);
  const names=Array.from({length:662},(_,i)=>`science-${i}.fits.fz`);
  await fs.writeFile(path.join(root,id,"observation-review.json"),JSON.stringify({frames:names.map(name=>({name}))}));
  const large=await exports.observationHistory("owner");
  assert.deepEqual(Array.from(large[0].files),names,"Large LCO imports must retain complete duplicate matching");
  const routeExports={};
  const routeSource=ts.transpileModule(readFileSync(new URL("../src/app/api/microobservatory/history/route.ts",import.meta.url),"utf8"),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  let requestedCode;
  vm.runInNewContext(routeSource,{exports:routeExports,Response,require:name=>({
    "next/server":{NextResponse:{json:(body,options={})=>({body,...options})}},
    "@/lib/session":{requireUser:async()=>({id:"owner",observerCode:"REAL"})},
    "@/lib/aavso-observations":{aavsoObservations:async code=>{requestedCode=code;return [{id:"18915",target:"WASP-52 b",url:"https://apps.aavso.org/exosite/g/18915/"}];},aavsoSearchUrl:code=>"https://apps.aavso.org/exosite/?obscode="+code},
  })[name]});
  const response=await routeExports.GET();
  assert.equal(requestedCode,"REAL");
  assert.equal(Object.hasOwn(response.body.observations[0],"files"),false);
  assert.equal(response.headers["Cache-Control"],"private, no-store");
});

const archiveNodes = tree => Array.isArray(tree) ? tree.flatMap(archiveNodes)
  : tree && typeof tree === 'object' ? [tree, ...archiveNodes(tree.props?.children)] : [];
const archiveText = tree => Array.isArray(tree) ? tree.map(archiveText).join('')
  : tree && typeof tree === 'object' ? archiveText(tree.props?.children) : typeof tree === 'string' || typeof tree === 'number' ? String(tree) : '';

test('MicroObservatory outages offer another source and recover with Check again without importing', async () => {
  const states=[],calls=[];let cursor=0,lcoChoices=0;
  const outage={available:false,runs:[],fetched_at:null,unavailable_reason:'The source image directory is offline.'};
  const jsx = archiveJsx,exports={};
  const mocks={react:{
    useState(initial){const i=cursor++;if(!(i in states))states[i]=i===0?outage:i===1?false:initial;return[states[i],value=>{states[i]=typeof value==='function'?value(states[i]):value;}];},
    useEffect(){},useMemo:fn=>fn(),useRef:initial=>({current:initial}),
  },'@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime':{jsx,jsxs:jsx},'next/link':{default:'Link'},'lucide-react':{},
    '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation':{},'@/components/lco-recent-targets':{},
    '@/lib/api-response':{readApiResponse:async response=>response.payload,apiErrorMessage:error=>error.message}};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText,
    {exports,require:name=>mocks[name] ?? lcoSessionMocks[name],AbortController,URLSearchParams,fetch:async(url,options)=>{calls.push({url,options});return{payload:{runs:[run],fetched_at:'2026-10-21T00:00:00Z'}};}});
  const render=()=>{cursor=0;return exports.MicroObservatoryBrowser({onImported(){assert.fail('Availability checks must not import');},onChooseLco(){lcoChoices++;}});};
  let tree=render();assert.match(archiveText(tree),/temporarily unavailable/);assert.match(archiveText(tree),/source image directory is offline/);
  assert.doesNotMatch(archiveText(tree),/HTTP 502|0 observations|Listing checked|Retry loading/);
  const button=label=>archiveNodes(tree).find(node=>node.type==='button'&&archiveText(node)===label);
  button('Browse LCO data').props.onClick();assert.equal(lcoChoices,1);
  assert.equal(archiveNodes(tree).find(node=>node.type==='Link').props.href,'/observations/new');
  button('Check again').props.onClick();await new Promise(resolve=>setImmediate(resolve));tree=render();
  assert.equal(calls.length,1);assert.equal(calls[0].url,'/api/microobservatory');assert.equal(calls[0].options.cache,'no-store');
  assert.match(archiveText(tree),/Choose a recent night/);assert.match(archiveText(tree),/1 observation/);
  assert.doesNotMatch(archiveText(tree),/temporarily unavailable/);
});

test('LCO full-sequence loading preserves search dates, other nights and pagination, and pins row actions', async () => {
  const query = { target: 'TrES-1', start: '2026-07-01', end: '2026-07-31', page: '0' };
  const refinedQuery = { target: 'TrES-1', start: '2026-07-21', end: '2026-07-21', request_id: '4287364',
    camera: 'sq31', filter: 'V', site: 'elp', telescope_id: '0m4a' };
  const partial = { ...run, target: 'TrES-1', night: '2026-07-21', frames: 100, incomplete: true,
    import_error: 'Full sequence not loaded.', refine_query: refinedQuery };
  const complete = { ...partial, id: 'b'.repeat(64), frames: 333, incomplete: false, import_error: null, refine_query: undefined };
  const other = { ...run, id: 'c'.repeat(64), target: 'TrES-1', night: '2026-07-20' };
  const nextQuery = { ...query, page: '1' };
  const states = [], calls = [], busy = { current: false }, listingRequest = { current: null };
  let cursor = 0;
  const jsx = archiveJsx, exports = {};
  const mocks = {
    react: { useState: initial => {
      const i = cursor++;
      if (!(i in states)) states[i] = i === 0 ? { runs: [partial, other], query, next_query: nextQuery } : initial;
      return [states[i], value => { states[i] = typeof value === 'function' ? value(states[i]) : value; }];
    }, useEffect() {}, useMemo: fn => fn(), useRef: initial => initial === false ? busy : initial === null ? listingRequest : {current:initial} },
    '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
    '@/components/lco-recent-targets': { LcoRecentTargets: 'LcoRecentTargets' },
    '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': {},
    '@/lib/api-response': { readApiResponse: async response => response.payload, apiErrorMessage: error => error.message },
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams, AbortController,
    fetch: async (url, options = {}) => { calls.push({ url, method: options.method ?? 'GET', body: options.body && JSON.parse(options.body) }); return { payload: { runs: [complete], query: refinedQuery, bad: true } }; },
  });
  const render = () => { cursor = 0; return exports.MicroObservatoryBrowser({ provider: 'lco', onImported() { assert.fail('Loading metadata must not import'); } }); };
  archiveNodes(render()).find(node => node.type === 'input' && node.props.type === 'search').props.onChange({ target: { value: query.target } });
  for (const [label, value] of [['LCO first observing night', query.start], ['LCO last observing night', query.end]]) {
    archiveNodes(render()).find(node => node.props['aria-label'] === label).props.onChange({ target: { value } });
  }
  const before = render();
  assert.match(archiveText(before), /100 frames found/);
  assert.match(archiveText(before), /Partial sequence/);
  assert.ok(!archiveNodes(before).some(node => node.props['aria-label']?.startsWith('Import TrES-1, night 2026-07-21')));
  archiveNodes(before).find(node => node.props['aria-label']?.startsWith('Load full sequence')).props.onClick();
  await new Promise(resolve => setImmediate(resolve));
  const after = render();
  assert.match(archiveText(after), /333 frames/);
  assert.doesNotMatch(archiveText(after), /frames found|Partial sequence/);
  assert.ok(archiveNodes(after).some(node => node.props['aria-label']?.startsWith('Import ')));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'GET');
  assert.equal(new URL(calls[0].url, 'https://example.test').searchParams.get('request_id'), '4287364');
  assert.equal(states[0].query, query);
  assert.equal(states[0].next_query, nextQuery);
  assert.equal(states[0].runs.length, 2);
  assert.equal(states[0].runs[1], other);
  assert.equal(states[0].runs[0].query, refinedQuery);
  for (const [label, value] of [['LCO first observing night', query.start], ['LCO last observing night', query.end]]) {
    assert.equal(archiveNodes(after).find(node => node.props['aria-label'] === label).props.value, value);
  }
  archiveNodes(after).find(node => node.props['aria-label'] === 'Mark as bad data: TrES-1, night 2026-07-21').props.onClick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls[1].method, 'PUT');
  assert.deepEqual(calls[1].body.query, refinedQuery);
  assert.ok(archiveNodes(after).some(node => node.type === 'select'), 'Multiple observing nights can still be filtered');
});

test('LCO opens a selectable recent-host list and choosing a host browses its observing nights', async () => {
  const states = [], calls = [], busy = { current: false }, listingRequest = { current: null };
  let cursor = 0;
  const query = { target: 'HAT-P-32', start: '', end: '', page: '0' };
  const jsx = archiveJsx, exports = {};
  const mocks = {
    react: { useState: initial => {
      const i = cursor++;
      if (!(i in states)) states[i] = initial;
      return [states[i], value => { states[i] = typeof value === 'function' ? value(states[i]) : value; }];
    }, useEffect() {}, useMemo: fn => fn(), useRef: initial => initial === false ? busy : initial === null ? listingRequest : {current:initial} },
    '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
    '@/components/lco-recent-targets': { LcoRecentTargets: 'LcoRecentTargets' },
    '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': {},
    '@/lib/api-response': { readApiResponse: async response => response.payload, apiErrorMessage: error => error.message },
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams, AbortController,
    fetch: async (url, options = {}) => { calls.push({ url, method: options.method ?? 'GET' }); return { payload: { runs: [run], query, fetched_at: '2026-10-21' } }; },
  });
  const render = () => { cursor = 0; return archiveNodes(exports.MicroObservatoryBrowser({ provider: 'lco', onImported() {} })); };
  const recent = render().find(node => node.type === 'LcoRecentTargets');
  assert.ok(recent);
  assert.ok(!render().some(node => node.type === 'select'), 'The host index has no empty nights dropdown');
  assert.equal(render().filter(node => node.type === 'input' && !['number', 'date'].includes(node.props.type)).length, 1, 'One search box');
  assert.equal(recent.props.query, '', 'The search box filters the host index');
  assert.equal(recent.props.disabled, false);
  recent.props.onChoose(query);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'GET');
  const params = new URL(calls[0].url, 'https://example.test').searchParams;
  assert.equal(params.get('target'), 'HAT-P-32');
  assert.equal(params.get('page'), '0');
  assert.equal(params.has('request_id'), false);
  assert.equal(states[3], 'HAT-P-32');
  assert.equal(states[4], '');
  const result = render();
  assert.ok(!result.some(node => node.type === 'select'), 'A single observing night needs no dropdown');
  assert.ok(result.find(node => node.props['aria-label']?.startsWith('Import ')));
  result.find(node => node.type === 'button' && archiveText(node) === 'Back to datasets').props.onClick();
  assert.ok(render().find(node => node.type === 'LcoRecentTargets'));
  assert.equal(states[3], '');
  assert.equal(states[4], '');
  render().find(node => node.type === 'LcoRecentTargets').props.onChoose(query);
  await new Promise(resolve => setImmediate(resolve));
  render().find(node => node.type === 'input' && node.props.type === 'search').props.onChange({ target: { value: '' } });
  assert.ok(render().find(node => node.type === 'LcoRecentTargets'));
  assert.equal(states[0], null, 'Clearing the search leaves the selected host results');
  assert.equal(states[3], '');
});

test('LCO clear and back abandon pending host, search, and full-sequence requests without reopening old results', async () => {
  for (const request of ['host', 'search', 'full sequence']) for (const action of ['clear', 'back']) {
    const states = [], refs = [], pending = [];
    let cursor = 0, refCursor = 0;
    const query = { target: 'HAT-P-32', start: '2026-10-01', end: '2026-10-20', page: '0' };
    const selected = { ...run, refine_query: { ...query, request_id: '123' } };
    const jsx = archiveJsx, exports = {};
    const mocks = {
      react: { useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = initial;
        return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
      }, useEffect() {}, useMemo: fn => fn(), useRef: initial => refs[refCursor++] ??= { current: initial } },
      '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
      '@/components/lco-recent-targets': { LcoRecentTargets: 'LcoRecentTargets' },
      '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': {},
      '@/lib/api-response': { readApiResponse: async response => response.payload, apiErrorMessage: error => error.message },
    };
    vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams, AbortController,
      fetch: (url, options) => new Promise(resolve => pending.push({ url, signal: options.signal, resolve })),
    });
    const render = () => { cursor = 0; refCursor = 0; return archiveNodes(exports.MicroObservatoryBrowser({ provider: 'lco', onImported() { assert.fail('Browsing must not import'); } })); };
    const flush = () => new Promise(resolve => setImmediate(resolve));
    if (request === 'search') {
      render().find(node => node.type === 'input' && node.props.type === 'search').props.onChange({ target: { value: query.target } });
      render().find(node => node.type === 'form').props.onSubmit({ preventDefault() {} });
    } else {
      render().find(node => node.type === 'LcoRecentTargets').props.onChoose(query);
      if (request === 'full sequence') {
        pending[0].resolve({ payload: { runs: [selected], query } });
        await flush();
        render().find(node => node.props['aria-label']?.startsWith('Load full sequence')).props.onClick();
      }
    }
    const abandoned = pending.at(-1);
    const back = render().find(node => node.type === 'button' && archiveText(node) === 'Back to datasets');
    assert.ok(back, request);
    assert.equal(back.props.disabled, false, request);
    if (action === 'back') back.props.onClick();
    else render().find(node => node.type === 'input' && node.props.type === 'search').props.onChange({ target: { value: '  ' } });
    assert.equal(abandoned.signal.aborted, true, `${request} ${action}`);
    const hosts = render().find(node => node.type === 'LcoRecentTargets');
    assert.ok(hosts, `${request} ${action}`);
    assert.equal(hosts.props.disabled, false);
    assert.equal(states[3].trim(), '');
    const preserveDates = action === 'clear' && request !== 'search';
    assert.equal(states[4], preserveDates ? query.start : '');
    assert.equal(states[5], preserveDates ? query.end : '');
    hosts.props.onChoose({ ...query, target: 'WASP-52' });
    const current = pending.at(-1);
    abandoned.resolve({ payload: { runs: [selected], query } });
    await flush();
    assert.equal(states[0], null, 'Late responses must not restore an abandoned host');
    assert.equal(render().find(node => node.type === 'section').props['aria-busy'], true, 'The new search stays busy');
    current.resolve({ payload: { runs: [run], query: { ...query, target: 'WASP-52' } } });
    await flush();
    assert.equal(states[0].query.target, 'WASP-52');
    assert.equal(states[1], false);
  }
});

test('LCO results stay usable during history checks and late history cannot overwrite a dataset flag', async () => {
  const states = [], effects = [], calls = [];
  let cursor = 0, finishHistory;
  const listing = { runs: [{ ...run, start: '2026-10-17T01:00:00Z', end: '2026-10-17T02:00:00Z' }],
    query: { target: run.target, start: '', end: '', page: '0' }, fetched_at: '2026-10-20', historyPending: true };
  const jsx = archiveJsx, exports = {};
  const mocks = {
    react: { useState: initial => {
      const index = cursor++;
      if (!(index in states)) states[index] = index === 0 ? listing : index === 1 ? false : initial;
      return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    }, useEffect: callback => effects.push(callback), useMemo: callback => callback(), useRef: () => ({ current: false }) },
    '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
    '@/components/lco-recent-targets': { LcoRecentTargets: 'LcoRecentTargets' },
    '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': {},
    '@/lib/api-response': { readApiResponse: async response => response.payload, apiErrorMessage: error => error.message },
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams, AbortController,
    fetch: async (url, options) => {
      calls.push(url);
      if (options.method === 'PUT') return { payload: { bad: true } };
      return new Promise(resolve => { finishHistory = resolve; });
    },
  });
  const render = () => { cursor = 0; return archiveNodes(exports.MicroObservatoryBrowser({ provider: 'lco', onImported() {} })); };
  const nodes = render();
  effects.splice(0).forEach(callback => callback());
  assert.equal(nodes.find(node => node.props['aria-label']?.startsWith('Import ')).props.disabled, false);
  assert.match(calls[0], /checks=1/);
  await nodes.find(node => node.props['aria-label']?.startsWith('Mark as bad data:')).props.onClick();
  const refined = { ...run, id: 'refined', history: [{ id: 'refined-history' }], submissions: [{ id: 'refined-submission' }] };
  states[0] = { ...states[0], runs: [...states[0].runs, refined] };
  finishHistory({ payload: { ...listing, runs: [{ ...listing.runs[0], badData: false, history: [{ id: 'existing' }] }] } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(states[0].historyPending, false);
  assert.equal(states[0].runs[0].badData, true);
  assert.equal(states[0].runs[0].history[0].id, 'existing');
  assert.equal(states[0].runs[1], refined, 'Late broad history must retain history from a newly loaded full sequence');
});

test('auto mode adds a dataset to the queue at once, with no import request, and takes it back out', async () => {
  for (const provider of ['microobservatory', 'lco']) {
    const states = [], busy = { current: false }, calls = [], held = new Map(), imported = [];
    let cursor = 0;
    const listing = { runs: [{ ...run, id: 'first', night: '2026-10-21' }, { ...run, id: 'second', night: '2026-10-18' }, { ...run, id: 'seen', night: '2026-10-19', history: [{ id: 'existing', overlap: 2, sameFrames: true }] }],
      query: provider === 'lco' ? { target: run.target } : undefined, fetched_at: '2026-10-20' };
    const exports = {};
    const mocks = {
      react: { useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = index === 0 ? listing : index === 1 ? false : initial;
        return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
      }, useEffect() {}, useMemo: callback => callback(), useRef: () => busy },
      '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx: archiveJsx, jsxs: archiveJsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
      '@/components/lco-recent-targets': { LcoRecentTargets: 'LcoRecentTargets' },
      '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': { ArchiveImportConfirmation: 'ImportConfirmation' },
      '@/lib/api-response': { readApiResponse: async response => response.payload, apiErrorMessage: error => error.message },
    };
    vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams,
      fetch: async (endpoint, options) => { calls.push({ endpoint, body: JSON.parse(options.body) }); return { status: 409, clone: () => ({ json: async () => ({ confirmationRequired: true, history: [], matches: [] }) }) }; } });
    const made = new Map(), queue = new Set();
    const picks = { find: (archive, id) => held.get(`${archive}:${id}`), job: (archive, id) => made.get(`${archive}:${id}`), queued: ids => ids.some(id => queue.has(id)), add: (archive, pick) => held.set(`${archive}:${pick.runId}`, { ...pick, state: 'waiting' }), remove: (archive, id) => held.delete(`${archive}:${id}`) };
    const render = () => { cursor = 0; return archiveNodes(exports.MicroObservatoryBrowser({ provider, queueing: true, picks, onImported: job => imported.push(job), onCheckout() {}, onHaveData() {} })); };
    const all = () => render().filter(node => node.type === 'button' && node.props['aria-label']?.startsWith('Import '));
    const buttons = () => ['2026-10-21', '2026-10-18', '2026-10-19'].map(night => all().find(node => node.props['aria-label'].includes(`night ${night}`)));
    const label = button => [button.props.children].flat(Infinity).filter(child => typeof child === 'string').join('');
    assert.deepEqual(buttons().map(label), ['Add to queue', 'Add to queue', 'Import again']);
    // Two picks in a row: neither waits on the server, and neither locks the other rows.
    buttons()[0].props.onClick(); buttons()[1].props.onClick();
    assert.equal(calls.length, 0);
    assert.deepEqual([...held.keys()], [`${provider}:first`, `${provider}:second`]);
    assert.deepEqual(held.get(`${provider}:first`).query, provider === 'lco' ? { target: run.target } : undefined);
    assert.deepEqual(buttons().map(button => [label(button), Boolean(button.props.disabled)]), [['Remove from queue', false], ['Remove from queue', false], ['Import again', false]]);
    assert.equal(render().filter(node => node.type === 'small' && node.props.children === 'Queued to import').length, 2);
    buttons()[0].props.onClick();
    assert.deepEqual([...held.keys()], [`${provider}:second`]);
    // A dataset already in the workspace is not queued silently: it asks first, as an ordinary import does.
    buttons()[2].props.onClick(); await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls.length, 1);
    assert.equal(held.has(`${provider}:seen`), false);
    assert.equal(render().some(node => node.type === 'ImportConfirmation'), true);
    // A dataset the queue could not import says why in its row and can be added again.
    held.set(`${provider}:first`, { state: 'failed', note: 'At least five frames are needed for a reduction.' });
    assert.ok(render().some(node => node.type === 'small' && [node.props.children].flat().join('') === 'Not imported: At least five frames are needed for a reduction.'));
    assert.equal(label(buttons()[0]), 'Add to queue');
    assert.equal(imported.length, 0);
    // Once the queue has imported a dataset, its observation is the queue entry: the row offers nothing to add
    // while that observation waits or runs, and "Import again" afterwards.
    held.delete(`${provider}:first`); held.delete(`${provider}:second`);
    made.set(`${provider}:second`, 'job-second'); queue.add('job-second'); queue.add('existing');
    assert.deepEqual(buttons().map(button => [label(button), Boolean(button.props.disabled)]), [['Add to queue', false], ['In the queue', true], ['In the queue', true]]);
    const before = calls.length;
    buttons()[1].props.onClick(); buttons()[2].props.onClick(); await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls.length, before);
    assert.equal(held.size, 0);
    queue.clear();
    assert.deepEqual(buttons().map(label), ['Add to queue', 'Import again', 'Import again']);
  }
});

test('both archive browsers show the duplicate confirmation and only an explicit continue imports again', async () => {
  for (const provider of ['microobservatory', 'lco']) {
    const states = [], busy = { current: false }, calls = [], imported = [];
    let cursor = 0;
    const workspace = [{ id: 'existing', overlap: 2, sameFrames: true }];
    const listing = { runs: [{ ...run, start: '2026-10-17T01:00:00Z', end: '2026-10-17T02:00:00Z' }],
      query: provider === 'lco' ? { target: run.target } : undefined, fetched_at: '2026-10-20' };
    const jsx = archiveJsx;
    const exports = {};
    const mocks = {
      react: { useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = index === 0 ? listing : index === 1 ? false : initial;
        return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
      }, useEffect() {}, useMemo: callback => callback(), useRef: () => busy },
      '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
      '@/components/lco-recent-targets': { LcoRecentTargets: 'LcoRecentTargets' },
    '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': { ArchiveImportConfirmation: 'ImportConfirmation' },
      '@/lib/api-response': { readApiResponse: async response => response.payload, apiErrorMessage: error => error.message },
    };
    const source = ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText;
    vm.runInNewContext(source, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams,
      fetch: async (endpoint, options) => {
        const body = JSON.parse(options.body); calls.push({ endpoint, body });
        return body.confirmImport ? { status: 202, payload: { job: { id: 'new-job' } } }
          : { status: 409, clone: () => ({ json: async () => ({ confirmationRequired: true, history: workspace, matches: [] }) }) };
      },
    });
    const render = () => { cursor = 0; return archiveNodes(exports.MicroObservatoryBrowser({ provider, onImported: job => imported.push(job), onCheckout() {}, onHaveData() {} })); };
    const clickImport = () => render().find(node => node.type === 'button' && node.props['aria-label']?.startsWith('Import ')).props.onClick();
    clickImport(); await new Promise(resolve => setImmediate(resolve));
    let modal = render().find(node => node.type === 'ImportConfirmation');
    assert.equal(modal.props.run.history[0].id, 'existing');
    assert.equal(imported.length, 0);
    modal.props.onClose(); assert.equal(render().some(node => node.type === 'ImportConfirmation'), false);
    assert.equal(calls.length, 1, 'Cancel never creates another import request');
    clickImport(); await new Promise(resolve => setImmediate(resolve));
    modal = render().find(node => node.type === 'ImportConfirmation');
    modal.props.onContinue(); await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls.at(-1).body.confirmImport, true);
    assert.equal(calls.at(-1).endpoint, provider === 'lco' ? '/api/lco' : '/api/microobservatory');
    assert.equal(imported.length, 1);
    if (provider === 'lco') assert.equal(calls.at(-1).body.query.target, run.target);
  }
});

test('reimport dialog distinguishes workspace and submitted data and links to existing observations', () => {
  const exports = {}, jsx = (type, props) => ({ type, props });
  const mocks = {
    react: { useRef: () => ({ current: null }), useId: () => 'confirm', useEffect() {} },
    '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': { default: 'Link' },
  };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/archive-import-confirmation.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, { exports, require: name => mocks[name] });
  for (const submitted of [false, true]) {
    const nodes = archiveNodes(exports.ArchiveImportConfirmation({ run: { ...run, history: [{ id: 'existing' }] },
      matches: submitted ? [{ id: 'receipt', target: run.target, observedAt: run.night, url: 'https://example.test/receipt' }] : [], onClose() {}, onContinue() {} }));
    assert.match(nodes.find(node => node.props?.id === 'confirm-description').props.children, /already in your workspace|also in your workspace/);
    if (submitted) assert.match(nodes.find(node => node.props?.id === 'confirm-description').props.children, /already submitted/);
    assert.ok(nodes.some(node => node.props?.href === '/observations/existing'));
    assert.ok(nodes.some(node => node.type === 'button' && node.props.children === 'Import again'));
  }
  for (const checkError of ['Could not verify alternate target names against NASA.', 'Could not check your current AAVSO submissions.']) {
    const nodes = archiveNodes(exports.ArchiveImportConfirmation({ run: { ...run, history: [] }, matches: [], checkError, onClose() {}, onContinue() {} }));
    assert.equal(nodes.find(node => node.props?.id === 'confirm-title').props.children, 'Submission check incomplete');
    assert.ok(nodes.find(node => node.props?.id === 'confirm-description').props.children.startsWith(checkError));
    assert.ok(nodes.some(node => node.type === 'button' && node.props.children === 'Import anyway'));
  }
});

test('direct LCO dataset import and flag keep the per-run query when no host is selected', async () => {
  const states=[],calls=[],refs=[];let cursor=0,refCursor=0;
  const search={target:'TOI6333',start:'2026-07-21',end:'2026-07-21',request_id:'123',camera:'sq31',filter:'V',site:'elp',telescope_id:'0m4a'};
  const selected={...run,provider:'lco',query:search};
  const jsx = archiveJsx,exports={};
  const mocks={react:{
    useState(initial){const i=cursor++;if(!(i in states))states[i]=initial;return[states[i],value=>{states[i]=typeof value==='function'?value(states[i]):value;}];},
    useEffect(){},useMemo:fn=>fn(),useRef:initial=>refs[refCursor++]??={current:initial},
  },'@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{},'next/link':{default:'Link'},
    '@/components/lco-recent-targets':{LcoRecentTargets:'LcoRecentTargets'},'@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation':{},
    '@/lib/api-response':{readApiResponse:async response=>response.payload,apiErrorMessage:error=>error.message}};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText,
    {exports,require:name=>mocks[name] ?? lcoSessionMocks[name],URLSearchParams,AbortController,fetch:async(url,options)=>{
      calls.push({url,method:options.method,body:JSON.parse(options.body)});
      return{payload:options.method==='PUT'?{bad:true}:{job:{id:'fixture'}},status:200};
    }});
  let imported=0;
  const render=()=>{cursor=0;refCursor=0;return archiveNodes(exports.MicroObservatoryBrowser({provider:'lco',onImported(){imported++;}})).find(node=>node.type==='LcoRecentTargets');};
  render().props.onImport(selected);await new Promise(resolve=>setImmediate(resolve));
  assert.equal(imported,1);assert.deepEqual(calls[0].body.query,search);
  assert.equal(calls[0].url,'/api/lco');assert.equal(calls[0].method,'POST');
  assert.equal(await render().props.onFlag(selected),true);
  assert.equal(calls[1].url,'/api/lco/flags');assert.equal(calls[1].method,'PUT');
  assert.deepEqual(calls[1].body.query,search);assert.equal(calls[1].body.runId,selected.id);
});

test('nightly LCO datasets retain constituent request flags and undo only that account dataset', async t => {
  const root=await fs.mkdtemp(path.join(tmpdir(),'exoplanet-night-flags-'));t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const flags=flagModule(root),owner='3ac16b2d-5d61-4475-a507-bb07f62a1663';
  const nightly={...run,provider:'lco',dataset_scope:'night',request_ids:['123','124']};
  await flags.flagArchiveDataset(owner,{...nightly,dataset_scope:'123'},true);
  await flags.flagArchiveDataset(owner,{...nightly,night:'2026-10-19',dataset_scope:'123'},true);
  assert.equal(flags.isBadArchiveDataset(nightly,await flags.badArchiveDatasets(owner)),true);
  assert.equal(flags.isBadArchiveDataset(nightly,await flags.badArchiveDatasets('94f5e121-7272-4157-bdf7-206dd2d89c26')),false);
  await flags.flagArchiveDataset(owner,nightly,false);
  const remaining=await flags.badArchiveDatasets(owner);
  assert.equal(flags.isBadArchiveDataset(nightly,remaining),false);
  assert.equal(remaining.size,1);
});
