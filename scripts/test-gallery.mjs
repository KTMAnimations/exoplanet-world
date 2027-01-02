import test from "node:test";
import { inputExpiryLabel } from "../src/lib/observation-inputs.ts";
import { fitSnr, fitSnrFromParams } from "../src/lib/fit-snr.ts";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { PGlite } from "@electric-sql/pglite";
import { deflateRawSync } from "node:zlib";
import { aavsoRecordId, isPublicOutput, primaryReport, publicGraphs, publicOutputs, publicReport, reportMetadata } from "../src/lib/gallery.ts";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createRequire } from "node:module";
import { jobStatusLabel } from "../src/lib/jobs.ts";
import * as gallery from "../src/lib/gallery.ts";
import { leaderboard, rankObservers } from "../src/lib/leaderboard.ts";
import { readArchive } from "../src/lib/aavso-archive.ts";
import { archivedFrameCount, reportHashes, stagedFrameCount } from "../src/lib/archived-frame-counts.ts";
import { zipStream, ZIP_LIMITS } from "../src/lib/zip.ts";
import { reductionFailure } from "../src/lib/reduction-failure.ts";
import { autoSavePending, badDataReason, observationStop } from "../src/lib/auto-queue.ts";

const require = createRequire(import.meta.url), views = {}, noop = () => null;
const source = ts.transpileModule(readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
vm.runInNewContext(source + "\nexports.card = ContributionCard; exports.gallery = Gallery; exports.observations = ObservationsIndex; exports.failure = FailureStep; exports.workbench = Workbench;", {
  exports: views,
  require: name => {
    if (["react", "react/jsx-runtime", "lucide-react"].includes(name)) return require(name);
    if (name === "next/link") return { default: ({ children, ...props }) => React.createElement("a", props, children) };
    if (name === "@/lib/jobs") return { jobStatusLabel };
    if (name === "@/lib/observation-inputs") return { inputExpiryLabel };
    if (name === "@/lib/gallery") return gallery;
    if (name === "@/lib/reduction-failure") return { reductionFailure };
    if (name === "@/lib/auto-queue") return { autoSavePending, badDataReason, observationStop };
    if (name === "@/components/auto-queue") return new Proxy({
      useAutoRetrying: () => new Set(globalThis.autoRetrying ?? []), useAutoOpening: () => new Set(),
    }, { get: (hooks, key) => hooks[key] ?? noop });
    if (name === "@/lib/auto-mode") return new Proxy({
      useAutoMode: () => ({ enabled: Boolean(globalThis.autoQueueItems) }),
      useAutoImports: () => ({ items: [], change() {} }),
      useAutoQueue: () => ({ items: globalThis.autoQueueItems ?? [], change() {} }),
    }, { get: (hooks, key) => hooks[key] ?? noop });
    return new Proxy({}, { get: () => noop });
  },
});

test('existing candidate failures render a missing-information explanation and a parameter-review action', () => {
  const job = { id: 'candidate', target: 'TOI 7094', message: 'Reduction failed', error: 'NASA catalog lookup failed: NASA recognizes the selected identity but has no transiting-planet parameter row for this reduction.' };
  const html = renderToStaticMarkup(React.createElement(views.failure, { job, onRetry() {}, onReset() {} }));
  assert.match(html, /FIT PARAMETERS NEEDED/);
  assert.match(html, /<h2>Insufficient candidate information<\/h2>/);
  assert.match(html, /Stellar or orbital parameters are missing/);
  assert.match(html, /Review fit parameters/);
  assert.doesNotMatch(html, /NASA catalog lookup failed|Retry this upload/);
  const network = renderToStaticMarkup(React.createElement(views.failure, { job: { ...job, error: 'NASA catalog lookup failed: NASA timed out.' }, onRetry() {}, onReset() {} }));
  assert.match(network, /NASA timed out/);
  assert.match(network, /Try again/);
});

test('an account-save failure explains the completed reduction without offering to rerun it', () => {
  const job = { id: 'local-save', state: 'failed', progress: 98, message: 'Local reduction complete; account save failed',
    execution: { kind: 'local', phase: 'syncing', syncError: 'Result format unavailable.' } };
  const html = renderToStaticMarkup(React.createElement(views.failure, { job, onRetry() {}, onReset() {} }));
  assert.match(html, /ACCOUNT SAVE FAILED/); assert.match(html, /Results need saving/);
  assert.match(html, /Result format unavailable/); assert.match(html, /EXOTIC finished in your browser/);
  assert.match(html, /Save results to account/);
  assert.doesNotMatch(html, /REDUCTION STOPPED|Try again|Use another upload|<button/);
});

test('failed archive imports retry the same observation and keep the archive as a secondary action', () => {
  const error = 'This complete sequence needs about 29.3 GB free for import, review and reduction; 29.1 GB is available.';
  for (const sourceName of ['LCO-wasp-95-2025-10-10.zip', 'MicroObservatory-WASP-10-2026-11-11.zip']) {
    let retries = 0;
    const job = { id: 'archive', sourceName, sourceSize: 0, state: 'failed', progress: 9, message: 'Inspection failed', error };
    const props = {job, onRetry() { retries++; }, onReset() { assert.fail('Retry must keep the current observation'); }};
    const html = renderToStaticMarkup(React.createElement(views.failure, props));
    assert.match(html, /Archive import stopped/); assert.match(html, /29\.3 GB/); assert.match(html, /IMPORT STOPPED/);
    assert.match(html, /<button class="primary-button single-task__action"[^>]*>.*?Retry import<\/button>/s);
    assert.match(html, /<a class="text-button" href="\/observations\/new\/archive">Open archive<\/a>/);
    assert.doesNotMatch(html, /Retry this upload|Choose the original file again/);
    const button = views.failure(props).props.children.find(child => child?.type === 'button');
    button.props.onClick(); assert.equal(retries, 1);
    const busy = renderToStaticMarkup(React.createElement(views.failure, {...props, disabled:true}));
    assert.match(busy, /<button class="primary-button single-task__action" disabled=""/);
  }
});

test('a failed observation waiting in the auto queue opens to a waiting page with its last error, not to the failure', () => {
  let retries = 0;
  const job = { id: 'archive', sourceName: 'MicroObservatory-WASP-50-2026-12-10.zip', sourceSize: 0, state: 'failed', progress: 3, message: 'Import failed', error: 'The observation archive does not exist.' };
  const props = { job, queued: true, onRetry() { retries++; }, onReset() { assert.fail('The queued observation is kept'); } };
  const stopped = renderToStaticMarkup(React.createElement(views.failure, { ...props, queued: false }));
  assert.match(stopped, /IMPORT STOPPED/); assert.match(stopped, /Archive import stopped/);
  const html = renderToStaticMarkup(React.createElement(views.failure, props));
  assert.match(html, /AUTO QUEUE/); assert.match(html, /<h2>Waiting to run again<\/h2>/);
  assert.match(html, /Last attempt: The observation archive does not exist\./);
  assert.doesNotMatch(html, /IMPORT STOPPED|Archive import stopped|single-task--failure|Use another upload/);
  views.failure(props).props.children.find(child => child?.type === 'button').props.onClick();
  assert.equal(retries, 1);
  //person only steps still get asked for
  const upload = renderToStaticMarkup(React.createElement(views.failure, { ...props, job: { ...job, sourceName: 'report.txt', progress: 9, error: 'Report lacks refit metadata.' } }));
  assert.doesNotMatch(upload, /Waiting to run again/);
});

test('an import or inspection failure stays at the input step rather than claiming step four', () => {
  for (const sourceName of ['LCO-night.zip', 'original-report.txt']) {
    const job = { id: 'failed-input', sourceName, sourceSize: 0, state: 'failed', progress: 1, message: 'Inspection failed' };
    const html = renderToStaticMarkup(React.createElement(views.workbench, { job, user: { id: 'owner' }, execution: 'server', browserView: false }));
    assert.match(html, /Step 1 of 4/);
    assert.doesNotMatch(html, /Step 4 of 4/);
  }
});

test('retired scientific assets offer a page reload instead of repeating a poisoned worker', () => {
  const job = { id: 'saved-input', state: 'failed', progress: 1, message: 'Inspection failed',
    error: 'Science download returned HTTP 404. Retry loading the observation.' };
  const html = renderToStaticMarkup(React.createElement(views.failure, { job, onRetry() {}, onReset() {} }));
  assert.match(html, /Scientific files unavailable/);
  assert.match(html, /Reload page/);
  assert.doesNotMatch(html, /Try again|HTTP 404/);
});

test('a night without a measurable target offers target review instead of a blind retry', () => {
  let reviews = 0;
  const props = { job: { id: 'unmeasurable-target', state: 'failed', progress: 29, message: 'Reduction failed',
    error: 'EXOTIC reduction failed: NonFiniteReferenceStar: No usable target measurement was found in any retained frame. The selected target cores are masked or cannot be fitted; review the target and data quality.' },
    onRetry() { reviews++; }, onReset() {} };
  const html = renderToStaticMarkup(React.createElement(views.failure, props));
  assert.match(html, /Unusable target data/);
  assert.match(html, /EXOTIC could not measure the selected target in any frame/);
  assert.match(html, /Review target/);
  assert.doesNotMatch(html, /NonFiniteReferenceStar|Try again/);
  views.failure(props).props.children.find(child => child?.type === 'button').props.onClick();
  assert.equal(reviews, 1);
});

test('saved browser failures recover their specific cause without rerunning EXOTIC', () => {
  const job = { id: 'old-browser-failure', state: 'failed', progress: 29, message: 'Reduction failed',
    error: 'EXOTIC could not complete this reduction. Review the browser EXOTIC log.',
    logTail: 'Checking target frame 161 of 161\nEXOTIC reduction failed: NonFiniteReferenceStar: No usable target measurement was found in any retained frame.\n' };
  const html = renderToStaticMarkup(React.createElement(views.failure, { job, onRetry() {}, onReset() {} }));
  assert.match(html, /Unusable target data/);
  assert.match(html, /Check the target selection or use another dataset/);
  assert.doesNotMatch(html, /Review the browser EXOTIC log|Try again/);
  assert.equal(job.error, 'EXOTIC could not complete this reduction. Review the browser EXOTIC log.');
  const concise = renderToStaticMarkup(React.createElement(views.failure, { job: { ...job,
    error: 'EXOTIC could not measure the selected target in any frame. Check the target selection or use another dataset.' }, onRetry() {}, onReset() {} }));
  assert.match(concise, /Unusable target data/);
  assert.doesNotMatch(concise, /Try again/);
  const generic = renderToStaticMarkup(React.createElement(views.failure, { job: { ...job, logTail: 'Loading libraries' }, onRetry() {}, onReset() {} }));
  assert.doesNotMatch(generic, /Unusable target data/);
});

test('reports without refit metadata open another upload instead of retrying the same file', () => {
  for (const error of ['Report lacks refit metadata. Use the original EXOTIC report.', 'This importer requires comma-separated BJD_TDB normalized-flux EXOTIC reports']) {
    let retries = 0, uploads = 0;
    const props = { job: { id: 'public-report', state: 'failed', progress: 1, message: 'Inspection failed', error }, onRetry() { retries++; }, onReset() { uploads++; } };
    const html = renderToStaticMarkup(React.createElement(views.failure, props));
    assert.match(html, /Original report required/);
    assert.match(html, /Use original report/);
    assert.doesNotMatch(html, /Try again|Use another upload|BJD_TDB/);
    const button = views.failure(props).props.children.find(child => child?.type === 'button');
    button.props.onClick();
    assert.equal(uploads, 1);
    assert.equal(retries, 0);
  }
});

test("reductions stay oldest-upload-first, as the queue runs them, with runs in progress on top", () => {
  const jobs = [1, 3, 2].map(day => ({ id: `job-${day}`, sourceName: "observation.zip", state: "ready", progress: 18,
    createdAt: `2026-10-0${day}T00:00:00Z`, updatedAt: day === 1 ? "2026-10-20T00:00:00Z" : `2026-10-0${day}T00:00:00Z` }));
  const order = items => [...renderToStaticMarkup(React.createElement(views.observations, {
    loading: false, user: { id: "owner" }, jobs: items,
  })).matchAll(/href="\/observations\/(job-\d)"/g)].map(match => match[1]);
  assert.deepEqual(order(jobs), ["job-1", "job-2", "job-3"]);
  assert.deepEqual(order([jobs[0], jobs[2], jobs[1]]), ["job-1", "job-2", "job-3"]);
  assert.deepEqual(order([jobs[0], { ...jobs[1], state: "running", progress: 40 }, jobs[2]]), ["job-3", "job-1", "job-2"]);
  assert.deepEqual(jobs.map(job => job.id), ["job-1", "job-3", "job-2"], "Rendering must not mutate stored jobs");
  //auto mode runs above, then its queue order
  globalThis.autoQueueItems = [{ id: "job-3", state: "waiting" }, { id: "job-1", state: "waiting" }, { id: "job-2", state: "working" }];
  try { assert.deepEqual(order(jobs), ["job-2", "job-3", "job-1"]); } finally { delete globalThis.autoQueueItems; }
});

test('Auto lists only saved reports as completed and only confirmed bad data in its separate section', () => {
  const report = { state: 'succeeded', artifacts: [{ kind: 'report' }] };
  const rejected = { state: 'failed', error: 'A NOIRLab flat frame is saturated or underexposed. Choose another night.' };
  const jobs = [{ id: 'complete', ...report }, { id: 'unsaved', ...report, synced: false }, { id: 'missing', state: 'succeeded' },
    { id: 'unusable', ...rejected }, { id: 'retry', ...rejected }, { id: 'busy', state: 'failed', error: 'Service unavailable' }]
    .map(job => ({ ...job, sourceName: job.id + '.zip', createdAt: '2026-10-23T00:00:00Z' }));
  globalThis.autoQueueItems = [{ id: 'retry', state: 'waiting' }];
  globalThis.autoRetrying = ['retry'];
  try {
    const html = renderToStaticMarkup(React.createElement(views.observations, { loading: false, user: { id: 'owner' }, jobs }));
    const sections = html.split(/<h2 class="observation-outcome"/);
    const ids = section => [...section.matchAll(/href="\/observations\/(\w+)"/g)].map(match => match[1]);
    assert.equal(sections.length, 3);
    assert.match(sections[1], /Completed \(1\)/);
    assert.match(sections[2], /Bad data \(1\)/);
    assert.deepEqual(ids(sections[1]), ['complete']);
    assert.deepEqual(ids(sections[2]), ['unusable']);
    assert.deepEqual(ids(sections[0]).sort(), ['busy', 'missing', 'retry', 'unsaved']);
  } finally {
    delete globalThis.autoQueueItems;
    delete globalThis.autoRetrying;
  }
});

test('ready and failed server rows show expiry beneath the telescope while successful and local rows keep their status', () => {
  const base={sourceName:'observation.zip',target:'WASP-12 b',telescope:'LCO',progress:18,createdAt:'2026-10-23T00:00:00Z'};
  const jobs=[
    {...base,id:'ready',state:'ready',inputs:{expired:false,expires_at:Date.now()/1000+18*3600}},
    {...base,id:'failed',state:'failed',inputs:{expired:true,expires_at:1}},
    {...base,id:'success',state:'succeeded',inputs:{expired:true,expires_at:1}},
    {...base,id:'browser',state:'ready',execution:{kind:'local',runtime:'browser'},inputs:{expired:true,expires_at:1}},
  ];
  const html=renderToStaticMarkup(React.createElement(views.observations,{loading:false,user:{id:'owner'},jobs}));
  assert.equal([...html.matchAll(/class="observation-expiry"/g)].length,2);
  assert.match(html, /Source data expires in 18h/);
  assert.match(html, /job-state--failed[^>]*>failed<\/span>.*?Source data expired/);
  assert.match(html, /job-state--succeeded[^>]*>succeeded<\/span>/);
});

test("the gallery keeps preview cards above skeletons until the full list arrives", () => {
  const preview = Array.from({ length: 4 }, (_, index) => gallery.galleryCard({
    id: `preview-${index}`, target: `WASP-${index} b`, observerCode: "DOEJ", graphs: [], outputs: [],
    receiptUrl: `https://apps.aavso.org/exosite/g/${index + 1}/`,
  }));
  const render = props => renderToStaticMarkup(React.createElement(views.gallery, {
    open() {}, contributions: preview, loading: true, error: "", onRetry() {}, ...props,
  }));
  const skeletons = html => [...html.matchAll(/gallery-card--loading/g)].length;
  assert.equal(skeletons(render({ contributions: [] })), 12);
  const html = render({});
  assert.equal([...html.matchAll(/<article class="gallery-card"/g)].length, 4);
  assert.equal(skeletons(html), 8);
  assert.ok(html.lastIndexOf("</article>") < html.indexOf("gallery-card--loading"));
  assert.match(html, /aria-busy="true"/);
  assert.match(html, /role="status">Loading light curves/);
  assert.doesNotMatch(html, /Show more/);
  assert.equal(skeletons(render({ contributions: preview.slice(0, 2) })), 10);
  for (const props of [{ loading: false }, { error: "Gallery unavailable" }, { complete: true, initial: preview }, { observer: "DOEJ" }]) {
    assert.doesNotMatch(render(props), /gallery-card--loading|Loading light curves|aria-busy="true"/);
  }
});

test("the gallery shows the newest 12 light curves and keeps the rest behind Show more", () => {
  const card = index => gallery.galleryCard({ id: `job-${index}`, target: `WASP-${index} b`, observerCode: "DOEJ", graphs: [], outputs: [],
    receiptUrl: `https://apps.aavso.org/exosite/g/${index}/`, fitSnr: 9, residualScatterPercent: 1, observedAt: "2026-10-11",
    submittedAt: `2026-10-${String(index + 1).padStart(2, "0")}T00:00:00Z` });
  const render = contributions => renderToStaticMarkup(React.createElement(views.gallery, { open() {}, contributions, loading: false, error: "", onRetry() {} }));
  //list is newest first
  const newestFirst = Array.from({ length: 30 }, (_, index) => card(29 - index));
  const html = render(newestFirst);
  assert.equal([...html.matchAll(/<article class="gallery-card"/g)].length, 12);
  assert.deepEqual([...html.matchAll(/aavso\.org\/exosite\/g\/(\d+)\//g)].map(match => Number(match[1])), Array.from({ length: 12 }, (_, index) => 29 - index));
  assert.match(html, />Show more<\/button>/);
  //twelve or fewer show without button
  const few = render(newestFirst.slice(0, 12));
  assert.equal([...few.matchAll(/<article class="gallery-card"/g)].length, 12);
  assert.doesNotMatch(few, /Show more/);
});

test("observer rankings use distinct receipts, normalized planets and known frames", () => {
  const entry = (id, observerCode, target, frameCount) => ({
    receiptUrl: `https://apps.aavso.org/exosite/g/${id}/`, observerCode, target, frameCount, submittedAt: null,
  });
  const result = leaderboard([
    entry(1, "RVBA", "WASP-12 b", 31),
    entry(1, "RVBA", "WASP-12 b", 31),
    entry(2, "rvba", "WASP12b", null),
    entry(3, "BBB", "HAT-P-32 b", 10),
    entry(4, "BBB", "HAT-P-32 c", 42),
    entry(5, "CCC", "WASP-12 b", null),
    entry("invalid", "XXX", "WASP-12 b", 55),
  ], new Date("2026-12-29T00:00:00Z"));
  const rows = result.periods.all;
  assert.equal(result.undated, 5);
  assert.deepEqual(result.periods.year, []);
  assert.deepEqual(rows[0], {observer:"RVBA", submissions:2, planets:1, frames:31, missingFrames:1});
  assert.deepEqual(rankObservers(rows, "submissions").map(row => [row.observer, row.rank]), [["BBB",1],["RVBA",1],["CCC",3]]);
  assert.deepEqual(rankObservers(rows, "planets").map(row => row.rank), [1,2,2]);
  assert.deepEqual(rankObservers(rows, "frames").map(row => [row.frames, row.rank]), [[52,1],[31,2],[null,null]]);
});

test("periods use submission timestamps and Monday UTC weeks across calendar years", () => {
  const times = ["2025-12-28T23:59:59Z", "2025-12-29T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-03T12:00:00+03:00", null];
  const items = times.map((submittedAt, i) => ({ submittedAt, observedAt:"2019-01-01", target:"WASP-35 b",
    observerCode:"TEST", frameCount:10, receiptUrl:`https://apps.aavso.org/exosite/g/${i+1}/` }));
  const {periods} = leaderboard(items, new Date("2026-01-04T12:00:00Z"));
  assert.equal(periods.all[0].submissions, 5);
  assert.equal(periods.week[0].submissions, 3);
  assert.equal(periods.month[0].submissions, 2);
  assert.equal(periods.year[0].submissions, 2);
  assert.equal(leaderboard(items, new Date("2026-02-02T00:00:00Z")).periods.month.length, 0);
});

test("leaderboard requests share verification and keep complete standings during outages", async () => {
  let calls = 0, now = Date.parse("2026-01-04T23:59:45Z");
  class Clock extends Date {
    constructor() { super(now); }
    static now() { return now; }
  }
  const mocks = {
    "@/lib/leaderboard": { leaderboard },
    "@/lib/gallery-server": { verifiedGallery: async unavailable => {
      calls++;
      if (calls === 2 || calls === 4) { unavailable(); return []; }
      return [{ observerCode: "ABC", target: "TrES-1 b", submittedAt: null, frameCount: calls === 3 ? null : 100, receiptUrl: "https://apps.aavso.org/exosite/g/1/" }];
    } },
  };
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/leaderboard-server.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, require: name => mocks[name], setTimeout, clearTimeout, Date: Clock });
  const results = await Promise.all([exports.observerLeaderboard(), exports.observerLeaderboard()]);
  assert.equal(results[0], results[1]);
  assert.equal(await exports.observerLeaderboard(), results[0]);
  assert.equal(calls, 1);
  now += 20_000;
  const fallback = await exports.observerLeaderboard();
  assert.equal(calls, 2);
  assert.equal(fallback.stale, true);
  assert.equal(fallback.periods.all[0].observer, "ABC");
  assert.equal((await exports.observerLeaderboard()).periods.all[0].missingFrames, 1);
  const lastComplete = await exports.observerLeaderboard();
  assert.equal(lastComplete.stale, true);
  assert.equal(lastComplete.periods.all[0].frames, 100);
  assert.equal((await exports.observerLeaderboard()).periods.all[0].missingFrames, 0);
  assert.equal(calls, 5);
});

test("gallery cards offer one ZIP download without an expanding file list", () => {
  const outputs = publicOutputs("job", [artifact("output/FinalLightCurve_WASP-2_b.csv"), artifact("output/FinalParams_WASP-2_b.json")]);
  const contribution = { id: "job", target: "WASP-2 b", observerCode: "RVBA", secondaryObserverCode: "MOBS",
    graphs: publicGraphs(outputs), outputs, receiptUrl: "https://apps.aavso.org/exosite/g/123/", fitSnr: 9, residualScatterPercent: 1.09,
    observedAt: "2026-10-11", submittedAt: "2026-10-22T01:02:03Z" };
  const html = renderToStaticMarkup(React.createElement(views.card, { contribution: gallery.galleryCard(contribution) }));
  assert.match(html, /<dt>SNR<\/dt><dd>9\.0<\/dd><\/div><div><dt[^>]*>Scatter/);
  assert.match(html, /<dd>1\.09%<\/dd>/);
  assert.match(html, /<dt>Observed<\/dt><dd><time dateTime="2026-10-11">2026-10-11<\/time>/);
  assert.match(html, /<dt>Submitted<\/dt><dd><time dateTime="2026-10-22T01:02:03Z">2026-10-22<\/time>/);
  assert.match(html, /href="\/api\/gallery\/job\/download"/);
  assert.match(html, /Download ZIP/);
  assert.doesNotMatch(html, /<details|<summary/);
  for (const output of outputs) assert.ok(!html.includes(`href="${output.url}?download"`));
  assert.ok(html.includes(contribution.receiptUrl));
  const empty = renderToStaticMarkup(React.createElement(views.card, { contribution: gallery.galleryCard({ ...contribution, outputs: [], submittedAt: null }) }));
  assert.doesNotMatch(empty, /Download ZIP|\/api\/gallery\/job\/download/);
  assert.match(empty, /<dt>Submitted<\/dt><dd>—<\/dd>/);
  assert.ok(empty.includes(contribution.receiptUrl));
});

test('gallery orders all sources newest first by submission date without changing the input', () => {
  const entries = [
    { id: 'mobs-new', dataSource: 'MOBS', submittedAt: '2026-10-22T02:00:00Z' },
    { id: 'lco-old', dataSource: 'LCO', submittedAt: '2026-10-20T02:00:00Z' },
    { id: 'other', dataSource: null, submittedAt: '2026-10-22T02:00:00Z' },
    { id: 'lco-new', dataSource: 'LCO', submittedAt: '2026-10-21T02:00:00Z' },
    { id: 'mobs-unknown-date', dataSource: 'MOBS', submittedAt: null },
    { id: 'mobs-old', dataSource: 'MOBS', submittedAt: '2026-10-19T02:00:00Z' },
    { id: 'lt-newest', dataSource: 'LT', submittedAt: '2026-10-30T08:18:21.991Z' },
    { id: 'invalid-date', dataSource: 'LCO', submittedAt: 'unknown' },
  ];
  const original = entries.map(item => item.id);
  assert.deepEqual(gallery.sortGalleryContributions(entries).map(item => item.id),
    ['lt-newest', 'mobs-new', 'other', 'lco-new', 'lco-old', 'mobs-old', 'mobs-unknown-date', 'invalid-date']);
  assert.deepEqual(entries.map(item => item.id), original);
});

test('gallery search matches planets and observer codes regardless of case or punctuation',()=>{
  const item={target:'TrES-3 b',observerCode:'RVBA',secondaryObserverCode:'MOBS'};
  for(const query of ['', 'rvba','tres3','TrES-3 b','RVBA tres3','mobs'])assert.equal(gallery.matchesGallerySearch(item,query),true,query);
  for(const query of ['WASP-52','OTHER','RVBA WASP52'])assert.equal(gallery.matchesGallerySearch(item,query),false,query);
});

const artifact = (path, kind = "other") => ({ path, name: path.split("/").at(-1), kind, size: 100 });

test("four native graphs select the submitted series, not comparison-star or high-res variants", () => {
  const outputs = publicOutputs("job", [
    artifact("output/Diagnostics/comp1/FinalLightCurve_target_date.png"),
    artifact("output/FinalLightCurve_target_date_HighRes.png"),
    artifact("output/FinalLightCurve_target_date.png"),
    artifact("output/AAVSO_Files/FOV_target_LinearStretch_date.png"),
    artifact("output/AAVSO_Files/FinalTriangle_target_date_HighRes.png"),
    artifact("output/AAVSO_Files/FinalTriangle_target_date.png"),
    artifact("output/AAVSO_Files/KTMF_QC_target_date.png"),
    artifact("output/Diagnostics/PriorPosteriorComparison_target_date.pdf"),
  ]);
  const graphs = publicGraphs(outputs);
  assert.deepEqual(graphs.map((graph) => graph.key), ["lightcurve", "field", "corner", "quality"]);
  assert.ok(graphs.every((graph) => graph.url && graph.source === "exotic"));
  assert.ok(graphs.every((graph) => !graph.url.includes("HighRes") && !graph.url.includes("comp1")));
  assert.equal(outputs.length, 8, "Other scientific outputs remain downloadable");
});

test("the field of view shows EXOTIC's squared stretch, then linear, then square-root", () => {
  const field = names => publicGraphs(publicOutputs("job", names.map(name => artifact(`output/temp/FOV_target_date_${name}Stretch.png`, "image")))).find(graph => graph.key === "field").url;
  assert.match(field(["Linear", "Log", "Sqrt", "Squared"]), /SquaredStretch/);
  assert.match(field(["Sqrt", "Linear", "Log"]), /LinearStretch/);
  assert.match(field(["Log", "Sqrt"]), /SqrtStretch/);
  assert.equal(field(["Log"]), null);
});

test("legacy manifests still attribute the target report, not comparison diagnostics", () => {
  const diagnostic = artifact("output/Diagnostics/comp1/AAVSO_target.txt", "report");
  const target = artifact("output/AAVSO_target.txt", "report");
  assert.equal(primaryReport([diagnostic, target]), target);
  assert.equal(primaryReport([diagnostic]), null);
});

test("historic missing graphs are not invented; original AAVSO curve is explicitly different", () => {
  const files = [{ name: "0018518_FOV_target_SqrtStretch_date.png", path: "archive/field.png", url: "/field.png", size: 100 }];
  const graphs = publicGraphs(files, "https://apps.aavso.org/exosite/g/18518/");
  assert.equal(graphs[0].source, "aavso");
  assert.equal(graphs[1].url, "/field.png");
  assert.equal(graphs[2].url, null);
  assert.equal(graphs[3].url, null);
});

test("public downloads exclude credentials, input files, logs and traversal", () => {
  for (const path of ["dataset/raw.fits", "output/inits.json", "output/credentials.json", "output/run.log", "output/../secret.csv", "output//secret.csv", "output/MasterDark.fits", "output\\inits.png"]) {
    assert.equal(isPublicOutput(artifact(path)), false, path);
  }
  for (const path of ["output/FinalParams_target.json", "output/AAVSO_Files/AAVSO_target.txt", "output/working_artifacts/NormalizedFlux_target.txt", "output/Diagnostics/corner.pdf"]) {
    assert.equal(isPublicOutput(artifact(path)), true, path);
  }
});

test("only an actual AAVSO record URL counts as a receipt", () => {
  assert.equal(aavsoRecordId("https://app.aavso.org/exosite/g/18518/"), "18518");
  for (const url of ["https://apps.aavso.org/exosite/?search=true", "https://evil.test/exosite/g/18518/", "http://app.aavso.org/exosite/g/18518/", "https://user@app.aavso.org/exosite/g/18518/", "https://apps.aavso.org:444/exosite/g/18518/"]) assert.equal(aavsoRecordId(url), null);
});

test("attribution comes from the submitted report, without publishing personal details", () => {
  const metadata = reportMetadata("#OBSCODE=RVBA\r\n#SECONDARY_OBSCODES=MOBS\n#EXOPLANET_NAME=HATS-43 b\n#OBSERVER_NAME=Private name\n#EMAIL=private@example.test\n2458412.8,1,0.01,1,1\n2458412.9,1,0.01,1,1\n");
  assert.deepEqual(metadata, { observerCode: "RVBA", secondaryObserverCode: "MOBS", target: "HATS-43 b", pointCount: 2 });
  assert.equal(reportMetadata("#OBSCODE=private@example.test").observerCode, null);
});

test("public report downloads omit names, contact information and free text", () => {
  const original = "#OBSCODE=RVBA\n#EXOPLANET_NAME=HATS-43 b\n#OBSERVER_NAME=Private name\n#EMAIL=private@example.test\n#NOTES=Personal information\n2458412.8,1,0.01,1,1\n";
  const sanitized = publicReport(original);
  assert.ok(sanitized.includes("#OBSCODE=RVBA"));
  assert.ok(sanitized.includes("2458412.8,1,0.01,1,1"));
  for (const text of ["Private name", "private@example.test", "Personal information"]) assert.ok(!sanitized.includes(text));
});

function zip(entries, method = 0) {
  const locals = [], directory = [];
  let offset = 0;
  for (const [name, content] of entries) {
    const filename = Buffer.from(name), raw = Buffer.from(content);
    const data = method === 8 ? deflateRawSync(raw) : raw;
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50); local.writeUInt16LE(method, 8);
    local.writeUInt32LE(data.length, 18); local.writeUInt32LE(raw.length, 22); local.writeUInt16LE(filename.length, 26);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50); central.writeUInt16LE(method, 10);
    central.writeUInt32LE(data.length, 20); central.writeUInt32LE(raw.length, 24); central.writeUInt16LE(filename.length, 28); central.writeUInt32LE(offset, 42);
    locals.push(local, filename, data); directory.push(central, filename);
    offset += local.length + filename.length + data.length;
  }
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50); end.writeUInt16LE(entries.length, 8); end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(Buffer.concat(directory).length, 12); end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, ...directory, end]);
}

