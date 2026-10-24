import test from "node:test";
import assert from "node:assert/strict";
import { build } from "esbuild";

// Exercise the real Next proxy while replacing only its account/session boundary.
// Worker-side ownership and API authorization have separate FastAPI tests.
const result = await build({
  entryPoints: ["src/app/api/rubin/[...path]/route.ts"], bundle: true, write: false, format: "esm", platform: "node",
  plugins: [{ name: "session-fixture", setup(builder) {
    builder.onResolve({ filter: /^@\/lib\/(session|discovery-access)$/ }, args => ({ path: args.path, namespace: "fixture" }));
    builder.onLoad({ filter: /.*/, namespace: "fixture" }, args => ({ contents: args.path.endsWith("/session")
      ? `export function assertSameOrigin(request) { if (request.headers.get("origin") !== "https://example.invalid") throw new Response("Cross-origin", {status:403}); }`
      : `export async function requireDiscovery() { if (!globalThis.rubinFixture.unlocked) throw new Response("Locked", {status:403}); return {id:globalThis.rubinFixture.owner}; }
         export async function discoveryBody(request, maxBytes) { const text=await request.text(); if (Buffer.byteLength(text)>maxBytes) throw new Response("Too large",{status:413}); return JSON.parse(text); }
         export async function discoveryError(error) { return Response.json({error:error instanceof Response ? await error.text() : "Request failed"},{status:error instanceof Response ? error.status : 502}); }`, loader: "js" }));
  } }],
});
const route = await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString("base64")}`);
const owner = "11111111-1111-4111-8111-111111111111";
const job = "22222222-2222-4222-8222-222222222222";
const originalFetch = globalThis.fetch;
test.after(() => { globalThis.fetch = originalFetch; delete globalThis.rubinFixture; });
function setup() {
  globalThis.rubinFixture = { owner, unlocked: true };
  const calls = [];
  globalThis.fetch = async (url, options) => { calls.push({ url, options }); return Response.json({ ok: true }); };
  return calls;
}
function request(path, method = "GET", body, origin = "https://example.invalid") {
  return new Request(`https://example.invalid/api/rubin/${path}`, { method, headers: { origin, "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
}
const context = path => ({ params: Promise.resolve({ path: path.split("/") }) });

test("Rubin result and export requests require private-workspace access", async () => {
  const calls = setup();
  globalThis.rubinFixture.unlocked = false;
  for (const endpoint of ["status", "jobs", `jobs/${job}`, `jobs/${job}/export`]) {
    assert.equal((await route.GET(request(endpoint), context(endpoint))).status, 403);
  }
  assert.equal(calls.length, 0);
});

test("Rubin proxy derives owner from the session and forwards no user-selected destination", async () => {
  const calls = setup();
  const endpoint = "jobs";
  const response = await route.POST(request(endpoint, "POST", { mode: "demo", owner: "someone-else" }), context(endpoint));
  assert.equal(response.status, 200);
  assert.match(calls[0].url, new RegExp(`/rubin/${owner}/jobs$`));
  assert.equal(calls[0].options.cache, "no-store");
  assert.equal(response.headers.get("Cache-Control"), "private, no-store");
  assert.equal(response.headers.get("X-Content-Type-Options"), "nosniff");
});

test("Rubin rejects cross-origin mutations and arbitrary figure paths", async () => {
  const calls = setup();
  assert.equal((await route.POST(request("jobs", "POST", { mode: "demo" }, "https://other.invalid"), context("jobs"))).status, 403);
  for (const endpoint of [`jobs/${job}/figures/secret.json`, "../../health", "jobs/not-a-uuid", "cache/env"]) {
    assert.equal((await route.GET(request(endpoint), context(endpoint))).status, 404);
  }
  assert.equal(calls.length, 0);
});

test("Rubin configuration uploads stay bounded and preserve long object IDs", async () => {
  const calls = setup();
  const body = { mode: "search", targets: [{ object_id: "743582465276261182", host: "Reference" }] };
  assert.equal((await route.POST(request("jobs", "POST", body), context("jobs"))).status, 200);
  assert.equal(JSON.parse(calls[0].options.body).targets[0].object_id, "743582465276261182");
  assert.equal((await route.POST(request("jobs", "POST", { text: "x".repeat(128001) }), context("jobs"))).status, 413);
  assert.equal(calls.length, 1);
});

test("Rubin streams download headers without exposing upstream validation objects", async () => {
  setup();
  globalThis.fetch = async () => new Response("ZIP", { headers: { "Content-Type": "application/zip", "Content-Disposition": "attachment; filename=example.zip" } });
  const endpoint = `jobs/${job}/export`;
  const response = await route.GET(request(endpoint), context(endpoint));
  assert.equal(response.headers.get("Content-Disposition"), "attachment; filename=example.zip");
  assert.equal(await response.text(), "ZIP");
  globalThis.fetch = async () => Response.json({ detail: [{ input: "private-value" }] }, { status: 422 });
  const failed = await route.POST(request("jobs", "POST", {}), context("jobs"));
  assert.equal(failed.status, 422);
  assert.doesNotMatch(await failed.text(), /private-value/);
});
