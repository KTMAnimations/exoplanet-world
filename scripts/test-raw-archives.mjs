import { ArchiveTiming } from "../src/lib/archive-timing.ts";
import { liverpoolTiming } from "../src/lib/archive-candidates.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { RAW_ARCHIVES, compareRawArchiveRuns, rawArchiveProvider, rawArchiveQuality, rawArchiveQuery, rawArchiveSourceName, rawArchiveSpanMinutes } from "../src/lib/raw-archives.ts";
import { archiveDatasetKey, archiveDatasetFlagKeys, isArchiveDataset, isBadArchiveDataset } from "../src/lib/archive-flags.ts";

const esoSearch = { target: "WASP-46", night: "2021-07-15", instrument: "SPECULOOS3" };
const noirSearch = { target: "WASP-19", night: "2018-01-06", telescope: "ct09m", instrument: "ccd_imager" };
const esoRun = { id: "e".repeat(64), provider: "eso", target: "WASP-46", host: "WASP-46", host_status: "confirmed", night: esoSearch.night,
  telescope: "SPECULOOS-South Ganymede", site: "Paranal", camera: "SPECULOOS3", filter: "r'", exposure: 20, dataset_scope: "0107.A-9008",
  frames: 528, darks: 0, start: "2021-07-16T01:03:00Z", end: "2021-07-16T03:58:00Z", airmass_min: 1.05, airmass_max: 1.4, seeing: 1.1,
  query: esoSearch, files: [{ url: "private transport" }], science_files: ["SPECU3.2021-07-16T01-03-00.000.fits.fz"] };

test("each raw archive validates its own query shape", () => {
  assert.deepEqual(rawArchiveQuery("eso", esoSearch), esoSearch);
  assert.deepEqual(rawArchiveQuery("noirlab", noirSearch), noirSearch);
  assert.equal(rawArchiveProvider("eso"), "eso");
  assert.throws(() => rawArchiveProvider("liverpool"), Response);
  for (const [provider, query] of [
    ["eso", { ...esoSearch, instrument: "SPECULOOS5" }],
    ["eso", { ...esoSearch, telescope: "ct09m" }],
    ["eso", { ...esoSearch, night: "2021-02-30" }],
    ["eso", { ...esoSearch, target: "" }],
    ["noirlab", { ...noirSearch, instrument: "y4kcam" }],
    ["noirlab", { target: "WASP-19", night: "2018-01-06", instrument: "ccd_imager" }],
    ["noirlab", { ...noirSearch, instrument: "goodman" }],
  ]) assert.throws(() => rawArchiveQuery(provider, query), Response, JSON.stringify(query));
});

test("observations with equal transit coverage sort by observing conditions, then newest", () => {
  const clean = { ...esoRun, id: "1".repeat(64), timing: { rank: 0, label: "" } };
  const lowAltitude = { ...clean, id: "2".repeat(64), airmass_max: 2.7, start: "2023-01-01T00:00:00Z" };
  const poorSeeing = { ...clean, id: "3".repeat(64), seeing: 3.2, start: "2024-01-01T00:00:00Z" };
  const partial = { ...clean, id: "4".repeat(64), timing: { rank: 1, label: "" } };
  const short = { ...clean, id: "5".repeat(64), frames: 30 };
  assert.equal(rawArchiveQuality(clean), 0);
  assert.equal(rawArchiveQuality(lowAltitude), 2);
  assert.equal(rawArchiveQuality(poorSeeing), 1);
  assert.equal(rawArchiveQuality(short), 1);
  //unknown conditions are not a problem
  assert.equal(rawArchiveQuality({ frames: 200, airmass_max: null, seeing: undefined }), 0);
  const order = [partial, lowAltitude, poorSeeing, short, clean].sort((a, b) => compareRawArchiveRuns(a, b)).map(run => run.id[0]);
  assert.deepEqual(order, ["1", "3", "5", "2", "4"]);
  //other orders ignore conditions
  assert.deepEqual([clean, poorSeeing].sort((a, b) => compareRawArchiveRuns(a, b, "newest")).map(run => run.id[0]), ["3", "1"]);
});

test("source names carry the archive prefix the workspace recognises", () => {
  assert.equal(rawArchiveSourceName("eso", esoRun), "ESO-WASP-46-2021-07-15.zip");
  assert.equal(rawArchiveSourceName("noirlab", { target: "WASP-19", night: "2018-01-06" }), "NOIRLab-WASP-19-2018-01-06.zip");
  assert.equal(RAW_ARCHIVES.noirlab.instruments.soi, "SOAR SOI");
  assert.equal(Math.round(rawArchiveSpanMinutes(esoRun)), 175);
});