test("original attachment bytes survive stored and deflated ZIPs, including historic Windows paths", () => {
  for (const method of [0, 8]) {
    const entries = readArchive(zip([["folder\\report.txt", "original report\n"], ["folder/field.png", "original bytes"]], method));
    assert.equal(entries.get("folder/report.txt").toString(), "original report\n");
    assert.equal(entries.get("folder/field.png").toString(), "original bytes");
  }
});

test("archive reader rejects traversal, duplicates, malformed bounds and excessive expansion", () => {
  for (const name of ["../report.txt", "folder\\..\\report.txt", "/report.txt", "folder//report.txt", "folder/\0report.txt"]) assert.throws(() => readArchive(zip([[name, "x"]])));
  assert.throws(() => readArchive(zip([["report.txt", "x"], ["report.txt", "y"]])));
  assert.throws(() => readArchive(Buffer.from("not a ZIP")));
  const bomb = zip([["report.txt", "x"]]);
  bomb.writeUInt32LE(33 * 1024 * 1024, bomb.indexOf(Buffer.from([0x50, 0x4b, 0x01, 0x02])) + 24);
  assert.throws(() => readArchive(bomb));
});

test("EXOTIC temp Triangle output appears as the corner graph before submission", () => {
  const outputs = publicOutputs("job", [
    artifact("output/temp/Triangle_K2-31 b_2021-06-12.png"),
    artifact("output/Diagnostics/comp1/Triangle_K2-31 b_2021-06-12.png"),
    artifact("output/temp/Triangle_K2-31 b_2021-06-12_HighRes.png"),
  ]);
  const corner = publicGraphs(outputs).find(graph => graph.key === "corner");
  assert.equal(corner.url, outputs[0].url);
});


