import { ArchiveTiming } from "../src/lib/archive-timing.ts";
import { archiveJsx, lcoSessionMocks } from "./fixtures/lco-session-ui.mjs";
import { lcoSessions } from "../src/lib/lco-sessions.ts";
import { archiveTiming } from "../src/lib/archive-candidates.ts";
import { archivePriority } from "../src/lib/microobservatory.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { lcoQuery } from "../src/lib/lco.ts";
import { archiveDatasetKey, archiveDatasetFlagKeys } from "../src/lib/archive-flags.ts";
import { archiveHistory } from "../src/lib/microobservatory.ts";
import { matchingAavsoObservations } from "../src/lib/aavso-observations.ts";
import { jobStatusLabel } from "../src/lib/jobs.ts";

const search = { target: "HAT-P-32", start: "2020-11-13", end: "2020-11-13" };
const run = { id: "a".repeat(64), provider: "lco", dataset_scope: "123", target: "HAT-P-32", night: "2020-11-13", telescope: "LCO ELP 0m4a", site: "elp", camera: "kb92", exposure: 20, filter: "V", frames: 120, darks: 0, calibrated: true, status: "confirmed", science_files: ["a.fits.fz"] };
function routes({ signedIn = true, origin = true, active = false, bad = false, runs = [run], truncated = false, submissions = [], history = [], workerError = false, receiptError = null, submissionError = false, profiles = {}, known = new Map() } = {}) {
  const calls = [];
  const mocks = {
    "@/lib/archive-timing": { ArchiveTiming },
    "node:fs/promises": {},
    "node:path": {},
    "node:crypto": { randomUUID: () => "new-job" },
    "@/lib/archive-candidates": { archiveTiming },
    "@/lib/auto-import-check": { autoImportCheck: async selected => {
      calls.push({ checked: selected.target });
      return Response.json({ review: true }, { status: 409 });
    } },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: 200, ...options }) } },
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    "@/lib/session": { requireUser: async () => { if (!signedIn) throw new Response("Sign in", { status: 401 }); return { id: "owner", observerCode: "REAL" }; },
      assertSameOrigin: () => { if (!origin) throw new Response("Wrong origin", { status: 403 }); } },
    "@/lib/lco": { lcoQuery },
    "@/lib/planet-identity": { planetIdentities: async () => [] },
    "@/lib/jobs": { serializeJob: job => job },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: sql.startsWith("SELECT id") ? active ? Array.from({ length: 10 }, (_, i) => ({ id: String(i) })) : [] : [{ id: "new-job" }] }; } },
    "@/lib/worker": { browseRecentLco: async (refresh, filters) => { calls.push({ recent: true, refresh, filters }); return { targets: [], runs, fetched_at: "2026-10-21" }; }, browseLco: async (query, cached = false, refresh = false) => { calls.push({ search: query, cached, refresh }); return { runs, query, truncated, fetched_at: "2026-10-20", source_url: "https://archive.lco.global/" }; },
      createWorkerJob: async input => { calls.push({ worker: input }); if (workerError) throw new Response("LCO unavailable", { status: 502 }); } },
    "@/lib/observation-history": { observationHistory: async owner => { calls.push({ historyOwner: owner }); return history; },
      archiveImportHistory: async owner => { calls.push({ historyOwner: owner }); const result=new Map(); for(const item of history.filter(item=>item.dataset)) { const datasetKey=archiveDatasetKey(item.dataset); for(const key of archiveDatasetFlagKeys(item.dataset)) result.set(key,[...result.get(key)??[],{id:item.id,submitted:false,overlap:0,sameFrames:false,datasetKey,receiptId:item.submitted?item.receiptId:undefined}]); } return result; } },
    "@/lib/microobservatory": { archiveHistory, archivePriority },
    "@/lib/archive-submission-matches": { archiveSubmissionMatches: async (run, records) => ({ matches: matchingAavsoObservations(run, records), error: null }) },
    "@/lib/aavso-observations": { recentAavsoObservations: () => undefined, aavsoObservations: async code => { calls.push({ observer: code }); if (submissionError) throw Error("Unavailable"); return submissions; }, matchingAavsoObservations,
      sameInstrumentObservations: async (run, records, aliases) => { if (profiles === "unavailable") throw Error("Unavailable");
        return matchingAavsoObservations(run, records, aliases).filter(record => `${profiles[record.id] ?? ""} `.toLowerCase().startsWith(`${run.telescope} ${run.camera} `.toLowerCase())); } },
    "@/lib/archive-flags": { knownSubmittedDatasets: async () => known, rememberSubmittedDatasets: async (owner, results) => { for (const [key, records] of results) { if (records.length) known.set(key, records); else known.delete(key); } },  archiveDatasetKey, archiveDatasetFlagKeys, isBadArchiveDataset: (run, bad) => bad.has("key"), badArchiveDatasets: async owner => { calls.push({ flagsOwner: owner }); return new Set(bad ? ["key", ...runs.map(archiveDatasetKey)] : []); },
      rememberArchiveImport: async (owner, jobId, run) => { calls.push({ receiptOwner: owner, jobId, run }); if (receiptError) throw receiptError; },
      flagArchiveDataset: async (owner, run, bad) => calls.push({ flagOwner: owner, run, bad }) },
  };
  const load = file => {
    const exports = {};
    vm.runInNewContext(ts.transpileModule(readFileSync(new URL(file, import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
      { exports, require: name => mocks[name] ?? lcoSessionMocks[name], Response, URL, URLSearchParams, process: { env: {} } });
    return exports;
  };
  mocks["@/lib/archive-submission-matches"] = load("../src/lib/archive-submission-matches.ts");
  const route = load("../src/app/api/lco/route.ts"), flags = load("../src/app/api/lco/flags/route.ts"), recent = load("../src/app/api/lco/recent/route.ts");
  return { calls, recent: (refresh = false, ids, filters = {}) => recent.GET(new Request("https://example.test/api/lco/recent?" + new URLSearchParams({ ...filters, ...(refresh ? { refresh: "true" } : {}), ...(ids ? { checks: "1", ids: ids.join(",") } : {}) }))),
    get: (query = search, checks = true, live = false) => route.GET(new Request(`https://example.test/api/lco?${new URLSearchParams({ ...query, ...(checks ? { checks: "1" } : {}), ...(live ? {live:"1"} : {}) })}`)),
    post: (body = { runId: run.id, query: search }) => route.POST(new Request("https://example.test/api/lco", { method: "POST", body: JSON.stringify(body) })),
    flag: body => flags.PUT(new Request("https://example.test/api/lco/flags", { method: "PUT", body: JSON.stringify(body) })) };
}

test("an unwritable LCO import receipt reports the save failure without queuing missing inputs", async () => {
  const r = routes({ receiptError: Object.assign(new Error("private filesystem path"), { code: "EACCES" }) });
  const response = await r.post();
  assert.equal(response.status, 503);
  assert.equal(response.body.error, "Could not save this import. Contact support.");
  assert.equal(r.calls.some(call => call.worker), false);
  assert.equal(r.calls.find(call => call.sql?.startsWith("UPDATE jobs")).values[1], response.body.error);
  assert.doesNotMatch(JSON.stringify(response.body), /private filesystem path/);
});

test("LCO search dates are valid and cannot be used to request arbitrary URLs", () => {
  assert.deepEqual(lcoQuery(search), search);
  for (const target of ["", "../private", "https://evil.test", "x", "a".repeat(81)]) assert.throws(() => lcoQuery({ ...search, target }));
  for (const dates of [{ start: "2026-02-30" }, { start: "2026-10-20", end: "2026-10-10" }, { end: "9999-12-31" }]) assert.throws(() => lcoQuery({ ...search, ...dates }));
});

test("recent LCO browsing requires a signed-in account, and no separate unlock, before querying the archive", async () => {
  for (const options of [{ signedIn: false }, {}]) {
    const r = routes(options);
    const result = await r.recent();
    assert.equal(result.status, options.signedIn === false ? 401 : 200);
    assert.equal(r.calls.filter(call => call.recent).length, options.signedIn === false ? 0 : 1);
    if (result.status === 200) assert.equal(result.headers["Cache-Control"], "private, no-store");
  }
});

test("explicit host refresh reaches the worker without bypassing access", async () => {
  const unlocked = routes();
  assert.equal((await unlocked.recent(true)).status, 200);
  assert.equal(unlocked.calls.find(call => call.recent).refresh, true);
  const signedOut = routes({ signedIn: false });
  assert.equal((await signedOut.recent(true)).status, 401);
  assert.equal(signedOut.calls.length, 0);
});

test("indexed datasets carry personal flags without leaking files or affecting other accounts", async () => {
  const r = routes({ bad: true });
  const listing = (await r.recent()).body;
  assert.equal(listing.runs[0].badData, true);
  assert.equal(listing.selectable_datasets, 0);
  assert.equal("science_files" in listing.runs[0], false);
  const other = (await routes().recent()).body;
  assert.equal(other.runs[0].badData, false);
  assert.equal(other.selectable_datasets, 1);
});

test("refined LCO request stays pinned through browsing, flags and import", async () => {
  const scoped = { ...search, request_id: "123", camera: "kb92", filter: "V", site: "elp", telescope_id: "0m4a" };
  assert.deepEqual(lcoQuery(scoped), scoped);
  assert.equal(lcoQuery({ ...scoped, filter: 'gp*diffuser' }).filter, 'gp*diffuser');
  for (const request_id of ["", "0", "-1", "1&limit=9999", "1".repeat(16), 123, null]) {
    assert.throws(() => lcoQuery({ ...search, request_id }));
  }
  for (const key of ["camera", "filter", "site", "telescope_id"]) {
    for (const value of ["", "../private", "x&limit=9999", "a".repeat(41), 123, null]) {
      assert.throws(() => lcoQuery({ ...scoped, [key]: value }));
    }
  }
  const r = routes();
  const result = await r.get(scoped);
  assert.equal(result.status, 200);
  assert.deepEqual(result.body.query, scoped);
  assert.equal((await r.flag({ runId: run.id, query: scoped, bad: false })).status, 200);
  assert.equal((await r.post({ runId: run.id, query: scoped })).status, 202);
  assert.ok(r.calls.filter(call => call.search).every(call => JSON.stringify(call.search) === JSON.stringify(scoped)));
  assert.deepEqual(r.calls.find(call => call.worker).worker.lcoQuery, scoped);
});

test("LCO listing, imports and flags require the signed-in account and same-origin writes", async () => {
  for (const action of [r => r.get(), r => r.post(), r => r.flag({ runId: run.id, query: search, bad: true })]) {
    const r = routes({ signedIn: false }); assert.equal((await action(r)).status, 401); assert.equal(r.calls.length, 0);
  }
  for (const action of [r => r.post(), r => r.flag({ runId: run.id, query: search, bad: true })]) {
    const r = routes({ origin: false }); assert.equal((await action(r)).status, 403); assert.equal(r.calls.length, 0);
  }
});

test("LCO browsing exposes only personal history/flags and no private frame filenames", async () => {
  const r = routes({ bad: true }); const result = await r.get();
  assert.equal(result.status, 200); assert.equal(result.body.runs[0].badData, true);
  assert.equal(Object.hasOwn(result.body.runs[0], "science_files"), false);
  assert.equal(result.headers["Cache-Control"], "private, no-store");
  assert.ok(r.calls.some(c => c.historyOwner === "owner")); assert.ok(r.calls.some(c => c.flagsOwner === "owner"));
});

test("initial LCO results include local receipts without waiting for AAVSO", async () => {
  const r = routes({ bad: true });
  const result = await r.get({ ...search, page: "0" }, false);
  assert.equal(result.status, 200);
  assert.equal(result.body.historyPending, true);
  assert.equal(result.body.runs[0].badData, true);
  assert.equal(Object.hasOwn(result.body.runs[0], "science_files"), false);
  assert.equal(r.calls.some(call => call.observer), false);
  assert.equal(r.calls.find(call => call.search).search.page, "0");
  for (const page of ["-1", "00", "1000", "1&limit=9999", 1, null]) assert.throws(() => lcoQuery({ ...search, page }));
});

test("an LCO import that failed before its frames were listed still marks its dataset as in the workspace after the history check", async () => {
  for (const checks of [false, true]) {
    const listing = (await routes({ history: [{ id: "failed-import", submitted: false, dataset: run }] }).get(search, checks)).body;
    assert.deepEqual(Array.from(listing.runs[0].history, item => item.id), ["failed-import"], checks ? "after the check" : "first listing");
  }
});

test("direct LCO results preserve candidate dispositions before and after history checks", async () => {
  const candidates = [
    { ...run, target: "TOI-7094.01", host: "TOI-7094", status: "candidate" },
    { ...run, id: "b".repeat(64), target: "TOI-2025.01", host: "TOI-2025", status: "confirmed" },
  ];
  for (const checks of [false, true]) {
    const listing = (await routes({ runs: candidates }).get(search, checks)).body;
    assert.equal(listing.runs[0].status, "candidate");
    assert.equal(listing.runs[1].status, "confirmed");
    assert.equal(listing.runs[0].target, "TOI-7094.01");
    assert.equal("science_files" in listing.runs[0], false);
  }
});

test("LCO import pins the server-selected run/query and owner, and keeps a receipt before starting work", async () => {
  const r = routes();
  assert.equal((await r.post({ runId: run.id, query: search, owner: "other", url: "https://evil.test" })).status, 202);
  const input = r.calls.find(c => c.worker).worker;
  assert.equal(input.lcoRun, run.id); assert.equal(input.lcoQuery.target, search.target); assert.equal(input.inspectOnly, true);
  assert.equal(input.observerCode, "REAL"); assert.equal(Object.hasOwn(input, "url"), false);
  const insert = r.calls.find(c => c.sql?.startsWith("INSERT")); assert.equal(insert.values[1], "owner"); assert.match(insert.values[2], /^LCO-/);
  assert.ok(r.calls.findIndex(c => c.receiptOwner === "owner") < r.calls.findIndex(c => c.worker));
  assert.equal(jobStatusLabel({ state: "running", progress: 3, sourceName: insert.values[2] }), "importing");
});
test("a complete LCO sequence above 599 frames creates one import for the whole sequence", async () => {
  const large = { ...run, frames: 786 };
  const r = routes({ runs: [large] });
  assert.equal((await r.post()).status, 202);
  assert.equal(r.calls.filter(call => call.worker).length, 1);
  assert.equal(r.calls.find(call => call.receiptOwner).run.frames, 786);
  assert.equal(r.calls.find(call => call.worker).worker.lcoRun, large.id);
});

test("bad flags, incomplete runs, stale IDs and overlapping imports never create a worker job", async () => {
  for (const options of [{ bad: true }, { active: true }, { runs: [] }, { runs: [{ ...run, import_error: "Sequence incomplete" }] }]) {
    const r = routes(options); assert.ok((await r.post({ runId: run.id, query: search, confirmImport: true })).status >= 400);
    assert.equal(r.calls.some(c => c.worker || c.sql?.startsWith("INSERT")), false);
  }
});

test("an unfinished LCO recheck requests a retry without claiming the sequence changed", async () => {
  for (const truncated of [true, false]) {
    for (const action of [r => r.post(), r => r.flag({ runId: run.id, query: search, bad: true })]) {
      const r = routes({ runs: [], truncated });
      const result = await action(r);
      assert.equal(result.status, truncated ? 503 : 409);
      assert.match(result.body.error, truncated ? /complete sequence.*retry/i : /sequence changed/i);
      assert.equal(r.calls.some(c => c.worker || c.flagOwner || c.sql?.startsWith("INSERT")), false);
    }
  }
});

test("an LCO import knows this account's own submission from its receipt, without asking AAVSO", async () => {
  const withTime = { ...run, start: "2020-11-14T05:00:00Z", end: "2020-11-14T08:00:00Z" };
  const s = routes({ runs: [withTime], history:[{id:"owned",dataset:withTime,submitted:true,receiptId:"1"}], submissions: [{ id: "1", target: "HAT-P-32 b", star: "HAT-P-32", observedAt: "2020-11-14", observerCode: "REAL" }] });
  const result = await s.post(); assert.equal(result.status, 409); assert.equal(result.body.confirmationRequired, true);
  assert.deepEqual(Array.from(result.body.matches, match => [match.id, match.url]), [["1", "https://apps.aavso.org/exosite/g/1/"]]);
  assert.equal(result.body.error, "You already submitted a reduction of this dataset. Import again?");
  assert.equal(s.calls.some(c => c.worker), false);
  assert.equal((await s.post({ runId: run.id, query: search, confirmImport: true })).status, 202);
  assert.equal(s.calls.some(c => c.observer), false, "Importing never waits on AAVSO");
});

test("an LCO import goes ahead at once while AAVSO does not answer", async () => {
  const s = routes({ submissionError: true });
  assert.equal((await s.post()).status, 202);
  assert.equal(s.calls.some(c => c.observer), false);
});

test("LCO flags ignore a forged owner and preserve undo", async () => {
  const r = routes();
  for (const bad of [true, false]) {
    assert.equal((await r.flag({ runId: run.id, query: search, owner: "other", bad })).status, 200);
    const saved = r.calls.filter(c => c.flagOwner).at(-1); assert.equal(saved.flagOwner, "owner"); assert.equal(saved.bad, bad);
  }
  const stale = routes({ runs: [] }); assert.equal((await stale.flag({ runId: run.id, query: search, bad: true })).status, 409);
  assert.equal(stale.calls.some(c => c.flagOwner), false);
});

test('LCO submissions belong only to the exact imported dataset and current observer receipt', async () => {
  const base={...run,start:'2020-11-14T05:00:00Z',end:'2020-11-14T08:00:00Z'};
  const rows=[base,{...base,id:'b'.repeat(64),filter:'i_narrow'},
    {...base,id:'c'.repeat(64),camera:'ep03'},{...base,id:'d'.repeat(64),exposure:30},
    {...base,id:'e'.repeat(64),telescope:'LCO OGG 2m0a'},
    {...base,id:'f'.repeat(64),dataset_scope:'night',request_ids:['123']}];
  const record={id:'1',target:'HAT-P-32 b',star:'HAT-P-32',observedAt:'2020-11-14',observerCode:'REAL',url:'https://apps.aavso.org/exosite/g/1/'};
  const r=routes({runs:rows,history:[{id:'owned',dataset:base,submitted:true,receiptId:'1'}],submissions:[record]});
  for(const result of [(await r.get()).body,(await r.recent(false,rows.map(row=>row.id))).body]) {
    assert.deepEqual(Array.from(result.runs).filter(row => row.submissions.length).map(row => row.id), [base.id]);
  }
  for(const history of [[],[{id:'unsubmitted',dataset:base}], [{id:'different-receipt',dataset:base,submitted:true,receiptId:'2'}]]) {
    const isolated=routes({runs:[base],history,submissions:[record]});
    assert.equal((await isolated.recent(false,[base.id])).body.runs[0].submissions.length,0);
  }
  const unrelated=routes({runs:[base],submissions:[record]});
  assert.equal((await unrelated.post()).status,202,'An unrelated same-target/date record must not block an import');
  const otherCamera=routes({runs:[base],submissions:[record],profiles:{1:'LCO ELP 0m4a kb93 V 1x1 central30x30'}});
  assert.equal((await otherCamera.post()).status,202,'Another camera that night is a different observation');
});

test('an AAVSO record from the same camera that the list check found warns at import without asking AAVSO again', async () => {
  const base={...run,start:'2020-11-14T05:00:00Z',end:'2020-11-14T08:00:00Z'};
  const record={id:'18987',target:'HAT-P-32 b',star:'HAT-P-32',observedAt:'2020-11-14',observerCode:'REAL',url:'https://apps.aavso.org/exosite/g/18987/'};
  const r=routes({runs:[base],submissions:[record],profiles:{18987:'LCO ELP 0m4a kb92 V 1x1 central30x30'}});
  assert.deepEqual((await r.get()).body.runs[0].submissions.map(item=>item.id),['18987'],'Search results show the earlier submission');
  const asked=r.calls.length;
  const response=await r.post();
  assert.equal(response.status,409);
  assert.equal(response.body.confirmationRequired,true);
  assert.deepEqual(Array.from(response.body.matches,item=>item.id),['18987']);
  assert.equal(response.body.error,'You already submitted a reduction of this dataset. Import again?');
  assert.equal(r.calls.slice(asked).some(call=>call.worker||call.observer),false,'Nothing is imported before confirmation, and AAVSO is not asked again');
  assert.equal((await r.post({runId:base.id,query:search,confirmImport:true})).status,202,'The observer can still import again deliberately');
});

test("a failed LCO import remains removable instead of disappearing", async () => {
  const r = routes({ workerError: true }); assert.equal((await r.post()).status, 502);
  assert.ok(r.calls.some(c => c.sql?.startsWith("UPDATE jobs SET state = 'failed'")));
});


test("LCO workspace duplicates require explicit confirmation before creating another import", async () => {
  const r = routes({ history: [{ id: "existing", telescope: run.telescope, files: run.science_files }] });
  const response = await r.post();
  assert.equal(response.status, 409);
  assert.equal(response.body.confirmationRequired, true);
  assert.equal(response.body.history[0].id, "existing");
  assert.ok(r.calls.some(call => call.historyOwner === "owner"));
  assert.equal(r.calls.some(call => call.worker || call.sql?.startsWith("INSERT")), false);
  assert.equal((await r.post({ runId: run.id, query: search, confirmImport: true })).status, 202);
});


test("LCO browsing, import and flags need a signed-in account and no private unlock", async () => {
  for (const action of [r => r.get(), r => r.get(search, false), r => r.post(),
    r => r.post({ runId: run.id, query: search, confirmImport: true }),
    r => r.flag({ runId: run.id, query: search, bad: true })]) {
    const signedOut = routes({ signedIn: false });
    const result = await action(signedOut);
    assert.equal(result.status, 401);
    assert.equal(result.headers["Cache-Control"], "private, no-store");
    assert.equal(signedOut.calls.length, 0);
    assert.ok([200, 202].includes((await action(routes())).status));
  }
});

test("frame limits default to 25 and unbounded, and include both endpoints for complete datasets", () => {
  const listing = { targets: [], runs: [4, 5, 25, 100, 101].map(frames => ({ ...run, id: String(frames), frames, query: search, start: '2026-10-21' })) };
  listing.runs.push({ ...listing.runs[4], id: 'partial', frames: 200, incomplete: true },
    { ...listing.runs[4], id: 'bad', frames: 200, badData: true });
  const states = []; let cursor = 0;
  const jsx = archiveJsx, exports = {};
  const mocks = { react: {
    useState(initial) { const i = cursor++; if (!(i in states)) states[i] = i === 0 ? listing : typeof initial === 'function' ? initial() : initial;
      return [states[i], value => { states[i] = typeof value === 'function' ? value(states[i]) : value; }]; },
    useRef(initial) { const i = cursor++; if (!(i in states)) states[i] = { current: initial }; return states[i]; },
    useEffect() {}, useMemo: fn => fn(),
  }, '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, '@/lib/api-response': {} };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/lco-recent-targets.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], URLSearchParams });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
  const text = tree => Array.isArray(tree) ? tree.map(text).join('') : tree && typeof tree === 'object' ? text(tree.props?.children) : typeof tree === 'string' || typeof tree === 'number' ? String(tree) : '';
  const props = { range: lcoSessionMocks["./archive-frame-filter"].defaultFrameRange, onRangeChange(value) { props.range = value; } };
  const render = () => { cursor = 0; return exports.LcoRecentTargets({ ...props, onChoose() {}, onImport() {}, onFlag() {}, disabled: false }); };
  const rows = () => nodes(render()).filter(node => node.type === 'li' && node.props.className !== 'lco-session').map(node => text(node));
  const change = value => nodes(render()).find(node => node.type === 'input' && node.props.type === 'number').props.onChange({ target: { value } });
  const systems=()=>nodes(render()).find(node=>node.props['aria-label']==='Filter LCO host status');
  assert.equal(rows().length, 0, 'Configurations are rendered on expansion');
  nodes(render()).find(node => node.type === 'details').props.onToggle({ currentTarget: { open: true } });
  assert.equal(systems().props.value,'confirmed');
  listing.runs.push({...run,id:'candidate',frames:999,query:search,start:'2026-10-21',status:'candidate',target:'TOI-9999'});
  assert.equal(rows().length,4,'Candidates stay hidden by default');
  systems().props.onChange({target:{value:'all'}});
  const max = () => nodes(render()).find(node => node.props?.placeholder === 'No limit');
  assert.equal(max().props.value, '350');
  assert.equal(rows().length,4,'The default cap of 350 frames hides a 999-frame night');
  max().props.onChange({target: {value:''}});
  assert.equal(rows().length,5,'Candidates remain available through the Systems selector');
  max().props.onChange({target: {value:'350'}});
  systems().props.onChange({target:{value:'confirmed'}});
  assert.equal(rows().length, 4);
  //shared search box filters this list
  assert.ok(!nodes(render()).some(node => node.type === 'input' && node.props.type !== 'number'));
  props.query = ' no such host ';
  assert.equal(rows().length, 0);
  props.query = run.target.toLowerCase();
  nodes(render()).find(node => node.type === 'details')?.props.onToggle({ currentTarget: { open: true } });
  assert.equal(rows().length, 4);
  delete props.query;
  const flagged = nodes(render()).find(node => node.props.className === 'archive-run--bad');
  assert.ok(flagged, 'Flagged datasets stay visible alongside unflagged datasets');
  assert.equal(nodes(flagged).find(node => node.props['aria-label']?.startsWith('Import ')).props.disabled, true);
  change('100');
  assert.equal(rows().length, 3);
  assert.ok(rows().some(row => row.includes('100 frames')), 'Exactly the requested minimum qualifies');
  assert.match(text(render()), /3 datasets across 1 host/);
  max().props.onChange({target: {value:'100'}});
  assert.equal(rows().length, 1);
  assert.ok(rows()[0].includes('100 frames'));
  max().props.onChange({target: {value:'99'}});
  assert.equal(rows().length, 0);
  assert.match(text(render()), /Maximum frames must be at least 100/);
  max().props.onChange({target: {value:''}});
  change('201');
  assert.equal(rows().length, 0);
  assert.match(text(render()), /No verified datasets match these filters/);
  change('');
  assert.equal(rows().length, 5);
  change('1');
  assert.equal(rows().length, 5, 'The archive eligibility floor remains five');
});


test('recent LCO status checks match owned import receipts and confirmed AAVSO records without exposing files', async () => {
  const dated={...run,start:'2020-11-13T23:00:00Z',end:'2020-11-14T01:00:00Z'};
  const records=[{id:'1',target:'HAT-P-32 b',star:'HAT-P-32',observedAt:'2020-11-14',observerCode:'REAL',url:'https://apps.aavso.org/exosite/g/1/'}];
  const r=routes({runs:[dated],history:[{id:'owned-run',dataset:dated,submitted:true,receiptId:'1'}],submissions:records});
  const initial=await r.recent();
  assert.equal(r.calls.some(c=>c.observer),false);
  assert.equal(initial.body.runs[0].history[0].submitted,true);
  const checked=await r.recent(false,[run.id]);
  assert.equal(checked.status,200);
  assert.equal(checked.body.runs[0].history[0].id,'owned-run');
  assert.equal(checked.body.runs[0].history[0].submitted,false);
  assert.equal(checked.body.runs[0].submissions[0].id,'1');
  assert.equal(Object.hasOwn(checked.body.runs[0],'science_files'),false);
  assert.equal(Object.hasOwn(initial.body.runs[0],'science_files'),false);
  assert.equal(checked.headers['Cache-Control'],'private, no-store');
  assert.ok(r.calls.some(c=>c.historyOwner==='owner'));
  assert.ok(r.calls.some(c=>c.observer==='REAL'));
});

test('a status check answers for the datasets still listed when the index dropped one', async () => {
  const r=routes({runs:[run]});
  const checked=await r.recent(false,[run.id,'f'.repeat(64)]);
  assert.equal(checked.status,200,'Show more during an index refresh must not fail the whole batch');
  assert.deepEqual(Array.from(checked.body.runs,item=>item.id),[run.id]);
});

test('recent LCO status checks preserve night request membership and isolate other cameras', async () => {
  const night={...run,dataset_scope:'night',request_ids:['123','124']};
  const r=routes({runs:[night],history:[{id:'owned-request',dataset:{...run,dataset_scope:'124'}},{id:'different-camera',dataset:{...run,camera:'other'}}]});
  const checked=await r.recent(false,[night.id]);
  assert.deepEqual(Array.from(checked.body.runs[0].history,item=>item.id),['owned-request']);
  for(const ids of [['invalid'],Array(49).fill(run.id)]) {
    const invalid=routes();assert.equal((await invalid.recent(false,ids)).status,422);
    assert.equal(invalid.calls.some(c=>c.recent||c.observer||c.historyOwner),false);
  }
  assert.equal((await routes({signedIn:false}).recent(false,[run.id])).status,401);
});

test('recent LCO rows stay importable while loading personal labels, then link to workspace and AAVSO', async () => {
  const rows=[{...run,id:'a'.repeat(64),query:search,start:'2020-11-13',end:'2020-11-14'},
    {...run,id:'b'.repeat(64),query:search,night:'2020-11-14',start:'2020-11-14',end:'2020-11-14'}];
  const states=[],effects=[],dependencies=[],cleanups=[],requests=[];
  let cursor=0,effectCursor=0,dirty=true,finish;
  const pending=new Promise(resolve=>{finish=resolve;});
  const jsx = archiveJsx,exports={};
  const react={useState(initial){const i=cursor++;if(!(i in states))states[i]=typeof initial==='function'?initial():initial;return[states[i],value=>{states[i]=typeof value==='function'?value(states[i]):value;dirty=true;}];},
    useRef(initial){const i=cursor++;if(!(i in states))states[i]={current:initial};return states[i];},
    useMemo:fn=>fn(),useEffect(fn,deps){const i=effectCursor++;if(!dependencies[i]||deps.some((value,j)=>value!==dependencies[i][j])){dependencies[i]=deps;effects.push(()=>{cleanups[i]?.();cleanups[i]=fn();});}}};
  const mocks={react,'@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{},'next/link':{default:'a'},
    '@/lib/api-response':{apiErrorMessage:e=>e.message,readApiResponse:async response=>{const data=await response.json();if(!response.ok)throw Error(data.error);return data;}}};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/lco-recent-targets.tsx',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX},
  }).outputText,{exports,require:name=>mocks[name] ?? lcoSessionMocks[name],AbortController,URLSearchParams,window:{dispatchEvent(){}},
    setTimeout:()=>0,clearTimeout(){},fetch:async url=>{requests.push(url);return url.includes('checks=1')?pending:Response.json({targets:[],runs:rows});}});
  const props={range:lcoSessionMocks["./archive-frame-filter"].defaultFrameRange,onRangeChange(){},onChoose(){},onImport(){},onFlag(){},disabled:false};
  const nodes=tree=>Array.isArray(tree)?tree.flatMap(nodes):tree&&typeof tree==='object'?[tree,...nodes(tree.props?.children)]:[];
  async function settle(){let tree;for(let i=0;i<20;i++){dirty=false;cursor=effectCursor=0;tree=exports.LcoRecentTargets(props);while(effects.length)effects.shift()();await new Promise(setImmediate);if(!dirty&&!effects.length)return tree;}throw Error('UI did not settle');}
  const loading=await settle();
  assert.ok(requests.some(url=>url.includes('checks=1')));
  assert.ok(nodes(loading).some(n=>n.type==='button'&&n.props['aria-label']?.startsWith('Import ')&&!n.props.disabled));
  assert.match(JSON.stringify(loading),/Checking your previous observations/);
  finish(Response.json({runs:[{id:rows[0].id,history:[{id:'existing'}],submissions:[]},
    {id:rows[1].id,history:[],submissions:[{id:'receipt',url:'https://apps.aavso.org/exosite/g/1/',observedAt:'2020-11-14'}]}]}));
  const done=await settle();
  assert.match(JSON.stringify(done),/In your workspace/);
  assert.match(JSON.stringify(done),/Submitted by you/);
  assert.doesNotMatch(JSON.stringify(done),/Checking your previous observations/);
  assert.ok(nodes(done).some(n=>n.props.href==='/observations/existing'));
  assert.ok(nodes(done).some(n=>n.props.href==='https://apps.aavso.org/exosite/g/1/'));
  assert.equal(nodes(done).filter(n=>n.type==='button'&&n.props['aria-label']?.endsWith(' again')).length,2);
  assert.equal(requests.filter(url=>url.includes('checks=1')).length,1);
  cleanups.forEach(cleanup=>cleanup?.());
});


