import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
function route(name, { owned = true, signedIn = true, origin = true, state = "ready", execution = null, workerError = null, workerReply = null, index = "0", aid = "calibrate" } = {}) {
  const calls = []; const exports = {};
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => ({ body, ...options }) } },
    "@/lib/session": { assertSameOrigin: () => { if (!origin) throw new Response("Wrong origin", {status:403}); }, requireUser: async () => { if (!signedIn) throw new Response("Sign in", {status:401}); return {id:"owner",observerCode:"REAL"}; } },
    "@/lib/account-astrometry": { getAccountAstrometryKey: async () => null },
    "@/lib/jobs": { serializeJob: row => row },
    "@/lib/db": { query: async (sql, values) => { calls.push({sql,values}); return {rows:owned ? [{id,state,execution,source_name:"report.txt"}] : []}; } },
    "@/lib/reference-aids": { catalogHost: value => / [b-z]$/.test(value) },
    "@/lib/archive-flags": { archiveDatasetKey: () => "", unstartedArchiveImport: async () => null },
    "@/lib/worker": Object.fromEntries(["referenceAid", "workerAction", "startWorkerJob", "createWorkerJob", "workerFramePreparation", "getWorkerFrame", "getWorkerReview", "saveWorkerExclusions"].map(name => [name, async (...args) => { calls.push({worker:args}); if (workerError) throw workerError; if (name === "getWorkerFrame") return Response.json({ pixels: "fixture" }); return workerReply ?? {state:"queued",progress:19,message:"Queued"}; }])),
  };
  const source = ts.transpileModule(readFileSync(new URL(`../src/app/api/jobs/[id]/${name}/route.ts`, import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, URL, console: { error() {} } });
  return {call: (method, body, search="") => exports[method](new Request(`https://example.test/api/jobs/${id}/${name}${search}`, {method,...(["POST", "PATCH"].includes(method) ? {body:JSON.stringify(body)} : {})}), {params:Promise.resolve({id, index, aid})}),calls};
}

test('exporting a review for local transfer disables server preparation without changing ownership checks', async () => {
  const source=route('review');
  const response=await source.call('GET',null,'?prepare=false');
  assert.equal(response.headers['Cache-Control'],'private, no-store');
  assert.deepEqual(Array.from(source.calls.find(call=>call.worker).worker),[id,false]);
  assert.equal((await route('review',{owned:false}).call('GET',null,'?prepare=false')).status,404);
});

test('target checks validate coordinates and retain account and execution boundaries', async () => {
  const body = { reference_file: 'reference.fits.fz', revision: 'a'.repeat(64), calibrated: false, target: [1112, 1209] };
  const accepted = route('selection/[aid]', { aid: 'target-check' });
  const response = await accepted.call('POST', body);
  assert.equal(response.headers['Cache-Control'], 'private, no-store');
  assert.deepEqual(JSON.parse(JSON.stringify(accepted.calls.find(call => call.worker).worker)), [id, 'target-check', 'POST', body]);
  for (const [options, status] of [[{ owned:false },404], [{ signedIn:false },401], [{ origin:false },403],
    [{ execution:{ kind:'local' } },409], [{ state:'running' },409]]) {
    const rejected = route('selection/[aid]', { aid:'target-check', ...options });
    assert.equal((await rejected.call('POST', body)).status, status);
    assert.equal(rejected.calls.some(call => call.worker), false);
  }
  for (const target of [[-1, 10], [1.1, 2], [null, 3], [2], 'target']) {
    const rejected = route('selection/[aid]', { aid:'target-check' });
    assert.equal((await rejected.call('POST', { ...body, target })).status, 422);
    assert.equal(rejected.calls.some(call => call.worker), false);
  }
  assert.equal((await route('selection/[aid]', { aid:'target-check' }).call('GET', null)).status, 404);
  const busy = route('selection/[aid]', { aid:'target-check', workerReply:{ retry:true } });
  const waiting = await busy.call('POST', body);
  assert.equal(waiting.status, 409);
  assert.equal(waiting.body.retry, true);
});
test("scientific endpoints enforce sign-in and account ownership before worker access", async () => {
  for (const [name,method] of [["diagnostics","POST"],["refit","POST"],["report","GET"],["transit-model","GET"],["review/preparation","GET"],["review/preparation","POST"]]) {
    for (const [options,status] of [[{signedIn:false},401],[{owned:false},404]]) {
      const r=route(name,options); assert.equal((await r.call(method,{})).status,status);
      assert.equal(r.calls.some(c=>c.worker),false);
      if (options.owned === false) assert.deepEqual(Array.from(r.calls[0].values),[id,"owner"]);
    }
  }
});

