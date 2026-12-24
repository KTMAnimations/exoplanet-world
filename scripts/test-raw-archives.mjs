import { ArchiveTiming } from "../src/lib/archive-timing.ts";
import { liverpoolTiming } from "../src/lib/archive-candidates.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { RAW_ARCHIVES, compareRawArchiveRuns, rawArchiveProvider, rawArchiveQuality, rawArchiveQuery, rawArchiveSourceName, rawArchiveSpanMinutes } from "../src/lib/raw-archives.ts";
import { archiveDatasetKey, isArchiveDataset, isBadArchiveDataset } from "../src/lib/archive-flags.ts";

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
  // Unknown conditions are not a problem: the archive may not record them.
  assert.equal(rawArchiveQuality({ frames: 200, airmass_max: null, seeing: undefined }), 0);
  const order = [partial, lowAltitude, poorSeeing, short, clean].sort((a, b) => compareRawArchiveRuns(a, b)).map(run => run.id[0]);
  assert.deepEqual(order, ["1", "3", "5", "2", "4"]);
  // Other orders ignore conditions.
  assert.deepEqual([clean, poorSeeing].sort((a, b) => compareRawArchiveRuns(a, b, "newest")).map(run => run.id[0]), ["3", "1"]);
});

test("source names carry the archive prefix the workspace recognises", () => {
  assert.equal(rawArchiveSourceName("eso", esoRun), "ESO-WASP-46-2021-07-15.zip");
  assert.equal(rawArchiveSourceName("noirlab", { target: "WASP-19", night: "2018-01-06" }), "NOIRLab-WASP-19-2018-01-06.zip");
  assert.equal(RAW_ARCHIVES.noirlab.instruments.soi, "SOAR SOI");
  assert.equal(Math.round(rawArchiveSpanMinutes(esoRun)), 175);
});

// Responses are built inside the route's sandbox; compare them as plain data.
const plain = response => JSON.parse(JSON.stringify(response));

function routes(provider, { active = false, importError = null, history = [], workerFailure = false, nameless = false } = {}) {
  const calls = [];
  const bad = new Set();
  const search = provider === "eso" ? esoSearch : noirSearch;
  const run = provider === "eso" ? esoRun : { ...esoRun, id: "f".repeat(64), provider, target: "WASP-19", host: "WASP-19", camera: "ccd_imager",
    telescope: "CTIO 0.9 m", night: noirSearch.night, start: "2018-01-07T01:00:00Z", end: "2018-01-07T04:00:00Z", query: noirSearch };
  const mocks = {
    "node:crypto": { randomUUID: () => "new-job" },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: 200, ...options }) } },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    "@/lib/site-update": { SITE_UPDATING: "Updating", siteUpdating: async () => false },
    "@/lib/archive-timing": { ArchiveTiming },
    "@/lib/archive-candidates": { liverpoolTiming },
    "@/lib/request-body": { jsonBody: async request => request.json() },
    "@/lib/session": { requireUser: async () => ({ id: "owner", observerCode: "TEST" }), assertSameOrigin: () => {} },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: sql.startsWith("SELECT id") ? active ? Array.from({ length: 10 }, (_, i) => ({ id: String(i) })) : [] : [{ id: "new-job" }] }; } },
    "@/lib/jobs": { serializeJob: job => job },
    "@/lib/worker": {
      browseRawArchive: async (name, query, selected) => { calls.push({ browse: { name, query, selected } }); return { runs: [{ ...run, import_error: importError }], truncated: false }; },
      browseRecentRawArchive: async name => { calls.push({ recent: name }); return { runs: [run, { ...run, id: "0".repeat(64), timing: undefined, target: "Not-A-Planet-1", host: undefined },
        ...(nameless ? [{ ...run, id: "1".repeat(64), target: "" }] : [])], truncated: false }; },
      createWorkerJob: async input => { calls.push({ worker: input }); if (workerFailure) throw new Response("Archive unavailable", { status: 502 }); },
    },
    "@/lib/archive-flags": { knownSubmittedDatasets: async () => new Map(), rememberSubmittedDatasets: async () => {}, archiveDatasetKey, isArchiveDataset,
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
