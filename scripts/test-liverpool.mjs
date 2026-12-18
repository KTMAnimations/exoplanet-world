import { ArchiveTiming } from "../src/lib/archive-timing.ts";
import { archiveTiming, liverpoolTiming } from "../src/lib/archive-candidates.ts";
import { archivePriority } from "../src/lib/microobservatory.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { compareLiverpoolRuns, liverpoolQuery, liverpoolSpanMinutes } from "../src/lib/liverpool.ts";
import { archiveDatasetKey, isBadArchiveDataset } from "../src/lib/archive-flags.ts";

const search = { target: "WASP-12", night: "2019-01-25", instrument: "IO:O" };
const run = { id: "a".repeat(64), provider: "liverpool", target: "WASP-12", night: search.night,
  telescope: "Liverpool Telescope", site: "ORM", camera: "IO:O", filter: "clear,sdss-i", exposure: 40,
  dataset_scope: "PL19A22:44", frames: 286, query: search, files: [{ url: "private transport" }], science_files: ["original.fits.gz"] };

function routes({ signedIn = true, sameOrigin = true, active = false, truncated = false, importError = null,
  history = [], submissions = [], workerFailure = false, recentRead, clock = Date, known = new Map(), remembered = [], over = null } = {}) {
  const calls = [];
  const bad = new Set();
  const mocks = {
    "@/lib/archive-timing": { ArchiveTiming },
    "node:crypto": { randomUUID: () => "new-job" },
    "@/lib/archive-candidates": { liverpoolTiming },
    "@/lib/microobservatory": { archivePriority },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: 200, ...options }) } },
    "@/lib/request-body": { jsonBody: async request => request.json() },
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async owner => { calls.push({ allowance: owner }); return over; } },
    "@/lib/session": { requireUser: async () => { calls.push({ signIn: true }); if (!signedIn) throw new Response("Authentication required.", { status: 401 }); return { id: "owner", observerCode: "TEST" }; },
      assertSameOrigin: () => { if (!sameOrigin) throw new Response("Wrong origin", { status: 403 }); } },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: sql.startsWith("SELECT id") ? active ? Array.from({ length: 10 }, (_, i) => ({ id: String(i) })) : [] : [{ id: "new-job" }] }; } },
    "@/lib/jobs": { serializeJob: job => job },
    "@/lib/liverpool": { compareLiverpoolRuns, liverpoolQuery },
    "@/lib/worker": { browseLiverpool: async query => { calls.push({ browse: query }); return { runs: [{ ...run, import_error: importError }], truncated }; },
      browseRecentLiverpool: async () => { calls.push({ recent: true }); if (recentRead) return recentRead(); return { runs: [{ ...run, host: "WASP-12", host_status: "confirmed" }], truncated: false, updating: true, searched_hosts: 42, catalogue_hosts: 8717, catalogue_date: "2026-10-29", next_search_at: null }; },
      createWorkerJob: async input => { calls.push({ worker: input }); if (workerFailure) throw new Response("Liverpool unavailable", { status: 502 }); } },
    "@/lib/archive-flags": { knownSubmittedDatasets: async () => known, rememberSubmittedDatasets: async (owner, results) => { remembered.push({ owner, results }); }, archiveDatasetKey, flagArchiveDataset: async (owner, dataset, value) => {
      calls.push({ flag: { owner, dataset, bad: value } });
      if (value) bad.add(archiveDatasetKey(dataset)); else bad.delete(archiveDatasetKey(dataset));
    }, rememberArchiveImport: async (owner, id, run) => calls.push({ receipt: { owner, id, run } }),
      badArchiveDatasets: async owner => { calls.push({ flags: owner }); return bad; }, isBadArchiveDataset },
    "@/lib/observation-history": { archiveImportHistory: async owner => { calls.push({ history: owner }); return new Map([[archiveDatasetKey(run), history]]); } },
    "@/lib/aavso-observations": { recentAavsoObservations: () => undefined, aavsoObservations: async code => { calls.push({ observer: code }); return submissions; } },
  };
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/app/api/liverpool/route.ts", import.meta.url), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports, require: key => mocks[key], Response, URL, Set, console, Date: clock, Error });
  return { calls, flag: body => exports.PUT(new Request("https://example.test/api/liverpool", { method: "PUT", body: JSON.stringify(body) })), get: (recent = false) => exports.GET(new Request("https://example.test/api/liverpool" + (recent === "checks" ? "?checks=1" : recent ? "" : "?" + new URLSearchParams(search)))),
    post: (body = { runId: run.id, query: search }) => exports.POST(new Request("https://example.test/api/liverpool", { method: "POST", body: JSON.stringify(body) })) };
}

