import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as citisens from "../src/lib/citisens.ts";
import { aavsoRecordId } from "../src/lib/gallery.ts";

const require = createRequire(import.meta.url);
function moduleAt(path, imports = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => imports[name] ?? require(name),
    Date, Buffer, URL, AbortSignal, fetch, console: { warn() {} } });
  return exports;
}
const { createCitisensCache } = moduleAt("../src/lib/citisens-cache.ts", { "./citisens": citisens });
const views = moduleAt("../src/components/citisens-status.tsx", {
  "@/lib/citisens": citisens, "@/lib/gallery": { aavsoRecordId }, "@/lib/api-response": {},
});
const DAY = 86_400_000;
const initial = Date.parse("2026-10-22T12:00:00Z");
function feed(date = "2025-09-09T07:31:44-07:00") {
  return { timestamp: date, update_action: "replace", target_count: "1", reduction_count: "3", targets: [{
    name: "HAT-P-32 b", identifier: "hat-p-32_b", timestamp: "2025-09-06T07:00:04-07:00", observations: [
      { identifier: "0000688", obscode: { org: "AAVSO", id: "ZDAB" }, secondary_obscodes: [{ org: "AAVSO", id: "MOBS" }], data_flag_ephemeris: true },
      { identifier: "0000723", obscode: { org: "AAVSO", id: "ZDAB" }, secondary_obscodes: [], data_flag_ephemeris: false },
      { identifier: "0000999", obscode: { org: "EPW", id: "MOBS" }, secondary_obscodes: [], data_flag_ephemeris: true },
    ],
  }] };
}
const response = value => Response.json(value, { headers: { ETag: '"v1"', "Last-Modified": "Tue, 09 Sep 2025 14:31:47 GMT" } });
async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), "citisens-test-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  return join(root, "snapshot.json");
}

test("receipts match exact normalized AAVSO IDs; EPW IDs cannot establish a match", () => {
  const index = citisens.parseCitisensFeed(feed());
  const result = citisens.lookupCitisens(index, new Date(initial).toISOString(), ["688", "0000723", "999", "18518"]);
  assert.deepEqual(Object.keys(result.matches), ["688", "723"]);
  assert.equal(result.matches["688"].includedInEphemeris, true);
  assert.equal(result.matches["723"].includedInEphemeris, false);
  assert.deepEqual(result.matches["688"].observerCodes, ["ZDAB", "MOBS"]);
  assert.equal(result.matches["688"].url, "https://epw.ipac.caltech.edu/results/targets/hat-p-32_b.html");
  for (const value of ["0", "000", "-688", "688.0", "688x", "__proto__", "12345678901", 688]) assert.equal(citisens.citisensRecordId(value), null);
});

test("partial, ambiguous or changed-format feeds cannot silently replace confirmed results", () => {
  const changes = [
    value => { value.target_count = "2"; },
    value => { value.reduction_count = "4"; },
    value => { value.update_action = "append"; },
    value => { value.targets[0].observations[0].data_flag_ephemeris = "false"; },
    value => { value.targets[0].observations[1].identifier = "688"; },
    value => { value.targets[0].identifier = "../other"; },
  ];
  for (const change of changes) { const value = feed(); change(value); assert.throws(() => citisens.parseCitisensFeed(value)); }
  assert.throws(() => citisens.parseCitisensFeed({}));
});

test("simultaneous observers share one fetch and restart reloads the persisted global index", async t => {
  const path = await fixture(t);
  let calls = 0;
  const fetchFeed = async url => { calls++; assert.equal(url, citisens.CITISENS_FEED_URL); return response(feed()); };
  const cache = createCitisensCache(path, fetchFeed, () => initial);
  const results = await Promise.all(Array.from({ length: 20 }, () => cache()));
  assert.equal(calls, 1);
  assert.ok(results.every(result => result === results[0]));
  assert.equal((await createCitisensCache(path, fetchFeed, () => initial + 1000)()).index.publishedAt, feed().timestamp);
  assert.equal(calls, 1);
  const saved = JSON.parse(await readFile(path, "utf8"));
  assert.equal(Object.keys(saved.snapshot.index.reductions).length, 2);
  assert.ok(!JSON.stringify(saved).includes("observations"), "Persist only the small index, not light curves or contact links");
});

test("daily conditional checks preserve the scientific date on 304 and advance only the check date", async t => {
  const path = await fixture(t);
  let clock = initial, calls = 0;
  const fetchFeed = async (_url, options) => {
    calls++;
    if (calls === 1) return response(feed());
    assert.equal(options.headers["If-None-Match"], '"v1"');
    assert.equal(options.headers["If-Modified-Since"], "Tue, 09 Sep 2025 14:31:47 GMT");
    return new Response(null, { status: 304 });
  };
  const cache = createCitisensCache(path, fetchFeed, () => clock);
  await cache();
  clock += DAY - 1; await cache(); assert.equal(calls, 1);
  clock++; const checked = await cache();
  assert.equal(calls, 2);
  assert.equal(checked.index.publishedAt, feed().timestamp);
  assert.equal(checked.checkedAt, new Date(clock).toISOString());
});