//compare sandbox responses as plain data
const plain = response => JSON.parse(JSON.stringify(response));

function routes(provider, { active = false, importError = null, history = [], workerFailure = false, nameless = false,
  listingGate, changes = {}, preflight = async () => undefined } = {}) {
  const calls = [];
  const bad = new Set();
  const search = provider === "eso" ? esoSearch : noirSearch;
  const run = provider === "eso" ? esoRun : { ...esoRun, id: "f".repeat(64), provider, target: "WASP-19", host: "WASP-19", camera: "ccd_imager",
    telescope: "CTIO 0.9 m", night: noirSearch.night, start: "2018-01-07T01:00:00Z", end: "2018-01-07T04:00:00Z", query: noirSearch };
  const mocks = {
    "node:crypto": { randomUUID: () => "new-job" },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: 200, ...options }) }, after: fn => calls.push({ after: fn }) },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    "@/lib/site-update": { SITE_UPDATING: "Updating", siteUpdating: async () => false },
    "@/lib/archive-timing": { ArchiveTiming },
    "@/lib/auto-import-check": { autoImportCheck: async selected => { calls.push({ preflight: selected }); return preflight(selected); },
      warmAutoTarget: async name => { calls.push({ warmed: name }); } },
    "@/lib/archive-candidates": { liverpoolTiming },
    "@/lib/request-body": { jsonBody: async request => request.json() },
    "@/lib/session": { requireUser: async () => ({ id: "owner", observerCode: "TEST" }), assertSameOrigin: () => {} },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: sql.startsWith("SELECT id") ? active ? Array.from({ length: 10 }, (_, i) => ({ id: String(i) })) : [] : [{ id: "new-job" }] }; } },
    "@/lib/jobs": { serializeJob: job => job },
    "@/lib/worker": {
      browseRawArchive: async (name, query, selected) => {
        calls.push({ browse: { name, query, selected } });
        if (selected && listingGate) await listingGate;
        return { runs: [{ ...run, import_error: importError, ...changes }], truncated: false };
      },
      browseRecentRawArchive: async name => { calls.push({ recent: name }); return { runs: [run, { ...run, id: "0".repeat(64), timing: undefined, target: "Not-A-Planet-1", host: undefined },
        ...(nameless ? [{ ...run, id: "1".repeat(64), target: "" }] : [])], truncated: false }; },
      createWorkerJob: async input => { calls.push({ worker: input }); if (workerFailure) throw new Response("Archive unavailable", { status: 502 }); },
    },
    "@/lib/archive-flags": { knownSubmittedDatasets: async () => new Map(), rememberSubmittedDatasets: async () => {}, archiveDatasetKey, archiveDatasetFlagKeys, isArchiveDataset,
      flagArchiveDataset: async (owner, dataset, value) => { calls.push({ flag: value }); if (value) bad.add(archiveDatasetKey(dataset)); },
      rememberArchiveImport: async (owner, id) => calls.push({ receipt: id }), forgetArchiveImport: async () => {},
      badArchiveDatasets: async () => bad, isBadArchiveDataset },
    "@/lib/observation-history": { archiveImportHistory: async () => new Map([[archiveDatasetKey(run), history]]) },
    "@/lib/aavso-observations": { recentAavsoObservations: () => undefined, aavsoObservations: async () => [] },
    "@/lib/raw-archives": { RAW_ARCHIVES, compareRawArchiveRuns, rawArchiveQuery, rawArchiveSourceName },
  };
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/raw-archive-route.ts", import.meta.url), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports, require: key => mocks[key], Response, URL, Set, Map, console, Date, Error, Promise });
  const handlers = exports.rawArchiveRoutes(provider);
  const url = `https://example.test/api/${provider}`;
  return { calls, run, search,
    get: (params = "") => handlers.GET(new Request(url + params)).then(plain),
    post: body => handlers.POST(new Request(url, { method: "POST", body: JSON.stringify(body) })).then(plain),
    flag: body => handlers.PUT(new Request(url, { method: "PUT", body: JSON.stringify(body) })).then(plain) };
}