test("fit SNR uses radius-ratio uncertainty, never transit-depth significance", () => {
  assert.equal(fitSnr({ radiusRatio: .14, radiusRatioUncertainty: .02, transitDepthPercent: 1.96, transitDepthUncertaintyPercent: .56 }), 7.000000000000001);
  assert.equal(fitSnr({ radiusRatio: -.12, radiusRatioUncertainty: .04 }), 3);
  for (const uncertainty of [null, undefined, 0, -1, Infinity, NaN]) assert.equal(fitSnr({ radiusRatio: .12, radiusRatioUncertainty: uncertainty }), null);
  assert.equal(fitSnr(null), null);
  assert.equal(fitSnr({ radiusRatio: Infinity, radiusRatioUncertainty: .02 }), null);
});

test("historical fit SNR comes only from fitted FinalParams, with unavailable values left missing", () => {
  const params = value => JSON.stringify({ "FINAL PLANETARY PARAMETERS": { "Ratio of Planet to Stellar Radius (Rp/R*)": value } });
  assert.equal(fitSnrFromParams(params("0.12 +/- 0.04")), 3);
  assert.equal(fitSnrFromParams(params("1.2e-1 ± 4e-2")), 3);
  for (const text of ["bad JSON", "null", params("0.12 +/- 0"), params("0.12"), JSON.stringify({ priors: { rprs: .12, rprs_err: .04 } }), JSON.stringify({ "FINAL PLANETARY PARAMETERS": { "Transit depth (Rp/Rs)^2": "1.44 +/- .1" } })]) assert.equal(fitSnrFromParams(text), null);
});


