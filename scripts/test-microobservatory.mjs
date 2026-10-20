import test from "node:test";
import assert from "node:assert/strict";
import { jobStatusLabel } from "../src/lib/jobs.ts";
import { readFileSync } from "node:fs";
import * as fs from "node:fs/promises";
import * as path from "node:path";
import { tmpdir } from "node:os";
import vm from "node:vm";
import ts from "typescript";
import { matchingAavsoObservations } from "../src/lib/aavso-observations.ts";
import { archiveHistory, originalFrameName } from "../src/lib/microobservatory.ts";

const run = { id: "a".repeat(64), target: "WASP-52", night: "2026-10-17", telescope: "Cecilia", frames: 78, darks: 2 };
function route({ signedIn = true, origin = true, active = false, workerError = false, runs = [run], history = [], submissions = [], aavsoError = false } = {}) {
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
    "@/lib/observation-history": { observationHistory: async userId => { calls.push({ historyOwner: userId }); return history; } },
    "@/lib/microobservatory": { archiveHistory },
    "@/lib/aavso-observations": { matchingAavsoObservations, aavsoObservations: async code => { calls.push({aavsoCode:code}); if(aavsoError)throw Error("Offline"); return submissions; } },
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

test("a repeated archive import remains allowed after the owner sees their history", async () => {
  const r = route({ history: [{ id: "mine", submitted: true, telescope: "Cecilia", files: ["a.FITS"] }] });
  assert.equal((await r.post()).status, 202);
});

test('current AAVSO matches require confirmation before any job is created',async()=>{
  const submissions=[{id:'18915',target:'WASP-52 b',star:'WASP-52',observedAt:run.night,observerCode:'REAL',url:'https://apps.aavso.org/exosite/g/18915/'}];
  const r=route({submissions});
  let result=await r.post();assert.equal(result.status,409);assert.equal(result.body.confirmationRequired,true);
  assert.equal(r.calls.some(call=>call.worker||call.sql?.startsWith('INSERT')),false);
  assert.ok(r.calls.some(call=>call.aavsoCode==='REAL'));
  result=await r.post({runId:run.id,confirmImport:true});assert.equal(result.status,202);
  const fresh=route({submissions});await fresh.get();submissions.length=0;
  assert.equal((await fresh.post()).status,202,'Deleting the AAVSO record must clear the duplicate warning');
});

test('an unavailable AAVSO check is explicit and importing can continue with confirmation',async()=>{
  const r=route({aavsoError:true});
  const result=await r.post();assert.equal(result.status,409);assert.equal(result.body.confirmationRequired,true);
  assert.equal(result.body.matches.length,0);assert.equal(r.calls.some(call=>call.worker),false);
  assert.equal((await r.post({runId:run.id,confirmImport:true})).status,202);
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