test("selected NOIRLab labels preserve sequence numbers and filter settings through import and flagging", async () => {
  for (const [target, host] of [["K2-33 #4 g-SDSS", "K2-33"], ["GJ 367 filter1 = dia, filter2 = v", "GJ 367"],
    ["HATS563-025 filter1 = dia, filter2 = r", "HATS-74 A"]]) {
    const query = { ...noirSearch, target };
    const route = routes("noirlab", { changes: { query, target, host } });
    const body = { runId: route.run.id, query };
    assert.throws(() => rawArchiveQuery("noirlab", query), Response);
    assert.throws(() => rawArchiveQuery("eso", { ...esoSearch, target }, "selection"), Response);
    assert.equal((await route.post({ ...body, runId: "invalid" })).status, 422);
    assert.equal((await route.post(body)).status, 202);
    assert.equal((await route.post({ ...body, auto: true })).status, 202);
    assert.equal((await route.flag({ ...body, bad: true })).status, 200);
    assert.deepEqual(route.calls.filter(c => c.browse).map(c => c.browse.selected), Array(3).fill(route.run.id));
    assert.deepEqual(route.calls.filter(c => c.worker).map(c => c.worker.archiveQuery), [query, query]);
    assert.equal(route.calls.find(c => c.preflight).preflight.target, host);
  }
  for (const target of ["invalid/name", "control\ncharacter", "X".repeat(81)]) {
    assert.throws(() => rawArchiveQuery("noirlab", { ...noirSearch, target }, "selection"), Response);
  }
});

test("NOIRLab field filters use the catalog host without replacing named planets", async () => {
  for (const [target, filter, expected] of [["NGC2215b", "dia b", "TOI-2538"], ["NGC2215r", "dia b", "NGC2215r"],
    ["WASP-19 b", "dia b", "WASP-19 b"]]) {
    const route = routes("noirlab", { changes: { target, host: "TOI-2538", archive_filter: filter } });
    assert.equal((await route.post({ runId: route.run.id, query: { ...noirSearch, target }, auto: true })).status, 202);
    assert.equal(route.calls.find(c => c.preflight).preflight.target, expected);
  }
});

test("NOIRLab observing notes skip name lookup and keep the archive selection", async () => {
  for (const [target, host, filter, expected] of [
    ["test", "GJ 367", "Cousins I", "GJ 367"],
    ["GJ0367 at V for PI", "GJ 367", "Johnson V", "GJ 367"],
    ["LP771-095ABC at V", "LTT 1445 A", "Johnson V", "LTT 1445 A"],
    ["wasp23_I_130104", "WASP-23", "Cousins I", "WASP-23"],
    ["GJ0367 at V for PI", "GJ 367", "Johnson B", "GJ0367 at V for PI"],
    ["WASP-23 b", "WASP-23", "Cousins I", "WASP-23 b"],
  ]) {
    const query = { ...noirSearch, target };
    const route = routes("noirlab", { changes: { query, target, host, filter } });
    assert.equal((await route.post({ runId: route.run.id, query, auto: true })).status, 202);
    assert.equal(route.calls.find(c => c.preflight).preflight.target, expected);
    assert.deepEqual(route.calls.find(c => c.worker).worker.archiveQuery, query);
  }
});

test("warming public targets starts only after a successful Auto import", async () => {
  for (const provider of ["eso", "noirlab"]) {
    for (const [options, auto] of [[{}, true], [{ workerFailure: true }, true], [{}, false], [{ active: true }, true]]) {
      const route = routes(provider, options);
      const result = await route.post({ runId: route.run.id, query: route.search, auto, nextTarget: "WASP-1" });
      const deferred = route.calls.filter(call => call.after);
      assert.equal(deferred.length, Number(auto && result.status === 202));
      assert.equal(route.calls.some(call => call.warmed), false);
      if (deferred.length) {
        await deferred[0].after();
        assert.equal(route.calls.at(-1).warmed, "WASP-1");
        assert.equal(route.calls.find(call => call.worker).worker.nextTarget, undefined);
      }
    }
  }
});

async function pendingSelection(options = {}, body = {}) {
  let release;
  const listingGate = new Promise(resolve => { release = resolve; });
  const route = routes("noirlab", { ...options, listingGate });
  await route.get();
  if (options.bad) await route.flag({ runId: route.run.id, query: route.search, bad: true });
  const selected = route.post({ runId: route.run.id, query: route.search, auto: true, ...body });
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(!route.calls.some(call => call.sql?.startsWith("INSERT") || call.worker));
  return { release, selected, calls: route.calls, checks: () => route.calls.filter(call => call.preflight) };
}