test("residual scatter reads EXOTIC percentages without changing units or accepting invalid metrics", () => {
  const params = (value, label = "Scatter in the residuals of the lightcurve fit is") => JSON.stringify({ "FINAL PLANETARY PARAMETERS": { [label]: value } });
  for (const [value, expected] of [["1.09 %", 1.09], ["1.2e-1 %", .12], ["0 %", 0], [1.09, 1.09]]) {
    assert.equal(gallery.residualScatterFromParams(params(value)), expected);
    assert.equal(gallery.residualScatterFromParams(params(value, "Scatter in the residuals")), expected);
  }
  for (const text of ["bad JSON", "null", "{}", params(null), params("-1 %"), params("NaN %"), params("1e309 %"), params("1.09 +/- .02 %"), params("1.09 % extra")]) {
    assert.equal(gallery.residualScatterFromParams(text), null, text);
  }
});

test("gallery fit metrics use saved values and backfill only missing metrics from the primary original fit", async () => {
  const report = artifact("output/AAVSO_target.txt", "report");
  const targetParams = artifact("output/temp/FinalParams_target.json");
  const compParams = artifact("output/Diagnostics/comp1/FinalParams_target.json");
  const rows = [
    { id:"saved", frame_count:100, quality:{radius_ratio:.12,radius_ratio_uncertainty:.04,residual_scatter_percent:1.09}, artifacts:[report,targetParams], submission:{receiptUrl:"https://apps.aavso.org/exosite/g/123/"} },
    { id:"legacy", quality:null, artifacts:[compParams,targetParams,report], submission:{receiptUrl:"https://apps.aavso.org/exosite/g/124/"} },
    { id:"partial-snr", quality:{radius_ratio:.12,radius_ratio_uncertainty:.04}, artifacts:[report,targetParams], submission:{receiptUrl:"https://apps.aavso.org/exosite/g/125/"} },
    { id:"partial-scatter", quality:{residual_scatter_percent:0}, artifacts:[report,targetParams], submission:{receiptUrl:"https://apps.aavso.org/exosite/g/126/"} },
    { id:"invalid-scatter", quality:{residual_scatter_percent:-1}, artifacts:[report,targetParams], submission:{receiptUrl:"https://apps.aavso.org/exosite/g/127/"} },
    { id:"missing", quality:null, artifacts:[report,compParams], submission:{receiptUrl:"https://apps.aavso.org/exosite/g/128/"} },
  ];
  const read=[];
  let archived=null;
  const exports={};
  const mocks={
    "node:path": { join:(...parts)=>parts.join("/"), resolve:(...parts)=>parts.join("/"), sep:"/" },
    "node:fs/promises": { realpath:async path=>path,stat:async()=>({isFile:()=>true,size:100}),readFile:async path=>{
      read.push(path);
      return Buffer.from(path.endsWith(".txt") ? "#OBSCODE=RVBA\n#EXOPLANET_NAME=WASP-2 b\n2459999,1,.01,1,1\n" :
        JSON.stringify({"FINAL PLANETARY PARAMETERS":{"Ratio of Planet to Stellar Radius (Rp/R*)":"0.15 +/- 0.03","Scatter in the residuals of the lightcurve fit is":"1.23 %"}}));
    } },
    "@/lib/db": {query:async()=>({rows})}, "@/lib/gallery":gallery, "@/lib/fit-snr":{fitSnr,fitSnrFromParams},
    "@/lib/aavso-submission-presence":{aavsoSubmissionPresent:async()=>true},
    "@/lib/archived-frame-counts":{archivedFrameCount, reportHashes, stagedFrameCount},
    "@/lib/aavso-archive":{recordExists:async()=>true,archivedOutputs:async()=>archived,archiveUrl:id=>`https://apps.aavso.org/exosite/d/${id}/`},
  };
  mocks['@/lib/result-files'] = resultSourceMock(mocks);
  const source=ts.transpileModule(readFileSync(new URL("../src/lib/gallery-server.ts",import.meta.url),"utf8"),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>mocks[name],process:{env:{EXOPLANET_WORLD_WORK_ROOT:"/work"}},Buffer});
  const preview = await exports.galleryPreview();
  assert.equal(preview.length, 4);
  const card = gallery.galleryCard(preview[0]);
  assert.equal(card.hasDownload, true);
  assert.ok(card.graphs.length);
  assert.equal("outputs" in card, false);
  const result=await exports.verifiedGallery();
  assert.deepEqual(Array.from(result,item=>item.fitSnr),[3,5,3,5,5,null]);
  assert.deepEqual(Array.from(result,item=>item.residualScatterPercent),[1.09,1.23,1.23,0,1.23,null]);
  assert.ok(read.includes("/work/legacy/output/temp/FinalParams_target.json"));
  assert.equal(read.some(path=>path.includes("comp1")),false);
  assert.equal(read.some(path=>path.includes("/saved/")&&path.endsWith(".json")),false);
  archived=new Map([["archive/0018518_AAVSO_target.txt",Buffer.from("#OBSCODE=RVBA\n#EXOPLANET_NAME=WASP-2 b\n2459999,1,.01,1,1\n")]]);
  assert.equal((await exports.verifiedGallery()).at(-1).residualScatterPercent,null);
  archived.set("archive/Diagnostics/comp1/FinalParams_target.json",Buffer.from('{"FINAL PLANETARY PARAMETERS":{"Scatter in the residuals":"99 %"}}'));
  archived.set("archive/0018518_FinalParams_target.json",Buffer.from('{"FINAL PLANETARY PARAMETERS":{"Scatter in the residuals":"0.42 %"}}'));
  const imported=(await exports.verifiedGallery()).at(-1);
  assert.equal(imported.id,"aavso-18518");
  assert.equal(imported.residualScatterPercent,.42);
  mocks["@/lib/aavso-submission-presence"].aavsoSubmissionPresent = async (_observer,id) => id !== "127";
  mocks["@/lib/aavso-archive"].archivedOutputs = async () => { throw Error("Archive unavailable"); };
  let partial = false;
  const verified = await exports.verifiedGallery(() => { partial = true; });
  assert.equal(partial, true);
  assert.ok(verified.length > 0);
  assert.ok(verified.every(row => !row.receiptUrl.includes("/127/") && row.source !== "imported"));
  //aavso down so only archive card missing
  mocks["@/lib/aavso-submission-presence"].aavsoSubmissionPresent = async () => null;
  mocks["@/lib/aavso-archive"].recordExists = async () => { throw Error("AAVSO archive unavailable."); };
  partial = false;
  const outage = await exports.verifiedGallery(() => { partial = true; });
  assert.equal(outage.filter(row => row.id !== "aavso-18518").length, result.filter(row => row.id !== "aavso-18518").length);
  assert.equal(partial, true);
});