function sessionRows(length) {
  return Array.from({length},(_,i)=>({...run,id:String(i).padStart(64,'0'),query:search,night:`2020-11-${String(28-i).padStart(2,'0')}`,start:`2020-11-${String(28-i).padStart(2,'0')}`,end:'2020-11-29'}));
}

function sessionBrowser(rows, options = {}, listing = limit => ({ targets: [], runs: rows.slice(0, limit), matching_sessions: rows.length })) {
  const states=[],effects=[],dependencies=[],cleanups=[],checks=[];
  let cursor=0,effectCursor=0,dirty=true;
  const jsx = archiveJsx,exports={};
  const react={useState(initial){const i=cursor++;if(!(i in states))states[i]=typeof initial==='function'?initial():initial;return[states[i],value=>{states[i]=typeof value==='function'?value(states[i]):value;dirty=true;}];},
    useRef(initial){const i=cursor++;if(!(i in states))states[i]={current:initial};return states[i];},
    useMemo:fn=>fn(),useEffect(fn,deps){const i=effectCursor++;if(!dependencies[i]||deps.some((value,j)=>value!==dependencies[i][j])){dependencies[i]=deps;effects.push(()=>{cleanups[i]?.();cleanups[i]=fn();});}}};
  const mocks={react,'@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{},'next/link':{default:'a'},
    '@/lib/api-response':{apiErrorMessage:e=>e.message,readApiResponse:async response=>{const data=await response.json();if(!response.ok)throw Error(data.error);return data;}}};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/lco-recent-targets.tsx',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX},
  }).outputText,{exports,require:name=>mocks[name] ?? lcoSessionMocks[name],AbortController,URLSearchParams,window:{dispatchEvent(){}},
    setTimeout:(callback,delay)=>{if(!delay)effects.push(callback);return 0;},clearTimeout(){},
    fetch:async (url,options)=>{if(!url.includes('checks=1'))return Response.json(await listing(Number(new URL(url,'https://x').searchParams.get('limit'))));
      let answer;const reply=new Promise(resolve=>{answer=resolve;});checks.push({ids:new URL(url,'https://x').searchParams.get('ids').split(','),answer,signal:options?.signal});return reply;}});
  const props={range:lcoSessionMocks["./archive-frame-filter"].defaultFrameRange,onRangeChange(){},onChoose(){},onImport(){},onFlag(){},disabled:false,...options};
  const nodes=tree=>Array.isArray(tree)?tree.flatMap(nodes):tree&&typeof tree==='object'?[tree,...nodes(tree.props?.children)]:[];
  async function settle(){let tree;for(let i=0;i<20;i++){dirty=false;cursor=effectCursor=0;tree=exports.LcoRecentTargets(props);while(effects.length)effects.shift()();await new Promise(setImmediate);if(!dirty&&!effects.length)return tree;}throw Error('UI did not settle');}
  const bulk = tree => nodes(tree).find(node => node.type === lcoSessionMocks["./auto-picks"].AutoPickAll)?.props;
  return { settle, checks, nodes, cleanups, bulk };
}