test("Liverpool query only accepts explicit supported instruments and a real night", () => {
  assert.deepEqual(liverpoolQuery(search), search);
  for (const change of [{ target: "../secret" }, { target: "" }, { night: "2026-02-30" }, { night: "1999-01-01" }, { instrument: "SPRAT" }, { instrument: undefined }])
    assert.throws(() => liverpoolQuery({ ...search, ...change }));
});

test("Liverpool needs a signed-in account, and no separate unlock, before archive or account I/O", async () => {
  const r = routes({ signedIn: false });
  assert.equal((await r.get()).status, 401);
  assert.equal((await r.post()).status, 401);
  assert.equal((await r.get(true)).status, 401);
  assert.deepEqual(r.calls, [{ signIn: true }, { signIn: true }, { signIn: true }]);
  const crossOrigin = routes({ sameOrigin: false });
  assert.equal((await crossOrigin.post()).status, 403);
  assert.deepEqual(crossOrigin.calls, []);
});

test("Liverpool history is account-specific and submissions require that exact dataset receipt", async () => {
  const r = routes({ history: [{ id: "mine", receiptId: "42" }], submissions: [{ id: "42" }, { id: "43" }] });
  const result = await r.get();
  assert.equal(result.status, 200);
  assert.equal(result.headers["Cache-Control"], "private, no-store");
  assert.deepEqual(result.body.runs[0].submissions, [{ id: "42" }]);
  assert.equal(result.body.runs[0].files, undefined);
  assert.equal(result.body.runs[0].science_files, undefined);
  assert.equal(r.calls.find(c => c.history).history, "owner");
  assert.equal(r.calls.find(c => c.observer).observer, "TEST");
  for (const change of [{ filter: "clear,sdss-r" }, { camera: "RISE" }, { dataset_scope: "OTHER:44" }, { exposure: 20 }, { provider: "lco" }])
    assert.notEqual(archiveDatasetKey(run), archiveDatasetKey({ ...run, ...change }));
});

test("the recent Liverpool list shows the last completed AAVSO check until a live list arrives", async () => {
  const known = new Map([[archiveDatasetKey(run), [{ id: "42" }]]]);
  // No live AAVSO list has been read on this visit: the saved check is shown at once.
  const first = routes({ history: [{ id: "mine", receiptId: "42" }], submissions: [{ id: "42" }], known });
  assert.deepEqual((await first.get(true)).body.runs[0].submissions, [{ id: "42" }]);
  assert.equal(first.calls.some(c => c.observer), false, "the first list does not wait for AAVSO");
  // A search reads AAVSO live; the live list decides even when the saved check disagrees.
  const withdrawn = routes({ history: [{ id: "mine", receiptId: "42" }], submissions: [], known });
  assert.deepEqual((await withdrawn.get()).body.runs[0].submissions, []);
});

test("Incomplete, unverified, active and duplicate imports do not queue work", async () => {
  for (const options of [{ truncated: true }, { importError: "Filter needs review" }, { active: true }, { history: [{ id: "mine" }] }]) {
    const r = routes(options), response = await r.post();
    assert.ok([409, 422].includes(response.status));
    assert.equal(r.calls.some(c => c.worker || c.receipt), false);
  }
});