test("a matching public index starts one catalog check while the worker verifies the sequence", async () => {
  const pending = await pendingSelection();
  assert.equal(pending.checks().length, 1);
  pending.release();
  assert.equal((await pending.selected).status, 202);
  assert.equal(pending.checks().length, 1);
  assert.equal(pending.calls.filter(call => call.worker).length, 1);
});

test("the worker's verified run determines the final catalog check", async () => {
  const pending = await pendingSelection({ changes: { host: "Changed" },
    preflight: async run => run.host === "Changed" ? { status: 409, body: { review: true } } : undefined });
  assert.equal(pending.checks().length, 1);
  pending.release();
  assert.deepEqual(await pending.selected, { status: 409, body: { review: true } });
  assert.deepEqual(pending.checks().map(call => call.preflight.host), ["WASP-19", "Changed"]);
  assert.ok(!pending.calls.some(call => call.sql?.startsWith("INSERT") || call.worker));
});

test("a discarded early catalog failure cannot supersede archive verification", async () => {
  const pending = await pendingSelection({ importError: "Flats missing", preflight: async () => { throw Error("Offline"); } });
  assert.equal(pending.checks().length, 1);
  pending.release();
  const response = await pending.selected;
  assert.equal(response.status, 422);
  assert.equal(response.body.error, "Flats missing");
  assert.ok(!pending.calls.some(call => call.sql?.startsWith("INSERT") || call.worker));
});

test("account history and flags, manual mode and mismatched searches skip early catalog work", async () => {
  for (const [options, body, status, checks] of [
    [{ history: [{ id: "old", receiptId: null }] }, {}, 409, 0],
    [{ bad: true }, {}, 409, 0],
    [{}, { auto: false }, 202, 0],
    [{}, { query: { ...noirSearch, night: "2018-01-07" } }, 202, 1],
  ]) {
    const pending = await pendingSelection(options, body);
    assert.equal(pending.checks().length, 0);
    pending.release();
    assert.equal((await pending.selected).status, status);
    assert.equal(pending.checks().length, checks);
  }
});

for (const provider of ["eso", "noirlab"]) {
  test(`${provider} leaves out a night with no target name instead of failing the list`, async () => {
    const route = routes(provider, { nameless: true });
    const response = await route.get();
    assert.equal(response.status, 200);
    assert.deepEqual(response.body.runs.map(run => run.id).sort(), [route.run.id, "0".repeat(64)].sort());
  });

  test(`${provider} lists the cached index ranked by predicted transit coverage, without frame URLs`, async () => {
    const route = routes(provider);
    const response = await route.get();
    assert.equal(response.status, 200);
    assert.deepEqual(route.calls.filter(call => call.recent), [{ recent: provider }]);
    const [first] = response.body.runs;
    assert.equal(first.id, route.run.id);
    assert.equal(first.files, undefined);
    assert.equal(first.science_files, undefined);
    assert.equal(typeof first.timing.rank, "number");
    assert.ok(response.body.runs.every((run, index, runs) => index === 0 || runs[index - 1].timing.rank <= run.timing.rank));
  });

  test(`${provider} imports a verified sequence as an archive observation`, async () => {
    const route = routes(provider);
    const response = await route.post({ runId: route.run.id, query: route.search });
    assert.equal(response.status, 202);
    const insert = route.calls.find(call => call.sql?.startsWith("INSERT INTO jobs"));
    assert.equal(insert.values[2], `${RAW_ARCHIVES[provider].prefix}${route.run.target}-${route.run.night}.zip`);
    assert.equal(insert.values[3], `Queued for ${RAW_ARCHIVES[provider].label} import`);
    const worker = route.calls.find(call => call.worker).worker;
    assert.deepEqual({ provider: worker.archiveProvider, run: worker.archiveRun, query: worker.archiveQuery, inspect: worker.inspectOnly },
      { provider, run: route.run.id, query: route.search, inspect: true });
    assert.equal(route.calls.find(call => call.browse).browse.selected, route.run.id);
  });

  test(`${provider} refuses unusable sequences before creating an observation`, async () => {
    const refused = routes(provider, { importError: "Bias, dark or flat frames are missing for this night." });
    const response = await refused.post({ runId: refused.run.id, query: refused.search });
    assert.equal(response.status, 422);
    assert.match(response.body.error, /missing/);
    assert.ok(!refused.calls.some(call => call.sql?.startsWith("INSERT")));
    const repeated = routes(provider, { history: [{ id: "old", receiptId: null }] });
    assert.deepEqual((await repeated.post({ runId: repeated.run.id, query: repeated.search })).body, { confirmationRequired: true });
    const busy = routes(provider, { active: true });
    assert.equal((await busy.post({ runId: busy.run.id, query: busy.search })).status, 409);
    const wrong = routes(provider);
    assert.equal((await wrong.post({ runId: wrong.run.id, query: { ...wrong.search, instrument: "x" } })).status, 422);
  });

  test(`${provider} marks a failed worker start on the observation`, async () => {
    const route = routes(provider, { workerFailure: true });
    const response = await route.post({ runId: route.run.id, query: route.search });
    assert.equal(response.status, 502);
    assert.ok(route.calls.some(call => call.sql?.startsWith("UPDATE jobs SET state = 'failed'")));
  });

  test(`${provider} flags a dataset as bad for this account`, async () => {
    const route = routes(provider);
    const response = await route.flag({ runId: route.run.id, query: route.search, bad: true });
    assert.deepEqual(response.body, { badData: true });
    assert.deepEqual(route.calls.filter(call => "flag" in call), [{ flag: true }]);
  });
}

