import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { createRequire } from "node:module";
import { randomBytes, scryptSync } from "node:crypto";
import { jsonBody } from "../src/lib/request-body.ts";

const owner = "0cbdfcf1-fff8-4cde-9301-275cfe1a4bda";
const run = "1e523cc5-ace9-476a-ba74-3b3152b20124";
const result = "0000011234567890abcdef00";
const compiled = ts.transpileModule(readFileSync(new URL("../src/app/api/roman/[[...path]]/route.ts", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function site({ signedIn = true, origin = true, unlocked = true, reply = () => Response.json({ ok: true }) } = {}) {
  const calls = [];
  const modules = {
    "@/lib/request-body": { jsonBody },
    "@/lib/roman-access": { romanAccessExpires: async () => unlocked ? Date.now() + 5000 : null },
    "@/lib/session": {
      requireUser: async () => {
        if (!signedIn) throw new Response("Sign in first.", { status: 401 });
        return { id: owner };
      },
      assertSameOrigin: () => {
        if (!origin) throw new Response("Wrong origin", { status: 403 });
      },
    },
    "@/lib/worker": {
      romanWorker: async (account, path, init) => {
        calls.push({ account, path, init });
        return reply();
      },
    },
  };
  const api = {};
  vm.runInNewContext(compiled, { require: name => modules[name], exports: api, URL, URLSearchParams, Headers, Response });
  return {
    calls,
    request(path = [], body = null, query = "") {
      const method = body === null ? "GET" : "POST";
      const request = new Request("https://example.test/api/roman" + query, {
        method,
        ...(body === null ? {} : { body: typeof body === "string" ? body : JSON.stringify(body) }),
      });
      return api[method](request, { params: Promise.resolve({ path }) });
    },
  };
}

test("Roman history, results, evidence and figures require an account", async () => {
  const guest = site({ signedIn: false });
  for (const path of [[], [run], [run, "export"], [run, "results", result], [run, "results", result, "plot", "pixels"]]) {
    const response = await guest.request(path);
    assert.equal(response.status, 401);
    assert.equal(response.headers.get("Cache-Control"), "private, no-store");
  }
  const denied = site({ origin: false });
  assert.equal((await denied.request([], { mode: "demo" })).status, 403);
  assert.equal(guest.calls.length + denied.calls.length, 0);
});

test("Roman routes derive ownership from the account and preserve query values", async () => {
  const web = site();
  const response = await web.request([run], null, "?owner=untrusted&filter=all&q=01%20A%26B&revision=3&offset=25");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  assert.equal(web.calls[0].account, owner);
  assert.equal(web.calls[0].path, "/" + run + "?filter=all&q=01+A%26B&offset=25&revision=3");
  assert.equal(web.calls[0].init.method, "GET");
  const payload = { mode: "commissioning", product: "image" };
  await web.request([], payload);
  assert.equal(web.calls[1].account, owner);
  assert.equal(web.calls[1].path, "");
  assert.deepEqual(JSON.parse(web.calls[1].init.body), payload);
});

test("Roman submit and read paths are separate, with bounded input", async () => {
  const web = site();
  for (const path of [[run, "export"], [run, "results", result, "plot", "overview"]]) {
    assert.equal((await web.request(path, {})).status, 404);
  }
  for (const path of [["unknown"], [run, "other"], [run, "results", "12"], [run, "results", result, "plot", "csv"]]) {
    assert.equal((await web.request(path)).status, 404);
  }
  assert.equal((await web.request([], "{")).status, 400);
  assert.equal((await web.request([], [])).status, 400);
  assert.equal((await web.request([], { light_curve_csv: "x".repeat(10 * 1024 * 1024) })).status, 413);
  assert.equal(web.calls.length, 0);
});

test("an exposure check requires the private workspace and sends the exact selection to the owner", async () => {
  const body = { action: "refit", revision: 7, exclude: ["r0105402002001002003_0003_wfi06_f146"], max_bytes: 520003 };
  for (const [options, status] of [[{ origin: false }, 403], [{ signedIn: false }, 401], [{ unlocked: false }, 403]]) {
    const blocked = site(options);
    assert.equal((await blocked.request([run], body)).status, status);
    assert.equal(blocked.calls.length, 0);
  }
  const web = site();
  const response = await web.request([run], body);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  const [call] = web.calls;
  assert.equal(call.account, owner);
  assert.equal(call.path, "/" + run);
  assert.deepEqual(JSON.parse(call.init.body), body);
});

test("Roman downloads return only the requested media, with private headers", async () => {
  const ok = site({ reply: () => new Response("bundle", { headers: { "content-type": "application/zip" } }) });
  const res = await ok.request([run, "results", result, "export"]);
  assert.equal(await res.text(), "bundle");
  assert.equal(res.headers.get("content-disposition"), 'attachment; filename="roman-' + result + '.zip"');
  assert.equal(res.headers.get("cache-control"), "private, no-store");
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  const plot = site({ reply: () => new Response("PNG", { headers: { "content-type": "image/png" } }) });
  assert.equal((await plot.request([run, "results", result, "plot", "events"])).status, 200);
  assert.equal((await plot.request([run, "results", result, "plot", "history"])).status, 200);
  assert.equal((await plot.request([run, "results", result, "plot", "field"])).status, 200);
  assert.equal((await plot.request([run, "export"])).status, 502);
  const old = await ok.request([run, "export"], null, "?revision=1");
  assert.equal(old.status, 200);
  assert.equal(ok.calls.at(-1).path, "/" + run + "/export?revision=1");
});

test("Roman archive inventory is read through a signed-in, same-origin POST only", async () => {
  const web = site();
  const payload = { mode: "commissioning", product: "catalog" };
  assert.equal((await web.request(["inventory"], payload)).status, 200);
  assert.equal(web.calls[0].account, owner);
  assert.equal(web.calls[0].path, "/inventory");
  assert.equal((await web.request(["inventory"])).status, 404);
  assert.equal((await web.request(["inventory", "export"], payload)).status, 404);
  assert.equal((await site({signedIn:false}).request(["inventory"], payload)).status, 401);
  assert.equal((await site({origin:false}).request(["inventory"], payload)).status, 403);
  assert.equal(web.calls.length, 1);
});

test("OGLE-IV comparisons use the signed-in result action and a private read-only figure", async () => {
  const path = [run, "results", result];
  const figure = [...path, "plot", "ogle"];
  const body = { action: "ogle" };
  const activity = { action: "ogle", state: "queued", error: null };
  const web = site({ reply: () => Response.json({ activity }, { status: 202 }) });
  const queued = await web.request(path, body);
  assert.equal(queued.status, 202);
  assert.deepEqual((await queued.json()).activity, activity);
  assert.equal(web.calls[0].account, owner);
  assert.equal(web.calls[0].path, "/" + path.join("/"));
  assert.deepEqual(JSON.parse(web.calls[0].init.body), body);
  assert.equal((await web.request(figure, body)).status, 404);
  assert.equal((await site({ origin: false }).request(path, body)).status, 403);
  const guest = site({ signedIn: false });
  assert.equal((await guest.request(path, body)).status, 401);
  assert.equal((await guest.request(figure)).status, 401);
  assert.equal(guest.calls.length, 0);
  const plot = site({ reply: () => new Response("PNG", { headers: { "content-type": "image/png" } }) });
  const image = await plot.request(figure, null, "?v=1");
  assert.equal(image.status, 200);
  assert.equal(image.headers.get("content-type"), "image/png");
  assert.equal(image.headers.get("cache-control"), "private, no-store");
  assert.equal(plot.calls[0].path, "/" + figure.join("/"));
});

test("Roman gateway surfaces input errors, keeps worker configuration errors private", async () => {
  const fail = status => site({ reply: () => Response.json({ detail: "specific reason" }, { status }) });
  assert.equal((await (await fail(400).request()).json()).error, "specific reason");
  for (const code of [401, 403, 500]) {
    const response = await fail(code).request();
    assert.equal(response.status, 502);
    assert.equal((await response.text()).includes("specific reason"), false);
  }
  assert.equal((await fail(507).request()).status, 507);
});

test("opening any Roman resource requires the password as well as the account", async () => {
  const web = site({ unlocked: false });
  for (const path of [[], [run], [run, "export"], [run, "results", result],
    [run, "results", result, "plot", "ogle"], [run, "results", result, "export"]]) {
    const response = await web.request(path);
    assert.equal(response.status, 403);
    assert.equal(response.headers.get("X-Roman-Locked"), "1");
    assert.equal(response.headers.get("cache-control"), "private, no-store");
  }
  for (const path of [[], ["inventory"], [run], [run, "results", result]]) {
    assert.equal((await web.request(path, { action: "catalogs" })).status, 403);
  }
  assert.deepEqual(web.calls, []);
});

test("direct paths use a server check and public navigation has no Roman links", () => {
  for (const file of ["public-site-shell", "transit-dashboard"]) {
    const source = readFileSync(new URL("../src/components/" + file + ".tsx", import.meta.url), "utf8");
    assert.doesNotMatch(source, /href=["']\/roman|RomanWorkspace|>Roman[ <]/);
  }
  const page = readFileSync(new URL("../src/app/(dashboard)/roman/[[...path]]/page.tsx", import.meta.url), "utf8");
  assert.match(page, /await romanAccessExpires\(\)/);
  assert.match(page, /if \(!expires\) return <RomanPassword/);
  assert.match(page, /index: false, follow: false/);
});

function gate({ real = false } = {}) {
  const req = createRequire(import.meta.url);
  const env = { NODE_ENV: "production", EXOPLANET_WORLD_DATA_ROOT: "/example", EXOPLANET_WORLD_SESSION_SECRET: randomBytes(32).toString("hex") };
  let now = Date.now();
  let record;
  const jar = new Map();
  const read = async () => JSON.stringify(record);
  const modules = {
    "server-only": {},
    "node:fs/promises": { readFile: read },
    "next/headers": { cookies: async () => ({ get: name => jar.get(name) }) },
    "next/server": { NextResponse: { json: (body, opts) => {
      const response = Response.json(body, opts);
      response.cookies = { set: (name, value, options) => jar.set(name, { value, options }) };
      return response;
    } } },
    "@/lib/request-body": { jsonBody },
    "@/lib/session": { assertSameOrigin: request => {
      if (request.headers.get("origin") !== "https://example.test") throw new Response("Wrong origin", { status: 403 });
    } },
  };
  if (!real) modules["node:crypto"] = { ...req("node:crypto"), scrypt: (_pass, _salt, len, _opts, done) => done(null, Buffer.alloc(len)) };
  const compile = (file) => {
    const code = ts.transpileModule(readFileSync(new URL("../src/" + file, import.meta.url), "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText;
    const exports = {};
    vm.runInNewContext(code, { exports, require: name => modules[name] ?? req(name), Buffer, Response, process: { env }, Date: { now: () => now } });
    return exports;
  };
  const access = compile("lib/roman-access.ts");
  modules["@/lib/roman-access"] = access;
  const route = compile("app/api/roman/access/route.ts");
  const post = (password, origin = "https://example.test", type = "application/json") =>
    route.POST(new Request("https://example.test/api/roman/access", {
      method: "POST", headers: { Origin: origin, "Content-Type": type }, body: JSON.stringify({ password }),
    }));
  return { access, route, post, jar, env, set: v => { record = v; }, tick: ms => { now += ms; } };
}

test("the password grants only a short-lived private cookie and rotation closes it", async () => {
  const g = gate({ real: true });
  const password = randomBytes(24).toString("base64url");
  const salt = randomBytes(16);
  const digest = scryptSync(password, salt, 32, { N: 131072, r: 8, p: 1, maxmem: 160 * 1024 ** 2 }).toString("hex");
  const settings = { version: 1, salt: salt.toString("hex"), digest };
  assert.equal((await g.route.GET()).status, 403);
  assert.equal((await g.post(password)).status, 503);
  g.set(settings);
  assert.equal((await g.post(password + " ")).status, 403);
  assert.equal(g.jar.size, 0);
  const ok = await g.post(password);
  assert.equal(ok.status, 200);
  assert.equal(ok.headers.get("cache-control"), "private, no-store");
  assert.deepEqual(await ok.json(), { ok: true });
  assert.equal(g.jar.size, 1);
  const cookie = [...g.jar.values()][0];
  assert.equal(cookie.options.httpOnly, true);
  assert.equal(cookie.options.secure, true);
  assert.equal(cookie.options.sameSite, "strict");
  assert.equal(cookie.options.maxAge, 1800);
  for (const privateValue of [password, digest, settings.salt]) assert.ok(!cookie.value.includes(privateValue));
  assert.equal((await g.route.GET()).status, 200);
  g.set({ ...settings, salt: randomBytes(16).toString("hex") });
  assert.equal((await g.route.GET()).status, 403);
  g.set(settings);
  const original = cookie.value;
  cookie.value = original.slice(0, -1) + (original.endsWith("1") ? "0" : "1");
  assert.equal(await g.access.romanAccessExpires(), null);
  cookie.value = original;
  assert.ok(await g.access.romanAccessExpires());
  g.tick(1800000);
  assert.equal(await g.access.romanAccessExpires(), null);
  const del = new Request("https://example.test/api/roman/access", { method: "DELETE", headers: { Origin: "https://example.test" } });
  assert.equal((await g.route.DELETE(del)).status, 200);
  assert.equal([...g.jar.values()][0].options.maxAge, 0);
});

test("the access route limits attempts and rejects invalid settings, origins and bodies", async () => {
  const g = gate();
  assert.equal((await g.post("wrong", "https://other.test")).status, 403);
  assert.equal((await g.post("x", undefined, "text/plain")).status, 415);
  assert.equal((await g.post("x".repeat(4096))).status, 413);
  assert.equal((await g.post("")).status, 400);
  assert.equal((await g.post(["unexpected"])).status, 400);
  g.set({ version: 1, salt: "bad", digest: "bad" });
  assert.equal((await g.post("check")).status, 503);
  g.set({ version: 1, salt: "1".repeat(32), digest: "f".repeat(64) });
  for (let i = 0; i < 5; i++) assert.equal((await g.post("test")).status, 403);
  const limited = await g.post("test");
  assert.equal(limited.status, 429);
  assert.equal(limited.headers.get("retry-after"), "300");
  g.tick(300001);
  assert.equal((await g.post("test")).status, 403);
  assert.equal(g.jar.size, 0);
});

function releaseWatch({ unlocked = true, registered = true, settingsError, remote } = {}) {
  const api = {}, calls = [], lookups = [];
  const catalog = "3981eed8-c803-42d0-9bb1-f7ccbf46857f";
  const settings = { owner, image: run, catalog };
  const modules = {
    "node:fs/promises": { readFile: async () => {
      if (settingsError) throw Object.assign(new Error(), { code: settingsError });
      return JSON.stringify(settings);
    } },
    "node:path": { join: (...parts) => parts.join("/") },
    "@/lib/roman-access": { romanAccessExpires: async () => unlocked ? Date.now() + 1000 : null },
    "@/lib/roman-watch-report": { currentReport: () => remote?.currentReport() },
    "@/lib/worker": {
      romanWatchRegistration: async () => {
        lookups.push(true);
        return remote ? new Response(null, { status: 404 }) : Response.json(settings);
      },
      romanWorker: async (account, suffix, opts) => {
        calls.push({ account, suffix, method: opts.method });
        if (!suffix) {
          const base = { mode: "archive", data_kind: "science", progress: 0, revision: 0 };
          return Response.json({ runs: [
            { ...base, id: "different", release_product: "image", state: "failed" },
            { ...base, id: run, state: "waiting", release_product: registered ? "image" : undefined },
            { ...base, id: catalog, state: "running", progress: 30, release_product: "catalog" },
          ] });
        }
        if (suffix.includes("/export")) return new Response("data", { headers: { "Content-Type": "application/zip" } });
        if (suffix.endsWith("/plot/overview")) return new Response("plot", { headers: { "Content-Type": "image/png" } });
        return Response.json({
          id: run, mode: "archive", release_product: registered ? "image" : undefined,
          data_kind: "science", revision: 1, config: { program: 1420, product: "image", band: "F146" },
          state: "waiting", progress: 100, watch: true, error: null,
          last_archive_check: "2026-12-31T05:33:11Z", next_check: "2026-12-31T05:34:11Z",
          counts: { exposures: 71, searched: 612, reviewed: 5 }, total_results: 30, warnings: ["Coverage limited."],
          results: ["rising", "anomaly", "review"].map((disposition, i) => ({
            id: result.slice(0, -1) + i, source_id: "star-" + i, kind: "microlensing",
            disposition, snr: 24 - i, ra_deg: 2.35, review: { note: "private" },
          })),
        });
      },
    },
  };
  const file = new URL("../src/app/api/roman/watch/route.ts", import.meta.url);
  const code = ts.transpileModule(readFileSync(file, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(code, {
    require: name => modules[name], exports: api, URL, URLSearchParams, Response,
    process: { env: { EXOPLANET_WORLD_DATA_ROOT: "/data" } },
  });
  return { calls, lookups, api, get: q => api.GET(new Request("https://example.test/api/roman/watch?" + q)) };
}

test("the independent program watch requires the workspace grant and has no write methods", async () => {
  const web = releaseWatch({ unlocked: false });
  const r = await web.get("product=image");
  assert.equal(r.status, 403);
  assert.equal(r.headers.get("X-Roman-Locked"), "1");
  assert.equal(r.headers.get("cache-control"), "private, no-store");
  assert.deepEqual(Object.keys(web.api).filter(k => typeof web.api[k] === "function"), ["GET"]);
  assert.equal((await web.get("summary=1")).status, 403);
  assert.equal(web.calls.length, 0);
  assert.equal(web.lookups.length, 0);
});

test("the Roman overview only exposes state for the two registered products", async () => {
  const web = releaseWatch();
  for (const q of ["", "summary=0", "summary=1&file=zip", "summary=1&product=image"]) {
    assert.equal((await web.get(q)).status, 400);
  }
  const response = await web.get("summary=1");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  assert.deepEqual(await response.json(), {
    image: { state: "waiting", progress: 0, revision: 0 },
    catalog: { state: "running", progress: 30, revision: 0 },
  });
  assert.deepEqual(web.calls, [{ account: owner, suffix: "", method: "GET" }]);
  assert.equal(web.lookups.length, 0);
  assert.equal((await releaseWatch({ registered: false }).get("summary=1")).status, 404);
});

test("watch previews keep the first two signals in worker order and omit private run details", async () => {
  const web = releaseWatch();
  for (const query of ["preview=1", "product=image&preview=0", "product=image&preview=1&offset=25",
    "preview=1&product=image&revision=1", "preview=1&product=image&file=zip", "preview=1&product=image&owner=other"]) {
    assert.equal((await web.get(query)).status, 400);
  }
  assert.equal(web.calls.length, 0);
  const response = await web.get("product=image&preview=1");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "private, no-store");
  assert.deepEqual(await response.json(), {
    state: "waiting", progress: 100, watch: true, revision: 1,
    last_archive_check: "2026-12-31T05:33:11Z", next_check: "2026-12-31T05:34:11Z",
    counts: { exposures: 71, searched: 612 }, total_results: 30, warnings: 1, has_error: false,
    results: [
      { id: result, source_id: "star-0", kind: "microlensing", disposition: "rising", snr: 24 },
      { id: result.slice(0, -1) + "1", source_id: "star-1", kind: "microlensing", disposition: "anomaly", snr: 23 },
    ],
  });
  assert.deepEqual(web.calls, [{ account: owner, method: "GET", suffix: "/" + run + "?limit=2&offset=0&filter=signals" }]);
  assert.equal((await releaseWatch({ unlocked: false }).get("product=image&preview=1")).status, 403);
  assert.equal((await releaseWatch({ registered: false }).get("product=image&preview=1")).status, 404);
});

test("only missing settings use the worker's private read-only registration", async () => {
  const web = releaseWatch({ settingsError: "ENOENT" });
  assert.equal((await web.get("product=image")).status, 200);
  assert.equal((await web.get("summary=1")).status, 200);
  assert.equal(web.lookups.length, 2);
  const denied = releaseWatch({ settingsError: "EACCES" });
  assert.equal((await denied.get("product=image")).status, 503);
  assert.equal(denied.lookups.length, 0);
  assert.equal(denied.calls.length, 0);
});

test("a separate web host accepts only fresh signed counters and never relays evidence or IDs", async () => {
  const key = randomBytes(32).toString("hex");
  let now = Date.now(), enabled = false, sent;
  const env = { EXOPLANET_WORLD_SESSION_SECRET: key };
  const catalog = "3981eed8-c803-42d0-9bb1-f7ccbf46857f";
  const modules = {
    "server-only": {}, "node:crypto": createRequire(import.meta.url)("node:crypto"),
    "node:path": { join: (...parts) => parts.join("/") },
    "node:fs/promises": { readFile: async () => JSON.stringify({ publishStatus: enabled, owner, image: run, catalog }) },
    "@/lib/request-body": { jsonBody },
    "@/lib/worker": { romanWorker: async (account, suffix, options) => {
      assert.equal(account, owner);
      assert.equal(options.method, "GET");
      const product = suffix.startsWith("/" + run) ? "image" : "catalog";
      return Response.json({
        id: product === "image" ? run : catalog, mode: "archive", data_kind: "science",
        release_product: product, config: { product, program: 1420, band: "F146", ra_deg: 42 },
        state: "waiting", watch: true, revision: 0, progress: 0, message: "private",
        counts: { exposures: 7, searched: 2 }, total_results: 1, results: [{ id: result }],
      });
    } },
  };
  function load(name) {
    const file = new URL("../src/" + name + ".ts", import.meta.url);
    const code = ts.transpileModule(readFileSync(file, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText;
    const api = {};
    vm.runInNewContext(code, {
      require: id => modules[id], exports: api, Date: { now: () => now }, Buffer,
      AbortSignal, Response, process: { env }, fetch: async (url, opts) => {
        assert.equal(url, "https://exoplanet.world/api/roman/watch/status");
        assert.equal(opts.redirect, "error");
        sent = new Request(url, opts);
        return new Response(null, { status: 204 });
      },
    });
    return api;
  }
  const remote = modules["@/lib/roman-watch-report"] = load("lib/roman-watch-report");
  const publisher = load("lib/roman-watch-publish");
  const { POST } = load("app/api/roman/watch/status/route");
  const web = releaseWatch({ settingsError: "ENOENT", remote });
  await publisher.publishStatus("/data");
  assert.equal(sent, undefined);
  enabled = true;
  await publisher.publishStatus("/data");
  const body = await sent.clone().text();
  for (const value of [owner, run, catalog, result, "private", "ra_deg"]) assert.ok(!body.includes(value));
  assert.equal((await POST(new Request(sent.url, { method: "POST", body }))).status, 403);
  const modified = new Request(sent.url, { method: "POST", headers: sent.headers, body: body.replace("waiting", "failed") });
  assert.equal((await POST(modified)).status, 403);
  assert.equal((await web.get("summary=1")).status, 503);
  assert.equal((await POST(sent.clone())).status, 204);
  assert.equal((await POST(sent.clone())).status, 403);
  assert.equal((await web.get("summary=1")).status, 200);
  const data = await (await web.get("product=catalog")).json();
  assert.equal(data.status_only, true);
  assert.equal(data.counts.exposures, 7);
  assert.deepEqual(await (await web.get("product=catalog&preview=1")).json(), data);
  assert.equal(Object.hasOwn(data, "results"), false);
  assert.equal((await web.get("product=image&file=zip")).status, 404);
  assert.equal((await releaseWatch({ unlocked: false, remote }).get("summary=1")).status, 403);
  now += 76_000;
  assert.equal((await web.get("product=catalog")).status, 503);
  assert.equal((await POST(sent)).status, 403);
});

test("watch reads are scoped to the registered public survey runs and fixed actions", async () => {
  const web = releaseWatch();
  for (const q of ["product=other", "product=image&file=plot", "product=image&file=zip&result=bad", "product=image&offset=-2"]) {
    assert.equal((await web.get(q)).status, 400);
  }
  assert.equal(web.calls.length, 0);
  const response = await web.get("product=image&owner=different&run=other&revision=1&offset=25");
  assert.equal(response.status, 200);
  assert.equal(web.calls[0].suffix, "/" + run + "?limit=25&offset=25&filter=signals&revision=1");
  const plot = await web.get("product=image&file=plot&result=" + result);
  assert.equal(plot.headers.get("content-type"), "image/png");
  assert.equal(web.calls.at(-1).suffix, "/" + run + "/results/" + result + "/plot/overview");
  const zip = await web.get("product=image&file=zip&result=" + result);
  assert.equal(zip.headers.get("content-type"), "application/zip");
  assert.equal(web.calls.at(-1).suffix, "/" + run + "/results/" + result + "/export");
  assert.ok(web.calls.every(c => c.account === owner && c.method === "GET"));
  const other = releaseWatch({ registered: false });
  assert.equal((await other.get("product=image&file=zip")).status, 404);
  assert.equal(other.calls.length, 1);
});