test("an account holding more unreduced data than its allowance cannot import until it reduces or deletes some", async () => {
  const message = "Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more.";
  const api = routes({ over: message });
  const refused = await api.post({ runId: run.id, query: search, confirmImport: true });
  assert.equal(refused.status, 409);
  assert.deepEqual({ ...refused.body }, { error: message, storageLimit: true });
  assert.deepEqual(api.calls.find(call => call.allowance), { allowance: "owner" });
  assert.ok(!api.calls.some(call => call.browse || call.worker || call.receipt || /INSERT/.test(call.sql ?? "")), "Nothing is searched, saved or queued");
  // Browsing is not getting data.
  assert.equal((await api.get()).status, 200);
});

test("Confirmed import saves exact dataset provenance and uses inspection only", async () => {
  const r = routes({ history: [{ id: "mine" }] });
  assert.equal((await r.post({ runId: run.id, query: search, confirmImport: true })).status, 202);
  const worker = r.calls.find(c => c.worker).worker;
  assert.equal(worker.inspectOnly, true);
  assert.equal(worker.liverpoolRun, run.id);
  assert.equal(worker.observerCode, "TEST");
  assert.deepEqual(worker.liverpoolQuery, search);
  assert.ok(r.calls.findIndex(c => c.receipt) < r.calls.findIndex(c => c.worker));
});

test("Failed worker dispatch becomes a failed import with a specific message", async () => {
  const r = routes({ workerFailure: true });
  assert.equal((await r.post()).status, 502);
  const update = r.calls.find(c => c.sql?.startsWith("UPDATE jobs"));
  assert.equal(update.values[1], "Liverpool unavailable");
});

test("Liverpool flags stay with the owner and exact dataset", async () => {
  const r = routes();
  assert.equal((await r.flag({runId:run.id,query:search,bad:true})).status,200);
  assert.equal(r.calls.find(c=>c.flag).flag.owner,"owner");
  assert.equal(r.calls.find(c=>c.flag).flag.dataset.id,run.id);
  assert.equal((await r.get()).body.runs[0].badData, true);
  assert.equal((await r.get(true)).body.runs[0].badData, true);
  assert.equal((await r.post()).status, 409);
  assert.equal(r.calls.some(c => c.worker || c.receipt), false, 'Flagged data must not start another import');
  assert.equal((await routes().get(true)).body.runs[0].badData, false, 'Flags are personal');
  assert.equal((await r.flag({runId:run.id,query:search,bad:false})).status,200);
  assert.equal((await r.get(true)).body.runs[0].badData, false);
  assert.equal((await r.post()).status, 202, 'Undo permits importing again');
  assert.equal((await r.flag({runId:run.id,query:search,bad:"yes"})).status,422);
  const locked=routes({signedIn:false});
  assert.equal((await locked.flag({runId:run.id,query:search,bad:false})).status,401);
  assert.equal(locked.calls.some(c=>c.flag || c.browse),false);
});


test("Cached Liverpool listing loads without a target, retains exact import queries and strips transport", async () => {
  const r = routes();
  const result = await r.get(true);
  assert.equal(result.status, 200);
  assert.equal(result.body.runs[0].host_status, "confirmed");
  assert.deepEqual(result.body.runs[0].query, search);
  assert.equal(result.body.runs[0].files, undefined);
  assert.equal(result.body.runs[0].science_files, undefined);
  assert.equal(r.calls.some(c => c.recent), true);
  assert.equal(result.body.searched_hosts, 42);
  assert.equal(result.body.catalogue_hosts, 8717);
  assert.equal(result.body.catalogue_date, "2026-10-29");
  assert.equal(r.calls.some(c => c.browse || c.worker || c.observer), false);
});


