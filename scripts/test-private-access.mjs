import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { hashDiscoveryPassword, checkDiscoveryPassword, discoveryToken, verifyDiscoveryToken, validDiscoveryConfig, DISCOVERY_SECONDS } from "../src/lib/discovery-security.ts";

const secret = "test-only-signing-key-".repeat(3);
const hash = await hashDiscoveryPassword("test-only-password");
test("password verification requires a salted server hash", async () => {
  assert.equal(await checkDiscoveryPassword("test-only-password", hash), true);
  assert.equal(await checkDiscoveryPassword("incorrect", hash), false);
  assert.equal(await checkDiscoveryPassword("", ""), false);
  assert.equal(validDiscoveryConfig(hash, "short"), false);
  assert.notEqual(hash, await hashDiscoveryPassword("test-only-password"));
});
test("unlock is bound to account, signed-in session, current secret and password hash", () => {
  const now = 1700000000000;
  const token = discoveryToken("owner-a", "session-a", hash, secret, now);
  assert.equal(verifyDiscoveryToken(token, "owner-a", "session-a", hash, secret, now), true);
  for (const [owner, session, passwordHash, signing] of [
    ["owner-b", "session-a", hash, secret], ["owner-a", "session-b", hash, secret],
    ["owner-a", "session-a", hash.replace(/.$/, hash.endsWith("0") ? "1" : "0"), secret], ["owner-a", "session-a", hash, secret + "rotated"],
  ]) assert.equal(verifyDiscoveryToken(token, owner, session, passwordHash, signing, now), false);
  assert.equal(verifyDiscoveryToken(token, "owner-a", "session-a", hash, secret, now + DISCOVERY_SECONDS * 1000), false);
  assert.equal(verifyDiscoveryToken(token, "owner-a", "", hash, secret, now), false);
  assert.equal(verifyDiscoveryToken(token.replace(/^./, "Z"), "owner-a", "session-a", hash, secret, now), false);
  assert.equal(verifyDiscoveryToken(token.split(".")[0] + "." + "é".repeat(43), "owner-a", "session-a", hash, secret, now), false);
  assert.throws(() => discoveryToken("a", "b", "", secret));
});test("a refused worker connection reads as a restart", async () => {
  const exports = {};
  const NextResponse = { json: (body, init) => Response.json(body, init) };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/discovery-access.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, { exports, require: name => name === "next/server" ? { NextResponse } : {}, Response, Error, console: { error() {} } });
  const refused = await exports.discoveryError(new TypeError("fetch failed", { cause: Object.assign(new Error("connect ECONNREFUSED"), { code: "ECONNREFUSED" }) }));
  assert.equal(refused.status, 503);
  assert.equal(refused.headers.get("Retry-After"), "5");
  assert.equal((await refused.json()).error, "The service is restarting. Retry shortly.");
  assert.equal((await exports.discoveryError(new Error("other"))).status, 502);
});