test('the newest verified cards can render while the full index loads and cannot overwrite a completed search index', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const loadGallery = useCallback');
  const end = source.indexOf('  useEffect(', start);
  const body = ts.transpileModule(source.slice(start, end), {compilerOptions:{target:ts.ScriptTarget.ES2022}}).outputText;
  const defer = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return {promise,resolve}; };
  for (const first of ['preview','index']) {
    const preview = defer(), index = defer();
    let cards = [], error = 'Earlier failure', loading = false;
    const scope = {useCallback:callback=>callback, galleryRequest:{current:0}, galleryPreviewURL:'/preview',
      publicPreloads:{read:()=>preview.promise}, fetch:()=>index.promise, readApiResponse:response=>response.json(),
      setContributions:next=>{cards=typeof next==='function'?next(cards):next;}, setGalleryError:value=>{error=value;},
      setGalleryLoading:value=>{loading=value;}};
    vm.runInNewContext(body+'\nglobalThis.load=loadGallery;', scope);
    const loadingIndex = scope.load(true);
    assert.equal(loading, true);
    assert.equal(error, '');
    if (first==='preview') {
      preview.resolve(Response.json({contributions:['first']}));
      await new Promise(setImmediate);
      assert.deepEqual(cards,['first']);
      assert.equal(loading,true);
    }
    index.resolve(Response.json({contributions:['latest','all']}));
    await loadingIndex;
    preview.resolve(Response.json({contributions:['obsolete']}));
    await new Promise(setImmediate);
    assert.deepEqual(cards,['latest','all']);
    assert.equal(error,''); assert.equal(loading,false);
    let extra = 0;
    scope.fetch = scope.publicPreloads.read = () => { extra++; return Promise.resolve(Response.json({})); };
    await scope.load(true, ['server']);
    assert.deepEqual(cards, ['server']);
    await scope.load(true, []);
    assert.deepEqual(cards, []);
    assert.equal(extra, 0, 'complete server data, including an empty gallery, needs no second request');
  }
});

test('gallery search expands verified aliases without requiring a special-case planet list', () => {
  const item = { target: 'WASP-11 b', observerCode: 'RVBA', secondaryObserverCode: null };
  assert.equal(gallery.matchesGallerySearch(item, 'HATP-10 b'), false);
  assert.equal(gallery.matchesGallerySearch(item, 'HATP-10 b', ['HAT-P-10 b', 'WASP-11 b']), true);
  assert.equal(gallery.matchesGallerySearch({ ...item, target: 'WASP-11 c' }, 'HATP-10 b', ['HAT-P-10 b', 'WASP-11 b']), false);
});

test('source attribution requires explicit provenance and preserves observer credits without duplicating MOBS', () => {
  for (const [name, telescope, secondary, expected] of [
    ['LCO-WASP12.zip', null, null, 'LCO'], ['night.zip', 'LCO ELP 1m', null, 'LCO'],
    ['night.zip', 'Las Cumbres Observatory', null, 'LCO'], ['MicroObservatory-night.zip', 'Cecilia', 'MOBS', 'MOBS'],
    ['night.zip', null, 'TSTA, MOBS', 'MOBS'], ['night.zip', 'My backyard telescope', null, null],
    ['night.zip', 'Cecilia', null, null],
    ['Liverpool-TOI-2096-2020-12-21.zip', null, null, 'LT'],
    ['night.zip', 'Liverpool Telescope', null, 'LT'],
    ['night.zip', 'Liverpool backyard telescope', null, null],
    ['ESO-WASP-18-2025-03-04.zip', 'Io', null, 'ESO'], ['night.zip', 'ESO SPECULOOS-South', null, 'ESO'],
    ['NOIRLab-WASP-18-2025-03-04.zip', 'SOAR', null, 'NOIRLab'], ['night.zip', 'NOIRLab', null, 'NOIRLab'],
    ['esoteric.zip', 'Esoteric backyard telescope', null, null],
  ]) assert.equal(gallery.observationSource(name, telescope, secondary), expected);
  assert.equal(gallery.observerAttribution({observerCode:'RVBA',secondaryObserverCode:null,dataSource:'ESO'}),'RVBA · ESO');
  assert.equal(gallery.matchesGallerySearch({target:'WASP-18 b',observerCode:'RVBA',secondaryObserverCode:null,dataSource:'NOIRLab'},'rvba noirlab'),true);
  assert.equal(gallery.observerAttribution({observerCode:'RVBA',secondaryObserverCode:null,dataSource:'LCO'}),'RVBA · LCO');
  assert.equal(gallery.observerAttribution({observerCode:'RVBA',secondaryObserverCode:null,dataSource:'LT'}),'RVBA · LT');
  assert.equal(gallery.observerAttribution({observerCode:'TSTA',secondaryObserverCode:'MOBS',dataSource:'MOBS'}),'TSTA · MOBS');
  assert.equal(gallery.observerAttribution({observerCode:'RVBA',secondaryObserverCode:'ABCD',dataSource:'LCO'}),'RVBA · ABCD · LCO');
  assert.equal(gallery.observerAttribution({observerCode:'RVBA',secondaryObserverCode:null,dataSource:null}),'RVBA');
  assert.equal(gallery.matchesGallerySearch({target:'WASP-12 b',observerCode:'RVBA',secondaryObserverCode:null,dataSource:'LCO'},'rvba lco'),true);
  assert.equal(gallery.matchesGallerySearch({target:'TOI-2096 b',observerCode:'RVBA',secondaryObserverCode:null,dataSource:'LT'},'rvba lt'),true);
});