test('Show more while a history check runs keeps that check and asks only about the new rows', async () => {
  const rows = sessionRows(14);
  const { settle, checks, nodes, cleanups } = sessionBrowser(rows);
  const first=await settle();
  assert.equal(checks.length,1);assert.equal(checks[0].ids.length,12);
  nodes(first).find(n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Show more sessions')).props.onClick();
  await settle();
  assert.equal(checks.length,2,'Show more asks only about the rows it added');
  assert.deepEqual(checks[1].ids,rows.slice(12).map(row=>row.id));
  assert.notEqual(checks[0].signal?.aborted,true,'The running check is not cancelled');
  checks[0].answer(Response.json({runs:checks[0].ids.map(id=>({id,history:[],submissions:id===rows[0].id?[{id:'receipt',url:'https://apps.aavso.org/exosite/g/1/',observedAt:'2020-11-14'}]:[]}))}));
  checks[1].answer(Response.json({runs:[{id:rows[13].id,history:[],submissions:[{id:'later',url:'https://apps.aavso.org/exosite/g/2/',observedAt:'2020-11-15'}]}]}));
  const done=await settle();
  assert.equal(JSON.stringify(done).match(/Submitted by you/g)?.length,2);
  assert.doesNotMatch(JSON.stringify(done),/Checking your previous observations/);
  assert.equal(checks.length,2,'A dataset the server left out counts as checked, not asked again');
  cleanups.forEach(cleanup=>cleanup?.());
});

test('one eligible LCO session is topped up before offering the next batch', async () => {
  const rows = sessionRows(24);
  const queued = new Set(rows.slice(0, 8).map(row => row.id));
  rows[8].badData = true;
  rows[9].submissions = [{id: 'receipt'}];
  rows[10].history = [{id: 'existing'}];
  const picks = { find: (_, id) => queued.has(id) ? { state: 'waiting' } : undefined, job() {}, queued: () => false };
  const limits = [], added = [];
  let finish;
  const { settle, bulk } = sessionBrowser(rows, {
    queueing: true, picks, onQueue: batch => batch.forEach(row => { added.push(row.id); queued.add(row.id); }),
  }, limit => {
    limits.push(limit);
    if (limit === 12) return { targets: [], runs: rows.slice(0, 12), matching_sessions: 24, more_queueable: true };
    return new Promise(resolve => { finish = resolve; });
  });
  const waiting = await settle();
  assert.deepEqual(limits, [12, 24]);
  assert.equal(bulk(waiting), undefined);
  assert.deepEqual(added, []);
  finish({ targets: [], runs: rows, matching_sessions: 24, more_queueable: false });
  const batch = bulk(await settle());
  assert.equal(batch.count, 12);
  batch.onAdd();
  assert.deepEqual(added, rows.slice(11, 23).reverse().map(row => row.id));
  const last = bulk(await settle());
  assert.equal(last.count, 1);
  last.onAdd();
  assert.equal(added.at(-1), rows[23].id);
  assert.equal(bulk(await settle()).count, 0);
  assert.deepEqual(limits, [12, 24]);
});

test('LCO workspace history remains available when AAVSO cannot confirm submissions', async () => {
  const r=routes({submissionError:true,history:[{id:'owned',dataset:run}]});
  const response=await r.recent(false,[run.id]);
  assert.equal(response.status,200);
  assert.equal(response.body.runs[0].history[0].id,'owned');
  assert.equal(response.body.runs[0].submissions.length,0);
  assert.match(response.body.submissionCheckError,/Could not check your AAVSO submissions/);
});

test('compact archive history checks only owned import metadata and never scans FITS reviews', async () => {
  const calls=[],exports={};
  let submitted=true;
  const dataset={...run,dataset_scope:'night',request_ids:['123','124']};
  const mocks={
    'node:fs/promises':new Proxy({},{get(){return()=>{throw Error('Frame review scan not allowed');};}}),
    'node:path':{},'@/lib/archive-flags':{archiveDatasetKey,archiveDatasetFlagKeys,importedArchiveDataset:async(owner,id)=>{calls.push({owner,id});return id==='owned'?dataset:null;}},
    '@/lib/db':{query:async(sql,values)=>{assert.match(sql,/WHERE user_id = \$1/);assert.equal(values[0],'owner');return{rows:[{id:'owned',submitted,receipt_url:'https://apps.aavso.org/exosite/g/123/'},{id:'not-an-import',submitted:false}]};}},
  };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/lib/observation-history.ts',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022},
  }).outputText,{exports,require:name=>mocks[name]});
  const [result,other]=await Promise.all([exports.archiveImportHistory('owner'),exports.archiveImportHistory('owner')]);
  assert.equal(result,other,'simultaneous provider reads share one history scan');
  assert.equal(result.get(archiveDatasetKey(dataset))[0].id,'owned');
  assert.equal(result.get(archiveDatasetKey({...run,dataset_scope:'124'}))[0].id,'owned');
  assert.equal(result.get(archiveDatasetKey(dataset))[0].submitted,false,'A saved job alone does not confirm AAVSO submission');
  assert.equal(result.get(archiveDatasetKey(dataset))[0].receiptId,'123');
  assert.equal(result.get(archiveDatasetKey({...run,dataset_scope:'124'}))[0].datasetKey,archiveDatasetKey(dataset),'Overlapping workspace imports must retain their original scope');
  assert.deepEqual(calls,[{owner:'owner',id:'owned'},{owner:'owner',id:'not-an-import'}]);
  submitted=false;
  const refreshed=await exports.archiveImportHistory('owner');
  assert.equal(refreshed.get(archiveDatasetKey(dataset))[0].receiptId,undefined);
  assert.deepEqual(calls.slice(2),[{owner:'owner',id:'not-an-import'}], 'only missing receipts need another read');
  await exports.archiveImportHistory('second',[{id:'owned'}]);
  assert.deepEqual(calls.at(-1),{owner:'second',id:'owned'});
  assert.equal((await exports.archiveImportHistory('owner',[])).size,0);
});

