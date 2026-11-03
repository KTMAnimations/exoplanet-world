import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";

const restoring = () => Response.json({ error: "Discovery is restoring its search index. Retry shortly." }, { status: 503, headers: { "Retry-After": "5" } });
const busy = () => Response.json({ error: "Busy. Retry shortly." }, { status: 503, headers: { "Retry-After": "5" } });

async function client(responses) {
  const calls = [], events = [];
  globalThis.window = new EventTarget();
  globalThis.fetch = async (url, options = {}) => { calls.push({ url, method: options.method }); const next = responses.shift(); if (next instanceof Error) throw next; return next(); };
  const api = await import(`../src/lib/discovery-client.ts?${Math.random()}`);
  window.addEventListener("discovery-restarting", () => events.push(api.discoveryRestarting()));
  return { module: api, calls, events };
}

test("reads wait out a restart once and announce it", async t => {
  const timer = globalThis.setTimeout;
  globalThis.setTimeout = callback => timer(callback, 0);
  t.after(() => { globalThis.setTimeout = timer; });
  const { module, calls, events } = await client([restoring, restoring, restoring, () => new Response("<html>", { status: 502 }), restoring, () => Response.json({ ok: 1 }), () => Response.json({ ok: 2 }), () => Response.json({ ok: 3 })]);
  const [first, second] = await Promise.all([module.discoveryApi("hunt"), module.discoveryApi("survey")]);
  assert.deepEqual([first, second], [{ ok: 2 }, { ok: 3 }]);
  // Two reads, one shared probe through a 502 from the restarting web service, then one retry each.
  assert.equal(calls.length, 8);
  assert.deepEqual(events, [true, false]);
  assert.equal(module.discoveryRestarting(), false);
});

test("a briefly busy ledger retries without the restart notice", async t => {
  const timer = globalThis.setTimeout;
  globalThis.setTimeout = callback => timer(callback, 0);
  t.after(() => { globalThis.setTimeout = timer; });
  const { module, events } = await client([busy, () => Response.json({ ok: 1 }), () => Response.json({ ok: 2 })]);
  assert.deepEqual(await module.discoveryApi("hunt"), { ok: 2 });
  assert.deepEqual(events, []);
});

test("changes and other failures still report their error", async () => {
  const { module, calls } = await client([restoring, () => Response.json({ error: "Down." }, { status: 503 })]);
  await assert.rejects(module.discoveryApi("survey", "POST", { action: "start" }), /restoring its search index/);
  await assert.rejects(module.discoveryApi("hunt"), /Down/);
  assert.equal(calls.length, 2);
});

test("a refused worker connection reads as a restart", async () => {
  const exports = {};
  const NextResponse = { json: (body, init) => Response.json(body, init) };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/discovery-access.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, { exports, require: name => name === "next/server" ? { NextResponse } : {}, Response, Error, console: { error() {} } });
  const refused = await exports.discoveryError(new TypeError("fetch failed", { cause: Object.assign(new Error("connect ECONNREFUSED"), { code: "ECONNREFUSED" }) }));
  assert.equal(refused.status, 503);
  assert.equal(refused.headers.get("Retry-After"), "5");
  assert.equal((await refused.json()).error, "Discover is restarting. Retry shortly.");
  assert.equal((await exports.discoveryError(new Error("other"))).status, 502);
});

test("the proxy keeps the worker's Retry-After", async () => {
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/app/api/discovery/[...path]/route.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, { exports, require: name => ({
    "@/lib/session": { assertSameOrigin() {} },
    "@/lib/discovery-access": { requireDiscovery: async () => ({ id: "owner" }), discoveryBody: request => request.json(), discoveryError: async error => { throw error; } },
    "@/lib/db": { query: async () => ({ rows: [] }) },
  })[name], Response, URL, URLSearchParams, Headers, AbortSignal, process: { env: {} },
  fetch: async () => Response.json({ detail: "Discovery is restoring its search index. Retry shortly." }, { status: 503, headers: { "Retry-After": "5" } }) });
  const response = await exports.GET(new Request("https://test/api/discovery/hunt"), { params: Promise.resolve({ path: ["hunt"] }) });
  assert.equal(response.status, 503);
  assert.equal(response.headers.get("Retry-After"), "5");
});

test("the computers proxy keeps the worker's Retry-After during a restart", async () => {
  const exports = {};
  let thrown;
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/discovery-computers.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, { exports, require: name => ({
    "@/lib/db": { query: async () => ({ rows: [{ id: "computer", name: "Laptop", port: 1, last_seen_at: "" }] }) },
    "@/lib/session": { assertSameOrigin() {} },
    "@/lib/discovery-access": { requireDiscovery: async () => ({ id: "owner" }), discoveryError: async error => { thrown = error; return error; } },
    "@/lib/local-runner-server": {},
  })[name], Response, Headers, AbortSignal, Number, Math, process: { env: { EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED: "true" } },
  fetch: async () => Response.json({ detail: "Discovery is restoring its search index. Retry shortly." }, { status: 503, headers: { "Retry-After": "5" } }) });
  await exports.discoveryComputers(new Request("https://test/api/discovery/computers"));
  assert.equal(thrown.status, 503);
  assert.equal(thrown.headers.get("Retry-After"), "5");
});

test("the reviewed signal stays in the address and leaves with the review", async () => {
  const { reviewParam, rememberReview } = await import("../src/lib/review-url.ts");
  const history = { state: { tree: 1 }, replaced: [], replaceState(state, _, url) { this.replaced.push(String(url)); globalThis.window.location.href = String(url); } };
  globalThis.window = { location: { href: "https://exoplanet.world/discover?tess=survey" }, history };
  rememberReview("abc");
  assert.equal(reviewParam(), "abc");
  assert.equal(history.replaced.at(-1), "https://exoplanet.world/discover?tess=survey&review=abc");
  rememberReview("abc");
  assert.equal(history.replaced.length, 1, "An unchanged address is not rewritten");
  rememberReview(null);
  assert.equal(reviewParam(), null);
  assert.equal(window.location.href, "https://exoplanet.world/discover?tess=survey");
});


test("a persistently busy service stops hiding its error after a short retry window", async t => {
  const timer = globalThis.setTimeout, now = Date.now;
  let elapsed = 0;
  Date.now = () => elapsed;
  globalThis.setTimeout = (callback, ms) => { elapsed += ms; return timer(callback, 0); };
  t.after(() => { globalThis.setTimeout = timer; Date.now = now; });
  const { module, calls, events } = await client(Array.from({ length: 10 }, () => restoring));
  await assert.rejects(module.discoveryApi("survey"), /restoring its search index/);
  assert.ok(elapsed <= 15_000, `Retry window was ${elapsed} ms`);
  assert.ok(calls.length <= 5);
  assert.deepEqual(events, [true, false]);
});
