import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import { parseQuickLook, quickLookPlot } from "../src/lib/quick-look.ts";

const require = createRequire(import.meta.url);
const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
const preview = { version: 1, source: "EXOTIC 4.3.1 selected least-squares fit", startBjd: 2459000,
  points: [[0, 1, .001], [1, .98, .002], [2, 1, .001]], model: [[0, 1], [1, .98], [2, 1]] };

function load(path, mocks, extra = {}) {
  const exports = {};
  mocks["@/lib/execution-context"] ??= { useObservationFetch: () => extra.fetch };
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), ...extra });
  return exports;
}

function route({ signedIn = true, owned = true, state = "running", error = null, content = JSON.stringify(preview), size = 1000, missing = false, registration } = {}) {
  const reads = [], queries = [];
  const { GET } = load("../src/app/api/jobs/[id]/quick-look/route.ts", {
    "next/server": { NextResponse: { json: (body, init) => ({ body, ...init }) } },
    "@/lib/session": { requireUser: async () => { if (!signedIn) throw new Response("Sign in", { status: 401 }); return { id: "owner" }; } },
    "@/lib/db": { query: async (sql, values) => { queries.push({ sql, values }); return { rows: owned ? [{ state, error }] : [] }; } },
    "@/lib/quick-look": { parseQuickLook },
    "node:fs/promises": { stat: async file => { reads.push(file); if (missing || file.endsWith("registration.json") && registration === undefined) throw Error("ENOENT"); return { size }; },
      readFile: async file => { reads.push(file); return file.endsWith("registration.json") ? registration : content; } },
  }, { Response, process: { env: { EXOPLANET_WORLD_WORK_ROOT: "/work" } } });
  return { call: (jobId = id) => GET(new Request("https://example.test"), { params: Promise.resolve({ id: jobId }) }), reads, queries };
}

test("quick-look requires sign-in and exact account ownership before reading data", async () => {
  for (const [options, status] of [[{ signedIn: false }, 401], [{ owned: false }, 404]]) {
    const f = route(options);
    assert.equal((await f.call()).status, status);
    assert.equal(f.reads.length, 0);
  }
  const f = route();
  const result = await f.call();
  assert.deepEqual(JSON.parse(JSON.stringify(result.body.preview)), preview);
  assert.deepEqual(Array.from(f.queries[0].values), [id, "owner"]);
  assert.match(f.queries[0].sql, /user_id = \$2/);
  assert.equal(result.headers["Cache-Control"], "private, no-store");
  assert.ok(f.reads.every(file => file === `/work/${id}/quick-look.json`));
});

test("old previews are not served while queued, in review, or after termination", async () => {
  for (const state of ["queued", "ready", "succeeded", "failed", "cancelled", "deleting"]) {
    const f = route({ state });
    assert.equal((await f.call()).body.preview, null);
    assert.equal(f.reads.length, 0);
  }
  const f = route();
  assert.equal((await f.call("../../somewhere")).status, 404);
  assert.equal(f.reads.length, 0);
});

test("a run stopped because no predicted transit fell in the frames keeps its preliminary curve", async () => {
  const stopped = "EXOTIC reduction failed: EXOTIC's predicted mid-transit is outside these frames, so it could not fit a transit.";
  const f = route({ state: "failed", error: stopped });
  assert.deepEqual(JSON.parse(JSON.stringify((await f.call()).body.preview)), preview);
  for (const error of [null, "EXOTIC reduction failed: FITS image has no finite pixels."]) {
    const other = route({ state: "failed", error });
    assert.equal((await other.call()).body.preview, null);
    assert.equal(other.reads.length, 0);
  }
});

test("missing, partial, oversized, and invalid snapshots stay optional", async () => {
  for (const options of [{ missing: true }, { content: "{" }, { content: "null" }, { size: 5e6 }, { content: JSON.stringify({ ...preview, version: 9 }) }]) {
    const f = route(options);
    assert.equal((await f.call()).body.preview, null);
    if (options.size) assert.equal(f.reads.length, 2, 'Neither oversized file is read');
  }
});

const registering = { version: 1, source: "EXOTIC 4.3.1 aperture sums during registration", startBjd: 2460000.5,
  points: [[0, 1, 0], [1, .99, 0], [2, 1.01, 0]], model: [], frames: 30, total: 180 };