test("Liverpool shares a cold index read and serves a recent snapshot while refreshing", async () => {
  let now = 1000;
  let complete;
  const read = () => new Promise(resolve => { complete = resolve; });
  const r = routes({ clock: class extends Date { static now() { return now; } }, recentRead: read });
  const first = r.get(true), second = r.get(true);
  await new Promise(setImmediate);
  assert.equal(r.calls.filter(call => call.recent).length, 1);
  complete({ runs: [run], truncated: false });
  assert.deepEqual((await Promise.all([first, second])).map(result => result.body.runs.length), [1, 1]);
  now += 31_000;
  assert.equal((await r.get(true)).body.runs.length, 1);
  assert.equal((await r.get(true)).body.runs.length, 1);
  assert.equal(r.calls.filter(call => call.recent).length, 2);
  complete({ runs: [], truncated: false });
  await new Promise(setImmediate);
  assert.equal((await r.get(true)).body.runs.length, 0);
});

test("Liverpool keeps the saved index through a brief failure and reports a timeout when that copy expires", async () => {
  let now = 1000, fail = false;
  const r = routes({ clock: class extends Date { static now() { return now; } }, recentRead: async () => {
    if (fail) throw new DOMException("Timed out", "TimeoutError");
    return { runs: [run], truncated: false };
  } });
  await r.get(true);
  fail = true;
  now += 31_000;
  assert.equal((await r.get(true)).body.runs.length, 1);
  await new Promise(setImmediate);
  now += 5 * 60_000;
  const expired = await r.get(true);
  assert.equal(expired.status, 504);
  fail = false;
  assert.equal((await r.get(true)).body.runs.length, 1);
});

test("Liverpool checks submission receipts separately from the cached list", async () => {
  const r = routes({ history: [{ id: "mine", receiptId: "42" }], submissions: [{ id: "42" }, { id: "43" }] });
  const result = await r.get("checks");
  assert.deepEqual(result.body.runs[0].submissions, [{ id: "42" }]);
  assert.equal(result.body.runs[0].target, undefined);
  assert.equal(result.body.runs[0].files, undefined);
  assert.equal(result.body.submissionCheckError, null);
  const locked = routes({ signedIn: false });
  assert.equal((await locked.get("checks")).status, 401);
  assert.deepEqual(locked.calls, [{ signIn: true }]);
});

test("Liverpool skips AAVSO reads when none of the datasets has an owned submission receipt", async () => {
  const r = routes({ history: [{ id: "mine" }] });
  const result = await r.get("checks");
  assert.equal(result.body.runs[0].history[0].id, "mine");
  assert.deepEqual(Array.from(result.body.runs[0].submissions), []);
  assert.equal(r.calls.some(c => c.observer), false);
});

test("LT observing-field aliases use the right planet before sorting, without redirecting named planets to siblings", () => {
  const wasp = {start:"2013-08-30T21:48:38Z", end:"2013-08-31T02:04:32Z", frames:5060};
  const expected = archiveTiming({...wasp, target:"WASP-3"});
  assert.equal(expected.rank, 0);
  assert.deepEqual(liverpoolTiming({...wasp, target:"WASP-3_field_center", host:"WASP-3"}), expected);
  assert.deepEqual(liverpoolTiming({...wasp, target:"WASP-3_field_center"}), expected);
  assert.deepEqual(liverpoolTiming({...wasp, target:"Unresolved alias", host:"WASP-3"}), expected);
  assert.equal(liverpoolTiming({...wasp, target:"Unknown c", host:"WASP-3"}).rank, 3);
  assert.equal(liverpoolTiming({...wasp, target:"TIC 123.02", host:"WASP-3"}).rank, 3);
});