test('editing the LCO target preserves dates and sends them with the next search', async () => {
  const states = [], requests = []; let cursor = 0;
  const jsx = archiveJsx, exports = {};
  const mocks = { react: {
    useState(initial) { const i = cursor++; if (!(i in states)) states[i] = initial;
      return [states[i], value => { states[i] = typeof value === 'function' ? value(states[i]) : value; }]; },
    useEffect() {}, useMemo: fn => fn(), useRef: value => ({ current: value }),
  }, '@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, 'next/link': {},
    '@/lib/api-response': { readApiResponse: async response => response.json() },
    '@/components/archive-transit-timing': { useArchiveTransitTiming: () => ({}) }, '@/components/archive-import-confirmation': {}, '@/components/lco-recent-targets': {} };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, require: name => mocks[name] ?? lcoSessionMocks[name], AbortController, URLSearchParams,
    fetch: async url => { requests.push(url); return Response.json({ runs: [] }); } });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
  const render = () => { cursor = 0; return nodes(exports.MicroObservatoryBrowser({ provider: 'lco', onImported() {} })); };
  const input = label => render().find(n => n.props['aria-label'] === label);
  const target = () => render().find(n => n.props.type === 'search');
  input('LCO first observing night').props.onChange({ target: { value: '2026-10-12' } });
  input('LCO last observing night').props.onChange({ target: { value: '2026-10-15' } });
  target().props.onChange({ target: { value: 'WASP-33' } });
  target().props.onChange({ target: { value: '' } });
  assert.equal(input('LCO first observing night').props.value, '2026-10-12');
  assert.equal(input('LCO last observing night').props.value, '2026-10-15');
  target().props.onChange({ target: { value: 'HAT-P-32' } });
  render().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} });
  const query = new URL(requests[0], 'https://example.test').searchParams;
  assert.equal(query.get('target'), 'HAT-P-32');
  assert.equal(query.get('start'), '2026-10-12');
  assert.equal(query.get('end'), '2026-10-15');
});

 test('paged recent reads and history checks pass only supported filters to the worker', async () => {
 const r=routes();
 await r.recent(false, undefined, {limit:'12',status:'confirmed',search:'WASP',sort:'name',minimum_frames:'100',maximum_frames:'150',view:'datasets',owner:'other'});
 assert.deepEqual({...r.calls.find(c=>c.recent).filters},{limit:'12',view:'datasets',status:'confirmed',search:'WASP',sort:'name',minimum_frames:'100',maximum_frames:'150'});
 const checks=routes();await checks.recent(false,[run.id]);
 assert.deepEqual({...checks.calls.find(c=>c.recent).filters},{ids:run.id,cached_only:'true'});
 });

