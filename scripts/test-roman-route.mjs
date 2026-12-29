import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { jsonBody } from "../src/lib/request-body.ts";

const owner = "0cbdfcf1-fff8-4cde-9301-275cfe1a4bda";
const run = "1e523cc5-ace9-476a-ba74-3b3152b20124";
const result = "0000011234567890abcdef00";
const compiled = ts.transpileModule(readFileSync(new URL("../src/app/api/roman/[[...path]]/route.ts", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function site({ signedIn = true, origin = true, reply = () => Response.json({ ok: true }) } = {}) {
  const calls = [];
  const modules = {
    "@/lib/request-body": { jsonBody },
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