test('public geometry reads only verified target scientific files, including historic records without jobs', async () => {
  const id='3ac16b2d-5d61-4475-a507-bb07f62a1663', read=[], sql=[];
  const report=Buffer.from('#OBSCODE=RVBA\n#EXOPLANET_NAME=WASP-2 b\n#EMAIL=private@example.test\n#RESULTS-XC={}\n');
  let rows=[], published=true;
  const files=[artifact('output/Diagnostics/comp1/AAVSO_other.txt','report'),artifact('output/AAVSO_Files/AAVSO_target.txt','report'),
    artifact('output/Diagnostics/comp1/FinalParams_other.json'),artifact('output/temp/FinalParams_target.json'),
    artifact('output/temp/FinalLightCurve_target.csv')];
  const entries=new Map([['archive/001_AAVSO_target.txt',report],['archive/001_FinalParams_target.json',Buffer.from('{}')],['archive/001_FinalLightCurve_target.csv',Buffer.from('curve')]]);
  const mocks={
    'node:path':{join:(...parts)=>parts.join('/'),resolve:(...parts)=>parts.join('/'),sep:'/'},
    'node:fs/promises':{realpath:async path=>path,stat:async()=>({isFile:()=>true,size:100}),readFile:async path=>{read.push(path);return path.endsWith('.txt')?report:Buffer.from(path.endsWith('.json')?'{}':'curve');}},
    '@/lib/db':{query:async statement=>{sql.push(statement);return{rows};}},'@/lib/gallery':gallery,'@/lib/fit-snr':{fitSnr,fitSnrFromParams},
    '@/lib/archived-frame-counts':{archivedFrameCount, reportHashes, stagedFrameCount},
    '@/lib/aavso-archive':{recordExists:async()=>published,archivedOutputs:async()=>published?entries:null,archiveUrl:id=>id},
  };
  const exports={};
  mocks['@/lib/result-files'] = resultSourceMock(mocks);
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/lib/gallery-server.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,
    {exports,require:name=>mocks[name],process:{env:{EXOPLANET_WORLD_WORK_ROOT:'/work'}},Buffer});
  assert.equal(await exports.publicTransitInputs(id),null); assert.equal(read.length,0);
  assert.ok(sql.every(statement=>statement.includes("state = 'succeeded'")&&statement.includes("submission->>'state' = 'submitted'")));
  rows=[{id,artifacts:files,submission:{receiptUrl:'https://apps.aavso.org/exosite/g/123/'}}];
  published=false; assert.equal(await exports.publicTransitInputs(id),null); assert.equal(read.length,0);
  published=true; const input=await exports.publicTransitInputs(id);
  assert.equal(input.planet_name,'WASP-2 b'); assert.equal(input.params,'{}'); assert.equal(input.curve,'curve');
  assert.equal(read.length,3); assert.equal(read.some(path=>path.includes('comp1')),false);
  const legacy=await exports.publicTransitInputs('aavso-18518'); assert.equal(legacy.planet_name,'WASP-2 b'); assert.equal(legacy.curve,'curve');
  assert.equal(await exports.publicTransitInputs('../../private'),null);
});

test('public geometry route uses the published target, ignores arbitrary planet names and never returns original reports', async () => {
  let input=null; const calls=[],exports={};
  const mocks={
    'next/server':{NextResponse:{json:(body,options)=>({body,...options})}},
    '@/lib/gallery-server':{publicTransitInputs:async()=>input},
    '@/lib/worker':{publishedTransitModel:async body=>{calls.push(body);return{nasa:null,result:{parameters:{radiusRatio:{value:.15}}}};}},
  };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/app/api/gallery/[id]/transit-model/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{exports,require:name=>mocks[name],URL});
  const get=()=>exports.GET(new Request('https://example.test/api/gallery/id/transit-model?planet_name=other&catalog=false'),{params:Promise.resolve({id:'id'})});
  assert.equal((await get()).status,404); assert.equal(calls.length,0);
  input={planet_name:'WASP-2 b',report:'#EMAIL=private@example.test',params:null,curve:null};
  const result=await get(); assert.equal(calls[0].planet_name,'WASP-2 b'); assert.equal(calls[0].catalog,false);
  assert.doesNotMatch(JSON.stringify(result.body),/EMAIL|private@example/); assert.equal(result.headers['Cache-Control'],'no-store');
});