test("a new complete feed updates inclusion, adds receipts and replaces the prior published set", async t => {
  const path = await fixture(t);
  let clock = initial;
  let value = feed();
  const cache = createCitisensCache(path, async () => response(value), () => clock);
  await cache();
  value = feed("2026-10-23T07:00:00-07:00");
  value.targets[0].observations[0].data_flag_ephemeris = false;
  value.targets[0].observations[1].identifier = "0018518";
  clock += DAY;
  const updated = await cache();
  assert.equal(updated.index.publishedAt, value.timestamp);
  assert.equal(updated.index.reductions["688"].includedInEphemeris, false);
  assert.equal(updated.index.reductions["18518"].includedInEphemeris, false);
  assert.equal(updated.index.reductions["723"], undefined, "An absent receipt becomes unknown, never rejected");
});

test("outages, HTML redirects, truncated JSON and older exports retain the last good snapshot", async t => {
  for (const failed of [
    () => new Response("Unavailable", { status: 503 }),
    () => new Response("<html>Moved</html>", { headers: { "Content-Type": "text/html" } }),
    () => new Response('{"targets":', { headers: { "Content-Type": "application/json" } }),
    () => response(feed("2024-01-01T00:00:00Z")),
  ]) {
    const path = await fixture(t);
    let clock = initial, calls = 0;
    const cache = createCitisensCache(path, async () => { calls++; return calls === 1 ? response(feed()) : failed(); }, () => clock);
    const original = await cache();
    clock += DAY;
    assert.equal(await cache(), original);
    assert.equal(original.checkedAt, new Date(initial).toISOString());
    clock += 1000;
    await cache(); assert.equal(calls, 2, "Failure retries are bounded across all viewers");
    assert.equal((await createCitisensCache(path, async () => { throw new Error("must not fetch"); }, () => clock)()).index.publishedAt, feed().timestamp);
  }
});

test("a cold outage stays unavailable rather than reporting missing submissions, and can recover", async t => {
  const path = await fixture(t);
  let clock = initial, calls = 0;
  const cache = createCitisensCache(path, async () => { calls++; return calls === 1 ? new Response(null, { status: 503 }) : response(feed()); }, () => clock);
  assert.equal(await cache(), null);
  clock += 1000; assert.equal(await cache(), null); assert.equal(calls, 1);
  clock += 60 * 60 * 1000;
  assert.ok((await cache()).index.reductions["688"]);
});

test("a damaged disk cache is rebuilt from the source", async t => {
  const path = await fixture(t);
  await writeFile(path, '{"partial":');
  const result = await createCitisensCache(path, async () => response(feed()), () => initial)();
  assert.ok(result.index.reductions["688"]);
});

test("UI distinguishes inclusion, processing and unknown coverage without claiming paper credit", () => {
  const snapshot = citisens.lookupCitisens(citisens.parseCitisensFeed(feed()), new Date(initial).toISOString(), ["688", "723", "18518"]);
  const render = (id, extra) => renderToStaticMarkup(React.createElement(views.CitisensStatus, { snapshot, receiptUrl: `https://apps.aavso.org/exosite/g/${id}/`, ...extra }));
  assert.match(render("688"), /Used in transit predictions/);
  assert.match(render("723"), /Processed by CITISENS/);
  assert.match(render("723"), /Not included in this Exoplanet Watch ephemeris/);
  assert.match(render("18518"), /Not in published set/);
  assert.match(render("18518"), /Processing status is unknown/);
  assert.doesNotMatch(render("18518"), /href=|rejected|coauthor|professional/i);
  assert.doesNotMatch(render("688", { link: false }), /<a /, "Submitted list rows must not nest links");
  assert.equal(renderToStaticMarkup(React.createElement(views.CitisensStatus, { snapshot: null, receiptUrl: "https://apps.aavso.org/exosite/g/688/" })), "");
  const source = renderToStaticMarkup(React.createElement(views.CitisensSource, { snapshot, loading: false }));
  assert.match(source, /Sep 9, 2025/);
  assert.match(source, /New submissions may not appear/);
});

test("the public API batches local lookups and rejects arbitrary URLs or oversized ID lists before reading the cache", async () => {
  let reads = 0;
  const index = citisens.parseCitisensFeed(feed());
  const route = moduleAt("../src/app/api/citisens/route.ts", {
    "next/server": { NextResponse: { json: Response.json } }, "@/lib/citisens": citisens,
    "@/lib/citisens-cache": { citisensSnapshot: async () => { reads++; return { index, checkedAt: new Date(initial).toISOString() }; } },
  });
  for (const records of ["", "https://example.test/", "688,", Array(201).fill("688").join(",")]) {
    assert.equal((await route.GET(new Request(`http://localhost/api/citisens?${new URLSearchParams({ records })}`))).status, 400);
  }
  assert.equal(reads, 0);
  const result = await route.GET(new Request("http://localhost/api/citisens?records=688,723,18518"));
  assert.equal(result.status, 200);
  assert.deepEqual(Object.keys((await result.json()).matches), ["688", "723"]);
  assert.equal(reads, 1);
});