test("the cached list leaves out nights with no transit to measure, and keeps submitted and flagged ones", async () => {
  const { archiveNoTransit } = await import("../src/lib/microobservatory.ts");
  const { liverpoolTiming } = await import("../src/lib/archive-candidates.ts");
  // One of the two-minute sequences Liverpool took on HAT-P-1 every night in spring 2012.
  const brief = { ...run, id: "brief", target: "HAT-P-1", host: "HAT-P-1", start: "2012-05-30T05:08:45Z", end: "2012-05-30T05:10:43Z", frames: 40 };
  const timing = liverpoolTiming(brief);
  assert.equal(timing.rank, 5);
  assert.match(timing.label, /^HAT-P-1 b · only 2 min of data; the transit lasts \d\.\d h$/);
  assert.equal(archiveNoTransit({ ...brief, timing }), true);
  for (const rank of [0, 0.5, 1, 2.5, 3, 3.5]) assert.equal(archiveNoTransit({ ...brief, timing: { rank, label: "" } }), false, String(rank));
  for (const rank of [4, 5, 6]) assert.equal(archiveNoTransit({ ...brief, timing: { rank, label: "" } }), true, String(rank));
  // Unknown timing is not a verdict.
  assert.equal(archiveNoTransit({ ...brief, timing: undefined }), false);
  // A night the person flagged or already submitted stays listed, at the bottom, with its mark.
  assert.equal(archiveNoTransit({ ...brief, timing, badData: true }), false);
  assert.equal(archiveNoTransit({ ...brief, timing, submissions: [{ id: "1" }] }), false);
  assert.equal(archiveNoTransit({ ...brief, timing, import_error: "Unknown filter" }), false);
});

test("LT uses the LCO session sort order for coverage, date, and host name", () => {
  const base = {...run, start:"2019-01-25T23:30:00Z", end:"2019-01-26T03:30:00Z", timing:{rank:1}};
  const short = {...base,id:"short",start:"2025-01-01T00:00:00Z",end:"2025-01-01T00:04:00Z", frames:800};
  const complete = {...base,id:"complete",timing:{rank:0}};
  const submitted = {...complete,id:"submitted",history:[{submitted:true}]};
  const blocked = {...complete,id:"blocked",import_error:"Unknown filter"};
  assert.equal(liverpoolSpanMinutes(base),240);
  assert.deepEqual([blocked,short,submitted,base,complete].sort(compareLiverpoolRuns).map(r=>r.id),
    ["complete","short",base.id,"submitted","blocked"]);
  assert.equal([complete, short].sort((a,b) => compareLiverpoolRuns(a,b,"newest"))[0].id, "short");
  const names = [{...short,host:"WASP-10"}, {...base,host:"WASP-2"}];
  assert.equal(names.sort((a,b) => compareLiverpoolRuns(a,b,"name"))[0].host, "WASP-2");
});

test("a sequence far shorter than the transit ranks below every night that could give a light curve", () => {
  const at = (start, end, frames = 80) => archiveTiming({ target: "HAT-P-12 b", start, end, frames });
  // Two real Liverpool RISE sequences: minutes of data against a transit of about 2.3 hours.
  const inside = at("2012-06-01T21:11:15Z", "2012-06-01T21:13:48Z", 39), away = at("2013-05-08T02:40:03Z", "2013-05-08T02:45:22Z");
  for (const short of [inside, away]) {
    assert.equal(short.rank, 5);
    assert.match(short.label, /^HAT-P-12 b · only \d+ min of data; the transit lasts 2\.\d h$/);
  }
  // A night-long window keeps its ordinary verdict, whether or not a transit falls in it.
  const night = at("2012-06-01T20:00:00Z", "2012-06-02T02:00:00Z", 3000);
  assert.ok(night.rank < 5, String(night.rank));
  assert.doesNotMatch(night.label, /only .* of data/);
  // Just over half the transit is still judged by where the transit falls.
  assert.doesNotMatch(at("2012-06-01T20:00:00Z", "2012-06-01T21:15:00Z", 900).label, /only .* of data/);
  // Too few frames stays the stronger reason.
  assert.equal(at("2012-06-01T21:11:15Z", "2012-06-01T21:11:30Z", 3).rank, 8);
});