test('LCO searches and history checks read cached results unless live search is explicitly requested',async()=>{
  for(const checks of [false,true]){
    const cached=routes();const result=await cached.get(search,checks);
    assert.equal(result.status,200);assert.equal(result.body.cached,true);
    assert.equal(cached.calls.find(call=>call.search).cached,true);
    const live=routes();const fresh=await live.get(search,checks,true);
    assert.equal(fresh.status,200);assert.equal(fresh.body.cached,false);
    assert.equal(live.calls.find(call=>call.search).cached,false);
    assert.equal(live.calls.find(call=>call.search).refresh,true);
  }
  const importRequest=routes();await importRequest.post();
  assert.equal(importRequest.calls.find(call=>call.search).cached,false,'Import must still validate the selected sequence');
  const filter=routes();await filter.recent(false,undefined,{search:'WASP',cached:'true'});
  assert.equal(filter.calls.find(call=>call.recent).filters.cached_only,'true');
});

test('repeating a cached LCO search reuses the screen and only its explicit archive action requests live data',async()=>{
  const states=[],refs=[],requests=[],exports={};let cursor=0,refCursor=0;
  const jsx = archiveJsx;
  const mocks={react:{
    useState(initial){const i=cursor++;if(!(i in states))states[i]=typeof initial==='function'?initial():initial;return[states[i],value=>{states[i]=typeof value==='function'?value(states[i]):value;}];},
    useRef(initial){return refs[refCursor++]??(refs[refCursor-1]={current:initial});},useEffect(){},useMemo:fn=>fn(),
  },'@/lib/microobservatory': { archivePriority }, 'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{},'next/link':{},
    '@/lib/api-response':{readApiResponse:async response=>response.json(),apiErrorMessage:error=>error.message},
    '@/components/archive-transit-timing':{useArchiveTransitTiming:()=>({})},'@/components/archive-import-confirmation':{},'@/components/lco-recent-targets':{}};
  const source=ts.transpileModule(readFileSync(new URL('../src/components/microobservatory-browser.tsx',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022},
  }).outputText;
  vm.runInNewContext(source,{exports,require:name=>mocks[name] ?? lcoSessionMocks[name],AbortController,URLSearchParams,fetch:async url=>{
    const params=new URL(url,'https://example.test').searchParams;requests.push(params);
    return Response.json({runs:[],query:{target:params.get('target'),start:params.get('start')??'',end:params.get('end')??'',page:'0'},cached:params.get('live')!=='1'});
  }});
  const nodes=tree=>Array.isArray(tree)?tree.flatMap(nodes):tree&&typeof tree==='object'?[tree,...nodes(tree.props?.children)]:[];
  const render=()=>{cursor=refCursor=0;return nodes(exports.MicroObservatoryBrowser({provider:'lco',onImported(){}}));};
  render().find(node=>node.props.type==='search').props.onChange({target:{value:'HAT-P-32'}});
  const submit=async()=>{render().find(node=>node.type==='form').props.onSubmit({preventDefault(){}});await new Promise(setImmediate);};
  await submit();assert.equal(requests.length,1);assert.equal(requests[0].has('live'),false);
  await submit();assert.equal(requests.length,1,'The displayed cached query needs no duplicate request');
  render().find(node=>node.props['aria-label']==='LCO first observing night').props.onChange({target:{value:'2020-11-13'}});
  await submit();assert.equal(requests.length,2);assert.equal(requests[1].has('live'),false);
  render().find(node=>node.type==='button'&&node.props.children==='Search LCO archive').props.onClick();await new Promise(setImmediate);
  assert.equal(requests.length,3);assert.equal(requests[2].get('live'),'1');
  assert.equal(render().some(node=>node.type==='button'&&node.props.children==='Search LCO archive'),false);
});