test("browser-owned observations cannot start server comparison analysis or EXOTIC", async () => {
  for (const name of ["diagnostics","selection/[aid]","run","refit"]) {
    const r=route(name,{execution:{kind:"local",runtime:"browser"}});
    assert.equal((await r.call("POST",{selection:{},settings:{}})).status,409);
    assert.equal(r.calls.some(call=>call.worker),false);
  }
});
test("diagnostic status accepts long selections in POST bodies without starting a check", async () => {
  const r=route("diagnostics"); const body={excluded_frames:Array.from({length:600},(_,i)=>`${i}/`+"x".repeat(200))};
  assert.equal((await r.call("POST",body,"?status=true")).body.state,"queued");
  const call=r.calls.find(c=>c.worker).worker;
  assert.equal(call[1],"diagnostics/status"); assert.equal(call[2],"POST"); assert.equal(call[3].excluded_frames.length,600);
});
test("large LCO observations can save more than 600 exclusions while payloads stay bounded", async () => {
  const body = { revision: "a".repeat(64), excluded_frames: Array.from({ length: 662 }, (_, i) => `science/${i}.fits.fz`) };
  const accepted = route("review");
  assert.equal((await accepted.call("PATCH", body)).body.state, "queued");
  assert.equal(accepted.calls.find(call => call.worker).worker[1].excluded_frames.length, 662);
  for (const [options, status] of [[{owned:false},404], [{signedIn:false},401], [{origin:false},403]]) {
    const blocked = route("review", options);
    assert.equal((await blocked.call("PATCH", body)).status, status);
    assert.equal(blocked.calls.some(call => call.worker), false);
  }
  const oversized = route("review");
  assert.equal((await oversized.call("PATCH", { ...body, excluded_frames: Array(10001).fill("a.fits") })).status, 400);
  assert.equal(oversized.calls.some(call => call.worker), false);
});
test("refit uses the verified account code and rejects unsafe origin or non-ready jobs", async () => {
  const r=route("refit"); assert.equal((await r.call("POST",{observer_code:"FAKE",settings:{revision:"a".repeat(64)}})).status,202);
  assert.equal(r.calls.find(c=>c.worker).worker[3].observer_code,"REAL");
  for(const [options,status] of [[{origin:false},403],[{state:"running"},409]]) {
    const blocked=route("refit",options); assert.equal((await blocked.call("POST",{})).status,status); assert.equal(blocked.calls.some(c=>c.worker),false);
  }
});

test("image validation identifies the rejected field without blaming an absent API key", async () => {
  const valid={reference_file:"frame.fits", revision:"a".repeat(64), calibrated:true};
  for (const [change,message] of [[{revision:"stale"},"Invalid reference image"], [{calibrated:null},"Invalid calibration choice"], [{api_key:"bad"},"Invalid Astrometry.net API key format"]]) {
    const r=route("selection/[aid]"); const result=await r.call("POST",{...valid,...change});
    assert.equal(result.status,422); assert.ok(result.body.error.startsWith(message));
    if (!change.api_key) assert.equal(result.body.error.includes("API key"),false);
  }
});

