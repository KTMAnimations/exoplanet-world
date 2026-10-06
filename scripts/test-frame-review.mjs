import test from "node:test";
import assert from "node:assert/strict";
import { frameWarnings } from "../src/lib/frame-review.ts";
import { coordinateString, fetchFinderChart, finderChartApiUrl, finderChartPageUrl, normalizeFinderChart, planetCoordinatesUrl } from "../src/lib/finder-chart.ts";
import { readFileSync } from "node:fs";

const frame = (changes = {}) => ({path:"science.fits", name:"science.fits", width:120, height:100, observed_at:null, error:null, warning:null, ...changes});

test("unreadable frames and pixel warnings are visible without opening a preview", () => {
  assert.deepEqual(frameWarnings(frame({error:"Invalid timestamp"})), ["EXOTIC cannot use this frame: Invalid timestamp"]);
  assert.deepEqual(frameWarnings(frame({warning:"No finite image pixels."})), ["No finite image pixels."]);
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

test("finder chart images are limited to the real AAVSO chart endpoint", () => {
  const payload = { chartid: "X43202YS", image_uri: "https://apps.aavso.org/vsp/chart/X43202YS.png?format=json" };
  assert.deepEqual(normalizeFinderChart(payload, "WASP-12"), {
    host: "WASP-12", chart_id: "X43202YS", image_url: payload.image_uri, chart_url: payload.image_uri,
  });
  for (const image_uri of ["https://other.example/chart.png", "javascript:alert(1)", "http://apps.aavso.org/vsp/chart/X.png", "https://apps.aavso.org/v2/accounts/settings/", "https://user:pass@apps.aavso.org/vsp/chart/X.png"]) {
    assert.throws(() => normalizeFinderChart({ ...payload, image_uri }, "WASP-12"));
  }
  assert.throws(() => normalizeFinderChart({}, "WASP-12"));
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

test("finder chart is rendered in both review steps and resets when the selected host changes", () => {
  const selection = readFileSync(new URL("../src/components/observation-selection.tsx", import.meta.url), "utf8");
  const chart = readFileSync(new URL("../src/components/finder-chart.tsx", import.meta.url), "utf8");
  const style = readFileSync(new URL("../src/components/finder-chart.module.css", import.meta.url), "utf8");
  assert.match(selection, /<FinderChart jobId=\{job.id\} planetName=\{settings.planet_name.trim\(\)\} \/>/);
  assert.match(chart, /key=\{`\$\{jobId\}:\$\{host \?\? ""\}`\}/);
  assert.match(chart, /abort.abort\(\)/);
  assert.match(chart, /planet_name: planetName/);
  assert.ok(!chart.includes("`${host} b`"));
  assert.match(style, /@media \(max-width: 700px\)/);
  assert.match(style, /grid-template-columns: minmax\(0, 1fr\);/);
});

test("finder-chart requests require the observation owner before querying AAVSO", () => {
  const route = readFileSync(new URL("../src/app/api/jobs/[id]/chart/route.ts", import.meta.url), "utf8");
  assert.ok(route.indexOf("await requireUser()") < route.indexOf("fetchFinderChart(host,"));
  assert.match(route, /SELECT id FROM jobs WHERE id = \$1 AND user_id = \$2/);
  assert.ok(route.indexOf("!owned.rows.length") < route.indexOf("fetchFinderChart(host,"));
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
    if (requested.length === 2) return Response.json([{ ra: 245.4405531, dec: -23.5482730 }]);
    return Response.json({ chartid: "X123", image_uri: "https://apps.aavso.org/vsp/chart/X123.png" });
  }, "K2-31 c");
  assert.ok(requested[1].searchParams.get("query").includes("'k2-31 c'"));
  assert.equal(requested[2].searchParams.get("star"), null);
  assert.equal(requested[2].searchParams.get("ra"), "16:21:45.73");
  assert.equal(requested[2].searchParams.get("dec"), "-23:32:53.78");
  assert.equal(result.host, "K2-31");
  assert.ok(new URL(planetCoordinatesUrl("O'Brien b")).searchParams.get("query").includes("'o''brien b'"));
});

test("missing catalog coordinates never produce an unrelated fallback chart", async () => {
  let calls = 0;
  await assert.rejects(fetchFinderChart("Unknown", async () => {
    calls += 1;
    return calls === 1 ? new Response("Unknown", { status: 400 }) : Response.json([]);
  }, "Unknown c"), /No catalog coordinates/);
  assert.equal(calls, 2);
});

test("finder-chart loading lasts through the image download, not just the metadata request", () => {
  const chart = readFileSync(new URL("../src/components/finder-chart.tsx", import.meta.url), "utf8");
  const style = readFileSync(new URL("../src/components/finder-chart.module.css", import.meta.url), "utf8");
  assert.match(chart, /loadedImage === chart.image_url/);
  assert.match(chart, /onLoad=\{\(\) => setLoadedImage\(chart.image_url\)\}/);
  assert.match(chart, /!imageLoaded && <div className=.*styles.imageLoading.*role="status"/);
  assert.match(chart, /aria-busy=\{!imageLoaded\}/);
  assert.match(chart, /tabIndex=\{imageLoaded \? 0 : -1\}/);
  assert.match(chart, /loading="eager"/);
  assert.match(chart, /setChart\(null\); setLoadedImage\(""\)/);
  assert.match(style, /\.imagePending img \{ opacity: 0; \}/);
  assert.match(style, /\.imageLoading.imageLoading \{ position: absolute; inset: 0; \}/);
});