test("a run still registering frames shows its growing light curve until EXOTIC's quick look exists", async () => {
  const early = route({ missing: false, content: "{", registration: JSON.stringify(registering) });
  assert.deepEqual(JSON.parse(JSON.stringify((await early.call()).body.preview)), registering);
  const later = route({ registration: JSON.stringify(registering) });
  assert.equal((await later.call()).body.preview.source, preview.source, "EXOTIC's preliminary fit replaces it");
  const ended = route({ state: "succeeded", registration: JSON.stringify(registering) });
  assert.equal((await ended.call()).body.preview, null); assert.equal(ended.reads.length, 0);
  for (const bad of [{ ...registering, model: [[0, 1], [1, 1]] }, { ...registering, frames: 0 }, { ...registering, total: 10 }, { ...preview, model: [] }]) {
    assert.equal(parseQuickLook(bad), null);
  }
});

test("the registration plot follows new frames and keeps a few wild frames from flattening the rest", () => {
  const steady = Array.from({ length: 60 }, (_, i) => [i / 10, 1 + (i % 5) * .001, 0]);
  const short = quickLookPlot({ ...registering, points: steady.slice(0, 30) }), long = quickLookPlot({ ...registering, points: steady });
  assert.equal(short.xTicks.at(-1).label, "0.621"); assert.equal(long.xTicks.at(-1).label, "0.746"); assert.equal(long.offset, "+2460000");
  const wild = steady.map((point, i) => i === 40 ? [point[0], 9, 0] : point);
  const framed = quickLookPlot({ ...registering, points: wild });
  assert.ok(Number(framed.yTicks.at(-1).label) < 1.1, "The outlier leaves the plot instead of setting its scale");
  assert.equal(framed.model, "");
});

test("plot validation rejects unusable time series and keeps real flat curves", () => {
  for (const points of [[], [[1, 1, .1], [1, 1, .1], [1, 1, .1]], [[1, 1, .1], [0, 1, .1], [2, 1, .1]],
    [[0, 1, -1], [1, 1, .1], [2, 1, .1]], [[0, NaN, .1], [1, 1, .1], [2, 1, .1]]]) {
    assert.equal(parseQuickLook({ ...preview, points }), null);
  }
  const flat = { ...preview, points: preview.points.map(p => [p[0], 1, 0]), model: [[0, 1], [2, 1]] };
  assert.ok(parseQuickLook(flat));
  for (const data of [preview, flat]) {
    const plot = quickLookPlot(data);
    assert.ok(plot.points && plot.model);
    assert.doesNotMatch(plot.points + plot.errors + plot.model, /NaN|Infinity/);
  }
});

test("quick-look chart labels preliminary data with accessible axes and no final precision claim", () => {
  const React = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  const { QuickLookPlot, QuickLookCurve } = load("../src/components/quick-look-curve.tsx", {
    "@/lib/quick-look": { parseQuickLook, quickLookPlot },
    "./quick-look-curve.module.css": { default: new Proxy({}, { get: (_, key) => key }) },
  });
  const chart = renderToStaticMarkup(React.createElement(QuickLookPlot, { preview }));
  assert.match(chart, /role="img"/);
  assert.match(chart, /Relative flux/);
  assert.match(chart, /Hours from first measurement/);
  assert.match(chart, /Final values may change/);
  assert.match(chart, /<path/);
  assert.doesNotMatch(chart, /SNR|±|Submit/);
  const waiting = renderToStaticMarkup(React.createElement(QuickLookCurve, { jobId: id }));
  assert.equal(waiting, "", "Keep the whole quick-look section hidden until photometry produces a preview");
});

test("a stopped run reads its saved preliminary curve once instead of polling", async () => {
  for (const stopped of [false, true]) {
    const timers = [], requests = []; let state = null;
    const { QuickLookCurve } = load("../src/components/quick-look-curve.tsx", {
      react: { useEffect: callback => { callback(); }, useState: value => [state ?? value, next => { state = next; }], useMemo: callback => callback(), useId: () => "id" },
      "react/jsx-runtime": { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) },
      "@/lib/quick-look": { parseQuickLook, quickLookPlot },
      "./quick-look-curve.module.css": { default: {} },
    }, { fetch: async url => { requests.push(url); return { ok: true, json: async () => ({ preview: null }) }; },
      setTimeout: callback => { timers.push(callback); return timers.length; }, clearTimeout() {}, AbortController });
    QuickLookCurve({ jobId: id, stopped });
    await new Promise(setImmediate);
    assert.equal(requests.length, 1);
    assert.equal(timers.length, stopped ? 0 : 1, stopped ? "A stopped run has no newer preview to wait for" : "A running reduction keeps polling");
  }
});