test('best coverage ranks the whole index before slicing and distinguishes uncertain timing', async () => {
  const snapshot = JSON.parse(readFileSync(new URL('../src/data/archive-timing.json', import.meta.url)));
  const planet = snapshot.planets.find(row => !row[7] && row[8] && row[9] > 0 && row[9] < .2 && row[4] > 1 && row[4] < 5 && row[2] > 2 && row[5] && row[6] && row[6] < .005);
  assert.ok(planet);
  const at = hours => new Date((planet[3] - 2440587.5 + hours / 24) * 86400000).toISOString();
  const good = {...run, target:planet[0], start:at(-5), end:at(5)};
  const missed = {...good, id:'b'.repeat(64), start:at(10), end:at(12)};
  assert.equal(archiveTiming(good).rank,0);
  assert.equal(archiveTiming(missed).rank,4);
  assert.equal(archiveTiming({...good, start:'unknown'}).rank,3);
  assert.match(archiveTiming({...good,frames:4}).label,/at least 5/);
  const r = routes({runs:[missed,good]});
  const result = await r.recent(false,undefined,{view:'datasets',sort:'coverage',limit:'1'});
  assert.equal(result.body.runs.length,1);
  assert.equal(result.body.runs[0].id,good.id);
  assert.match(result.body.runs[0].timing.label,/midpoint.*UTC/);
  const variable = snapshot.planets.find(row => row[7] && row[2] && row[3]);
  //timing variation is caveat not blocker
  const near = hours => new Date((variable[3] - 2440587.5 + hours / 24) * 86400000).toISOString();
  const inWindow = archiveTiming({...good,target:variable[0],start:near(-12),end:near(12)});
  assert.match(inWindow.label,/transit times vary/); assert.ok(inWindow.rank < 3);
  const away = archiveTiming({...good,target:variable[0],start:near(variable[2]*12-3),end:near(variable[2]*12+3)});
  assert.match(away.label,/no predicted (transit|midpoint).*transit times vary/); assert.ok(away.rank >= 3.5);
});