test("an eclipsing binary host with no predicted planet transit ranks below every night that could give a planet's light curve", () => {
  // Liverpool RISE proposal PL25A11 observed these hosts' stellar eclipses in 2025.
  const primary = liverpoolTiming({ target: "Kepler47", host: "Kepler-47", start: "2025-08-12T00:13:51Z", end: "2025-08-12T02:41:28Z", frames: 178 });
  assert.deepEqual(primary, { rank: 6, label: "Kepler-47 · eclipsing binary host · stellar eclipse predicted ≈ 2025-08-12 02:30 UTC · no predicted planet transit" });
  const ingress = liverpoolTiming({ target: "Kepler1647", host: "Kepler-1647", start: "2025-07-21T22:57:59Z", end: "2025-07-22T01:04:32Z", frames: 380 });
  assert.deepEqual(ingress, { rank: 6, label: "Kepler-1647 · eclipsing binary host · stellar eclipse predicted ≈ 2025-07-22 02:50 UTC · no predicted planet transit" });
  // The other eclipse of the orbit, which the index does not time, and a planet whose own timing is unpublished.
  const secondary = liverpoolTiming({ target: "Kepler1647", host: "Kepler-1647", start: "2025-07-17T00:14:18Z", end: "2025-07-17T03:24:38Z", frames: 571 });
  assert.deepEqual(secondary, { rank: 6, label: "Kepler-1647 · eclipsing binary host · no predicted planet transit" });
  assert.deepEqual(archiveTiming({ target: "Kepler-453", start: "2025-08-16T18:00:00Z", end: "2025-08-16T23:00:00Z", frames: 300 }),
    { rank: 6, label: "Kepler-453 · eclipsing binary host · no predicted planet transit" });
  // A prediction three days away with a ±150 h uncertainty is not a reason to list a stellar eclipse above clear misses.
  assert.equal(liverpoolTiming({ target: "Kepler-1661", host: "Kepler-1661", start: "2025-08-18T22:20:43Z", end: "2025-08-19T03:13:04Z", frames: 585 }).rank, 6);
  const run = { id: "run", provider: "liverpool", frames: 100, start: "2025-08-12T00:13:51Z", end: "2025-08-12T02:41:28Z" };
  const order = [{ ...run, id: "submitted", timing: { rank: 0 }, history: [{ submitted: true }] }, { ...run, id: "eclipse", timing: primary },
    { ...run, id: "short", timing: { rank: 5 } }, { ...run, id: "miss", timing: { rank: 4 } }].sort(compareLiverpoolRuns).map(item => item.id);
  assert.deepEqual(order, ["miss", "short", "eclipse", "submitted"]);
});

test("a planet transit predicted for an eclipsing binary host keeps its verdict with the binary as a caveat", () => {
  const planet = archiveTiming({ target: "Kepler-47", start: "2025-08-16T18:00:00Z", end: "2025-08-16T23:00:00Z", frames: 300 });
  assert.equal(planet.rank, 1.5);
  assert.match(planet.label, /^Kepler-47 b · predicted midpoint ≈ 2025-08-16 20:36 UTC · midpoint in window, duration unknown · .* · eclipsing binary host$/);
  // Too few frames and too short a sequence stay the stronger reasons.
  assert.equal(archiveTiming({ target: "Kepler-47", start: "2025-08-16T18:00:00Z", end: "2025-08-16T18:00:40Z", frames: 3 }).rank, 8);
  assert.match(archiveTiming({ target: "TOI-1338 A", start: "2025-08-16T18:00:00Z", end: "2025-08-16T23:00:00Z", frames: 300 }).label, /only 5\.0 h of data/);
  // An ordinary host is untouched.
  assert.deepEqual(archiveTiming({ target: "WASP-12", start: "2017-02-25T22:00:00Z", end: "2017-02-26T03:00:00Z", frames: 300 }),
    { rank: 0, label: "WASP-12 b · predicted midpoint ≈ 2017-02-26 00:31 UTC · full transit in window" });
});

