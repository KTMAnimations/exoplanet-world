import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";

const realRequire = createRequire(import.meta.url);
const activity = [];
function load(name, env, mocks = {}, extra = {}) {
  mocks = { "@/lib/sign-in-audit": { recordActivity: async (headers, code) => { activity.push([headers.get("cf-connecting-ip"), code]); } }, ...mocks };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/lib/" + name + ".ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  vm.runInNewContext(source, { exports, Buffer, Response, Request, URL, AbortSignal, process: { env },
    fetch: () => { throw new Error("Unexpected network request"); },
    require: name => name in mocks ? mocks[name] : name === "server-only" ? {} : realRequire(name), ...extra });
  return exports;
}
const jar = values => ({ get: name => name in values ? { value: values[name] } : undefined });
const secret = "same-private-session-signing-secret-123";

test("service configuration uses the Exoplanet World names", async () => {
  const calls = [];
  const api = load("submission", { EXOPLANET_WORLD_SUBMISSION_URL: "http://existing", EXOPLANET_WORLD_SUBMISSION_TOKEN: "same-token" }, {}, {
    fetch: async (url, options) => {
      calls.push([url, options.headers.Authorization]);
      return Response.json({ percent: 25, message: "Preparing equipment", active: true });
    } });
  await api.submissionProgress("job");
  assert.deepEqual(calls, [["http://existing/status/job", "Bearer same-token"]]);
  const disabled = load("submission", { EXOPLANET_WORLD_SUBMISSION_TOKEN: "" });
  await assert.rejects(disabled.submissionProgress("job"), /EXOPLANET_WORLD_SUBMISSION_TOKEN is not configured/);
});

test("the login cookie finds its database session and logout deletes it", async () => {
  const calls = [];
  const api = load("session", {}, {
    "next/headers": { cookies: async () => jar({ exoplanet_world_session: "same-session" }), headers: async () => new Headers({ "cf-connecting-ip": "192.0.2.7" }) },
    "@/lib/db": { query: async (_sql, parameters) => { calls.push(parameters); return { rows: [{ id: "owner", email: "observer@example.test", observer_code: "TEST" }] }; } },
  });
  activity.length = 0;
  assert.equal((await api.currentUser()).id, "owner");
  assert.deepEqual(activity, [["192.0.2.7", "TEST"]], "a signed-in request records the account's address");
  assert.equal(calls[0][0], createHash("sha256").update("same-session").digest("hex"));
  await api.deleteCurrentSession();
  assert.equal(calls[1][0], calls[0][0]);
});

test("a request without the login cookie is signed out", async () => {
  const api = load("session", {}, {
    "next/headers": { cookies: async () => jar({ other_session: "unrelated" }) },
    "@/lib/db": { query: async () => { throw new Error("no lookup without the login cookie"); } },
  });
  assert.equal(await api.currentUser(), null);
});

test("sign-in sets the login cookie and logout clears it", () => {
  const api = load("session", { NODE_ENV: "production", NEXT_PUBLIC_APP_URL: "https://exoplanet.world" }, { "@/lib/db": {}, "next/headers": {} });
  const values = {};
  const response = { cookies: { set(name, value, options) {
    assert.equal(options.httpOnly, true);
    assert.equal(options.secure, true);
    assert.equal(options.path, "/");
    if (options.maxAge === 0) delete values[name]; else values[name] = value;
  } } };
  api.attachSession(response, "current-session");
  assert.deepEqual(values, { exoplanet_world_session: "current-session" });
  api.clearSession(response);
  assert.deepEqual(values, {});
});

test("logins do not expire: no expiry filter, far-future rows, and a long refreshed cookie", async () => {
  const queries = [];
  const db = { query: async (sql) => { queries.push(sql); return { rows: [{ id: "u", email: "e", display_name: null, observer_code: "RVBA", aavso_profile: null }] }; } };
  const api = load("session", { NODE_ENV: "production", NEXT_PUBLIC_APP_URL: "https://exoplanet.world" },
    { "@/lib/db": db, "next/headers": { cookies: async () => jar({ exoplanet_world_session: "live" }), headers: async () => new Headers() },
      "@/lib/sign-in-audit": { recordActivity: async () => { throw Error("Disk full"); } } });
  await api.createSession("u");
  assert.match(queries.at(-1), /INSERT INTO sessions/);
  assert.doesNotMatch(queries.at(-1), /30 days/, "sessions are no longer created with a 30-day limit");
  assert.match(queries.at(-1), /1000 years/);
  await api.currentUser();
  assert.doesNotMatch(queries.at(-1), /expires_at > now\(\)/, "sign-in must not be gated on expiry");
  const maxAges = [];
  const response = { cookies: { set: (_name, _value, options) => maxAges.push(options.maxAge) } };
  api.attachSession(response, "live");
  assert.ok(maxAges.some(age => age > 60 * 60 * 24 * 365), "the login cookie outlives a year");
  await api.refreshSession(response);
  assert.ok(maxAges.filter(age => age > 60 * 60 * 24 * 365).length >= 2, "an active visit slides the cookie forward");
});