test("LCO sessions preserve separate imports and rank each configuration on its own timing and passband", () => {
  const choice = (id, filter, changes = {}) => ({ ...run, id, filter, start: '2020-11-13T04:00:00Z',
    end: '2020-11-13T06:00:00Z', timing: {rank: 0}, ...changes });
  const red = choice('red','rp'), longer = choice('longer','ip',{frames:180});
  const runs = [choice('custom','Na_D'), choice('manual','v'), choice('visual','V'), red, longer,
    choice('missed','R',{timing:{rank:4}}), choice('submitted','R',{submissions:[{id:'receipt'}]}),
    choice('flagged','ip',{badData:true}), choice('other scope','rp',{telescope:'1m0a'}),
    choice('other site','R',{site:'coj'}), choice('other night','R',{night:'2020-11-14'}),
    choice('other target','R',{target:'WASP-10'})];
  const grouped = lcoSessions(runs);
  assert.equal(grouped.length, 5);
  const options = grouped.find(group => group.runs.includes(red)).runs;
  assert.deepEqual(options.slice(0, 3).map(run => run.id), ['longer','red','visual']);
  assert.deepEqual(options.slice(-3).map(run => run.id), ['missed','submitted','flagged']);
  assert.equal(new Set(grouped.flatMap(group => group.runs)).size, runs.length);
});