test("a night EXOTIC would search at the wrong time is ranked by the publication's own transit", () => {
  // L 98-59 b from LCO, 2025-01-24: NASA's newest row gives only a period rounded to 2.25 d, which EXOTIC pairs with
  // Schwarz et al.'s transit time and so searches a day before the transit in these frames.
  const night = archiveTiming({ target: "L 98-59 b", start: "2025-01-24T20:03:00Z", end: "2025-01-24T22:43:00Z", frames: 189 });
  assert.deepEqual(night, { rank: .5, label: "L 98-59 b · published midpoint ≈ 2025-01-24 21:31 UTC (Schwarz et al. 2026) · full transit in window · EXOTIC searches 23.8 h earlier unless the published time is chosen at review" });
  // The night before holds EXOTIC's predicted time but no published transit: it ranks with the nights that have none.
  const before = archiveTiming({ target: "L 98-59 b", start: "2025-01-23T20:03:00Z", end: "2025-01-23T22:43:00Z", frames: 189 });
  assert.equal(before.rank, 4);
  assert.match(before.label, /^L 98-59 b · published midpoint ≈ 2025-01-24 21:31 UTC \(Schwarz et al\. 2026\) · no predicted transit · EXOTIC pairs this time with Weisserman et al\. 2026’s period and searches 23\.8 h earlier$/);
  // Only part of the published transit in the frames: the review cannot offer its midpoint, so EXOTIC cannot fit it.
  const partial = archiveTiming({ target: "L 98-59 b", start: "2025-01-24T22:10:00Z", end: "2025-01-25T01:00:00Z", frames: 189 });
  assert.equal(partial.rank, 4); assert.match(partial.label, /transit end only · EXOTIC pairs this time/);
});

test("a published forecast of individual transits decides the verdict inside the dates it covers", () => {
  // Three Liverpool IO:O windows on TRAPPIST-1. NASA's linear prediction puts no transit in the first two and one in the third.
  const at = (start, end) => liverpoolTiming({ target: "TRAPPIST-1", host: "TRAPPIST-1", start, end, frames: 80 });
  assert.deepEqual(at("2020-10-29T21:49:13Z", "2020-10-29T23:15:00Z"),
    { rank: 0, label: "TRAPPIST-1 c · published midpoint ≈ 2020-10-29 22:33 UTC · full transit in window" });
  assert.deepEqual(at("2021-08-27T01:54:18Z", "2021-08-27T03:51:10Z"),
    { rank: 0, label: "TRAPPIST-1 e · published midpoint ≈ 2021-08-27 02:58 UTC · full transit in window" });
  const none = at("2018-07-22T02:02:20Z", "2018-07-22T04:58:35Z");
  assert.equal(none.rank, 4);
  assert.match(none.label, /^TRAPPIST-1 [b-h] · published midpoint ≈ 2018-07-2\d \d\d:\d\d UTC · no predicted transit$/);
  // A transit cut off by the end of the frames, and a sequence shorter than any transit.
  assert.deepEqual(at("2018-06-16T03:28:00Z", "2018-06-16T04:10:00Z"),
    { rank: 2, label: "TRAPPIST-1 d · published midpoint ≈ 2018-06-16 04:50 UTC · transit start only" });
  assert.equal(at("2016-09-19T21:33:00Z", "2016-09-19T21:43:00Z").rank, 5);
  // Past the forecast's last date the linear prediction and its caveats return.
  const later = at("2030-06-02T00:00:00Z", "2030-06-02T06:00:00Z");
  assert.match(later.label, /predicted midpoint ≈ .* · transit times vary/);
  assert.equal(later.rank % 1, .5);
});