test("run and retry errors preserve validation but hide raw service failures", async () => {
  for (const [name, state, message] of [["run", "ready", "Could not start EXOTIC. Try again."], ["retry", "failed", "Could not retry this observation. Try again."]]) {
    const failure = route(name, { state, workerError: new TypeError("fetch failed") });
    const result = await failure.call("POST", { selection: {} });
    assert.equal(result.status, 502);
    assert.equal(result.body.error, message);
    const validation = route(name, { state, workerError: new Response("Exposure timing is missing.", { status: 422 }) });
    const rejected = await validation.call("POST", { selection: {} });
    assert.equal(rejected.status, 422);
    assert.equal(rejected.body.error, "Exposure timing is missing.");
  }
});

test('frame preparation status and retry preserve revision and require a safe retry origin', async () => {
  const search='?revision='+ 'a'.repeat(64);
  const status=route('review/preparation'); await status.call('GET',null,search);
  assert.deepEqual(Array.from(status.calls.find(call=>call.worker).worker),[id,'a'.repeat(64),false]);
  const retry=route('review/preparation'); await retry.call('POST',null,search);
  assert.deepEqual(Array.from(retry.calls.find(call=>call.worker).worker),[id,'a'.repeat(64),true]);
  const blocked=route('review/preparation',{origin:false});
  assert.equal((await blocked.call('POST',null,search)).status,403);
  const stale=route('review/preparation'); assert.equal((await stale.call('GET',null,'?revision=stale')).status,422);
  assert.equal(stale.calls.some(call=>call.worker),false);
});

test("frame resolutions remain private, validated and scoped to the signed-in owner", async () => {
  for (const [options, status] of [[{signedIn:false},401], [{owned:false},404]]) {
    const r = route("frames/[index]", options);
    assert.equal((await r.call("GET", null, "?resolution=preview")).status, status);
    assert.equal(r.calls.some(call => call.worker), false);
  }
  const invalid = route("frames/[index]");
  assert.equal((await invalid.call("GET", null, "?resolution=bad")).status, 422);
  assert.equal(invalid.calls.some(call => call.worker), false);
  for (const resolution of ["preview", "full"]) {
    const r = route("frames/[index]");
    const response = await r.call("GET", null, `?view=calibrated&resolution=${resolution}`);
    assert.equal(response.headers.get("cache-control"), "private, no-store");
    assert.deepEqual(Array.from(r.calls.find(call => call.worker).worker), [id, 0, "calibrated", resolution, "float64"]);
    assert.deepEqual(await response.json(), {pixels:"fixture"});
  }
});

test('lossless full-detail transport is opt-in and unsupported formats never reach the worker', async () => {
  const valid = route('frames/[index]');
  assert.equal((await valid.call('GET', null, '?pixel_encoding=lossless')).status, 200);
  assert.deepEqual(Array.from(valid.calls.find(call => call.worker).worker), [id, 0, 'uploaded', 'full', 'lossless']);
  const invalid = route('frames/[index]');
  assert.equal((await invalid.call('GET', null, '?pixel_encoding=uint8')).status, 422);
  assert.equal(invalid.calls.some(call => call.worker), false);
});

test('large LCO sequences can preview frames after index 999',async()=>{
  for(const index of ['999','1000','1688','999999']) {
    const r=route('frames/[index]',{index});
    assert.equal((await r.call('GET',null,'?view=calibrated&resolution=full')).status,200);
    assert.deepEqual(Array.from(r.calls.find(call=>call.worker).worker),[id,Number(index),'calibrated','full','float64']);
  }
  for(const index of ['-1','1.2','1e3','1000000','NaN']) {
    const r=route('frames/[index]',{index});
    assert.equal((await r.call('GET')).status,404);
    assert.equal(r.calls.some(call=>call.worker),false);
  }
});


test('transit comparison refresh and local-result requests remain private and owner-scoped',async()=>{
  const r=route('transit-model');const result=await r.call('GET',null,'?planet_name=TRES-3%20b&refresh=true&catalog=false');
  assert.equal(result.headers['Cache-Control'],'private, no-store');
  const request=r.calls.find(call=>call.worker).worker;
  assert.equal(request[1],'transit-model');assert.equal(request[2],'GET');
  assert.deepEqual(JSON.parse(JSON.stringify(request[3])),{planet_name:'TRES-3 b',refresh:true,catalog:false});
});