test('gallery plot switches retain decoded images, preserve the previous plot while loading and ignore late decodes', async () => {
  const slots=[],effects=[];let cursor=0,dirty=true,tree;
  const react={
    useState(initial){const i=cursor++;slots[i]??={value:initial};return[slots[i].value,value=>{const next=typeof value==='function'?value(slots[i].value):value;if(!Object.is(next,slots[i].value)){slots[i].value=next;dirty=true;}}];},
    useRef(initial){return slots[cursor++]??={current:initial};},
    useEffect(callback,deps){const i=cursor++;if(!slots[i]||deps.some((value,j)=>!Object.is(value,slots[i].deps[j])))effects.push(()=>{slots[i]?.cleanup?.();slots[i]={deps,cleanup:callback()};});},
  };
  const jsx=(type,props,key)=>({type,props,key}),exports={};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/components/gallery-plots.tsx',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText,
    {exports,require:name=>({react,'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{ArrowUpRight:noop},'@/components/transit-visualizer':{TransitVisualizer:'GeometryControls'}})[name],window:{setTimeout,clearTimeout},IntersectionObserver:class{observe(){} disconnect(){}}});
  const contribution={id:'job',target:'WASP-2 b',graphs:[['lightcurve','Light curve'],['field','Field of view'],['corner','Corner plot']].map(([key,label])=>({key,label,url:`/${key}.png`,source:'exotic'}))};
  const settle=async()=>{for(let i=0;i<20;i++){if(dirty){dirty=false;cursor=0;tree=exports.GalleryPlots({contribution});effects.splice(0).forEach(run=>run());}await new Promise(resolve=>setImmediate(resolve));if(!dirty)return tree;}throw Error('Did not settle');};
  const nodes=tree=>Array.isArray(tree)?tree.flatMap(nodes):tree&&typeof tree==='object'?[tree,...nodes(tree.props?.children)]:[];
  const button=label=>nodes(tree).find(node=>node.type==='button'&&node.props.children===label);
  const img=key=>nodes(tree).find(node=>node.type==='img'&&node.props.src===`/${key}.png`);
  const visible=()=>nodes(tree).filter(node=>node.type==='a'&&!node.props.hidden).map(node=>node.props.href);
  await settle();assert.equal(nodes(tree).some(node=>node.type==='GeometryControls'),false);
  await img('lightcurve').props.onLoad({currentTarget:{decode:async()=>{}}});await settle();
  button('Field of view').props.onFocus();await settle();assert.ok(img('field'));assert.deepEqual(visible(),['/lightcurve.png']);
  button('Field of view').props.onClick();await settle();
  let release;const oldDecode=img('field').props.onLoad({currentTarget:{decode:()=>new Promise(resolve=>{release=resolve;})}});
  button('Corner plot').props.onClick();await settle();assert.deepEqual(visible(),['/lightcurve.png']);
  assert.equal(nodes(tree).find(node=>node.props?.className==='gallery-card__plots').props['aria-busy'],true);
  await img('corner').props.onLoad({currentTarget:{decode:async()=>{}}});await settle();
  release();await oldDecode;await settle();assert.deepEqual(visible(),['/corner.png']);
  button('Field of view').props.onClick();await settle();assert.deepEqual(visible(),['/field.png']);
  assert.equal(nodes(tree).filter(node=>node.type==='img').length,3,'Loaded image nodes remain mounted for instant revisits');
  button('Geometry').props.onClick();await settle();assert.ok(nodes(tree).find(node=>node.type==='GeometryControls').props.active);
  button('Light curve').props.onClick();await settle();assert.deepEqual(visible(),['/lightcurve.png']);
  assert.equal(nodes(tree).find(node=>node.type==='GeometryControls').props.active,false,'Geometry remains mounted but playback stops when hidden');
  slots.forEach(slot=>slot?.cleanup?.());
});

const zipBytes = async files => Buffer.from(await new Response(zipStream(files)).arrayBuffer());

test('download ZIPs preserve paths, UTF-8 names, original bytes and valid CRC checksums', async () => {
  const files = [
    ['output/report.txt', Buffer.from('123456789')],
    ['output/measurements.csv', Buffer.from('1,2,3\n'.repeat(1000))],
    ['output/plot.png', Buffer.from([137, 80, 78, 71, 0, 255, 128])],
    ['output/Diagnostics/plot.png', Buffer.from('different image')],
    ['output/étoile.json', Buffer.from('{"radius":0.15}')],
  ];
  const data = await zipBytes(files.map(([name, data]) => ({ name, read: async () => data })));
  assert.equal(data.readUInt32LE(14), 0xcbf43926, 'Standard CRC-32 check value');
  assert.equal(data.readUInt16LE(6), 0x800, 'UTF-8 filenames are declared');
  const entries = readArchive(data);
  assert.deepEqual([...entries.keys()], files.map(([name]) => name));
  for (const [name, original] of files) assert.deepEqual(entries.get(name), original);
  assert.ok(data.length < files.reduce((total, [, bytes]) => total + bytes.length, 0));
});

test('ZIP downloads reject unsafe paths, duplicate members and excessive files or bytes', async () => {
  const file = name => ({ name, read: async () => Buffer.from('data') });
  for (const name of ['../private.txt', '/private.txt', 'C:/private.txt', 'output/../private.txt', 'output\\private.txt', 'output//x.txt', 'output/\0.txt']) {
    assert.throws(() => zipStream([file(name)]), /Unsafe/);
  }
  assert.throws(() => zipStream([file('same.txt'), file('same.txt')]), /Unsafe/);
  assert.throws(() => zipStream([]), /file count/);
  assert.throws(() => zipStream(Array.from({ length: ZIP_LIMITS.entries + 1 }, (_, i) => file(`${i}.txt`))), /file count/);
  await assert.rejects(() => zipBytes([{ name: 'large.csv', read: async () => Buffer.alloc(ZIP_LIMITS.fileBytes + 1) }]), /too large/);
});

test('cancelling a ZIP stream stops before loading later output files', async () => {
  const reads = [];
  const reader = zipStream(['one.csv', 'two.csv'].map(name => ({ name, read: async () => {
    reads.push(name); return Buffer.from('scientific data');
  } }))).getReader();
  await reader.read(); await reader.cancel();
  assert.deepEqual(reads, ['one.csv']);
});

function downloadServer(overrides = {}) {
  const id = '3ac16b2d-5d61-4475-a507-bb07f62a1663', reads = [], queries = [], checks = [];
  const report = Buffer.from('#OBSCODE=RVBA\n#EXOPLANET_NAME=WASP-2 b\n#EMAIL=private@example.test\n#OBSERVER_NAME=Private name\n2459999,1,.01,1,1\n');
  const published = new Map([
    ['output/AAVSO_Files/AAVSO_target.txt', report], ['output/AID_AAVSO_target.txt', report],
    ['output/temp/FinalParams_target.json', Buffer.from('{"radius":0.15}')],
    ['output/field.png', Buffer.from([0, 255, 137, 80])], ['output/Diagnostics/field.png', Buffer.from('diagnostic image')],
  ]);
  const root = `/work/${id}/`, files = new Map([...published].map(([name, data]) => [root + name, data]));
  const state = { rows: [{ id, artifacts: [...published.keys(), 'submission.zip', 'output/inits.json', 'output/run.log', 'dataset/raw.fits', 'output/../private.csv', 'output/field.png'].map(path => artifact(path)),
    submission: { receiptUrl: 'https://apps.aavso.org/exosite/g/123/' } }], exists: true, entries: null, sizes: null, escape: false };
  const exports = {};
  const mocks = {
    'node:path': require('node:path'),
    'node:fs/promises': {
      realpath: async path => state.escape && path.endsWith('field.png') ? '/private/field.png' : path,
      stat: async path => { if (!files.has(path)) throw Error('Missing original'); return { isFile: () => true, size: state.sizes ?? files.get(path).length }; },
      readFile: async path => { reads.push(path); if (!files.has(path)) throw Error('Missing original'); return files.get(path); },
    },
    '@/lib/db': { query: async sql => { queries.push(sql); return { rows: state.rows }; } },
    '@/lib/archived-frame-counts': { archivedFrameCount, reportHashes, stagedFrameCount },
    '@/lib/aavso-archive': { recordExists: async record => { checks.push(record); return state.exists; }, archivedOutputs: async () => state.entries },
    '@/lib/gallery': gallery, '@/lib/fit-snr': { fitSnr, fitSnrFromParams }, '@/lib/zip': { ZIP_LIMITS },
    ...overrides,
  };
  mocks['@/lib/result-files'] = resultSourceMock(mocks);
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/lib/gallery-server.ts', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, require: name => mocks[name], process: { env: { EXOPLANET_WORLD_WORK_ROOT: '/work' } }, Buffer });
  return { ...exports, id, state, published, files, reads, queries, checks, report };
}

test('archive counts never transfer to a replacement report or unknown receipt', () => {
  const replacement = Buffer.from('#OBSCODE=RVBA\n#EXOPLANET_NAME=TrES-1 b\n');
  for (const id of ['18973', '18974', '18987', '20933', '21689', '999']) {
    assert.equal(archivedFrameCount(id, replacement), null);
  }
});

test("a late AAVSO receipt recovers only the matching observer's processed frames", async t => {
  const db = new PGlite();
  t.after(() => db.close());
  await db.exec(`CREATE TABLE users (id text PRIMARY KEY, observer_code text);
    CREATE TABLE aavso_accounts (observer_code text);
    CREATE TABLE jobs (id text PRIMARY KEY, user_id text, source_name text, state text, target text, telescope text,
      observed_at text, frame_count integer, artifacts jsonb, submission jsonb, quality jsonb, updated_at timestamptz DEFAULT now());
    INSERT INTO users VALUES ('one','test'),('two','OTHER');
    INSERT INTO aavso_accounts VALUES ('TEST');`);
  const listing = { id: '70001', observerCode: 'TEST', target: 'HATS-18 b', observedAt: '2023-01-24' };
  const report = '#OBSCODE=TEST\n#EXOPLANET_NAME=HATS-18 b\n#NOTES=Reduced with Exoplanet World.\n2459968.7,1,.02,1,1\n';
  const archive = Buffer.from('\uFEFF' + report.replaceAll('\n', '\r\n'));
  const hash = text => createHash('sha256').update(text).digest('hex');
  const h = downloadServer({
    '@/lib/db': { query: db.query.bind(db) },
    '@/lib/aavso-observations': { aavsoObservations: async () => [listing] },
    '@/lib/aavso-submission-presence': { aavsoSubmissionPresent: async () => true },
    '@/lib/aavso-archive': {
      archiveUrl: id => `https://apps.aavso.org/exosite/d/${id}/`,
      archivedOutputs: async id => id === listing.id ? new Map([['archive/0070001_AAVSO_target.txt', archive]]) : null,
    },
  });
  const primary = { ...artifact('output/AAVSO_target.txt', 'report'), sha256: hash(report) };
  const add = (id, frames, { owner = 'one', source = 'images.zip', state = 'succeeded', files = [primary] } = {}) =>
    db.query(`INSERT INTO jobs (id, user_id, source_name, state, target, observed_at, frame_count, artifacts, submission)
      VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'{"state":"uncertain","uploadAcknowledged":true}')`,
    [id, owner, source, state, listing.target, listing.observedAt, frames, JSON.stringify(files)]);
  await add('other', 20, { owner: 'two' });
  await add('refit', 21, { source: 'refit.TXT' });
  await add('unfinished', 22, { state: 'running' });
  await add('different', 23, { files: [{ ...primary, sha256: hash(report.replace('.02', '.03')) }] });
  await add('comparison', 24, { files: [{ ...primary, path: 'output/comp1/AAVSO_target.txt' }] });
  await add('legacy', 25, { files: [{ ...primary, sha256: null }] });
  const original = '/work/legacy/output/AAVSO_target.txt';
  h.files.set(original, Buffer.from(report.replace('.02', '.04')));
  assert.equal((await h.verifiedGallery())[0].frameCount, null);
  h.files.set(original, Buffer.from(report));
  await add('pending', 156);
  assert.equal((await h.verifiedGallery())[0].frameCount, null);
  assert.deepEqual(h.reads, [original, original]);
  await db.exec("DELETE FROM jobs WHERE id = 'legacy'");
  const items = await h.verifiedGallery();
  assert.equal(items.length, 1);
  assert.equal(items[0].frameCount, 156);
  assert.equal(items[0].pointCount, 1);
  assert.equal(items[0].id, 'aavso-70001');
  assert.equal(items[0].submittedAt, null);
  assert.doesNotMatch(JSON.stringify(items), /pending|images\.zip|sha256/);
  assert.equal(h.reads.length, 2);
  assert.equal(leaderboard(items, new Date()).periods.all[0].missingFrames, 0);
  h.files.set('/work/pending/output/AAVSO_target.txt', Buffer.from(report));
  await db.query("UPDATE jobs SET submission = $1 WHERE id = 'pending'",
    [JSON.stringify({ state: 'submitted', receiptUrl: 'https://apps.aavso.org/exosite/g/70001/', submittedAt: '2026-12-31T23:30:00Z' })]);
  const confirmed = await h.verifiedGallery();
  assert.equal(confirmed.length, 1);
  assert.equal(confirmed[0].id, 'pending');
  assert.equal(confirmed[0].frameCount, 156);
  assert.equal(leaderboard(confirmed, new Date('2027-01-01')).periods.week[0].frames, 156);
});

test('missing metadata recovers staged images without counting light curve rows', async () => {
  const h = downloadServer({
    '@/lib/aavso-archive': { recordExists: async () => true, archiveUrl: id => id },
  });
  const row = h.state.rows[0];
  row.artifacts[0].kind = 'report';
  row.version = '1';
  row.frame_count = 0;
  const selection = `/work/${h.id}/reduction-selection.json`;
  const write = frames => h.files.set(selection, Buffer.from(JSON.stringify({ staged_frames: frames })));
  const a = { source: 'science/a.fits', input: '00001.fits' }, b = { source: 'science/b.fits', input: '00002.fits' };
  for (const invalid of [[], [a, a], [a, { ...b, input: a.input }], [null], [{ source: 'a.fits' }]]) {
    write(invalid);
    assert.equal((await h.galleryPreview())[0].frameCount, null);
  }
  write([a, b]);
  const [result] = await h.galleryPreview();
  assert.equal(result.frameCount, 2);
  assert.equal(result.pointCount, 1);
  assert.doesNotMatch(JSON.stringify(result), /staged_frames|science\/a\.fits/);
});

test('gallery reconciles distinct receipts across observers and verifies recovered reports', async () => {
  const history = { RVBA: ['123', '124'], TEST: ['125', '126', '127'], EMPTY: [] };
  const archiveReads = [];
  const h = downloadServer({
    '@/lib/archived-frame-counts': { reportHashes, stagedFrameCount, archivedFrameCount: (id, report) => {
      if (id === '123' && report.equals(h.report)) return 10;
      if (id === '125' && report.includes('#OBSCODE=TEST')) return 20;
      return null;
    } },
    '@/lib/db': { query: async sql => ({ rows: sql.includes('aavso_accounts')
      ? Object.keys(history).map(observer_code => ({ observer_code })) : h.state.rows }) },
    '@/lib/aavso-submission-presence': { aavsoSubmissionPresent: async () => true },
    '@/lib/aavso-observations': { aavsoObservations: async code => history[code].map(id => ({
      id, observerCode: code, observedAt: '2024-12-02', target: 'WASP-2 b',
    })) },
    '@/lib/aavso-archive': {
      archiveUrl: id => `https://apps.aavso.org/exosite/d/${id}/`,
      recordExists: async () => true,
      archivedOutputs: async id => {
        archiveReads.push(id);
        if (id === '18518') return null;
        const code = id === '124' || id === '127' ? 'RVBA' : 'TEST';
        const notes = id === '126' ? 'Other software.' : 'Reduced with Exoplanet World.';
        return new Map([['archive/AAVSO_target.txt', Buffer.from(`#OBSCODE=${code}\n#EXOPLANET_NAME=WASP-2 b\n#EMAIL=private@example.test\n#NOTES=${notes}\n`)]]);
      },
    },
  });
  h.state.rows[0].artifacts[0].kind = 'report';
  h.state.rows.push({ ...h.state.rows[0], submission: {receiptUrl:'https://app.aavso.org/exosite/g/123'} });
  assert.equal((await h.galleryPreview()).length, 1);
  const cards = await h.verifiedGallery();
  assert.deepEqual(Array.from(cards, item => item.id).sort(), [h.id, 'aavso-124', 'aavso-125'].sort());
  assert.ok(!archiveReads.includes('123'));
  assert.equal(cards.find(item => item.id === h.id).frameCount, 10);
  assert.equal(cards.find(item => item.id === 'aavso-124').frameCount, null);
  const card = cards.find(item => item.id === 'aavso-125');
  assert.equal(card.frameCount, 20);
  h.state.rows[0].frame_count = 12;
  assert.equal((await h.galleryPreview())[0].frameCount, 12);
  h.state.rows[0].source_name = 'refit.txt';
  assert.equal((await h.galleryPreview())[0].frameCount, null);
  assert.equal(card.observerCode, 'TEST');
  assert.equal(card.observedAt, '2024-12-02');
  assert.match(card.outputs[0].url, /gallery\/aavso-125\/artifacts/);
  const html = renderToStaticMarkup(React.createElement(views.card, { contribution: gallery.galleryCard(card), own: true }));
  assert.doesNotMatch(html, /Open observation/);
  assert.match(html, /View AAVSO record/);
  assert.doesNotMatch((await h.publicFile(card.id, card.outputs[0].path)).toString(), /private@/);
  assert.equal((await h.publicTransitInputs(card.id)).planet_name, 'WASP-2 b');
  assert.ok(await h.publicDownload(card.id));
  for (const id of ['126','127','999']) assert.equal(await h.publicDownload('aavso-' + id), null);
  assert.ok(!archiveReads.includes('999'));
});

test('gallery bundles only verified published outputs, sanitizes reports and keeps duplicate basenames in separate folders', async () => {
  const h = downloadServer(), download = await h.publicDownload(h.id);
  assert.match(download.filename, /^exoplanet-world-.*\.zip$/);
  assert.deepEqual(h.checks, ['123']);
  assert.equal(h.reads.length, 0, 'Original files are loaded only as the download consumes them');
  const entries = readArchive(await zipBytes(download.files));
  assert.deepEqual([...entries.keys()], [...h.published.keys()]);
  for (const [name, data] of h.published) {
    assert.deepEqual(entries.get(name), /AAVSO_.*\.txt$/.test(name) ? Buffer.from(publicReport(data.toString())) : data);
  }
  for (const data of entries.values()) assert.doesNotMatch(data.toString(), /private@example|Private name/);
  assert.ok(h.queries.every(sql => sql.includes("state = 'succeeded'") && sql.includes("submission->>'state' = 'submitted'")));
  assert.equal(h.reads.length, h.published.size);
});

test('unpublished or invalid gallery downloads do not read files; unsafe or oversized output sets fail before streaming', async () => {
  const h = downloadServer();
  assert.equal(await h.publicDownload('../../private'), null); assert.equal(h.queries.length, 0);
  h.state.rows = []; assert.equal(await h.publicDownload(h.id), null);
  const available = downloadServer(); available.state.exists = false;
  assert.equal(await available.publicDownload(available.id), null); assert.equal(available.reads.length, 0);
  for (const change of [{ escape: true }, { sizes: ZIP_LIMITS.fileBytes + 1 }]) {
    const blocked = downloadServer(); Object.assign(blocked.state, change);
    await assert.rejects(() => blocked.publicDownload(blocked.id)); assert.equal(blocked.reads.length, 0);
  }
  const large = downloadServer(); large.state.sizes = ZIP_LIMITS.fileBytes;
  large.state.rows[0].artifacts = Array.from({ length: 9 }, (_, i) => artifact(`output/${i}.csv`));
  for (const file of large.state.rows[0].artifacts) large.files.set(`/work/${large.id}/${file.path}`, Buffer.from('data'));
  await assert.rejects(() => large.publicDownload(large.id), /too large/); assert.equal(large.reads.length, 0);
});

test('historic AAVSO ZIP downloads retain the public attachment allowlist and remove report contact details', async () => {
  const h = downloadServer();
  h.state.entries = new Map([
    ['archive/0018518_AAVSO_target.txt', h.report], ['archive/FOV_target.png', Buffer.from('original image')],
    ['archive/Dmag.txt', Buffer.from('original measurements')], ['archive/inits.json', Buffer.from('private settings')],
    ['archive/FinalParams_target.json', Buffer.from('server-side metadata')],
  ]);
  const download = await h.publicDownload('aavso-18518');
  assert.equal(h.queries.length, 0);
  const entries = readArchive(await zipBytes(download.files));
  assert.deepEqual([...entries.keys()], ['archive/0018518_AAVSO_target.txt', 'archive/FOV_target.png', 'archive/Dmag.txt']);
  assert.doesNotMatch(entries.get('archive/0018518_AAVSO_target.txt').toString(), /private@example|Private name/);
});

test('gallery download endpoint sends an attachment ZIP and reports missing or unavailable contributions', async () => {
  let result = null, failure = false; const calls = [], exports = {};
  const mocks = {
    'next/server': { NextResponse: { json: (body, options) => Response.json(body, options) } },
    '@/lib/gallery-server': { publicDownload: async (...args) => { calls.push(args); if (failure) throw Error('Private filesystem details'); return result; } },
    '@/lib/zip': { zipStream },
  };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/app/api/gallery/[id]/download/route.ts', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, { exports, require: name => mocks[name], Response });
  const request = new Request('https://example.test/api/gallery/id/download');
  const get = () => exports.GET(request, { params: Promise.resolve({ id: 'id' }) });
  assert.equal((await get()).status, 404);
  failure = true; const unavailable = await get(); assert.equal(unavailable.status, 503);
  assert.doesNotMatch(await unavailable.text(), /Private filesystem/);
  failure = false; result = { filename: 'observation.zip', files: [{ name: 'output/data.csv', read: async () => Buffer.from('1,2,3\n') }] };
  const response = await get();
  assert.equal(response.headers.get('content-type'), 'application/zip');
  assert.equal(response.headers.get('content-disposition'), "attachment; filename*=UTF-8''observation.zip");
  assert.equal(response.headers.get('cache-control'), 'no-store');
  assert.equal(response.headers.get('x-content-type-options'), 'nosniff');
  assert.equal(calls.at(-1)[1], request.signal);
  assert.equal(readArchive(Buffer.from(await response.arrayBuffer())).get('output/data.csv').toString(), '1,2,3\n');
});

function resultSourceMock(mocks) {
  const fs=mocks['node:fs/promises'], paths=mocks['node:path'];
  return { resultFileSource: async (directory,relative) => {
    const root=await fs.realpath(directory), absolute=await fs.realpath(paths.resolve(root,relative));
    if (!absolute.startsWith(root+'/')) return null;
    const info=await fs.stat(absolute);
    if (!info.isFile() || info.size>32*1024*1024) return null;
    return {size:info.size,read:()=>fs.readFile(absolute)};
  }};
}


test('a run stopped because no predicted transit fell in the frames shows its preliminary light curve', () => {
  const error = "EXOTIC reduction failed: EXOTIC's predicted mid-transit is outside these frames, so it could not fit a transit. Check the planet, or correct its mid-transit time and period.";
  const page = views.failure({ job: { id: 'qatar', state: 'failed', progress: 84, message: 'Reduction failed', error }, onRetry() {}, onReset() {} });
  const [curve, details] = page.props.children;
  assert.equal(curve.props.jobId, 'qatar');
  assert.equal(curve.props.stopped, true);
  assert.equal(details.type, 'section');
  assert.match(renderToStaticMarkup(details), /Transit outside these frames/);
  const other = views.failure({ job: { id: 'other', state: 'failed', progress: 84, message: 'Reduction failed', error: 'FITS image has no finite pixels.' }, onRetry() {}, onReset() {} });
  assert.equal(other.type, 'section', 'Other failures show no preliminary curve');
});