test("combined NOIRLab sequences preserve each exposure's prior receipt and flags", () => {
  const combined = { ...esoRun, provider: "noirlab", exposure: 4, exposures: [4, 5, 6] };
  const older = [4, 5, 6].map(exposure => archiveDatasetKey({ ...combined, exposure, exposures: undefined }));
  const key = archiveDatasetKey(combined);
  assert.ok(!older.includes(key));
  assert.deepEqual(archiveDatasetFlagKeys(combined), [key, ...older]);
  assert.equal(isBadArchiveDataset(combined, new Set([older[1]])), true);
  for (const exposures of [[4], [4, 4], [4, 2], [4, NaN], [3, 4]]) {
    assert.equal(isArchiveDataset({ ...combined, exposures }), false);
  }
});

test("a mixed NOIRLab import finds an earlier single exposure in account history", async () => {
  const r = routes("noirlab", { changes: { exposure: 4, exposures: [4, esoRun.exposure] }, history: [{ id: "old", receiptId: "123" }] });
  const response = await r.post({ runId: r.run.id, query: r.search });
  assert.equal(response.status, 409);
  assert.equal(response.body.confirmationRequired, true);
  assert.equal(r.calls.some(call => call.worker), false);
});

test("NOIRLab prioritizes opening the list and pauses refreshes in hidden tabs", async () => {
  const exports = {}, effects = [], requests = [], timers = new Set(), listeners = new Set();
  const document = { hidden: false, addEventListener: (_, fn) => listeners.add(fn), removeEventListener: (_, fn) => listeners.delete(fn) };
  const mocks = {
    react: { useEffect: fn => effects.push(fn), useState: value => [value, () => {}], useRef: current => ({ current }), useMemo: fn => fn() },
    "react/jsx-runtime": { jsx() {}, jsxs() {} },
    "./archive-frame-filter": { frameBounds: () => ({ minimum: 0, maximum: 1000 }) },
    "./auto-picks": { ARCHIVE_PAGE: 12, autoPickShown: limit => limit },
    "@/lib/raw-archives": { RAW_ARCHIVES },
    "@/components/archive-transit-timing": { useArchiveTransitTiming: () => ({}) },
    "@/lib/api-response": { readApiResponse: async () => ({ runs: [] }) },
  };
  const source = readFileSync(new URL("../src/components/raw-archive-browser.tsx", import.meta.url), "utf8");
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, {
    exports, require: name => mocks[name] ?? {}, document, AbortSignal, AbortController,
    setTimeout: fn => { timers.add(fn); return fn; }, clearTimeout: fn => timers.delete(fn),
    fetch: async (url, init) => requests.push([url, init.priority]),
  });
  exports.RawArchiveBrowser({ provider: "noirlab", onImported: assert.fail });
  const cleanup = effects.map(fn => fn());
  await new Promise(setImmediate);
  assert.deepEqual(requests, [["/api/noirlab", "high"]]);
  const tick = async () => {
    assert.equal(timers.size, 1);
    const [fn] = timers;
    timers.delete(fn);
    fn();
    await new Promise(setImmediate);
  };
  document.hidden = true;
  await tick();
  assert.equal(requests.length, 1);
  document.hidden = false;
  for (const resume of listeners) resume();
  await tick();
  assert.deepEqual(requests[1], ["/api/noirlab", "low"]);
  for (const stop of cleanup) stop?.();
  assert.equal(listeners.size + timers.size, 0);
});
