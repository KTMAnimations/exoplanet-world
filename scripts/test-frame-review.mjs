import test from "node:test";
import assert from "node:assert/strict";
import { canShowReductionImages, frameReviewIndices, frameWarnings, recoverCloudFrames, skyBackgroundNote } from "../src/lib/frame-review.ts";
import { coordinateString, fetchFinderChart, finderChartApiUrl, finderChartPageUrl, normalizeFinderChart, planetCoordinatesUrl } from "../src/lib/finder-chart.ts";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import * as finderCharts from "../src/lib/finder-chart.ts";
import { catalogHost } from "../src/lib/reference-aids.ts";
import { apiErrorMessage, readApiResponse } from "../src/lib/api-response.ts";

test("only fresh automatic SOI 567 reviews prefer a clear central frame", () => {
  const source = readFileSync(new URL("../src/components/observation-selection.tsx", import.meta.url), "utf8");
  const helper = source.slice(source.indexOf("function preferredCentralReference("), source.indexOf("function riseReferenceAfterTwilight("));
  const selection = source.slice(source.indexOf("  const centralSoi ="), source.indexOf("  const referenceIndex ="));
  const code = ts.transpileModule(helper + selection + "\nglobalThis.result = referencePath;",
    { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const frames = Array.from({ length: 8 }, (_, i) => ({ path: String(i), width: 2048, height: 2028 }));
  const review = { frames, noirlab_layout: "soi-567" };
  const job = { sourceName: "NOIRLab-sequence.zip" };
  const choose = (changes = {}) => {
    const context = { auto: true, job, review, reviewedFrames: frames, excluded: [], selectedReference: null,
      registering: false, alignment: null, headless: true, execution: "browser", recovery: undefined, useMemo: fn => fn(), ...changes };
    vm.runInNewContext(code, context);
    return context.result;
  };
  assert.equal(choose(), "3");
  assert.equal(choose({ excluded: ["3"] }), "4");
  assert.equal(choose({ reviewedFrames: frames.map((frame, i) => i === 3 ? { ...frame, warning: "Cloud" } : frame) }), "4");
  assert.equal(choose({ selectedReference: "6" }), "6");
  const provisional = { selectedReference: "0", excluded: ["0"], registering: true, recovery: "registration" };
  assert.equal(choose(provisional), "1");
  const lco = { ...provisional, job: { sourceName: "LCO-night.zip" } };
  assert.equal(choose(lco), "0");
  assert.equal(choose({ ...lco, alignment: {} }), "1");
  assert.equal(choose({ ...lco, headless: false }), "1");
  assert.equal(choose({ auto: false }), "0");
  assert.equal(choose({ job: { ...job, reviewedBy: "person" } }), "0");
  assert.equal(choose({ job: { sourceName: "upload.zip" } }), "0");
  assert.equal(choose({ review: { ...review, noirlab_layout: "soi-568" } }), "0");
  assert.equal(choose({ job: { sourceName: "MicroObservatory-sequence.zip" }, auto: false }), "3");
});

test("cloud recovery needs measurable stars, missing center and both baselines", () => {
  const time = Date.parse("2026-12-29T08:00:00Z"), mid = time / 86400000 + 2440587.5;
  const cloud = { star_warning: "Stars 80% fainter than this night's clearest frames; cloud is likely.",
    star_signal_adu: 51, background_noise_adu: 5 };
  const frames = [-120, -110, -100, -10, 0, 10, 100, 110, 120].map(minutes => ({
    path: String(minutes), width: 50, height: 50, observed_at: new Date(time + minutes * 60000).toISOString(),
    screening: Math.abs(minutes) < 20 ? cloud : undefined,
  }));
  const recover = (change = {}, excluded = ["-10", "0", "10"], transits = {}) =>
    recoverCloudFrames(frames.map(frame => frame.path === "0" ? { ...frame, ...change } : frame), excluded, frames[0], transits, mid, 2);
  assert.deepEqual(recover(), ["-10", "0", "10"]);
  assert.deepEqual(recover({}, []), ["-10", "0", "10"]);
  for (const change of [{ width: 45 }, { error: "bad" }, { warning: "sky" }, { uploaded_warning: "bad" },
    { calibration_error: "bad" }, { observed_at: "unknown" }, { screening: null },
    ...[{ star_signal_adu: 50 }, { background_noise_adu: undefined }, { sequence_warning: "sky" }, { rise_warning: "bad" },
      { star_warning: "Saturated" }].map(data => ({ screening: { ...cloud, ...data } }))])
    assert.deepEqual(recover(change), []);
  assert.deepEqual(recover({}, ["-120"]), []);
  assert.deepEqual(recover({}, ["120"]), []);
  assert.deepEqual(recover({}, [], { 0: "Another transit" }), []);
  assert.deepEqual(recover({ screening: null }, []), []);
});

test('frame preparation reconnects after exhausted network retries without reopening the observation', async () => {
  const source = readFileSync(new URL('../src/components/observation-selection.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  useEffect(() => {\n    if (!preparationRevision)');
  const end = source.indexOf('\n\n  const aidReference', start);
  assert.ok(start >= 0 && end > start);
  const body = ts.transpileModule(source.slice(start, end), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const timers = new Map(), states = [], errors = [], events = new EventTarget();
  let calls = 0, serial = 0, cleanup;
  vm.runInNewContext(body, { useEffect: callback => { cleanup = callback(); }, preparationRevision: 'revision', preparationRetry: 0,
    job: { id: 'job' }, execution: 'server', headless: false, review: { on_demand_calibration: true }, AbortController, Error, URLSearchParams, window: events,
    fetch: async () => ++calls <= 3 ? Response.json({ error: 'Service unavailable.' }, { status: 503 })
      : Response.json({ revision: 'revision', state: 'succeeded', frames: {} }),
    setFramePreparation: next => states.push(next), setPreparationError: error => errors.push(error), readApiResponse, apiErrorMessage,
    setTimeout: callback => { timers.set(++serial, callback); return serial; }, clearTimeout: id => timers.delete(id) });
  const flush = () => new Promise(setImmediate);
  await flush();
  for (let i = 0; i < 2; i++) {
    const [id, retry] = [...timers][0]; timers.delete(id); retry(); await flush();
  }
  assert.equal(calls, 3); assert.equal(timers.size, 0); assert.equal(states.length, 0);
  events.dispatchEvent(new Event('online')); await flush();
  assert.equal(calls, 4); assert.equal(states.at(-1).state, 'succeeded'); assert.equal(errors.at(-1), '');
  events.dispatchEvent(new Event('focus')); await flush(); assert.equal(calls, 4);
  cleanup(); events.dispatchEvent(new Event('online')); await flush(); assert.equal(calls, 4);
});

const frame = (changes = {}) => ({path:"science.fits", name:"science.fits", width:120, height:100, observed_at:null, error:null, warning:null, ...changes});

test('browser preparation progress updates in hidden tabs while server status retains its polling interval', async () => {
  const source = readFileSync(new URL('../src/components/observation-selection.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  useEffect(() => {\n    if (!preparationRevision)');
  const end = source.indexOf('\n\n  const aidReference', start);
  const body = ts.transpileModule(source.slice(start, end), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [execution, visibilityState] of [['browser', 'visible'], ['browser', 'hidden'], ['server', 'visible']]) {
    const delays = [], states = []; let next, calls = 0, cleanup, cancelled = 0;
    vm.runInNewContext(body, { execution, headless: false, document: { visibilityState }, review: { on_demand_calibration: true }, useEffect: callback => { cleanup = callback(); },
      preparationRevision: 'revision', preparationRetry: 0, job: { id: 'job' },
      AbortController, Error, URLSearchParams, window: new EventTarget(),
      fetch: async () => Response.json({ revision: 'revision', state: ++calls === 1 ? 'preparing' : 'succeeded', frames: {} }),
      setFramePreparation: state => states.push(state), setPreparationError() {}, readApiResponse, apiErrorMessage,
      setTimeout: (callback, delay) => { next = callback; delays.push(['page', delay]); return 1; }, clearTimeout() {},
      //hidden tabs throttle timers so worker paces
      backgroundTimeout: (callback, delay) => { next = callback; delays.push(['worker', delay]); return () => { cancelled++; }; } });
    if (execution === 'browser' && visibilityState === 'visible') {
      assert.equal(calls, 0, 'The first visible preview can enqueue before the preparation poll');
      assert.deepEqual(delays.shift(), ['page', 0]); next();
    }
    await new Promise(setImmediate);
    assert.equal(delays.length, 1);
    const [timer, delay] = delays[0];
    assert.equal(timer, execution === 'browser' ? 'worker' : 'page');
    assert.ok(execution === 'browser' ? delay <= 250 : delay >= 1000);
    next(); await new Promise(setImmediate);
    assert.equal(states.at(-1).state, 'succeeded');
    assert.equal(calls, 2); cleanup();
    if (execution === 'browser') assert.ok(cancelled >= 1, 'Leaving the review cancels the pending tick');
  }
});

test('only a hidden Local review asks for frame checks without playback images', async () => {
  const source = readFileSync(new URL('../src/components/observation-selection.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  useEffect(() => {\n    if (!preparationRevision)');
  const end = source.indexOf('\n\n  const aidReference', start);
  const body = ts.transpileModule(source.slice(start, end), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const asked = {};
  for (const [execution, headless] of [['browser', true], ['browser', false], ['server', true]]) {
    let cleanup;
    vm.runInNewContext(body, { execution, headless, document: { visibilityState: 'hidden' }, review: { on_demand_calibration: true },
      useEffect: callback => { cleanup = callback(); }, preparationRevision: 'revision', preparationRetry: 0, job: { id: 'job' },
      AbortController, Error, URLSearchParams, window: new EventTarget(),
      fetch: async (url, options) => { asked[`${execution}:${headless}`] = [url, options.headers]; return Response.json({ revision: 'revision', state: 'succeeded', frames: {} }); },
      setFramePreparation() {}, setPreparationError() {}, readApiResponse, apiErrorMessage, setTimeout() {}, clearTimeout() {}, backgroundTimeout: () => () => {} });
    await new Promise(setImmediate);
    cleanup();
  }
  //same address since workspace keys status
  for (const [url] of Object.values(asked)) assert.equal(url, '/api/jobs/job/review/preparation?revision=revision');
  assert.deepEqual({ ...asked['browser:true'][1] }, { 'x-frame-playback': 'none' });
  assert.equal(asked['browser:false'][1], undefined);
  assert.equal(asked['server:true'][1], undefined);
});

test('the waits before the planet lookup and the other-planet check keep their length in a hidden tab', async () => {
  //hidden tab holds timers to whole second
  const source = readFileSync(new URL('../src/components/observation-selection.tsx', import.meta.url), 'utf8');
  const slice = (from, to) => {
    const start = source.indexOf(from), end = source.indexOf(to, start);
    assert.ok(start >= 0 && end > start, from);
    return ts.transpileModule(source.slice(start, end), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  };
  const timers = () => {
    const made = [];
    return { made, setTimeout: (callback, delay) => { made.push({ kind: 'page', delay, callback }); return made.length; }, clearTimeout() {},
      backgroundTimeout: (callback, delay) => { const timer = { kind: 'worker', delay, callback, cancelled: false }; made.push(timer); return () => { timer.cancelled = true; }; } };
  };
  const flush = () => new Promise(setImmediate);

  const lookup = timers(), lookups = [], requests = [];
  let cleanup;
  vm.runInNewContext(slice('  useEffect(() => {\n    if (disabled || !review || !lookupName', '\n\n  const reviewRevision = review?.revision;'), {
    ...lookup, useEffect: callback => { cleanup = callback(); }, disabled: false, manualParameters: false, lookupName: 'WASP-12 b',
    review: { settings: { planet_name: 'WASP-12 b' } }, job: { id: 'job' }, planetTimingTimes: [], choosePlanet() {}, choiceRef: { current: null },
    AbortController, AbortSignal, URLSearchParams, Error,
    setPlanetLookup: state => lookups.push(state), fetch: async url => { requests.push(url); throw new Error('offline'); } });
  assert.deepEqual(lookup.made.map(timer => [timer.kind, timer.delay]), [['worker', 250]]);
  assert.deepEqual(requests, []);
  lookup.made[0].callback(); await flush();
  assert.deepEqual(requests, ['/api/planet-identity?name=WASP-12+b']);
  assert.deepEqual(lookups.map(state => state.state), ['loading', 'unavailable']);
  //failed lookup retries after longer wait
  assert.deepEqual(lookup.made.slice(1).map(timer => [timer.kind, timer.delay]), [['page', 5000]]);
  cleanup();

  const pending = timers();
  vm.runInNewContext(slice('  useEffect(() => {\n    if (disabled || !review || !lookupName', '\n\n  const reviewRevision = review?.revision;'), {
    ...pending, useEffect: callback => { cleanup = callback(); }, disabled: false, manualParameters: false, lookupName: 'WASP-12 b',
    review: { settings: { planet_name: 'WASP-12 b' } }, job: { id: 'job' }, planetTimingTimes: [], choosePlanet() {}, fetch() {}, AbortController });
  cleanup();
  assert.equal(pending.made[0].cancelled, true, 'Leaving the review withdraws a lookup that has not started');

  const sibling = timers(), checked = [], found = [];
  const match = { candidates: [] };
  vm.runInNewContext(slice('  useEffect(() => {\n    const host = catalogHost(planetName);', '\n  const siblings = useMemo('), {
    ...sibling, useEffect: callback => { cleanup = callback(); }, disabled: false, reviewRevision: 'rev', planetName: 'WASP-12 b',
    planetTimingTimes: [2460000.5, 2460000.6], catalogHost, isCandidate: () => false, planetCatalogKey: name => name, AbortController,
    timingMatches: { current: new Map([['WASP-12\n2460000.5,2460000.6', match]]) },
    setSiblingTiming: value => found.push(value), setSiblingsChecked: value => checked.push(value),
    fetch: async () => assert.fail('The lookup already answered this') });
  assert.deepEqual(sibling.made.map(timer => [timer.kind, timer.delay]), [['worker', 500]]);
  sibling.made[0].callback(); await flush();
  assert.deepEqual(checked, ['rev\nWASP-12 b']);
  assert.equal(found[0].match, match);
  cleanup();
  assert.equal(sibling.made[0].cancelled, true);
});

test("reduction image view is unavailable when a frame has no applicable calibration", () => {
  const review = { calibrations: { biases: false, darks: false, flats: false },
    calibration_review: { counts: { biases: 0, darks: 0, flats: 0 } } };
  assert.equal(canShowReductionImages(review), false);
  assert.equal(canShowReductionImages(review, { view: "uploaded" }), false);
  assert.equal(canShowReductionImages(review, { view: "calibrated", calibration: { existing_calibration: true } }), true);
  const withBias = { ...review, calibrations: { ...review.calibrations, biases: true } };
  assert.equal(canShowReductionImages(withBias), true);
  assert.equal(canShowReductionImages(withBias, { view: "uploaded" }), false);
});

test("unreadable frames and pixel warnings are visible without opening a preview", () => {
  assert.deepEqual(frameWarnings(frame({error:"Invalid timestamp"})), ["EXOTIC cannot use this frame: Invalid timestamp"]);
  assert.deepEqual(frameWarnings(frame({warning:"No finite image pixels."})), ["No finite image pixels."]);
});

test("sky level alone is descriptive for bright and dark exposures while pixel defects still flag the same frame", () => {
  for (const sign of [1, -1]) {
    const screening = { sequence_warning:"Unusual sky background", background_group_count:49,
      background_difference_adu:sign*137.9, background_deviation:sign*11.5 };
    const normal = frame({path:"clear.fits", screening});
    const defective = frame({path:"constant.fits", screening, warning:"All finite pixels have the same value."});
    assert.equal(skyBackgroundNote(screening), `137.9 image units ${sign > 0 ? "above" : "below"} the median of 49 matching frames`);
    assert.deepEqual(frameWarnings(normal), []);
    assert.deepEqual(frameReviewIndices([normal, defective], normal, [], "flagged"), [1]);
    assert.deepEqual(frameWarnings(defective), [defective.warning]);
  }
});

test("dark subtraction cannot hide a defective upload's warning or duplicate it", () => {
  const warning = "All finite pixels have the same value.";
  const original = frame({ uploaded_warning: warning, warning: null });
  assert.deepEqual(frameWarnings(original), [warning]);
  assert.deepEqual(frameWarnings({ ...original, warning }), [warning]);
  assert.deepEqual(frameWarnings({ ...original, warning: "Dark correction left negative pixels." }),
    [warning, "Dark correction left negative pixels."]);
  assert.equal(original.warning, null);
});

test("dimension flags follow the chosen first retained frame", () => {
  const large = frame(), small = frame({width:60,height:50});
  assert.deepEqual(frameWarnings(large, large), []);
  assert.deepEqual(frameWarnings(small, small), []);
  assert.match(frameWarnings(small, large)[0], /120 × 100/);
  assert.match(frameWarnings(large, small)[0], /60 × 50/);
});

test("unreadable dimensions do not masquerade as a geometry conflict", () => {
  assert.equal(frameWarnings(frame({error:"Cannot read",width:0,height:0}), frame()).length, 1);
  assert.deepEqual(frameWarnings(frame(), frame({error:"Cannot read",width:0,height:0})), []);
});

test("flagging preserves the observation and combines independent reasons", () => {
  const original = frame({warning:"Flat-looking image",width:60});
  const before = structuredClone(original);
  assert.equal(frameWarnings(original, frame()).length, 2);
  assert.deepEqual(original, before);
  assert.equal("excluded" in original, false);
  const {warning, ...legacy} = frame();
  assert.equal(warning, null);
  assert.deepEqual(frameWarnings(legacy, frame()), []);
});

test("finder charts use the selected host and the same field/orientation as plate-solve guides", () => {
  const url = new URL(finderChartApiUrl("CoRoT-2"));
  assert.equal(url.origin, "https://apps.aavso.org");
  assert.equal(url.searchParams.get("star"), "CoRoT-2");
  assert.equal(url.searchParams.get("fov"), "56.44");
  assert.equal(url.searchParams.get("north"), "down");
  assert.equal(url.searchParams.get("east"), "left");
  assert.equal(new URL(finderChartPageUrl("Host + name")).searchParams.get("star"), "Host + name");
});

test("finder charts keep AAVSO's sequence but never load its unreliable chart renderer", () => {
  const payload = { chartid: "X43202YS", image_uri: "https://apps.aavso.org/vsp/chart/X43202YS.png?format=json" };
  assert.deepEqual(normalizeFinderChart(payload, "WASP-12"), { host: "WASP-12", chart_id: "X43202YS" });
  for (const chartid of ["", "../X", "X".repeat(41), 7, null]) {
    assert.throws(() => normalizeFinderChart({ ...payload, chartid }, "WASP-12"));
  }
  assert.throws(() => normalizeFinderChart({}, "WASP-12"));
  const image = new URL(finderCharts.finderChartImageUrl("WASP-12 b"), "https://exoplanet.world");
  assert.equal(image.origin, "https://exoplanet.world");
  assert.equal(image.pathname, "/api/finder-chart");
  assert.equal(image.searchParams.get("planet_name"), "WASP-12 b");
});

test("finder-chart failures stay separate from frame inspection and EXOTIC", async () => {
  await assert.rejects(fetchFinderChart("WASP-12", async () => new Response("Down", { status: 503 })), /AAVSO/);
  let requested;
  const chart = await fetchFinderChart("K2-31", async (url) => {
    requested = new URL(url);
    return Response.json({ chartid: "X123", image_uri: "https://apps.aavso.org/vsp/chart/X123.png" });
  });
  assert.equal(requested.searchParams.get("star"), "K2-31");
  assert.equal(chart.host, "K2-31");
});

test("HTML gateway failures explain the external chart source without exposing proxy error pages", async () => {
  for (const status of [502, 503, 504]) {
    await assert.rejects(finderCharts.readFinderChartPayload(new Response('<h1>Bad Gateway</h1>', { status })), error => {
      assert.equal(error.message, "AAVSO finder chart unavailable. Try again.");
      assert.doesNotMatch(error.message, /HTTP|Bad Gateway|unexpected response/);
      return true;
    });
  }
  const generic = await finderCharts.readFinderChartPayload(Response.json({error:'Internal Server Error'}, {status:502}));
  assert.match(generic.error, /AAVSO/);
  const nasa = await finderCharts.readFinderChartPayload(Response.json({error:'Unavailable',code:'nasa_unavailable'}, {status:502}));
  assert.match(nasa.error, /NASA/);
  assert.doesNotMatch(nasa.error, /AAVSO/);
  await assert.rejects(finderCharts.readFinderChartPayload(new Response('Session expired', {status:401})), /Sign in/);
  await assert.rejects(finderCharts.readFinderChartPayload(new Response('<html>Denied</html>', {status:403})), /access denied/);
  const target = await finderCharts.readFinderChartPayload(Response.json({error:'Check the full planet name'}, {status:422}));
  assert.equal(target.error, 'Check the full planet name');
  const chart = {host:'HAT-P-32',chart_id:'X1',image_url:'/api/finder-chart?planet_name=HAT-P-32+b'};
  assert.deepEqual(await finderCharts.readFinderChartPayload(Response.json(chart)), chart);
});

test("finder chart is rendered in both review steps and resets when the selected host changes", () => {
  const selection = readFileSync(new URL("../src/components/observation-selection.tsx", import.meta.url), "utf8");
  const chart = readFileSync(new URL("../src/components/finder-chart.tsx", import.meta.url), "utf8");
  const style = readFileSync(new URL("../src/components/finder-chart.module.css", import.meta.url), "utf8");
  assert.match(selection, /<FinderChart jobId=\{job.id\} planetName=\{settings.planet_name.trim\(\)\} orientation=\{chartOrientation\} field=\{chartField\} nominal=\{nominalPointing\} active=\{chartActive\} \/>/);
  assert.match(chart, /key=\{`\$\{jobId\}:\$\{planetName.trim\(\)\}`\}/);
  assert.match(chart, /abort.abort\(\)/);
  assert.match(chart, /planet_name: planetName/);
  assert.ok(!chart.includes("`${host} b`"));
  assert.match(style, /@media \(max-width: 700px\)/);
  assert.match(style, /grid-template-columns: minmax\(0, 1fr\);/);
});

test("finder-chart requests require the observation owner before querying AAVSO", () => {
  const route = readFileSync(new URL("../src/app/api/jobs/[id]/chart/route.ts", import.meta.url), "utf8");
  assert.ok(route.indexOf("await requireUser()") < route.indexOf("cachedFinderChart(host,"));
  assert.match(route, /SELECT id FROM jobs WHERE id = \$1 AND user_id = \$2/);
  assert.ok(route.indexOf("!owned.rows.length") < route.indexOf("cachedFinderChart(host,"));
  assert.match(route, /Cache-Control": "private, no-store/);
});

test("coordinates convert degrees to RA hours and signed declination without rounding overflow", () => {
  assert.equal(coordinateString(245.4405531, true), "16:21:45.73");
  assert.equal(coordinateString(-23.5482730), "-23:32:53.78");
  assert.equal(coordinateString(359.99999999, true), "00:00:00.00");
  assert.equal(coordinateString(90), "+90:00:00.00");
  for (const value of [NaN, Infinity, -1, 360]) assert.throws(() => coordinateString(value, true));
  assert.throws(() => coordinateString(91));
});

test("hosts missing from VSX use the selected planet's NASA coordinates, not a guessed planet b", async () => {
  const requested = [];
  const result = await fetchFinderChart("K2-31", async (url) => {
    requested.push(new URL(url));
    if (requested.length === 1) return Response.json({ errors: ["Star not in VSX"] }, { status: 400 });
    if (requested.length === 2) return Response.json([{ pl_name: "K2-31 c", ra: 245.4405531, dec: -23.5482730 }]);
    return Response.json({ chartid: "X123", image_uri: "https://apps.aavso.org/vsp/chart/X123.png" });
  }, "K2-31 c");
  assert.ok(requested[1].searchParams.get("query").includes("'k231c'"));
  assert.equal(requested[2].searchParams.get("star"), null);
  assert.equal(requested[2].searchParams.get("ra"), "16:21:45.73");
  assert.equal(requested[2].searchParams.get("dec"), "-23:32:53.78");
  assert.equal(result.host, "K2-31");
  assert.ok(new URL(planetCoordinatesUrl("O'Brien b")).searchParams.get("query").includes("'o''brienb'"));
});

const missingAliases = {manifest:{lookup_status:"System Not Found"}};
const aliasesFor = planets => ({manifest:{lookup_status:"OK"}, system:{objects:{planet_set:{planets}}}});
const aliasPlanet = (name, aliases) => ({alias_set:{default_name:name, aliases}});

test("missing catalog coordinates never produce an unrelated fallback chart", async () => {
  let calls = 0;
  await assert.rejects(fetchFinderChart("Unknown", async () => {
    calls += 1;
    return calls === 1 ? new Response("Unknown", { status: 400 }) : Response.json(calls === 2 ? [] : missingAliases);
  }, "Unknown c"), /No unique catalog coordinates/);
  assert.equal(calls, 3);
});

test("catalog formatting variants resolve uniquely while retaining the chosen host", async () => {
  for (const [input, canonical] of [["HATP-32 b", "HAT-P-32 b"], ["hatp32 b", "HAT-P-32 b"],
    ["WASP12 b", "WASP-12 b"], ["TRES-3 b", "TrES-3 b"], ["Kepler_10 c", "Kepler-10 c"],
    ["TOI–700 d", "TOI-700 d"], ["CoRoT 2 b", "CoRoT-2 b"]]) {
    const host = input.slice(0,-2), requested = [];
    const chart = await fetchFinderChart(host, async url => {
      requested.push(new URL(url));
      if (requested.length === 1) return new Response("Not in VSX", {status:400});
      if (requested.length === 2) return Response.json([{pl_name:canonical, ra:31.04285, dec:46.68785}]);
      return Response.json({chartid:"X123", image_uri:"https://apps.aavso.org/vsp/chart/X123.png"});
    }, input);
    assert.equal(chart.host, host);
    assert.equal(requested.length, 3);
    assert.equal(requested[2].searchParams.get("star"), canonical.slice(0,-2));
    assert.ok(requested[1].searchParams.get("query").includes(`'${finderCharts.planetCatalogKey(canonical)}'`));
  }
});

test("recorded aliases resolve only the matching planet in a multi-planet system", async () => {
  const requested = [];
  const coordinates = await finderCharts.resolvePlanetCoordinates("TOI-123 c", async url => {
    requested.push(new URL(url));
    if (requested.length === 1) return Response.json([]);
    if (requested.length === 2) return Response.json(aliasesFor({
      b:aliasPlanet("Kepler-123 b", ["TOI-123 b"]), c:aliasPlanet("Kepler-123 c", ["TOI-123 c"]),
    }));
    return Response.json([{pl_name:"Kepler-123 c",ra:31,dec:46}]);
  });
  assert.deepEqual(coordinates, {ra:31,dec:46,planet_name:"Kepler-123 c"});
  assert.equal(requested[1].searchParams.get("objname"), "TOI-123 c");
  assert.ok(requested[2].searchParams.get("query").includes("'kepler123c'"));
  for (const planets of [{b:aliasPlanet("Kepler-123 b", ["TOI-123 b"])}, {
    b:aliasPlanet("Kepler-123 b", ["TOI-123 c"]), c:aliasPlanet("Kepler-123 c", ["TOI-123 c"]),
  }]) {
    let calls = 0;
    await assert.rejects(finderCharts.resolvePlanetCoordinates("TOI-123 c", async () => Response.json(++calls === 1 ? [] : aliasesFor(planets))), finderCharts.FinderChartTargetError);
    assert.equal(calls, 2);
  }
});

test("MicroObservatory HATP-10 resolves NASA's verified WASP-11 alias", async () => {
  for (const name of ["HATP-10 b", "hatp10 b", "HAT_P_10 b", "HAT-P-10 b"]) {
    const requested = [];
    const result = await finderCharts.resolvePlanetCoordinates(name, async url => {
      requested.push(new URL(url));
      if (requested.length === 1) return Response.json([]);
      if (requested.length === 2) return Response.json(aliasesFor({ b: aliasPlanet("WASP-11 b", ["HAT-P-10 b", "WASP-11 b"]) }));
      return Response.json([{ pl_name: "WASP-11 b", ra: 47.3689472, dec: 30.6733817 }]);
    });
    assert.equal(requested[1].searchParams.get("objname"), "HAT-P-10 b");
    assert.deepEqual(result, { planet_name: "WASP-11 b", ra: 47.3689472, dec: 30.6733817 });
  }
  let calls = 0;
  await assert.rejects(finderCharts.resolvePlanetCoordinates("HATP-10 c", async () => Response.json(++calls === 1 ? []
    : aliasesFor({ b: aliasPlanet("WASP-11 b", ["HAT-P-10 b"]) }))), finderCharts.FinderChartTargetError);
});

test("catalog resolution rejects collisions, wrong planets, and invalid coordinates", async () => {
  await assert.rejects(finderCharts.resolvePlanetCoordinates("K2-31 b", async () => Response.json([
    {pl_name:"K2-31 b",ra:31,dec:46}, {pl_name:"K231 b",ra:32,dec:47},
  ])), finderCharts.FinderChartTargetError);
  for (const row of [{pl_name:"K2-31 c",ra:31,dec:46}, {pl_name:"K2-31 b",ra:360,dec:46},
    {pl_name:"K2-31 b",ra:31,dec:91}, {pl_name:"K2-31 b",ra:true,dec:46}, {pl_name:"K2-31 b",ra:null,dec:46}]) {
    await assert.rejects(finderCharts.resolvePlanetCoordinates("K2-31 b", async () => Response.json([row])), /NASA/);
  }
  for (const [signed, unsigned] of [["2MASS J123456-123456 b","2MASS J123456123456 b"], ["BD-08 2823 b","BD08 2823 b"]]) {
    assert.notEqual(finderCharts.planetCatalogKey(signed), finderCharts.planetCatalogKey(unsigned));
    await assert.rejects(finderCharts.resolvePlanetCoordinates(unsigned, async () => Response.json([{pl_name:signed,ra:31,dec:46}])), /NASA/);
  }
});

function chartRoute(fetcher, { signedIn = true, owned = true } = {}) {
  const exports = {}, calls = [];
  const mocks = {
    "next/server": { NextResponse: Response },
    "@/lib/session": { requireUser: async () => {
      if (!signedIn) throw new Response("Sign in", {status:401});
      return {id:"owner"};
    } },
    "@/lib/db": { query: async (sql, values) => {
      calls.push({sql, values});
      return {rows:owned ? [{id:"observation"}] : []};
    } },
    "@/lib/reference-aids": { catalogHost },
    "@/lib/finder-chart": finderCharts,
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/jobs/[id]/chart/route.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, URL, fetch: fetcher });
  const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
  return { calls, get: (planet, source) => exports.GET(new Request(`https://example.test/api/jobs/${id}/chart?${new URLSearchParams({planet_name:planet, ...(source ? {source} : {})})}`), {
    params: Promise.resolve({id}),
  }) };
}

function finderImageRoute(image, { signedIn = true, fetcher } = {}) {
  const exports = {}, requested = [];
  const mocks = {
    "next/server": { NextResponse: Response },
    "@/lib/session": { requireUser: async () => {
      if (!signedIn) throw new Response("Sign in", {status:401});
      return {id:"owner"};
    } },
    "@/lib/reference-aids": { catalogHost },
    "@/lib/finder-chart": finderCharts,
    "@/lib/worker": { finderChartImage: async planet => { requested.push(planet); return image(planet); } },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/finder-chart/route.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Response, URL, fetch: fetcher });
  return { requested, get: (planet, format) => exports.GET(new Request(`https://example.test/api/finder-chart?${new URLSearchParams({planet_name:planet, ...(format && {format})})}`)) };
}

test("a Local review can preload its public chart without opening an observation or tying up the image worker", async () => {
  const lookups = [];
  const fetcher = async url => {
    lookups.push(url);
    return Response.json({ chartid:"X123", image_uri:"https://apps.aavso.org/vsp/chart/X123.png" });
  };
  const route = finderImageRoute(() => assert.fail("metadata should not render an image"), { fetcher });
  const responses = await Promise.all([route.get("WASP-12 b", "metadata"), route.get("WASP-12 b", "metadata")]);
  for (const response of responses) {
    assert.equal(response.status, 200);
    const chart = await response.json();
    assert.equal(chart.chart_id, "X123");
    assert.equal(chart.image_url, finderCharts.finderChartImageUrl("WASP-12 b"));
  }
  assert.equal(lookups.length, 1);
  assert.equal((await finderImageRoute(null, { signedIn:false, fetcher }).get("WASP-12 b", "metadata")).status, 401);
  assert.equal((await route.get("no planet", "metadata")).status, 422);
  assert.equal(lookups.length, 1);
});

test("the drawn finder-chart image requires sign-in and a full planet name", async () => {
  const png = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
  let route = finderImageRoute(async () => png);
  let response = await route.get(" WASP-12 b ");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("content-type"), "image/png");
  assert.equal(response.headers.get("cache-control"), "private, max-age=3600");
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), png);
  assert.deepEqual(route.requested, ["WASP-12 b"]);
  for (const planet of ["WASP-12", "", `${"x".repeat(79)} b`, "WASP/12 b"]) {
    response = await route.get(planet);
    assert.equal(response.status, 422);
  }
  assert.equal(route.requested.length, 1);
  route = finderImageRoute(async () => png, { signedIn: false });
  assert.equal((await route.get("WASP-12 b")).status, 401);
  assert.equal(route.requested.length, 0);
  route = finderImageRoute(async () => { throw new Response("Sky survey image unavailable. Try again.", { status: 502 }); });
  response = await route.get("WASP-12 b");
  assert.equal(response.status, 502);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  assert.equal((await response.json()).error, "Sky survey image unavailable. Try again.");
  route = finderImageRoute(async () => { throw new TypeError("fetch failed"); });
  response = await route.get("WASP-12 b");
  assert.equal(response.status, 502);
  assert.doesNotMatch((await response.json()).error, /fetch failed/);
});

test("every execution host shows the drawn chart instead of AAVSO's chart image", () => {
  const engine = readFileSync(new URL("../services/browser_runner/engine.py", import.meta.url), "utf8");
  const local = readFileSync(new URL("../services/local_runner/finder_chart.py", import.meta.url), "utf8");
  const app = readFileSync(new URL("../services/local_runner/app.py", import.meta.url), "utf8");
  for (const source of [engine, local]) {
    assert.match(source, /"image_url": "\/api\/finder-chart\?" \+ urlencode\(\{"planet_name": planet\.strip\(\)\}\)/);
    assert.doesNotMatch(source, /"image_url": image/);
  }
  assert.ok(app.indexOf('@app.get("/api/finder-chart")') < app.indexOf('@app.get("/{path:path}")'));
});

test("the chart endpoint loads and caches HATP-32 b without changing the requested host", async () => {
  const requested = [];
  const route = chartRoute(async url => {
    requested.push(new URL(url));
    if (requested.length === 1) return new Response("Not in VSX", {status:400});
    if (requested.length === 2) return Response.json([{pl_name:"HAT-P-32 b",ra:31,dec:46}]);
    return Response.json({ chartid:"X123", image_uri:"https://apps.aavso.org/vsp/chart/X123.png" });
  });
  for (const planet of ["HATP-32 b", "hatp-32 b"]) {
    const response = await route.get(planet);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "private, no-store");
    const chart = await response.json();
    assert.equal(chart.host, planet.slice(0,-2));
    assert.equal(chart.chart_id, "X123");
    assert.equal(chart.image_url, finderCharts.finderChartImageUrl(planet));
  }
  assert.equal(requested.length, 3);
  assert.equal(requested[0].searchParams.get("star"), "HATP-32");
  assert.equal(requested[2].searchParams.get("star"), "HAT-P-32");
  assert.deepEqual(Array.from(route.calls[0].values), ["3ac16b2d-5d61-4475-a507-bb07f62a1663", "owner"]);
});

test("the SkyView fallback resolves the selected planet without contacting AAVSO", async () => {
  const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
  const url = new URL(finderCharts.finderChartBackupUrl(id, "HATP-32 b"), "https://example.test");
  assert.equal(url.pathname, `/api/jobs/${id}/chart`);
  assert.equal(url.searchParams.get("planet_name"), "HATP-32 b");
  assert.equal(url.searchParams.get("source"), "skyview");
  const requested = [];
  const route = chartRoute(async url => {
    requested.push(new URL(url));
    return Response.json([{pl_name:"HAT-P-32 b",ra:31.0427614,dec:46.6878512}]);
  });
  const response = await route.get(url.searchParams.get("planet_name"), url.searchParams.get("source"));
  assert.equal(response.status, 303);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  const image = new URL(response.headers.get("location"));
  assert.equal(image.origin, "https://skyview.gsfc.nasa.gov");
  assert.equal(image.searchParams.get("Position"), "02:04:10.26,+46:41:16.26");
  assert.equal(image.searchParams.get("Survey"), "DSS2 Red");
  assert.equal(requested.length, 1);
  assert.equal(requested[0].hostname, "exoplanetarchive.ipac.caltech.edu");
});

test("NextFinder links open the same field with verified coordinates instead of a guessed name", async () => {
  const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
  const url = new URL(finderCharts.nextFinderOpenUrl(id, "HATP-32 b"), "https://example.test");
  assert.equal(url.pathname, `/api/jobs/${id}/chart`);
  assert.equal(url.searchParams.get("source"), "nextfinder");
  const requested = [];
  const route = chartRoute(async url => {
    requested.push(new URL(url));
    return Response.json([{pl_name:"HAT-P-32 b",hostname:"HAT-P-32",ra:31.0427614,dec:46.6878512}]);
  });
  const response = await route.get(url.searchParams.get("planet_name"), url.searchParams.get("source"));
  assert.equal(response.status, 303);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  const chart = new URL(response.headers.get("location"));
  assert.equal(`${chart.origin}${chart.pathname}`, "https://arbiter.nextastro.org/toolkit/star-chart");
  assert.deepEqual(Object.fromEntries(chart.searchParams), {
    target: "HAT-P-32", fov: "0.940667", mag: "15", ra: "31.042761", dec: "46.687851", target_ra: "31.042761", target_dec: "46.687851",
  });
  assert.deepEqual(requested.map(url => url.hostname), ["exoplanetarchive.ipac.caltech.edu"]);
  //browser reviews have no server observation
  assert.deepEqual(Object.fromEntries(new URL(finderCharts.nextFinderUrl(" WASP-12 ")).searchParams), { target: "WASP-12", fov: "0.940667", mag: "15" });
  assert.throws(() => finderCharts.nextFinderUrl("WASP-12", { ra: 400, dec: 0 }));
});

test("AAVSO Open links use verified canonical names without waiting for its chart API", async () => {
  const id = "3ac16b2d-5d61-4475-a507-bb07f62a1663";
  for (const [entered, canonical] of [["HATP-32 b", "HAT-P-32 b"], ["WASP12 b", "WASP-12 b"], ["TRES2 b", "TrES-2 b"]]) {
    const url = new URL(finderCharts.finderChartOpenUrl(id, entered), "https://example.test");
    assert.equal(url.searchParams.get("source"), "aavso");
    const requested = [];
    const route = chartRoute(async url => {
      requested.push(new URL(url));
      return Response.json([{pl_name:canonical,ra:31,dec:46}]);
    });
    const response = await route.get(url.searchParams.get("planet_name"), url.searchParams.get("source"));
    assert.equal(response.status, 303);
    assert.equal(response.headers.get("cache-control"), "private, no-store");
    const destination = new URL(response.headers.get("location"));
    assert.equal(destination.origin, "https://apps.aavso.org");
    assert.equal(destination.pathname, "/vsp/");
    assert.equal(destination.searchParams.get("star"), canonical.slice(0,-2));
    assert.equal(destination.searchParams.get("fov"), "56.44");
    assert.equal(requested.length, 1);
    assert.equal(requested[0].hostname, "exoplanetarchive.ipac.caltech.edu");
  }
});

test("external chart redirects require the observation owner and verified matching coordinates", async () => {
  for (const source of ["skyview", "aavso"]) {
    let calls = 0;
    const never = async () => { calls++; throw new Error("Unexpected catalog call"); };
    for (const [options, status] of [[{signedIn:false}, 401], [{owned:false}, 404]]) {
      assert.equal((await chartRoute(never, options).get("HATP-32 b", source)).status, status);
    }
    assert.equal((await chartRoute(never).get("HATP-32", source)).status, 422);
    assert.equal(calls, 0);
    for (const rows of [[{pl_name:"HAT-P-32 c",ra:31,dec:46}], [{pl_name:"HAT-P-32 b",ra:null,dec:46}],
      [{pl_name:"HAT-P-32 b",ra:31,dec:46},{pl_name:"HATP32 b",ra:32,dec:47}]]) {
      const response = await chartRoute(async () => Response.json(rows)).get("HATP-32 b", source);
      assert.ok(response.status === 422 || response.status === 502);
      assert.equal(response.headers.get("location"), null);
    }
  }
});

test("SkyView reports a failed coordinate lookup and a fresh request can recover", async () => {
  let calls = 0;
  const route = chartRoute(async () => ++calls === 1 ? new Response("Unavailable", {status:503})
    : Response.json([{pl_name:"HAT-P-32 b",ra:31,dec:46}]));
  const failure = await route.get("HATP-32 b", "skyview");
  assert.equal(failure.status, 502);
  assert.equal((await failure.json()).code, "nasa_unavailable");
  assert.equal(failure.headers.get("location"), null);
  assert.equal((await route.get("HATP-32 b", "skyview")).status, 303);
  assert.equal(calls, 2);
});

test("chart requests reject unauthorized access and invalid names before contacting catalogs", async () => {
  let calls = 0;
  const fetcher = async () => { calls++; throw new Error("Unexpected catalog call"); };
  for (const [options, status] of [[{signedIn:false}, 401], [{owned:false}, 404]]) {
    assert.equal((await chartRoute(fetcher, options).get("HATP-32 b")).status, status);
  }
  for (const planet of ["HATP-32", "HATP-32\u0000 b", "HATP-32\u007f b", ""]) {
    assert.equal((await chartRoute(fetcher).get(planet)).status, 422);
  }
  assert.equal(calls, 0);
});

test("unknown chart targets return actionable validation errors and failed lookups can be retried", async () => {
  const requested = [];
  const route = chartRoute(async url => {
    requested.push(new URL(url));
    if (requested.length === 1) return Response.json({errors:["Star not in VSX"]}, {status:400});
    if (requested.length === 2) return Response.json([]);
    if (requested.length === 3) return Response.json(missingAliases);
    return Response.json({ chartid:"X123", image_uri:"https://apps.aavso.org/vsp/chart/X123.png" });
  });
  const unknown = await route.get("Unknown c");
  assert.equal(unknown.status, 422);
  assert.match((await unknown.json()).error, /Check the planet name/);
  assert.equal((await route.get("Unknown c")).status, 200);
  assert.equal(requested.length, 4);
});

test("upstream chart failures remain server errors rather than blaming the selected planet", async () => {
  const unavailable = chartRoute(async () => new Response("<html>Bad gateway</html>", {status:502}));
  const response = await unavailable.get("HATP-32 b");
  assert.equal(response.status, 502);
  assert.deepEqual(await response.json(), {
    error: new finderCharts.FinderChartServiceError("aavso").message, code: "aavso_unavailable",
  });
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  for (const payload of [null, {}, [null], [{ra:31}]]) {
    let calls = 0;
    const invalidCatalog = chartRoute(async () => ++calls === 1 ? new Response("Unknown", {status:400}) : Response.json(payload));
    const response = await invalidCatalog.get("Unknown b");
    assert.equal(response.status, 502);
    const failure = await response.json();
    assert.equal(failure.code, "nasa_unavailable");
    assert.match(failure.error, /NASA target coordinates/);
    assert.equal(failure.atlas_url, undefined);
    assert.equal(calls, 2);
  }
});

test("AAVSO failures offer a direct SkyView image centered on the verified target", async () => {
  for (const fail of [
    () => new Response("<html>Bad gateway</html>", {status:502}),
    () => new Response("Rate limit", {status:429}),
    () => { throw new TypeError("fetch failed"); },
    () => { throw new DOMException("Timed out", "TimeoutError"); },
    () => new Response("<html>Unavailable</html>"),
    () => Response.json({}),
    () => Response.json({chartid:"../X123", image_uri:"https://apps.aavso.org/vsp/chart/X123.png"}),
  ]) {
    const requests = [];
    const route = chartRoute(async (url, options) => {
      requests.push({url:new URL(url), signal:options.signal});
      if (requests.length === 1) return fail();
      return Response.json([{pl_name:"HAT-P-32 b", ra:31.04285, dec:46.68785}]);
    });
    const response = await route.get("HATP-32 b");
    assert.equal(response.status, 502);
    const failure = await response.json();
    assert.equal(failure.code, "aavso_unavailable");
    assert.equal(failure.error, "AAVSO finder chart unavailable. Try again.");
    const atlas = new URL(failure.atlas_url);
    assert.equal(atlas.origin, "https://skyview.gsfc.nasa.gov");
    assert.equal(atlas.pathname, "/cgi-bin/images");
    assert.equal(atlas.searchParams.get("Position"), "02:04:10.28,+46:41:16.26");
    assert.equal(atlas.searchParams.get("Coordinates"), "J2000");
    assert.equal(atlas.searchParams.get("Survey"), "DSS2 Red");
    assert.ok(Math.abs(Number(atlas.searchParams.get("Size")) * 60 - 56.44) < 0.0001);
    assert.equal(atlas.searchParams.get("Return"), "GIF");
    assert.equal(atlas.searchParams.get("Pixels"), "900");
    assert.equal(atlas.searchParams.get("Draw"), "color yellow,thick 2,circle 0 0 18");
    assert.equal(requests.length, 2);
    assert.notEqual(requests[0].signal, requests[1].signal);
    assert.equal(requests[1].signal.aborted, false);
  }
});

test("an AAVSO failure reuses verified coordinates and a retry can recover", async () => {
  let aavsoCalls = 0, nasaCalls = 0;
  const route = chartRoute(async url => {
    if (new URL(url).hostname === "exoplanetarchive.ipac.caltech.edu") {
      nasaCalls++;
      return Response.json([{pl_name:"K2-31 c", ra:245.4405531, dec:-23.5482730}]);
    }
    aavsoCalls++;
    if (aavsoCalls === 1) return new Response("Not in VSX", {status:400});
    if (aavsoCalls === 2) return new Response("Unavailable", {status:503});
    return Response.json({chartid:"X123", image_uri:"https://apps.aavso.org/vsp/chart/X123.png"});
  });
  const failure = await (await route.get("K2-31 c")).json();
  assert.equal(new URL(failure.atlas_url).searchParams.get("Position"), "16:21:45.73,-23:32:53.78");
  assert.equal(nasaCalls, 1);
  assert.equal(aavsoCalls, 2);
  const retry = await route.get("K2-31 c");
  assert.equal(retry.status, 200);
  assert.equal((await retry.json()).chart_id, "X123");
  assert.equal(aavsoCalls, 3);
});

test("unverified backup positions never produce an atlas link or hide the AAVSO failure", async () => {
  for (const catalog of [
    () => new Response("Unavailable", {status:503}),
    () => { throw new DOMException("Timed out", "TimeoutError"); },
    () => Response.json([{pl_name:"K2-31 b", ra:31, dec:46}]), //wrong planet name in lookup
    () => Response.json([{pl_name:"K2-31 c", ra:31, dec:46}, {pl_name:"K231 c", ra:32, dec:47}]),
    () => Response.json([{pl_name:"K2-31 c", ra:31, dec:null}]),
  ]) {
    const route = chartRoute(async url => new URL(url).hostname === "apps.aavso.org"
      ? new Response("Unavailable", {status:503}) : catalog());
    const failure = await (await route.get("K2-31 c")).json();
    assert.equal(failure.code, "aavso_unavailable");
    assert.equal(failure.atlas_url, undefined);
  }
});

test("NASA connection and malformed-response failures are not attributed to AAVSO", async () => {
  for (const catalog of [
    () => { throw new TypeError("fetch failed"); },
    () => { throw new DOMException("Timed out", "TimeoutError"); },
    () => new Response("<html>Bad gateway</html>"),
  ]) {
    const route = chartRoute(async url => new URL(url).hostname === "apps.aavso.org"
      ? new Response("Not in VSX", {status:400}) : catalog());
    const failure = await (await route.get("K2-31 c")).json();
    assert.equal(failure.code, "nasa_unavailable");
    assert.doesNotMatch(failure.error, /AAVSO/);
    assert.equal(failure.atlas_url, undefined);
  }
});

test("finder-chart loading lasts through the image download, not just the metadata request", () => {
  const chart = readFileSync(new URL("../src/components/finder-chart.tsx", import.meta.url), "utf8");
  const style = readFileSync(new URL("../src/components/finder-chart.module.css", import.meta.url), "utf8");
  assert.match(chart, /loadedImage === imageSrc/);
  assert.match(chart, /onLoad=\{\(\) => setLoadedImage\(imageSrc\)\}/);
  assert.match(chart, /!imageLoaded && <div className=.*styles.imageLoading.*role="status"/);
  assert.match(chart, /aria-busy=\{!imageLoaded\}/);
  assert.match(chart, /tabIndex=\{imageLoaded \? 0 : -1\}/);
  assert.match(chart, /loading="eager"/);
  assert.match(chart, /setChart\(null\); setLoadedImage\(""\)/);
  assert.match(style, /\.imagePending img \{ opacity: 0; \}/);
  assert.match(style, /\.imageLoading.imageLoading \{ position: absolute; inset: 0; \}/);
});

function keyboardReview(options = {}) {
  const frames = [frame({ path: 'a' }), frame({ path: 'b', warning: 'Flagged' }), frame({ path: 'c' }), frame({ path: 'd', warning: 'Flagged' })];
  let props = { frames, reference: frames[0], excluded: ['b'], index: 0, filter: 'selected', disabled: false, ...options };
  const listeners = new Map(), cleanups = [], calls = [];
  const list = { scrollTop: 0, getBoundingClientRect: () => ({ top: 0, bottom: 460 }) };
  const activeRow = { current: { parentElement: list, getBoundingClientRect: () => ({ top: 500 - list.scrollTop, bottom: 540 - list.scrollTop }),
    scrollIntoView: () => { throw new Error('The page must not scroll'); } } };
  class Target {
    constructor(kind) { this.kind = kind; }
    closest(selector) {
      if (selector.startsWith('input')) return ['input', 'textarea', 'select', 'editable', 'dialog'].includes(this.kind) ? this : null;
      if (selector === 'button, a, summary') return ['button', 'frame', 'filter'].includes(this.kind) ? this : null;
      return ['frame', 'filter'].includes(this.kind) ? this : null;
    }
  }
  const jsx = (type, props) => ({ type, props });
  const mocks = {
    react: { memo: component => component, useMemo: fn => fn(), useRef: initial => initial === null ? activeRow : { current: initial }, useLayoutEffect: callback => callback(), useEffect: callback => { const cleanup = callback(); if (cleanup) cleanups.push(cleanup); } },
    'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/frame-review': { frameWarnings, frameReviewIndices },
  };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL('../src/components/frame-review.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  let modal = false, tree;
  vm.runInNewContext(source, { exports, require: name => mocks[name], Element: Target,
    window: { addEventListener: (name, listener) => listeners.set(name, listener), removeEventListener: name => listeners.delete(name) },
    document: { querySelector: () => modal ? {} : null },
  });
  const render = () => {
    cleanups.splice(0).forEach(cleanup => cleanup());
    tree = exports.FrameReviewList({ ...props, onFrame: index => { calls.push(['frame', index]); props = { ...props, index }; },
      onExclusions: paths => { calls.push(['excluded', Array.from(paths)]); props = { ...props, excluded: paths }; }, onFilter() {} });
  };
  render();
  return { calls, list, render, tree: () => tree, setModal: value => { modal = value; },
    key(key, kind = 'body', extra = {}) {
      let prevented = false;
      listeners.get('keydown')?.({ key, target: new Target(kind), preventDefault: () => { prevented = true; }, ...extra });
      return prevented;
    }, cleanup: () => cleanups.splice(0).forEach(cleanup => cleanup()),
  };
}

test('frame review shows completed checks while leaving the selected-frame count separate', () => {
  const review = keyboardReview({ checksPending: true, checksCompleted: 2 });
  const nodes = node => Array.isArray(node) ? node.flatMap(nodes)
    : node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : [];
  const text = node => Array.isArray(node) ? node.map(text).join('')
    : node && typeof node === 'object' ? text(node.props?.children) : node ?? '';
  const status = nodes(review.tree()).find(node => node.props?.role === 'status');
  assert.equal(text(status), 'Checking frames 2 / 4…');
  review.cleanup();
});

test('arrow keys follow selected, flagged and excluded lists in both directions without wrapping', () => {
  for (const [filter, excluded, expected] of [['selected', ['b'], 2], ['flagged', ['b'], 1], ['excluded', ['b', 'd'], 1]]) {
    const review = keyboardReview({ filter, excluded });
    review.key('ArrowRight'); assert.deepEqual(review.calls.at(-1), ['frame', expected]);
    review.render(); review.key('ArrowDown'); assert.deepEqual(review.calls.at(-1), ['frame', 3]);
    review.render(); const count = review.calls.length; review.key('ArrowRight'); assert.equal(review.calls.length, count);
    review.key('ArrowLeft'); assert.deepEqual(review.calls.at(-1), ['frame', expected]);
    review.render(); assert.equal(review.list.scrollTop, 80);
    review.cleanup(); review.key('ArrowRight'); assert.equal(review.calls.at(-1)[1], expected);
  }
});

test('Space excludes or restores the current frame, protects the last selection and ignores repeats', () => {
  const selected = keyboardReview(); selected.key(' '); assert.deepEqual(selected.calls.at(-1), ['excluded', ['b', 'a']]);
  const excluded = keyboardReview({ index: 1, filter: 'excluded' }); excluded.key(' ', 'frame'); assert.deepEqual(excluded.calls.at(-1), ['excluded', []]);
  const last = keyboardReview({ excluded: ['b', 'c', 'd'] }); last.key(' '); assert.equal(last.calls.length, 0);
  const repeat = keyboardReview(); repeat.key(' ', 'body', { repeat: true }); assert.equal(repeat.calls.length, 0);
  for (const review of [selected, excluded, last, repeat]) review.cleanup();
});

test('review shortcuts leave form controls, other button activation, modifiers and dialogs alone', () => {
  const review = keyboardReview();
  for (const kind of ['input', 'textarea', 'select', 'editable', 'dialog']) {
    assert.equal(review.key('ArrowRight', kind), false); assert.equal(review.key(' ', kind), false);
  }
  assert.equal(review.key(' ', 'button'), false);
  for (const modifier of ['altKey', 'ctrlKey', 'metaKey', 'shiftKey', 'defaultPrevented', 'isComposing']) {
    assert.equal(review.key('ArrowRight', 'body', { [modifier]: true }), false);
  }
  review.setModal(true); assert.equal(review.key('ArrowRight'), false); assert.equal(review.calls.length, 0);
  review.cleanup();
  const disabled = keyboardReview({ disabled: true }); disabled.key('ArrowRight'); disabled.key(' '); assert.equal(disabled.calls.length, 0); disabled.cleanup();
});


test("every name in the 6,451-planet NASA snapshot passes UI validation without identity collisions", () => {
  const catalog = JSON.parse(readFileSync(new URL('../src/data/nasa-planet-names.json', import.meta.url), 'utf8'));
  const names = catalog.planets.map(([name]) => name);
  assert.ok(names.length > 6000);
  assert.equal(new Set(names.map(finderCharts.planetCatalogKey)).size, names.length);
  for (const name of names) assert.ok(catalogHost(name), name);
});

test("NASA's host column takes precedence over stripping the planet suffix", async () => {
  const result = await finderCharts.resolvePlanetCoordinates('TOI-1338 b', async () => Response.json([
    { pl_name: 'TOI-1338 b', hostname: 'TOI-1338 A', ra: 31, dec: 46 },
  ]));
  assert.equal(result.host_name, 'TOI-1338 A');
});


test("MAST finder links encode host names and prefer verified coordinates", () => {
  for (const host of ['TIC 93209580', 'WASP-52', 'BD+20 594', 'TOI-123 & test']) {
    const url=new URL(finderCharts.mastFinderUrl(host));
    assert.equal(url.origin,'https://mast.stsci.edu');
    assert.equal(url.pathname,'/portal/Mashup/Clients/Mast/Portal.html');
    assert.deepEqual(JSON.parse(url.searchParams.get('searchQuery')),{service:'CAOMDB',inputText:host+' r=1m'});
  }
  const position=new URL(finderCharts.mastFinderUrl('WASP-52',{ra:31.0427614,dec:-46.6878512}));
  assert.equal(JSON.parse(position.searchParams.get('searchQuery')).inputText,'31.0427614 -46.6878512 r=1m');
  assert.throws(()=>finderCharts.mastFinderUrl('WASP-52',{ra:NaN,dec:0}),/invalid sky coordinates/);
});

test('review shows timing advice when no predicted mid-transit falls in the kept frames', async () => {
  const { exoticMidpoint, sequenceTooShort } = await import('../src/lib/transit-window.ts');
  const { planetCatalogKey } = await import('../src/lib/finder-chart.ts');
  const source = readFileSync(new URL('../src/components/observation-selection.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  //warn when no midpoint falls in frames');
  const end = source.indexOf('  const forecastOffset =', start);
  assert.ok(start >= 0 && end > start);
  const code = ts.transpileModule(source.slice(start, end) + '\nglobalThis.result = { transitWarning, transitNote, transitUnusable };',
    { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const timedFrames = Array.from({ length: 90 }, (_, i) => ({ path: `science/${i}.fits`, time: new Date(Date.parse('2025-08-12T03:00:55.737Z') + i * 50000).toISOString() }));
  const firstJd = Date.parse(timedFrames[0].time) / 86400000 + 2440587.5, lastJd = Date.parse(timedFrames.at(-1).time) / 86400000 + 2440587.5;
  const run = changes => {
    const context = { useMemo: callback => callback(), exoticMidpoint, sequenceTooShort, planetCatalogKey, timedFrames, excluded: [], planetName: 'Kepler-47 b',
      settings: { planet_name: 'Kepler-47 b' }, pairedTransit: null, forecastTransit: null, spanStart: firstJd, spanEnd: lastJd,
      siblingTiming: { planet: 'Kepler-47 b', match: { ephemerides: { 'Kepler-47 b': { period: 49.4643, tranmid: 2454968.6427 } } } }, ...changes };
    vm.runInNewContext(code, context);
    return context.result;
  };
  const warned = run({});
  assert.match(warned.transitWarning, /^No predicted mid-transit of Kepler-47 b falls in these frames; the nearest is about 4\.7 days after them\./);
  //planet fit parameters replace nasa values
  const inside = run({ settings: { planet_name: 'Kepler-47 b', planetary_parameters: { 'Orbital Period (days)': 49.4643, 'Published Mid-Transit Time (BJD-UTC)': 2460899.65 } } });
  assert.equal(inside.transitWarning, '');
  //frames with transit end get a caution
  const egress = run({ planetName: 'TOI-4600 b', settings: { planet_name: 'TOI-4600 b' },
    siblingTiming: { planet: 'TOI-4600 b', match: { ephemerides: { 'TOI-4600 b': { period: 82.6869, tranmid: firstJd - 1.2 / 24, duration: 7.54 } } } } });
  assert.equal(egress.transitWarning, '');
  assert.match(egress.transitNote, /^The predicted mid-transit of TOI-4600 b is about 1\.2 hours before these frames, so they cover only the end of the transit\.$/);
  const ingress = run({ planetName: 'TOI-4600 b', settings: { planet_name: 'TOI-4600 b' },
    siblingTiming: { planet: 'TOI-4600 b', match: { ephemerides: { 'TOI-4600 b': { period: 82.6869, tranmid: lastJd + 2 / 24, duration: 7.54 } } } } });
  assert.match(ingress.transitWarning, /cover only the start of the transit\. EXOTIC fits around the previous predicted transit/);
  //exotic pairs publications and searches away
  const paired = { midpoint: firstJd + 0.02, uncertainty: 0.0003, inside: true, searched: firstJd + 0.02 - 23.8 / 24, period: 2.25311419, periodUncertainty: 1.8e-7,
    reference: 'Schwarz et al. 2026', url: 'https://example.test/paper', periodReference: 'Weisserman et al. 2026', tranmidReference: 'Schwarz et al. 2026' };
  const choice = { midpoint: paired.midpoint, uncertainty: 0.0003, period: 2.25311419, periodUncertainty: 1.8e-7, source: 'https://example.test/paper', label: 'Schwarz et al. 2026, NASA Exoplanet Archive' };
  const offered = run({ pairedTransit: paired, forecastTransit: choice });
  assert.match(offered.transitWarning, /^EXOTIC will search about 23\.8 hours before this transit: NASA’s entry pairs the period from Weisserman et al\. 2026 with the transit time from Schwarz et al\. 2026\. Schwarz et al\. 2026’s own period puts the mid-transit at \d\d:\d\d UT, in these frames\. Tick “Start EXOTIC’s search at the published time” below\.$/);
  //frames judged against chosen published time
  assert.equal(run({ pairedTransit: paired, forecastTransit: choice,
    settings: { planet_name: 'Kepler-47 b', mid_transit: paired.midpoint, mid_transit_period: 2.25311419 } }).transitWarning, '');
  //publication transit outside frames so another night
  const elsewhere = run({ pairedTransit: { ...paired, midpoint: lastJd + 22.8 / 24, inside: false, searched: firstJd + 0.02 } });
  assert.match(elsewhere.transitWarning, /^NASA’s entry pairs the period from Weisserman et al\. 2026 with the transit time from Schwarz et al\. 2026, so EXOTIC’s predicted time for Kepler-47 b is one no publication gives\. Schwarz et al\. 2026’s own period puts the nearest mid-transit about 22\.8 hours after these frames; use an observation that includes it\.$/);
  //few minutes show no transit
  const minutes = Array.from({ length: 40 }, (_, i) => ({ path: `science/${i}.fits`, time: new Date(Date.parse('2012-05-30T05:08:45Z') + i * 3000).toISOString() }));
  const middle = (Date.parse(minutes[20].time)) / 86400000 + 2440587.5;
  const brief = run({ timedFrames: minutes, planetName: 'HAT-P-1 b', settings: { planet_name: 'HAT-P-1 b' },
    siblingTiming: { planet: 'HAT-P-1 b', match: { ephemerides: { 'HAT-P-1 b': { period: 4.4652968, tranmid: middle, duration: 2.5 } } } } });
  assert.match(brief.transitWarning, /^These frames span 2 minutes; the transit of HAT-P-1 b lasts about 2\.5 hours\. That is too short to show the transit/);
  assert.deepEqual({ ...brief.transitUnusable }, { bad: 'Too short for a transit', note: 'These frames span 2 minutes; the transit of HAT-P-1 b lasts about 2.5 hours.' });
  //same two minutes are also too short
  assert.equal(run({ timedFrames: minutes, planetName: 'HAT-P-1 b', settings: { planet_name: 'HAT-P-1 b' },
    siblingTiming: { planet: 'HAT-P-1 b', match: { ephemerides: { 'HAT-P-1 b': { period: 4.4652968, tranmid: middle + 1, duration: 2.5 } } } } }).transitUnusable.bad, 'Too short for a transit');
  //good transit coverage judged by mid transit
  assert.equal(sequenceTooShort(timedFrames.map(frame => frame.time), { duration: 7.54 }), null);
  assert.equal(sequenceTooShort(minutes.map(frame => frame.time), { duration: null }), null);
  assert.equal(warned.transitUnusable.bad, 'No transit in these frames');
  assert.equal(inside.transitUnusable, null);
  //no warning without catalogue answer
  assert.equal(run({ siblingTiming: null }).transitWarning, '');
  assert.equal(run({ siblingTiming: { planet: 'Kepler-47 c', match: { ephemerides: {} } } }).transitWarning, '');
});