test("a one-session index page returns every filter for that session and the full session count", async () => {
  const inputs = ['ip','H-Alpha','rp'].map((filter,i) => ({ ...run, id: String(i), filter, query: search, start:'2020-11-13T04:00:00Z',end:'2020-11-13T06:00:00Z' }));
  inputs.push({ ...inputs[0], id:'older', target:'Fixture star', night:'2020-11-12', start:'2020-11-12T04:00:00Z', end:'2020-11-12T06:00:00Z' });
  const response = await routes({runs:inputs}).recent(false,undefined,{view:'sessions',sort:'newest',limit:'1'});
  assert.equal(response.status,200);
  assert.equal(response.body.matching_sessions,2);
  assert.equal(response.body.more_queueable,true);
  assert.deepEqual(Array.from(response.body.runs,run=>run.filter).sort(), ['H-Alpha','ip','rp']);
  const owned = await routes({runs:inputs, history:[{id:'existing',dataset:inputs[3]}]}).recent(false,undefined,{view:'sessions',sort:'newest',limit:'1'});
  assert.equal(owned.body.more_queueable, false);
});

test("dashboard listings hand off in-flight or ready reads once and retry failed or expired preloads", async () => {
  const requests = [], blocked = { saveData: false }, document = { hidden: false };
  const exports = {}; let now = 0;
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/lib/listing-preloads.ts',import.meta.url),'utf8'), {
    compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS},
  }).outputText, {exports, Response, AbortSignal, document, navigator: {connection: blocked}, Date: {now: () => now},
    fetch: (url, options) => new Promise(resolve => requests.push({url, options, resolve}))});
  const type = exports.ListingPreloads, url = exports.firstLcoSessions, one = new type('one'), two = new type('two');
  const warm = one.warm(url); void one.warm(url);
  const read = one.read(url);
  assert.equal(requests.length, 1);
  requests[0].resolve(Response.json({owner:'one'})); await warm;
  assert.equal((await (await read).json()).owner,'one');
  const other = two.read(url);
  assert.equal(requests.length, 2);
  requests[1].resolve(Response.json({owner:'two'})); await other;
  const attempt = one.warm(url); requests[2].resolve(new Response(null,{status:503})); await attempt;
  const retry = one.read(url); await new Promise(setImmediate);
  requests[3].resolve(Response.json({ok:true})); assert.equal((await retry).ok,true);
  const expired = one.warm(url); requests[4].resolve(Response.json({stale:true})); await expired;
  now += 31000;
  const fresh = one.read(url); requests[5].resolve(Response.json({fresh:true})); assert.equal((await (await fresh).json()).fresh,true);
  blocked.saveData = true; await one.warm(url); blocked.saveData = false;
  document.hidden = true; await one.warm(url); document.hidden = false;
  await new type().warm(url); await one.warm('/api/jobs/123/run');
  assert.equal(requests.length,6);
  const truncated = one.warm(url);
  requests[6].resolve(new Response(new ReadableStream({ start(controller) { controller.error(new Error('Interrupted body')); } })));
  await truncated;
  const recovered = one.read(url); await new Promise(setImmediate);
  requests[7].resolve(Response.json({fresh:true}));
  assert.equal((await (await recovered).json()).fresh,true);
  one.warmArchives();
  one.warmArchives();
  assert.deepEqual(requests.slice(8).map(item=>item.url),['/api/microobservatory']);
  void one.warm(url, 'high');
  assert.equal(requests[9].options.priority, 'high');
  const controller = new AbortController();
  const firstRead = one.read(url, controller.signal);
  controller.abort();
  const returned = one.read(url);
  requests[9].resolve(Response.json({provider:'lco'}));
  await assert.rejects(firstRead,{name:'AbortError'});
  assert.equal((await (await returned).json()).provider,'lco');
  assert.equal(requests.length,10,'aborting a tab does not discard the in-flight handoff');
  requests[8].resolve(Response.json({}));
});

test("the LCO list ranks a night an earlier check found in AAVSO last, before it is cut to its limit", async () => {
  const night = (id, date) => ({ ...run, id: id.repeat(64), night: date, start: `${date}T03:00:00Z`, end: `${date}T07:00:00Z`, dataset_scope: id });
  const sent = night("b", "2020-11-20"), fresh = night("c", "2020-11-10");
  const record = { id: "7", target: "HAT-P-32 b", star: "HAT-P-32", observedAt: "2020-11-20", observerCode: "REAL", url: "https://apps.aavso.org/exosite/g/7/" };
  const first = routes({ runs: [sent, fresh] });
  const listed = filters => first.recent(false, undefined, { view: "sessions", sort: "coverage", limit: "1", ...filters });
  //nothing known so newer night leads
  assert.equal(JSON.stringify((await listed()).body.runs.map(item => item.id)), JSON.stringify([sent.id]));
  //check finds newer night in aavso
  const known = new Map();
  const checked = routes({ runs: [sent, fresh], known, submissions: [record], profiles: { 7: "LCO ELP 0m4a kb92 V" } });
  const result = (await checked.recent(false, [sent.id, fresh.id])).body.runs;
  assert.equal(JSON.stringify(result.map(item => item.submissions.length)), JSON.stringify([1, 0]));
  assert.equal(known.size, 1);
  //next list uses it
  const later = routes({ runs: [sent, fresh], known });
  assert.equal(JSON.stringify((await later.recent(false, undefined, { view: "sessions", sort: "coverage", limit: "1" })).body.runs.map(item => item.id)), JSON.stringify([fresh.id]));
  const both = (await later.recent(false, undefined, { view: "sessions", sort: "coverage", limit: "2" })).body.runs;
  assert.equal(JSON.stringify(both.map(item => [item.id, item.submissions.length])), JSON.stringify([[fresh.id, 0], [sent.id, 1]]));
  //failed aavso check saves nothing
  const kept = new Map(known);
  await routes({ runs: [sent, fresh], known, submissionError: true }).recent(false, [sent.id, fresh.id]);
  assert.equal(JSON.stringify([...known.keys()]), JSON.stringify([...kept.keys()]));
});

test("slow archive imports log only phase durations and provider, including failed phases", async () => {
  const logs = [], exports = {};
  let now = 0;
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/lib/archive-timing.ts',import.meta.url),'utf8'), {
    compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS},
  }).outputText, {exports, performance: {now: () => now}, console: {info: (_, json) => logs.push(JSON.parse(json))}});
  const timer = new exports.ArchiveTiming("lco");
  now = 4999;
  timer.finish();
  assert.equal(logs.length, 0);
  const error = timer.measure("listing", Promise.reject(Error("private details")));
  now = 5010;
  await assert.rejects(error);
  timer.finish();
  assert.deepEqual(logs, [{provider:"lco", elapsedMs:5010, phasesMs:{listing:11}}]);
});

test("auto checks the listed target before creating any job even on confirmation", async () => {
  const r = routes();
  const response = await r.post({ runId: run.id, query: search, auto: true, confirmImport: true, target: "ignored" });
  assert.equal(response.status, 409);
  assert.equal((await response.json()).review, true);
  assert.equal(r.calls.find(call => call.checked).checked, run.target);
  assert.ok(!r.calls.some(call => call.worker || call.receiptOwner || call.sql?.startsWith("INSERT")));
});
