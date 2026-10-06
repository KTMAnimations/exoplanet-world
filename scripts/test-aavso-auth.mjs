import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
const realRequire = createRequire(import.meta.url);

function loadRoute(overrides = {}) {
  const calls = [];
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => ({ body, ...options }) } },
    "@/lib/aavso-login": { pendingLogin: async () => ({ owner: "pending-owner", session: "s".repeat(64) }), clearPendingLogin: () => {}, attachPendingLogin: () => {}, loginOwner: () => "pending-owner" },
    "@/lib/aavso-session": { attachAavsoSession: (response, owner) => { response.owner = owner; }, connectionRouteError: () => ({ status: 502 }) },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: [{ user_id: "canonical-account" }] }; } },
    "@/lib/session": { assertSameOrigin: () => {}, attachSession: (response) => { response.signedIn = true; }, createSession: async () => "session", deleteCurrentSession: async () => {} },
    "@/lib/submission": { aavsoConnectionRequest: async (url, options) => { calls.push({ url, options }); return { json: async () => ({ state: "connected", connected: true, profile: { observerCode: "RVBA", observer: {}, equipment: [] } }) }; } },
    ...overrides,
  };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/auth/aavso/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: (name) => mocks[name] ?? realRequire(name), Buffer, Response });
  return { ...exports, calls };
}

test("only a verified AAVSO observer code creates an application session", async () => {
  for (const status of [{ state: "connecting" }, { state: "failed" }, { state: "connected", profile: { observerCode: "private@example.test" } }]) {
    const route = loadRoute({ "@/lib/submission": { aavsoConnectionRequest: async () => ({ json: async () => status }) } });
    const response = await route.GET();
    assert.equal(response.signedIn, undefined);
    assert.equal(route.calls.length, 0);
  }
});

test("verified login resolves canonical ownership by observer code and claims its browser", async () => {
  const route = loadRoute();
  const response = await route.GET();
  assert.equal(response.signedIn, true);
  assert.equal(response.owner, "canonical-account");
  const lookup = route.calls.find((call) => call.sql?.startsWith("SELECT user_id"));
  assert.equal(lookup.values[0], "RVBA");
  const claim = route.calls.find((call) => call.url?.endsWith("/claim"));
  assert.deepEqual(JSON.parse(claim.options.body), { owner_id: "pending-owner", user_id: "canonical-account", observer_code: "RVBA" });
  assert.equal(JSON.stringify(response).includes("password"), false);
});

test("no pending login grants no account and never queries the service or database", async () => {
  const route = loadRoute({ "@/lib/aavso-login": { pendingLogin: async () => null } });
  assert.equal((await route.GET()).body.state, "disconnected");
  assert.equal(route.calls.length, 0);
});

test("a rejected browser claim cannot establish an application session", async () => {
  const route = loadRoute({ "@/lib/submission": { aavsoConnectionRequest: async (url) => {
    if (url.endsWith("/claim")) throw new Error("Rejected");
    return { json: async () => ({ state: "connected", profile: { observerCode: "RVBA" } }) };
  } } });
  const response = await route.GET();
  assert.equal(response.status, 502);
  assert.equal(response.signedIn, undefined);
});

function loginCookies() {
  let cookie;
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/lib/aavso-login.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, Buffer, Date, process: { env: { EXORELAY_SESSION_SECRET: "test-session-secret-for-cookie-signature" } }, require: (name) => {
    if (name === "server-only") return {};
    if (name === "next/headers") return { cookies: async () => ({ get: () => cookie ? { value: cookie } : undefined }) };
    return realRequire(name);
  } });
  const response = { cookies: { set: (_name, value) => { cookie = value; } } };
  return { ...exports, response, getCookie: () => cookie, setCookie: (value) => { cookie = value; } };
}

test("pending login cookies reject tampering and cannot create a session without a valid signature", async () => {
  const login = loginCookies();
  const owner = login.loginOwner("observer@example.test");
  login.attachPendingLogin(login.response, owner, "s".repeat(64));
  assert.equal((await login.pendingLogin()).owner, owner);
  const [payload, signature] = login.getCookie().split(".");
  const forged = JSON.parse(Buffer.from(payload, "base64url"));
  forged.owner = "12345678-1234-4123-a123-123456789012";
  login.setCookie(`${Buffer.from(JSON.stringify(forged)).toString("base64url")}.${signature}`);
  assert.equal(await login.pendingLogin(), null);
  login.setCookie(`${payload}.bad-signature`);
  assert.equal(await login.pendingLogin(), null);
});

test("clearing pending login invalidates the browser cookie and email casing preserves login rate limiting", async () => {
  const login = loginCookies();
  assert.equal(login.loginOwner(" Observer@Example.test "), login.loginOwner("observer@example.test"));
  login.attachPendingLogin(login.response, login.loginOwner("observer@example.test"), "s".repeat(64));
  login.clearPendingLogin(login.response);
  assert.equal(await login.pendingLogin(), null);
});
