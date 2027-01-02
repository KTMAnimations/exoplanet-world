import test from "node:test";
import { inputExpiryLabel } from "../src/lib/observation-inputs.ts";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { mkdtemp, mkdir, writeFile, readFile, symlink, rm, open, rename } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as paths from "node:path";
import { Readable } from "node:stream";
import ts from "typescript";
import { removeSubmittedArchive } from "../src/lib/submitted-storage.ts";
import { supportUrl, SUPPORT_EMAIL } from "../src/lib/support.ts";
import * as reductionExecution from "../src/lib/reduction-execution.ts";
import * as aavsoReceipt from "../src/lib/aavso-receipt.ts";
import * as archiveProviders from "../src/lib/archive-providers.ts";
//compiled routes import real archive registry
const archiveRegistry = name => /^(?:@\/lib\/|\.\/)archive-providers(?:\.ts)?$/.test(name) ? archiveProviders : undefined;

test("support requests include the correct observation and stage without account data", () => {
  for (const stage of ["reduction", "submission"]) {
    const link = new URL(supportUrl("run-id?other=value", stage));
    assert.equal(link.protocol, "mailto:");
    assert.equal(link.pathname, SUPPORT_EMAIL);
    assert.equal(link.searchParams.get("subject"), `Exoplanet World ${stage} help`);
    assert.equal(link.searchParams.get("body"), `Please help with this ${stage}.\n\nObservation: https://exoplanet.world/observations/run-id%3Fother%3Dvalue\n\nWhat happened:\n`);
  }
});

function compile(path, mocks, globals = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  //pure shared code runs unmocked
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? archiveRegistry(name) ?? (name === "@/lib/aavso-receipt" ? aavsoReceipt : undefined), Response, Request, URL, ...globals });
  return exports;
}

test("package downloads verify ownership before refresh and stream one atomic file generation", async () => {
  const root = await mkdtemp(join(tmpdir(), "lco-package-download-"));
  const id = "observation";
  await mkdir(join(root, id));
  const old = Buffer.from("first complete package"), replacement = Buffer.from("a different complete replacement package");
  await writeFile(join(root, id, "submission.zip"), old);
  const refreshes = [];
  let owned = false, replaceAfterOpen = false;
  const route = compile("../src/app/api/jobs/[id]/artifacts/[...artifact]/route.ts", {
    "next/server": { NextResponse: { json: (body, options) => Response.json(body, options) } },
    "@/lib/session": { requireUser: async () => ({ id: "owner" }) },
    "@/lib/db": { query: async () => ({ rows: owned ? [{ artifacts: [{ path: "submission.zip" }, { path: "figure.pdf" }] }] : [] }) },
    "@/lib/worker": { workerAction: async (...args) => { refreshes.push(args); } },
    "node:path": paths, "node:stream": { Readable },
    "node:fs/promises": { open: async (...args) => {
      const file = await open(...args);
      if (replaceAfterOpen) {
        await writeFile(join(root, id, "replacement.zip"), replacement);
        await rename(join(root, id, "replacement.zip"), join(root, id, "submission.zip"));
      }
      return file;
    } },
  }, { process: { env: { EXOPLANET_WORLD_WORK_ROOT: root } } });
  const request = new Request("https://example.test/observations/observation");
  const context = { params: Promise.resolve({ id, artifact: ["submission.zip"] }) };
  try {
    assert.equal((await route.GET(request, context)).status, 404);
    assert.equal(refreshes.length, 0);
    owned = true; replaceAfterOpen = true;
    const response = await route.GET(request, context);
    assert.deepEqual(refreshes.map(row => [...row]), [[id, "package", "POST"]]);
    assert.equal(response.headers.get("Content-Length"), String(old.length));
    assert.equal(response.headers.get("Content-Type"), "application/zip");
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), old);
    assert.deepEqual(await readFile(join(root, id, "submission.zip")), replacement);
    replaceAfterOpen = false;
    await writeFile(join(root, id, "figure.pdf"), "%PDF-1.4\n");
    const pdf = await route.GET(request, { params: Promise.resolve({ id, artifact: ["figure.pdf"] }) });
    assert.equal(pdf.headers.get("Content-Type"), "application/pdf");
    await pdf.arrayBuffer();
    assert.equal(refreshes.length, 1);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("artifact misses before publication cannot be cached and the saved image becomes readable", async () => {
  const root = await mkdtemp(join(tmpdir(), "artifact-publication-"));
  const path = "output/FinalLightCurve_HAT-P-32 b.png";
  const context = { params: Promise.resolve({ id: "observation", artifact: path.split("/") }) };
  const request = new Request(`https://example.test/api/jobs/observation/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`);
  let published = false, signedIn = true;
  const route = compile("../src/app/api/jobs/[id]/artifacts/[...artifact]/route.ts", {
    "next/server": { NextResponse: { json: (body, options) => Response.json(body, options) } },
    "@/lib/session": { requireUser: async () => { if (!signedIn) throw new Response("Authentication required.", { status: 401 }); return { id: "owner" }; } },
    "@/lib/db": { query: async () => ({ rows: [{ artifacts: published ? [{ path }] : [] }] }) },
    "@/lib/worker": {}, "node:path": paths, "node:stream": { Readable }, "node:fs/promises": { open },
  }, { process: { env: { EXOPLANET_WORLD_WORK_ROOT: root } } });
  try {
    const missing = await route.GET(request, context);
    assert.equal(missing.status, 404);
    assert.equal(missing.headers.get("Cache-Control"), "private, no-store");
    published = true;
    const unavailable = await route.GET(request, context);
    assert.equal(unavailable.status, 500);
    assert.equal(unavailable.headers.get("Cache-Control"), "private, no-store");
    await mkdir(join(root, "observation/output"), { recursive: true });
    const png = Buffer.from("89504e470d0a1a0a", "hex");
    await writeFile(join(root, "observation", path), png);
    const saved = await route.GET(request, context);
    assert.equal(saved.status, 200);
    assert.equal(saved.headers.get("Content-Type"), "image/png");
    assert.equal(saved.headers.get("Cache-Control"), "private, no-store");
    assert.deepEqual(Buffer.from(await saved.arrayBuffer()), png);
    signedIn = false;
    const unauthenticated = await route.GET(request, context);
    assert.equal(unauthenticated.status, 401);
    assert.equal(unauthenticated.headers.get("Cache-Control"), "private, no-store");
  } finally { await rm(root, { recursive: true, force: true }); }
});

test("web-owned ZIP cleanup preserves reports, other jobs and symlink targets", async () => {
  const root = await mkdtemp(join(tmpdir(), "submitted-storage-"));
  const previous = process.env.EXOPLANET_WORLD_DATA_ROOT;
  process.env.EXOPLANET_WORLD_DATA_ROOT = root;
  const id = "00000000-0000-0000-0000-000000000001";
  const linkId = "00000000-0000-0000-0000-000000000002";
  try {
    await mkdir(join(root, id));
    await mkdir(join(root, "outside"));
    await writeFile(join(root, id, "input.zip"), "FITS archive");
    await writeFile(join(root, id, "input.txt"), "report");
    await writeFile(join(root, "outside", "input.zip"), "keep");
    await symlink(join(root, "outside"), join(root, linkId), "dir");
    await removeSubmittedArchive("../outside");
    await removeSubmittedArchive(linkId);
    assert.equal(await readFile(join(root, "outside", "input.zip"), "utf8"), "keep");
    await removeSubmittedArchive(id);
    await assert.rejects(readFile(join(root, id, "input.zip")), { code: "ENOENT" });
    assert.equal(await readFile(join(root, id, "input.txt"), "utf8"), "report");
    await removeSubmittedArchive(id); //retry after partial cleanup
  } finally {
    if (previous === undefined) delete process.env.EXOPLANET_WORLD_DATA_ROOT;
    else process.env.EXOPLANET_WORLD_DATA_ROOT = previous;
    await rm(root, { recursive: true, force: true });
  }
});

test("only a completed reduction with a confirmed AAVSO receipt releases FITS inputs", async () => {
  const released = [];
  const removed = [];
  const { cleanSubmittedInputs } = compile("../src/lib/aavso-submission-state.ts", {
    "server-only": {},
    "@/lib/submitted-storage": { removeSubmittedArchive: async id => { removed.push(id); } },
    "@/lib/worker": { releaseSubmittedInputs: async (...args) => { released.push(args); } },
  });
  const receiptUrl = "https://apps.aavso.org/exosite/g/123";
  for (const state of ["submitting", "uncertain", "failed", "removed"]) {
    await cleanSubmittedInputs({ id: "job", state: "succeeded", submission: { state, receiptUrl } });
  }
  await cleanSubmittedInputs({ id: "job", state: "running", submission: { state: "submitted", receiptUrl } });
  await cleanSubmittedInputs({ id: "job", state: "succeeded", submission: { state: "submitted", receiptUrl: "https://example.com" } });
  assert.equal(released.length, 0);
  assert.equal(removed.length, 0);
  await cleanSubmittedInputs({ id: "job", state: "succeeded", submission: { state: "submitted", receiptUrl } });
  assert.deepEqual(released, [["job", receiptUrl]]);
  assert.deepEqual(removed, ["job"]);
});

function route({ submission = null, result = { status: "submitted", message: "Accepted" }, insertFails = false, owned = true, lco = false, preparationError = null, cancelError = null, clock = Date, prior = [] } = {}) {
  const calls = [];
  const submissionRules = compile("../src/lib/jobs.ts", {}, { Date: clock });
  const job = { id: "job", state: "succeeded", quality: {}, telescope: "Cecilia", submission,
    artifacts: [{ kind: "report", path: "output/report.txt" }, { kind: "plot", path: "output/plot.png" }] };
  if (lco) Object.assign(job, { source_name: "LCO-WASP-39-2024-06-06.zip", telescope: "LCO OGG 2m0a" });
  const prepared = [];
  let sent = 0;
  let sentInput;
  let progress = null;
  const cancellations = [];
  const mocks = {
    "node:crypto": { randomUUID: () => "attempt-123" },
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: options.status ?? 200 }) } },
    "@/lib/session": { assertSameOrigin() {}, requireUser: async () => ({ id: "owner", observerCode: "REAL" }) },
    "@/lib/aavso-session": { aavsoSession: async () => "session" },
    "@/lib/jobs": { ...submissionRules, serializeJob: value => value,
      submissionAttemptExpired: value => value.expired ?? submissionRules.submissionAttemptExpired(value) },
    "@/lib/submission": { submissionProgress: async () => { if (progress instanceof Error) throw progress; return progress; }, cancelAavsoSubmission: async (...args) => { cancellations.push(args); if (cancelError) throw cancelError; return progress; }, submitAavso: async input => { sentInput = input; sent++; if (result instanceof Error) throw result; return result; } },
    "@/lib/submitted-storage": { removeSubmittedArchive: async () => {} },
    "@/lib/worker": { releaseSubmittedInputs: async () => {}, workerAction: async (...args) => { prepared.push(args); if (preparationError) throw preparationError; return { instrument: "lco" }; } },
    "@/lib/db": { query: async (sql, values) => {
      calls.push({ sql, values });
      if (sql.includes("AS receipt FROM jobs")) return { rows: prior };
      if (sql.includes("count(*)")) return { rows: [{ count: "0" }] };
      if (sql.includes("INSERT INTO submission_attempts") && insertFails) throw Error("Insert failed");
      if (sql.includes("jsonb_array_elements(artifacts)")) {
        assert.match(sql, /submission IS NOT DISTINCT FROM \$6::jsonb/);
        if (JSON.stringify(job.submission ?? null) !== JSON.stringify(JSON.parse(values[5]))) return { rows: [] };
      }
      if (sql.includes("UPDATE jobs SET submission")) job.submission = JSON.parse(values[2]);
      return { rows: owned ? [job] : [] };
    } },
  };
  mocks["@/lib/aavso-submission-state"] = compile("../src/lib/aavso-submission-state.ts", { ...mocks, "server-only": {} });
  const exports = compile("../src/app/api/jobs/[id]/submit/route.ts", mocks, { Date: clock });
  return { calls, job, prepared, cancellations, cancel: attemptId => exports.PATCH(new Request("https://example.test/api/jobs/job/submit", { method: "PATCH", body: JSON.stringify({ attemptId }) }), { params: Promise.resolve({ id: "job" }) }), sent: () => sent, input: () => sentInput, progress: value => { progress = value; }, get: () => exports.GET(new Request("https://example.test"), { params: Promise.resolve({ id: "job" }) }), post: (consent, check = false, reportSha256, retryOf) => exports.POST(new Request("https://example.test/api/jobs/job/submit", {
    method: "POST", body: JSON.stringify({ consent, check, reportSha256, retryOf }),
  }), { params: Promise.resolve({ id: "job" }) }) };
}

test("archive uploads check only the owner's confirmed reports for this target, date and telescope", async () => {
  const r = route({ prior: [
    { id: "original", receipt: "https://apps.aavso.org/exosite/g/22477" },
    { id: "foreign", receipt: "https://example.test/exosite/g/22478" },
  ] });
  Object.assign(r.job, { source_name: "NOIRLab-WASP-22.zip", telescope: "SOAR 4.1 m",
    observed_at: "2010-12-02T03:22:00Z", target: "WASP-22 b" });
  await r.post(true);
  const lookup = r.calls.find(call => call.sql.includes("AS receipt FROM jobs"));
  assert.match(lookup.sql, /user_id = \$1 AND id <> \$2/);
  assert.match(lookup.sql, /submission->>'state' = 'submitted'/);
  assert.deepEqual([...lookup.values], ["owner", "job", "2010-12-02", "SOAR 4.1 m", "wasp22b"]);
  assert.deepEqual({ ...r.input().priorReports }, { 22477: "original" });
});

test("a stale result tab returns to the current report before starting an AAVSO upload", async () => {
  const r = route();
  const digest = "b".repeat(64);
  r.job.artifacts[0].sha256 = digest;
  for (const viewed of [undefined, "a".repeat(64)]) {
    const response = await r.post(true, false, viewed);
    assert.equal(response.status, 409);
    assert.equal(response.body.reviewRequired, true);
    assert.equal(response.body.job.artifacts[0].sha256, digest);
    assert.equal(r.prepared.length, 0);
    assert.equal(r.sent(), 0);
  }
  assert.equal((await r.post(true, false, digest)).status, 200);
  assert.equal(r.sent(), 1);
  const claim = r.calls.find(call => call.sql.includes("jsonb_array_elements(artifacts)"));
  assert.equal(JSON.parse(claim.values[4]).sha256, digest);
});

test("submission requires consent and ownership before sending artifacts", async () => {
  for (const [options, consent, status] of [[{}, false, 400], [{ owned: false }, true, 404]]) {
    const r = route(options); assert.equal((await r.post(consent)).status, status); assert.equal(r.sent(), 0);
  }
});

test('cancellation requires ownership and the exact attempt and records the durable outcome', async () => {
  const pending = { state: 'submitting', attemptId: 'attempt', attemptedAt: new Date().toISOString() };
  for (const [options, attempt, expected] of [[{ owned: false }, 'attempt', 404], [{}, 'old', 409]]) {
    const r = route({ submission: pending, ...options });
    assert.equal((await r.cancel(attempt)).status, expected);
    assert.equal(r.cancellations.length, 0);
  }
  for (const checking of [false, true]) {
    const r = route({ submission: { ...pending, checking } });
    r.progress({ active: false, percent: 100, message: 'Cancelled', cancellable: false, attempt_id: 'attempt', result: { status: 'cancelled', message: 'Submission cancelled. No report was submitted.' } });
    const response = await r.cancel('attempt');
    assert.equal(response.status, 200);
    assert.deepEqual(r.cancellations, [['job', 'owner', 'attempt']]);
    assert.equal(response.body.job.submission.state, checking ? 'uncertain' : 'failed');
    assert.match(response.body.job.submission.message, /cancelled/);
  }
});

test('late cancellation preserves an accepted receipt or the active attempt after a service conflict', async () => {
  const accepted = { state: 'submitted', attemptId: 'attempt', receiptUrl: 'https://apps.aavso.org/exosite/g/123' };
  const done = route({ submission: accepted });
  assert.equal((await done.cancel('attempt')).body.job.submission, accepted);
  assert.equal(done.cancellations.length, 0);
  const pending = { state: 'submitting', attemptId: 'attempt', attemptedAt: new Date().toISOString() };
  const busy = route({ submission: pending, cancelError: new Response('The final AAVSO submit has started.', { status: 409 }) });
  assert.equal((await busy.cancel('attempt')).status, 409);
  assert.equal(busy.job.submission, pending);
  assert.equal(busy.calls.some(call => call.sql.includes('UPDATE')), false);
});
test("LCO submissions refresh original hardware metadata and use the same submission service", async () => {
  const r = route({ lco: true });
  assert.equal((await r.post(true)).status, 200);
  assert.deepEqual(r.prepared, [["job", "submission-files", "POST"], ["job", "observing-setup", "POST"]]);
  assert.equal(r.input().observatory, "Las Cumbres Observatory");
  assert.equal(r.input().telescope, "LCO OGG 2m0a");
  assert.equal(r.sent(), 1);
});
test("AAVSO receives the observatory of each archive's telescope", async () => {
  for (const [source_name, telescope, observatory] of [
    ["Liverpool-WASP-12-2020-12-21.zip", "Liverpool Telescope", "Liverpool Telescope"],
    ["ESO-WASP-18-2025-03-04.zip", "Io", "ESO SPECULOOS-South"],
    ["NOIRLab-WASP-18-2025-03-04.zip", "SOAR", "NOIRLab"],
    ["MicroObservatory-WASP-52-2026-10-17.zip", "Cecilia", "MicroObservatory"],
    ["night.zip", "Luke", "Table Mountain Facility"],
    ["night.zip", "Cecilia", "MicroObservatory"],
  ]) {
    const r = route();
    Object.assign(r.job, { source_name, telescope });
    assert.equal((await r.post(true)).status, 200);
    assert.equal(r.input().observatory, observatory, source_name);
    assert.equal(r.input().telescope, telescope);
    assert.deepEqual(r.prepared, [["job", "submission-files", "POST"]], "Only LCO refreshes its hardware record");
  }
});
test("an incompatible saved baseline is explained before an upload attempt starts", async () => {
  const reason = "Every measurement is on the same side of the exported model. Reduce the original frames again before submitting.";
  const r = route({ preparationError: new Response(reason, { status: 422 }) });
  const response = await r.post(true);
  assert.equal(response.status, 422);
  assert.equal(response.body.error, reason);
  assert.equal(r.sent(), 0);
  assert.equal(r.calls.some(call => call.sql.includes("INSERT INTO submission_attempts")), false);
});
test("LCO hardware failure never starts an upload, and receipt checks need no original frames", async () => {
  const r = route({ lco: true, preparationError: Error("Original unavailable") });
  assert.equal((await r.post(true)).status, 502);
  assert.equal(r.sent(), 0);
  assert.equal(r.calls.some(call => call.sql.includes("INSERT INTO submission_attempts")), false);
  const check = route({ lco: true, submission: { state: "uncertain" } });
  assert.equal((await check.post(false, true)).status, 200);
  assert.deepEqual(structuredClone(check.prepared), [["job", "submission-files", "POST", { receipt_check: true }]]);
  for (const opts of [{ owned: false }, { submission: { state: "submitted" } }]) {
    const blocked = route({ lco: true, ...opts });
    await blocked.post(true);
    assert.equal(blocked.prepared.length, 0);
  }
});

function filterRefitRoute({ owned = true, state = "succeeded", submission = { state: "failed" }, workerError = null } = {}) {
  const job = { id: "job", user_id: "owner", state, progress: 100, message: "Reduction complete", submission, artifacts: [{ path: "old-report" }] };
  const calls = [];
  const mocks = {
    "next/server": { NextResponse: { json: (body, options = {}) => ({ body, status: options.status ?? 200 }) } },
    "@/lib/session": { assertSameOrigin() {}, requireUser: async () => ({ id: "owner", observerCode: "TEST" }) },
    "@/lib/jobs": { serializeJob: value => value },
    "@/lib/worker": { workerAction: async (...args) => { calls.push(args); if (workerError) throw workerError; return args[2] === "GET" ? { required: true, revision: "a".repeat(64), bounds: [586, 592.2] } : { state: "queued", progress: 19, message: "Queued for filter refit" }; } },
    "@/lib/db": { query: async sql => {
      if (!owned) return { rows: [] };
      if (sql.includes("state='queued', progress=19")) job.state = "queued";
      if (sql.includes("state='succeeded', progress=100")) job.state = "succeeded";
      if (sql.includes("submission=NULL")) job.submission = null;
      return { rows: [job] };
    } },
  };
  const api = compile("../src/app/api/jobs/[id]/refit-filter/route.ts", mocks);
  const context = { params: Promise.resolve({ id: "job" }) };
  return { calls, job, get: () => api.GET(new Request("https://example.test"), context),
    post: (revision = "a".repeat(64)) => api.POST(new Request("https://example.test", { method: "POST", body: JSON.stringify({ revision, bounds: [1, 2] }) }), context) };
}

test("filter refit sends only the owned report revision and reuses the existing observation", async () => {
  const r = filterRefitRoute();
  assert.equal((await r.get()).body.required, true);
  assert.equal((await r.post()).status, 202);
  assert.equal(r.job.state, "queued");
  assert.equal(r.job.submission, null);
  assert.equal(r.job.artifacts[0].path, "old-report");
  assert.equal(r.calls[1][3].revision, "a".repeat(64));
  assert.equal(Object.hasOwn(r.calls[1][3], "bounds"), false);
});
test("filter refit cannot alter other accounts, unfinished results or AAVSO submissions", async () => {
  for (const options of [{ owned: false }, { state: "running" }, ...["submitted", "submitting", "uncertain"].map(state => ({ submission: { state } }))]) {
    const r = filterRefitRoute(options);
    assert.ok((await r.post()).status >= 400);
    assert.equal(r.calls.length, 0);
  }
  const stale = filterRefitRoute();
  assert.equal((await stale.post("invalid")).status, 422);
  assert.equal(stale.calls.length, 0);
});
test("a rejected filter refit keeps the old completed result while transport uncertainty remains recoverable", async () => {
  const rejected = filterRefitRoute({ workerError: new Response("Changed report", { status: 409 }) });
  assert.equal((await rejected.post()).status, 409);
  assert.equal(rejected.job.state, "succeeded");
  assert.equal(rejected.job.submission.state, "failed");
  const uncertain = filterRefitRoute({ workerError: Error("Connection ended") });
  assert.equal((await uncertain.post()).status, 502);
  assert.equal(uncertain.job.state, "queued");
});
test("a completed filter correction clears only the obsolete failed submission, once", async () => {
  const calls = [];
  const { refreshWorkerJob } = compile("../src/lib/job-status.ts", {
    "@/lib/worker": { getWorkerJob: async () => ({ state: "succeeded", message: "Filter refit complete", progress: 100 }) },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: [{}] }; } },
  });
  await refreshWorkerJob({ id: "job", state: "succeeded", message: "Reduction complete", updated_at: "before" });
  assert.equal(calls[0].values[12], true);
  assert.match(calls[0].sql, /submission->>'state'='failed'/);
  await refreshWorkerJob({ id: "job", state: "succeeded", message: "Filter refit complete", updated_at: "after" });
  assert.equal(calls[1].values[12], false);
});
test("submitted and unconfirmed observations cannot be uploaded again", async () => {
  for (const state of ["submitted", "uncertain", "submitting"]) {
    const r = route({ submission: { state } });
    assert.equal((await r.post(true)).status, 409); assert.equal(r.sent(), 0);
  }
});
test("failed setup remains retryable and final updates are bound to their attempt", async () => {
  const r = route({ result: { status: "setup_mismatch", message: "Site did not load" } });
  assert.equal((await r.post(true)).status, 409); assert.equal(r.job.submission.state, "failed");
  const update = r.calls.find(c => c.sql.includes("submission->>'attemptId' = $4"));
  assert.equal(update.values[3], "attempt-123");
});
test("a lost start acknowledgement follows the same attempt to its receipt", async () => {
  const r = route({ result: Error("Connection ended") });
  assert.equal((await r.post(true)).status, 202);
  assert.equal(r.job.submission.state, "submitting");
  assert.equal(r.job.submission.attemptId, "attempt-123");
  r.progress({ percent: 100, active: false, attempt_id: "attempt-123", result: {
    status: "submitted", message: "Exact match", receipt_url: "https://apps.aavso.org/exosite/g/18650" } });
  assert.equal((await r.get()).body.job.submission.state, "submitted");
  assert.equal(r.sent(), 1);
});

test("a missing service task recovers after admission time, while an outage preserves a live claim until expiry", async () => {
  const r = route({ result: null });
  await r.post(true);
  assert.equal((await r.get()).body.job.submission.state, "submitting");
  r.job.submission.attemptedAt = new Date(Date.now() - 95_000).toISOString();
  r.progress(new Error("Service unreachable"));
  const unavailable = (await r.get()).body;
  assert.equal(unavailable.progressUnavailable, true);
  assert.equal(unavailable.job.submission.state, "submitting");
  r.progress(null);
  assert.equal((await r.get()).body.job.submission.state, "uncertain");
  const expired = route({ submission: { state: "submitting", expired: true, attemptId: "old" } });
  expired.progress(new Error("Service unreachable"));
  assert.equal((await expired.get()).body.job.submission.state, "uncertain");
  assert.equal(r.sent(), 1);
});
test("failure recording an attempt releases its claim without implying an upload", async () => {
  const r = route({ insertFails: true });
  const response = await r.post(true);
  assert.equal(response.status, 502); assert.equal(r.sent(), 0); assert.equal(r.job.submission.state, "failed");
  assert.equal(response.body.error, "The submission could not start. Try again.");
});
test("expiry recovery compares the previous state instead of overwriting a receipt", async () => {
  const previous = { state: "submitting", expired: true, attemptedAt: "2026-10-06T00:00:00Z" };
  const r = route({ submission: previous }); await r.post(true);
  const update = r.calls.find(c => c.sql.includes("submission = $4::jsonb"));
  assert.equal(update.values[3], JSON.stringify(previous)); assert.equal(r.sent(), 0);
});

test("confirmed AAVSO removal preserves the reduction, receipt, attempt history and observation order", async () => {
  const previous = { state: "submitted", attemptedAt: "2026-10-01T00:00:00Z", submittedAt: "2026-10-01T00:00:10Z",
    receiptUrl: "https://apps.aavso.org/exosite/g/18929", attemptId: "old-attempt" };
  for (const present of [false, true, null]) {
    const calls = [];
    const job = { id: "job", state: "succeeded", submission: previous, artifacts: [{ path: "output/result.txt" }], updated_at: "unchanged" };
    const { reconcileAavsoSubmission } = compile("../src/lib/aavso-submission-state.ts", {
      "@/lib/submitted-storage": { removeSubmittedArchive: async () => {} },
    "@/lib/worker": { releaseSubmittedInputs: async () => {} },
      "server-only": {}, "@/lib/jobs": { submissionAttemptExpired: () => false },
      "@/lib/aavso-submission-presence": { aavsoSubmissionPresent: async (code, id) => { assert.equal(code, "RVBA"); assert.equal(id, "18929"); return present; } },
      "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: [{ ...job, submission: JSON.parse(values[2]) }] }; } },
    });
    const result = await reconcileAavsoSubmission(job, "owner", undefined, "RVBA");
    assert.equal(result.submission.state, present === false ? "removed" : "submitted");
    assert.equal(result.state, "succeeded");
    assert.equal(result.artifacts, job.artifacts);
    assert.equal(result.submission.receiptUrl, previous.receiptUrl);
    assert.equal(result.submission.attemptId, "old-attempt");
    assert.equal(calls.length, present === false ? 1 : 0);
    if (present === false) {
      assert.match(calls[0].sql, /user_id = \$2 AND submission = \$4/);
      assert.doesNotMatch(calls[0].sql, /updated_at|submission_attempts/);
      assert.equal(calls[0].values[3], JSON.stringify(previous));
    }
  }
});

test("AAVSO removal cannot overwrite a concurrent submission and skips new receipts", async () => {
  let checked = 0;
  const newer = { id: "job", submission: { state: "submitting", attemptId: "new" } };
  const { reconcileAavsoSubmission } = compile("../src/lib/aavso-submission-state.ts", {
    "server-only": {}, "@/lib/jobs": {},
    "@/lib/aavso-submission-presence": { aavsoSubmissionPresent: async () => { checked++; return false; } },
    "@/lib/db": { query: async sql => ({ rows: sql.startsWith("SELECT") ? [newer] : [] }) },
  });
  const job = { id: "job", submission: { state: "submitted", submittedAt: "2026-10-01T00:00:00Z", receiptUrl: "https://apps.aavso.org/exosite/g/18929/" } };
  assert.equal(await reconcileAavsoSubmission(job, "owner", undefined, "RVBA"), newer);
  job.submission.submittedAt = new Date().toISOString();
  assert.equal(await reconcileAavsoSubmission(job, "owner", undefined, "RVBA"), job);
  assert.equal(checked, 1);
});

test("deletion checks require a complete observer search and an absent archive, sharing account searches", async () => {
  for (const [records, archive, expected] of [[[], false, false], [[], true, true], [[], Error("502"), null],
    [Error("Incomplete pagination"), false, null], [[{ id: "18929" }], false, true]]) {
    let searches = 0, archiveChecks = 0;
    const { aavsoSubmissionPresent } = compile("../src/lib/aavso-submission-presence.ts", {
      "server-only": {},
      "./aavso-observations": { aavsoObservations: async () => { searches++; if (records instanceof Error) throw records; return records; } },
      "./aavso-archive": { recordExists: async () => { archiveChecks++; if (archive instanceof Error) throw archive; return archive; } },
    });
    const results = await Promise.all([aavsoSubmissionPresent("RVBA", "18929"), aavsoSubmissionPresent("rvba", "18929")]);
    assert.deepEqual(results, [expected, expected]);
    assert.equal(searches, 1);
    if (records instanceof Error || records.length) assert.equal(archiveChecks, 0);
  }
});

test("a reduction removed from AAVSO can be submitted again", async () => {
  const r = route({ submission: { state: "removed", receiptUrl: "https://apps.aavso.org/exosite/g/18929/" } });
  assert.equal((await r.post(true)).status, 200);
  assert.equal(r.sent(), 1);
  assert.match(r.calls.find(call => call.sql.includes("state = 'succeeded'") && call.sql.includes("SET submission")).sql, /'removed'/);
});

function transport(response) {
  return compile("../src/lib/submission.ts", { "server-only": {} }, {
    process: { env: { EXOPLANET_WORLD_SUBMISSION_TOKEN: "test-token" } },
    AbortSignal, fetch: async () => response,
  }).submitAavso({ jobId: "job", ownerId: "owner", browserSession: "session", observerCode: "REAL",
    telescope: "Cecilia", observatory: "MicroObservatory", reportPath: "report.txt", imagePaths: ["plot.png"] });
}
test("busy service and request-validation rejection are safe to retry", async () => {
  for (const status of [429, 422]) {
    assert.equal((await transport(new Response("{}", { status }))).status, "rejected");
  }
});
test("unrecognized service results cannot make an upload retryable", async () => {
  await assert.rejects(transport(new Response(JSON.stringify({ status: "unknown", message: "Bad response" }))));
});

test('cancellation transport confirms the exact finished attempt before returning success', async () => {
  const completed = { attempt_id: 'attempt', active: false, percent: 100, message: 'Cancelled', result: { status: 'cancelled', message: 'Submission cancelled.' } };
  const calls = [];
  let result = completed;
  const api = compile('../src/lib/submission.ts', { 'server-only': {} }, {
    process: { env: { EXOPLANET_WORLD_SUBMISSION_TOKEN: 'token' } }, AbortSignal,
    fetch: async (url, options) => { calls.push({ url, body: JSON.parse(options.body), authorization: options.headers.Authorization }); return Response.json(result); },
  });
  assert.equal((await api.cancelAavsoSubmission('job', 'owner', 'attempt')).result.status, 'cancelled');
  assert.deepEqual(calls[0], { url: 'http://127.0.0.1:8002/submissions/job/cancel', body: { owner_id: 'owner', attempt_id: 'attempt' }, authorization: 'Bearer token' });
  for (const invalid of [{ ...completed, active: true }, { ...completed, attempt_id: 'old' }, { ...completed, result: null }]) {
    result = invalid;
    await assert.rejects(api.cancelAavsoSubmission('job', 'owner', 'attempt'));
  }
});

function dashboard(initial, fetcher, windowMocks = {}) {
  const text = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const names = [...text.slice(0, text.indexOf('function NavItem')).matchAll(/const \[(\w+),[^\]]+\] = useState/g)].map(match => match[1]);
  const states = { ...initial };
  if (states.submissionOpen === true) states.submissionOpen = initial.activeJob.id;
  states.jobs ??= initial.activeJob ? [initial.activeJob] : [];
  let pathname = initial.pathname ?? (initial.activeJob ? `/observations/${initial.activeJob.id}` : '/observations');
  const location = { hash: '', get pathname() { return pathname; } };
  const navigate = href => {
    const url = new URL(href, 'https://example.test');
    pathname = url.pathname;
    windowMocks.onNavigate?.(href);
    location.hash = url.hash;
  };
  const router = { push: navigate, replace: navigate };
  Object.defineProperties(states, {
    activeJob: { get: () => states.jobs.find(job => job.id === pathname.split('/')[2]) ?? null },
    view: { get: () => pathname === '/settings' ? 'settings' : pathname === '/gallery' ? 'gallery' : pathname.startsWith('/observations/') ? 'workbench' : 'observations' },
  });
  let index = 0;
  let refIndex = 0;
  let callbackIndex = 0;
  let memoIndex = 0;
  let effects = [];
  const refs = [], callbacks = [], memos = [], previousEffects = [];
  const setters = {};
  const timers=[];
  const jsx = (type, props) => ({ type, props });
  const api = compile('../src/lib/api-response.ts', {}, { Error });
  const exports = {};
  const source = ts.transpileModule(text, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  const mocks = {
    react: {
      createContext: () => ({ Provider: 'DashboardPages' }),
      useContext: () => null,
      useState: value => {
        const name = names[index++];
        if (!(name in states)) states[name] = typeof value === 'function' ? value() : value;
        //stable across renders like react setters
        setters[name] ??= next => { states[name] = typeof next === 'function' ? next(states[name]) : next; };
        return [states[name], setters[name]];
      },
      useRef: current => refs[refIndex++] ?? (refs[refIndex - 1] = { current }),
      useEffect: (callback, dependencies) => { effects.push({ callback, dependencies }); },
      useLayoutEffect() {},
      useCallback: (callback, dependencies) => {
        const index = callbackIndex++;
        const previous = callbacks[index];
        if (previous && dependencies.every((value, i) => Object.is(value, previous.dependencies[i]))) return previous.callback;
        callbacks[index] = { callback, dependencies };
        return callback;
      },
      useMemo: (callback, dependencies) => {
        const index = memoIndex++;
        const previous = memos[index];
        if (previous && dependencies.every((value, i) => Object.is(value, previous.dependencies[i]))) return previous.value;
        const value = callback();
        memos[index] = { value, dependencies };
        return value;
      },
    },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'next/link': { default: 'a' },
    'next/dynamic': { default: () => 'LazyComponent' },
    './listing-preloads-context': { ListingPreloadsContext: { Provider: 'ListingPreloads' } },
    '@/lib/listing-preloads': compile('../src/lib/listing-preloads.ts', {}, { fetch: fetcher }),
    'next/navigation': { useRouter: () => router, usePathname: () => pathname, useParams: () => ({ id: pathname.startsWith('/observations/') && pathname !== '/observations/new' ? pathname.split('/')[2] : undefined }) },
    '@/lib/activity-client': { track: () => {}, followJob: () => {}, stopFollowing: () => {} },
    '@/lib/in-place-navigation': { navigateInPlace: () => false, pushInPlace: navigate, replaceInPlace: navigate },
    '@/components/latest-frame': { LatestFrame: 'LatestFrame', latestFrameIndex: () => null },
    '@/lib/api-response': api,
    '@/lib/aavso-poll': compile('../src/lib/aavso-poll.ts', { '@/lib/api-response': api }, {
      performance: windowMocks.performance ?? performance, fetch: fetcher, AbortSignal, TypeError,
      setTimeout: (callback, delay) => timers.push({ callback, delay }),
    }),
    '@/lib/local-compute-budget': { setForegroundComputation: windowMocks.setForegroundComputation ?? (() => {}) },
    '@/lib/jobs': { ...compile('../src/lib/jobs.ts', {}, { Date }), jobStatusLabel: job => job.state },
    '@/lib/observation-inputs': { inputExpiryLabel },
    '@/components/execution-choice': { ExecutionChoice: 'ExecutionChoice' },
    '@/components/submit-all': { SubmitAll: 'SubmitAll' },
    '@/components/auto-queue': { AutoPickRows: 'AutoPickRows', AutoModeSwitch: 'AutoModeSwitch', useAutoRetrying: () => windowMocks.autoRetrying ?? new Set(), useAutoOpening: () => windowMocks.autoOpening ?? new Set(), useAutoBad: () => windowMocks.autoBad ?? new Map(), AutoHost: 'AutoHost', AutoModeSettings: 'AutoModeSettings', AutoQueueRow: 'AutoQueueRow', AutoQueueRunner: 'AutoQueueRunner', AutoQueueStatus: 'AutoQueueStatus',
      useAutoDriving: id => windowMocks.autoDriving === id ? 'user' : null },
    '@/lib/auto-queue': compile('../src/lib/auto-queue.ts', {
      './auto-outcome.ts': compile('../src/lib/auto-outcome.ts', { './api-response.ts': api }), './api-response.ts': api,
    }, { Date }),
    '@/lib/auto-outcome': compile('../src/lib/auto-outcome.ts', { './api-response.ts': api }),
    '@/lib/auto-mode': { useAutoImports: () => ({ items: [], change() {} }), useAutoMode: () => ({ enabled: Boolean(windowMocks.autoMode), setEnabled() {} }),
      useAutoQueue: () => ({ items: windowMocks.autoQueue ?? [], change: update => { windowMocks.autoQueue = update(windowMocks.autoQueue ?? []); } }),
      useAutoStage: () => windowMocks.autoStage ?? null, useAutoLane: id => windowMocks.autoStage?.lanes.find(lane => lane.id === id) ?? null, releaseAutoItem: (...released) => windowMocks.releaseAutoItem?.(...released),
      useAutoPicks: () => windowMocks.autoPicks ?? { find() {}, job() {}, queued: () => false, add() {}, remove() {} }, reportAutoReview: (...reported) => windowMocks.reportAutoReview?.(...reported),
      setSiteUpdating: value => windowMocks.setSiteUpdating?.(value) },
    '@/components/account-name': { AccountNameForm: 'AccountNameForm' },
    '@/components/result-plot': { ResultPlot: 'ResultPlot' },
    '@/components/result-caution': { ResultCaution: 'ResultCaution' },
    '@/components/observation-inputs': { useObservationInputs: () => windowMocks.inputs ?? ({ checking: false }), ObservationInputRecovery: 'ObservationInputRecovery' },
    '@/components/browser-observation-workspace': { useBrowserWorkspace: () => ({ preparation: {}, prepare: windowMocks.prepareBrowser ?? (async () => {}), jobs: windowMocks.browserJobs ?? [], workspace: windowMocks.workspace ?? null, error: '', cancelOpening: windowMocks.cancelOpening ?? (async () => windowMocks.workspace ?? null), open: windowMocks.openBrowser ?? (async () => {}), cancelPrefetch: async () => {}, discard: windowMocks.discardBrowser ?? (async () => true), stop: windowMocks.stopBrowser ?? (async () => null) }), BrowserObservationWorkspace: 'BrowserObservationWorkspace' },
    '@/lib/observation-review-draft': { clearObservationDrafts: () => {} },
    '@/lib/gallery': windowMocks.gallery ?? { publicGraphs: () => [] },
    '@/lib/fit-snr': compile('../src/lib/fit-snr.ts', {}),
    '@/lib/aavso-observations': compile('../src/lib/aavso-observations.ts', {}, { URLSearchParams }),
    '@/lib/reduction-execution': reductionExecution,
    '@/lib/browser-archive-limit': { checkBrowserArchive: windowMocks.checkBrowserArchive ?? (async () => 'fits') },
    '../../services/browser_runner/client': { stageBrowserUpload: windowMocks.stageBrowserUpload, releaseSubmittedOriginals: async () => {} },
  };
  vm.runInNewContext(source + '\nexports.index = ObservationsIndex; exports.settings = Settings; exports.result = ResultStep; exports.artifacts = ArtifactList; exports.workbench = Workbench; exports.stage = ObservationStage;', {
    exports, require: name => mocks[name] ?? archiveRegistry(name) ?? {}, Error, AbortSignal, AbortController, URL, URLSearchParams, XMLHttpRequest: windowMocks.XMLHttpRequest, fetch: fetcher, setTimeout:(callback,delay)=>{timers.push({callback,delay});return timers.length;},
    window: { location, addEventListener() {}, removeEventListener() {}, setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {}, ...windowMocks },
  });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
  const render = () => { index = refIndex = callbackIndex = memoIndex = 0; effects = []; return nodes(exports.TransitDashboard({ children: null })); };
  const flushEffects = () => effects.forEach((effect, index) => {
    const previous = previousEffects[index];
    if (previous && effect.dependencies?.every((value, i) => Object.is(value, previous.dependencies?.[i]))) return;
    previous?.cleanup?.();
    previousEffects[index] = { ...effect, cleanup: effect.callback() };
  });
  return { states, render, flushEffects, nodes, exports, navigate, pathname: () => pathname, advanceTimer:()=>{
    const timer = timers.shift();
    timer?.callback();
    return timer?.delay;
  } };
}

test('saved result plots and downloads replace image URLs from before account publication', () => {
  const d = dashboard({}, async () => Response.json({}));
  const job = { id: 'observation', state: 'succeeded', sourceName: 'frames.zip', updatedAt: '2026-10-22T07:00:00Z',
    artifacts: [{ kind: 'plot', path: 'output/FinalLightCurve_HAT-P-32 b.png' }, { kind: 'package', path: 'submission.zip' }] };
  const plotUrl = current => d.nodes(d.exports.result({ job: current })).find(node => node.type === 'ResultPlot').props.url;
  const before = new URL(plotUrl(job), 'https://example.test');
  const saved = { ...job, updatedAt: '2026-10-22T07:01:00Z' };
  const after = new URL(plotUrl(saved), 'https://example.test');
  assert.equal(before.pathname, after.pathname);
  assert.notEqual(before.href, after.href);
  assert.equal(after.searchParams.get('v'), saved.updatedAt);
  const links = d.nodes(d.exports.artifacts({ job: saved })).filter(node => node.type === 'a');
  assert.equal(links.length, 2);
  assert.ok(links.every(link => new URL(link.props.href, 'https://example.test').searchParams.get('v') === saved.updatedAt));
});

test('a refresh that returns the list the page already holds leaves the page alone', async () => {
  const callbacks = new Map(), requests = [], updating = [];
  const job = { id: 'job', state: 'succeeded', sourceName: 'frames.zip', artifacts: [], submission: { state: 'submitted' } };
  const listed = { ...job, message: 'first' };
  const d = dashboard({ loading: false, activeJob: job, user: { id: 'owner' } }, async url => {
    requests.push(url);
    return Response.json((url === '/api/jobs' || url === '/api/jobs?snapshot=1') ? { jobs: [listed] } : { contributions: [] });
  }, { setInterval: (callback, delay) => { callbacks.set(delay, callback); return delay; }, clearInterval() {}, addEventListener() {}, removeEventListener() {},
    setSiteUpdating: value => updating.push(value) });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  //each render lets page see its list
  const settle = async () => { await flush(); await flush(); d.render(); d.flushEffects(); await flush(); await flush(); };
  d.render(); d.flushEffects(); await flush();
  d.states.jobs = [job]; d.render();
  callbacks.get(30_000)(); await settle();
  const applied = d.states.jobs;
  assert.equal(applied[0].message, 'first');
  const asked = requests.filter(url => url === '/api/jobs').length;
  callbacks.get(30_000)(); await settle();
  assert.ok(requests.filter(url => url === '/api/jobs').length > asked, 'The list is still asked for');
  assert.equal(d.states.jobs, applied, 'The same list does not replace the page state');
  //list says if deployment waits for work
  assert.equal(updating.at(-1), false);
});

test('submitted observations refresh on the 30-second timer and returning to the tab', async () => {
  const callbacks = new Map(), listeners = new Map(), requests = [];
  const job = { id: 'job', state: 'succeeded', sourceName: 'frames.zip', artifacts: [], submission: { state: 'submitted' } };
  const removed = { ...job, submission: { state: 'removed', message: 'Removed from AAVSO. Your reduction and downloads are still saved.' } };
  const d = dashboard({ loading: false, activeJob: job, user: { id: 'owner' } }, async url => {
    requests.push(url);
    return Response.json((url === '/api/jobs' || url === '/api/jobs?snapshot=1') ? { jobs: [removed] } : { contributions: [] });
  }, {
    setInterval: (callback, delay) => { callbacks.set(delay, callback); return delay; }, clearInterval() {},
    addEventListener: (name, callback) => listeners.set(name, callback), removeEventListener() {},
  });
  d.render();
  const flush = () => new Promise(resolve => setImmediate(resolve));
  d.flushEffects();
  //initial requests are independent of periodic check
  await flush();
  d.states.jobs = [job];
  d.render();
  callbacks.get(30_000)();
  await flush();
  assert.equal(d.states.jobs[0].submission.state, 'removed');
  assert.ok(requests.includes('/api/gallery?view=cards'));
  const resultNodes = d.nodes(d.exports.result({ job: removed, connected: true, checkingSubmission: false }));
  assert.equal(resultNodes.find(node => node.props.className === 'primary-button result-submit').props.disabled, false);
  assert.equal(resultNodes.some(node => node.props.children === 'View AAVSO record'), false);
  assert.equal(typeof listeners.get('focus'), 'function');
});

test('one Submit click reuses the AAVSO connection and sends the report without another confirmation',async()=>{
  const job={id:'job',state:'succeeded',target:'TrES-3 b',artifacts:[{kind:'report'},{kind:'plot'}]};
  let now=0;
  const requests=[];let release;
  const d=dashboard({loading:false,activeJob:job,user:{id:'owner',observerCode:'REAL'}},async(url,options)=>{
    requests.push({url,method:options?.method??'GET',body:options?.body&&JSON.parse(options.body)});
    if(url.endsWith('/submit')) return Response.json({job:{...job,submission:{state:'submitting'}}},{status:202});
    if(requests.length===1)return new Promise(resolve=>{release=()=>resolve(Response.json({state:'connecting',percent:65,message:'Reading your observer code in 6s'}));});
    return Response.json({state:'connected',connected:true});
  }, {performance:{now:()=>now}});
  const workbench=d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench;
  const flow=workbench.props.onSubmit(job);
  assert.equal(d.states.submissionOpen,'job');assert.equal(d.states.submissionPreparation,'connecting');
  assert.ok(d.render().some(node=>node.type?.name==='Modal'));
  await workbench.props.onSubmit(job);
  assert.equal(requests.length,1,'A second click cannot start another request');
  now=750;
  release();await new Promise(resolve=>setImmediate(resolve));
  assert.match(d.states.submissionProgress.message,/Reading your observer code in 6s/);
  assert.equal(d.states.toast,'');assert.equal(requests.some(request=>request.method==='POST'),false);
  assert.equal(d.advanceTimer(),450,'a 750 ms status read leaves 450 ms in the sign-in interval');
  await flow;
  assert.equal(d.states.submissionPreparation,'idle');assert.equal(d.states.submissionOpen,'job');
  assert.equal(d.states.submissionBusy,true);
  assert.equal(requests.filter(request=>request.method==='POST').length,1);
  assert.equal(requests.find(request=>request.method==='POST').body.consent,true);
  assert.equal(d.render().some(node=>node.type==='input'&&node.props.type==='checkbox'),false);
});

test('opening a finished result warms only its session and Submit joins the in-flight lookup', async () => {
  const job = {id:'job',state:'succeeded',artifacts:[{kind:'report'},{kind:'plot'}]};
  const user = {id:'owner',observerCode:'REAL'};
  const requested = [];
  let finish;
  const d = dashboard({loading:false,activeJob:job,user}, async (url, options) => {
    if (url.startsWith('/api/aavso/connection') || url.endsWith('/submit')) requested.push([url,options?.method ?? 'GET']);
    if (url.endsWith('?preload=1')) return new Promise(resolve => { finish=resolve; });
    if (url.endsWith('/submit')) return Response.json({job:{...job, submission:{state:'submitting'}}},{status:202});
    if (url === '/api/auth/session') return Response.json({user});
    if (url.startsWith('/api/jobs?') || url === '/api/jobs') return Response.json({jobs:[job]});
    return Response.json({job,contributions:[],checks:{}});
  });
  const workbench=d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench;
  d.flushEffects();
  assert.deepEqual(requested,[['/api/aavso/connection?preload=1','GET']]);
  const submitting=workbench.props.onSubmit(job);
  await new Promise(setImmediate);
  assert.equal(requested.length,1);
  finish(Response.json({connected:true,observerCode:'REAL'})); await submitting;
  assert.deepEqual(requested,[['/api/aavso/connection?preload=1','GET'],['/api/jobs/job/submit','POST']]);
});

test('the speculative AAVSO check never starts a login or updates the saved profile', async () => {
  for (const [session, available] of [[null,false],['saved',false],['saved',true]]) {
    const calls = [];
    const route = compile('../src/app/api/aavso/connection/route.ts',{
      'next/server':{NextResponse:Response}, '@/lib/session':{requireUser:async()=>({id:'owner',observerCode:'REAL'})},
      '@/lib/aavso-session':{aavsoSession:async()=>session,connectionRouteError:err=>{throw err;}},
      '@/lib/db':{query:()=>assert.fail('speculation changed the account')},
      '@/lib/submission':{aavsoConnectionRequest:async path=>{
        calls.push(path);
        if (!available) throw new Response('Expired',{status:428});
        return Response.json({connected:true,state:'connected',profile:{observerCode:'REAL'}});
      }},
    });
    const response=await route.GET(new Request('https://example.test/api/aavso/connection?preload=1'));
    assert.equal((await response.json()).connected,available);
    assert.deepEqual(calls,session ? ['/saved?owner_id=owner&preload=true'] : []);
  }
});

test('missing sessions and verification open sign-in without retrying or sending the report', async () => {
  const job={id:'job',state:'succeeded',artifacts:[{kind:'report'},{kind:'plot'}]};
  for (const [state,status] of [['verification',200],['disconnected',200],['failed',200],[undefined,428]]) {
    const requests=[];
    const d=dashboard({loading:false,activeJob:job,user:{id:'owner',observerCode:'REAL'}},async(url,options)=>{
      requests.push([url,options?.method??'GET']);
      return Response.json({state,connected:false},{status});
    });
    await d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
    assert.equal(d.states.connectOpen,true);
    assert.equal(d.states.submissionOpen,null);
    assert.deepEqual(requests,[['/api/aavso/connection','GET']]);
  }
});

test('closing submission preparation cancels its read and ignores the late connection result',async()=>{
  const job={id:'job',state:'succeeded',artifacts:[{kind:'report'},{kind:'plot'}]};let release,signal;
  const d=dashboard({loading:false,activeJob:job,user:{id:'owner',observerCode:'REAL'}},async(_url,options)=>{
    signal=options.signal;return new Promise(resolve=>{release=()=>resolve(Response.json({state:'connected',connected:true}));});
  });
  const flow=d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
  d.render().find(node=>node.type==='button'&&node.props.children==='Cancel').props.onClick();
  assert.ok(signal.aborted);release();await flow;
  assert.equal(d.states.submissionOpen,null);assert.equal(d.states.submissionPreparation,'idle');
});

test('Cancel remains clickable during equipment preparation and stops the exact background attempt', async () => {
  const job = { id: 'job', state: 'succeeded', target: 'WASP-52 b', artifacts: [], submission: { state: 'submitting', attemptId: 'attempt' } };
  const cancelled = { ...job, submission: { state: 'failed', attemptId: 'attempt', message: 'Submission cancelled. No report was submitted.' } };
  const calls = [];
  const d = dashboard({ loading: false, activeJob: job, submissionOpen: 'job', submissionBusy: true, submissionProgress: { percent: 25, active: true, cancellable: true, attempt_id: 'attempt', message: 'Preparing observing site and equipment' } }, async (url, options) => {
    calls.push({ url, method: options.method, body: JSON.parse(options.body) });
    return Response.json({ job: cancelled, progress: { active: false, percent: 100, cancellable: false, message: cancelled.submission.message } });
  });
  const button = d.render().find(node => node.type === 'button' && node.props.children === 'Cancel');
  assert.equal(button.props.disabled, false);
  button.props.onClick();
  assert.equal(d.render().find(node => node.type === 'button' && node.props.children === 'Cancelling…').props.disabled, true);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, [{ url: '/api/jobs/job/submit', method: 'PATCH', body: { attemptId: 'attempt' } }]);
  assert.equal(d.states.submissionBusy, false);
  assert.equal(d.states.submissionOpen, null);
  assert.match(d.states.toast, /cancelled/);
});

test('submission progress shows completed work from the service and the current file count', () => {
  const job = { id: 'job', state: 'succeeded', artifacts: [], submission: { state: 'submitting' } };
  const completed = ['Opened the AAVSO session', 'Verified observing site: MicroObservatory'];
  const message = 'Attaching images · 1 of 4 files attached';
  const d = dashboard({ loading: false, activeJob: job, submissionOpen: 'job', submissionBusy: true,
    submissionProgress: { percent: 82, active: true, completed, message } }, async () => Response.json({}));
  const view = d.render();
  const list = view.find(node => node.props['aria-label'] === 'Completed submission steps');
  assert.deepEqual(Array.from(list.props.children, row => row.props.children[1]), completed);
  assert.ok(view.some(node => node.props.role === 'status' && node.props.children[1] === message));
});

test('a closed submission dialog reopens the same attempt without cancelling or sending another report', async () => {
  const job = { id: 'job', state: 'succeeded', sourceName: 'frames.zip', artifacts: [], submission: { state: 'submitting', attemptId: 'attempt' } };
  const calls = [];
  const d = dashboard({ loading: false, activeJob: job, submissionOpen: 'job', submissionBusy: true, submissionProgress: { percent: 88, active: true, cancellable: false, message: 'Waiting for receipt' } }, async (...args) => { calls.push(args); throw Error('Reopening must not send a request'); });
  const button = d.render().find(node => node.type === 'button' && node.props.children === 'Close');
  assert.equal(button.props.disabled, false);
  button.props.onClick();
  assert.equal(d.states.submissionOpen, null);
  assert.equal(d.states.submissionBusy, true);
  assert.equal(d.states.jobs[0].submission.state, 'submitting');
  const onSubmit = d.render().find(node => node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit;
  const result = d.nodes(d.exports.result({ job, connected: false, checkingSubmission: true,
    onSubmit: () => onSubmit(job), onConnect: () => { throw Error('Viewing an existing attempt needs no new login'); } }));
  const reopen = result.find(node => node.props.className === 'primary-button result-submit');
  assert.equal(reopen.props.disabled, false);
  assert.ok(reopen.props.children.includes('View submission progress'));
  await reopen.props.onClick();
  assert.equal(d.states.submissionOpen, 'job');
  assert.equal(d.states.submissionBusy, true);
  assert.equal(d.states.submissionProgress.percent, 88);
  assert.equal(d.states.jobs[0].submission.attemptId, 'attempt');
  assert.equal(calls.length, 0);
});

test('a saved pending receipt check can reopen before polling resumes without another check or upload', async () => {
  const job = { id: 'job', state: 'succeeded', sourceName: 'frames.zip', artifacts: [], submission: { state: 'submitting', checking: true, attemptId: 'saved-attempt' } };
  const calls = [];
  const d = dashboard({ loading: false, activeJob: job, submissionBusy: false }, async (...args) => { calls.push(args); throw Error('Viewing a saved check must not resend it'); });
  const onSubmit = d.render().find(node => node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit;
  const result = d.nodes(d.exports.result({ job, connected: true, checkingSubmission: false, onSubmit: () => onSubmit(job) }));
  const reopen = result.find(node => node.props.className === 'primary-button result-submit');
  assert.equal(reopen.props.disabled, false);
  assert.ok(reopen.props.children.includes('View AAVSO check'));
  await reopen.props.onClick();
  assert.equal(d.states.submissionOpen, 'job');
  assert.equal(d.states.jobs[0].submission.attemptId, 'saved-attempt');
  assert.equal(calls.length, 0);
});

test('an acknowledged upload closes its dialog once and a receipt from the account wins over a late progress poll', async () => {
  const job = { id: 'job', state: 'succeeded', sourceName: 'frames.zip', artifacts: [],
    submission: { state: 'submitting', attemptId: 'attempt', message: 'Submitting' } };
  const confirmed = { ...job, submission: { ...job.submission, state: 'submitted', receiptUrl: 'https://apps.aavso.org/exosite/g/19968' } };
  const user = { id: 'owner', observerCode: 'REAL' };
  const timers = new Map(), calls = [];
  const revisions = [];
  let acknowledged = false, attempt = 'attempt', release, accountJob = job;
  const response = () => Response.json({ job, progress: { active: true, percent: 92, attempt_id: attempt, revision: 17,
    upload_acknowledged: acknowledged, message: 'Checking AAVSO report' } });
  const d = dashboard({ pathname: '/observations/job' }, async (url, options) => {
    calls.push(options?.method ?? 'GET');
    if (url === '/api/auth/session') return Response.json({ user });
    if (url === '/api/jobs' || url === '/api/jobs?snapshot=1') return Response.json({ jobs: [accountJob] });
    if (url.endsWith('/submit')) {
      revisions.push(options?.headers?.['x-progress-revision']);
      return new Promise(resolve => { release = () => resolve(response()); });
    }
    if (url === '/api/gallery?view=cards') return Response.json({ contributions: [] });
    return Response.json({ job: accountJob });
  }, { setInterval(callback, delay) { timers.set(delay, callback); return delay; }, clearInterval(delay) { timers.delete(delay); } });
  const tick = async () => { d.render(); d.flushEffects(); await new Promise(setImmediate); };
  const workbench = () => d.render().find(node => node.props?.value?.pages?.workbench).props.value.pages.workbench.props;
  await tick(); await tick();
  await workbench().onSubmit(job);
  release(); await tick();
  assert.equal(d.states.submissionOpen, 'job', 'Sending the files still shows progress');
  acknowledged = true;
  attempt = 'previous-attempt';
  const poll = () => timers.get(1200)();
  const stale = poll(); release(); await stale;
  assert.deepEqual(revisions.slice(0, 2), [undefined, '17'], 'Only a repeat read waits for a new progress revision');
  assert.equal(d.states.submissionOpen, 'job', 'A stale acknowledgment cannot dismiss the current upload');
  attempt = 'attempt';
  const accepted = poll(); release(); await accepted;
  assert.equal(d.states.submissionOpen, null);
  assert.match(workbench().job.submission.message, /accepted the upload.*receipt/i);
  assert.equal(workbench().job.submission.receiptUrl, undefined);
  await workbench().onSubmit(job);
  const checking = poll(); release(); await checking;
  assert.equal(d.states.submissionOpen, 'job', 'An explicitly reopened receipt check stays visible');
  const late = poll();
  accountJob = confirmed;
  d.states.jobs = [accountJob];
  await tick();
  assert.equal(d.states.submissionBusy, false);
  assert.equal(d.states.submissionOpen, null);
  release(); await late; await tick();
  assert.equal(workbench().job.submission.receiptUrl, confirmed.submission.receiptUrl);
  assert.equal(workbench().job.submission.state, 'submitted');
  assert.ok(calls.every(method => method === 'GET'));
});

test('submission preparation can reopen before its POST returns and stays scoped to that observation', async () => {
  for (const checking of [false, true]) {
    const job = { id: 'job', state: 'succeeded', sourceName: 'frames.zip', artifacts: [{ kind: 'report', path: 'output/report.txt' }, { kind: 'plot', path: 'output/plot.png' }],
      submission: checking ? { state: 'uncertain' } : null };
    const calls = []; let release;
    const d = dashboard({ loading: false, activeJob: job, user: { id: 'owner', observerCode: 'REAL' } }, async (url, options) => {
      calls.push({ url, method: options?.method ?? 'GET' });
      if (url.endsWith('/submit')) return new Promise(resolve => { release = () => resolve(Response.json({ job: { ...job, submission: { state: 'submitting', checking } } }, { status: 202 })); });
      return Response.json({ connected: true });
    });
    const workbench = () => d.render().find(node => node.props?.value?.pages?.workbench).props.value.pages.workbench.props;
    const flow = checking ? workbench().onCheckSubmission() : workbench().onSubmit(job);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(d.states.submissionBusy, true);
    d.render().find(node => node.type === 'button' && node.props.children === 'Close').props.onClick();
    assert.equal(d.states.submissionOpen, null);
    const props = workbench();
    const result = current => d.nodes(d.exports.result({ job: current, connected: true,
      checkingSubmission: props.checkingSubmission, submissionJobId: props.submissionJobId, onSubmit: () => props.onSubmit(current) }));
    const reopen = result(job).find(node => node.props.className === 'primary-button result-submit');
    assert.equal(reopen.props.disabled, false);
    await reopen.props.onClick();
    assert.equal(d.states.submissionOpen, 'job');
    assert.equal(calls.filter(call => call.method === 'POST').length, 1, 'Viewing progress cannot send a second POST');
    assert.equal(result({ ...job, id: 'other', submission: null }).find(node => node.props.className === 'primary-button result-submit').props.disabled, true);
    release(); await flow;
  }
});

test('a cancel racing the final click refreshes progress and never claims cancellation', async () => {
  const job = { id: 'job', state: 'succeeded', artifacts: [], submission: { state: 'submitting', attemptId: 'attempt' } };
  const d = dashboard({ loading: false, activeJob: job, submissionOpen: 'job', submissionBusy: true, submissionProgress: { percent: 25, active: true, cancellable: true, attempt_id: 'attempt' } }, async (_url, options) => options?.method === 'PATCH'
    ? Response.json({ error: 'The final AAVSO submit has started.' }, { status: 409 })
    : Response.json({ job, progress: { percent: 88, active: true, cancellable: false } }));
  d.render().find(node => node.type === 'button' && node.props.children === 'Cancel').props.onClick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(d.states.submissionBusy, true);
  assert.equal(d.states.submissionOpen, 'job');
  assert.equal(d.states.toast, '');
  assert.ok(d.render().some(node => node.type === 'button' && node.props.children === 'Close'));
});

test('a late POST response cannot resurrect an attempt that cancellation already stopped', async () => {
  const job = { id: 'job', state: 'succeeded', artifacts: [{ kind: 'report' }, { kind: 'plot' }] };
  const pending = { ...job, submission: { state: 'submitting', attemptId: 'attempt' } };
  const cancelled = { ...job, submission: { state: 'failed', attemptId: 'attempt', message: 'Submission cancelled.' } };
  let release;
  const d = dashboard({ loading: false, activeJob: job, user: { id: 'owner', observerCode: 'REAL' } }, async (url, options) => {
    if (options?.method === 'PATCH') return Response.json({ job: cancelled });
    if (url.endsWith('/submit')) return new Promise(resolve => { release = () => resolve(Response.json({ job: pending }, { status: 202 })); });
    return Response.json({ state: 'connected', connected: true });
  });
  const flow = d.render().find(node => node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
  await new Promise(resolve => setImmediate(resolve));
  d.states.jobs = [pending];
  d.states.submissionProgress = { percent: 25, active: true, cancellable: true, attempt_id: 'attempt' };
  d.render().find(node => node.type === 'button' && node.props.children === 'Cancel').props.onClick();
  await new Promise(resolve => setImmediate(resolve));
  release(); await flow;
  assert.equal(d.states.jobs[0].submission.state, 'failed');
  assert.equal(d.states.submissionBusy, false);
  assert.equal(d.states.submissionOpen, null);
});

test('an unreadable submit response reconciles the saved outcome without claiming rejection', async () => {
  for (const savedState of ['submitted', 'uncertain', 'submitting', null]) {
    const requests = [];
    const job = { id: 'job', state: 'succeeded', artifacts: [{kind:'report'},{kind:'plot'}], submission: null };
    const d = dashboard({ loading:false, activeJob: job, user:{id:'owner',observerCode:'REAL'} }, async (url, options) => {
      requests.push({ url, method: options?.method ?? 'GET' });
      if (url === '/api/aavso/connection') return Response.json({connected:true});
      if (url.endsWith('/submit')) return new Response('<h1>Bad gateway</h1>', { status: 502 });
      if (url === '/api/gallery?view=cards') return Response.json({ contributions: [] });
      return Response.json({ job: { ...job, submission: savedState ? { state: savedState } : null } });
    });
    await d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(requests.filter(request => request.method === 'POST').length, 1);
    assert.ok(requests.some(request => request.url === '/api/jobs/job'));
    assert.equal(d.states.submissionBusy, savedState === 'submitting');
    assert.doesNotMatch(d.states.toast + d.states.submissionError, /did not accept|rejected|Unexpected token/);
    if (savedState === 'submitted') assert.match(d.states.toast, /accepted/);
    else if (savedState === 'submitting') {
      assert.equal(d.states.submissionOpen, job.id);
      assert.equal(d.states.reloadCheckJobId, job.id);
    }
    else assert.match(d.states.toast + d.states.submissionError, /Check AAVSO before retrying/);
  }
});

test('confirmed rejection preserves the reason and sign-in opens the existing dialog directly', async () => {
  const job = { id: 'job', state: 'succeeded', artifacts: [{kind:'report'},{kind:'plot'}] };
  const d = dashboard({ loading:false, activeJob: job, user:{id:'owner',observerCode:'REAL'} }, async url => url === '/api/aavso/connection' ? Response.json({connected:true}) : Response.json({ job: { ...job, submission: { state: 'failed' } }, error: 'Report filter is invalid.' }, { status: 409 }));
  await d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(d.states.submissionOpen, null, 'A terminal error closes the progress popup');
  assert.equal(d.states.submissionBusy, false);
  let signedIn = false, started = false;
  const index = d.nodes(d.exports.index({ loading: false, user: null, jobs: [], onNew: () => { started = true; }, onSignIn: () => { signedIn = true; } }));
  index.find(node => node.type === 'button' && node.props.children === 'Sign in').props.onClick();
  assert.equal(signedIn, true);
  assert.equal(started, false);
});

test('settings lets a signed-in person save a name that only they see', () => {
  const d = dashboard({}, async () => {});
  const saved = [];
  const settings = d.nodes(d.exports.settings({ user: { id: 'owner', displayName: 'Jane', observerCode: 'REAL' }, onSignOut() {}, onNameSaved: name => saved.push(name) }));
  const form = settings.find(node => node.type === 'AccountNameForm');
  assert.equal(form.props.name, 'Jane');
  form.props.onSaved('Jane Doe');
  assert.deepEqual(saved, ['Jane Doe']);
  //heading says what name is for
  assert.match(JSON.stringify(settings), /Name for scientific publication/);
  assert.doesNotMatch(JSON.stringify(settings), /Only you see/);
  assert.equal(d.nodes(d.exports.settings({ user: null, onSignOut() {} })).some(node => node.type === 'AccountNameForm'), false);
});

test('an account without a name is asked for one and cannot dismiss the request', async () => {
  for (const [displayName, prompted] of [[null, true], ['Jane', false]]) {
    const fetcher = async url => String(url).startsWith('/api/auth/session')
      ? Response.json({ user: { id: 'owner', email: 'owner@example.test', displayName, observerCode: 'REAL' } }) : Response.json({ jobs: [] });
    const d = dashboard({ authOpen: true }, fetcher);
    await d.render().find(node => node.props?.signIn === true).props.onConnected();
    assert.equal(d.states.authOpen, false);
    assert.equal(d.states.toast, prompted ? '' : 'Signed in with AAVSO.');
    const nodes = d.render();
    const form = nodes.find(node => node.type === 'AccountNameForm');
    assert.equal(Boolean(form), prompted);
    if (!prompted) continue;
    assert.equal(form.props.name, null);
    assert.ok(nodes.some(node => node.type === 'h2' && node.props.children === 'Name for scientific publication'));
    assert.doesNotMatch(JSON.stringify(nodes.filter(node => node.type === 'p').map(node => node.props.children)), /Only you see/);
    //no way out except signing out
    const modal = nodes.find(node => typeof node.type === 'function' && d.nodes(node.props.children).includes(form));
    assert.equal(modal.type.name, 'Modal');
    assert.equal(modal.props.onClose, undefined);
    const shown = d.nodes(modal.type(modal.props));
    assert.equal(shown.some(node => node.props?.['aria-label'] === 'Close'), false);
    shown[0].props.onMouseDown({ target: shown[0], currentTarget: shown[0] });
    assert.deepEqual(d.nodes(form.props.children).filter(node => node.type === 'button').map(node => node.props.children), ['Sign out']);
    //asked on every load until name saved
    d.states.toast = '';
    assert.ok(d.render().some(node => node.type === 'AccountNameForm'));
    form.props.onSaved('Jane Doe');
    assert.equal(d.states.user.displayName, 'Jane Doe');
    assert.equal(d.render().some(node => node.type === 'AccountNameForm'), false);
  }
});

test('a saved name is tidied, bounded and stored only for the signed-in account', async () => {
  const writes = [];
  const route = compile('../src/app/api/account/name/route.ts', {
    'next/server': { NextResponse: { json: (body, init) => Response.json(body, init) } },
    '@/lib/account-name': compile('../src/lib/account-name.ts', {}),
    '@/lib/db': { query: async (_sql, values) => { writes.push(values); return { rows: [] }; } },
    '@/lib/session': { assertSameOrigin() {}, requireUser: async () => ({ id: 'owner' }) },
  });
  const put = body => route.PUT(new Request('https://exoplanet.world/api/account/name', { method: 'PUT', body: typeof body === 'string' ? body : JSON.stringify(body) }));
  const response = await put({ name: '  Jane \n  Doe ' });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { name: 'Jane Doe' });
  assert.equal(JSON.stringify(writes), JSON.stringify([['owner', 'Jane Doe']]));
  assert.deepEqual(await (await put({ name: 'Alex Blake Smith' })).json(), { name: 'Alex Blake Smith' });
  assert.equal(writes.at(-1)[1], 'Alex Blake Smith');
  assert.deepEqual(await (await put({ name: 'Vaid' })).json(), { name: 'Vaid' });
  //capitals added only if none typed
  const rules = compile('../src/lib/account-name.ts', {});
  for (const [typed, saved] of [['agent meow', 'Agent Meow'], ['mary-jane o\'brien', 'Mary-Jane O\'Brien'], ['élodie d’arcy', 'Élodie D’Arcy'],
    ['Ludwig van Beethoven', 'Ludwig van Beethoven'], ['Ronald McDonald', 'Ronald McDonald'], ['jane Doe', 'jane Doe'], ['JANE DOE', 'JANE DOE'], ['李 娜', '李 娜']]) {
    assert.equal(rules.normalizeAccountName(typed), saved);
  }
  assert.deepEqual(await (await put({ name: ' agent   meow ' })).json(), { name: 'Agent Meow' });
  assert.equal(writes.pop()[1], 'Agent Meow');
  for (const name of ['', '   ', 'x'.repeat(81), 'Jane\u202eDoe', 42, null]) assert.equal((await put({ name })).status, 422, String(name));
  assert.equal((await put('{broken')).status, 400);
  assert.equal(writes.length, 3, 'only the three valid names write; rejected inputs never do');
});

test('the name field opens with the complete saved name for editing', () => {
  const accountName = compile('../src/lib/account-name.ts', {});
  const source = ts.transpileModule(readFileSync(new URL('../src/components/account-name.tsx', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  const jsx = (type, props) => ({ type, props });
  const flatten = tree => Array.isArray(tree) ? tree.flatMap(flatten) : tree && typeof tree === 'object' ? [tree, ...flatten(tree.props?.children)] : [];
  const render = name => {
    const exports = {};
    vm.runInNewContext(source, { exports, Response, require: moduleName => ({
      react: { useState: init => [init, () => {}] },
      'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
      '@/lib/api-response': { apiErrorMessage: () => '', readApiResponse: async () => ({}) },
      '@/lib/account-name': accountName,
    })[moduleName] });
    return flatten(exports.AccountNameForm({ name, onSaved() {} }));
  };
  const input = tree => tree.find(node => node.type === 'input');
  assert.equal(input(render('Alex Blake Smith')).props.value, 'Alex Blake Smith');
  assert.equal(input(render(null)).props.value, '');
  //publication name field asks for full name
  const label = render(null).find(node => node.type === 'label');
  assert.equal([].concat(label.props.children).find(part => typeof part === 'string'), 'Full name, including middle names');
  assert.equal(input(render(null)).props.placeholder, 'Jane Marie Doe');
});

test('settings shows the observer code and direct contact links without service or equipment clutter', () => {
  const d = dashboard({}, async () => {});
  const settings = d.nodes(d.exports.settings({ user: { observerCode: 'REAL' }, onSignOut: () => {} }));
  assert.ok(settings.some(node => node.type === 'dd' && node.props.children === 'REAL'));
  assert.doesNotMatch(JSON.stringify(settings), /equipment packages|Database|Online|Offline|EXOTIC|Account linked/);
  const emails = settings.filter(node => node.type === 'a' && node.props.href.startsWith('mailto:'));
  assert.equal(emails.length, 1);
  assert.equal(emails[0].props.href, 'mailto:royvaid@ucsb.edu');
  const submissions = settings.find(node => node.type?.name === 'AavsoSubmissionsLink');
  assert.equal(submissions.props.observerCode, 'REAL');
  const link = submissions.type(submissions.props);
  assert.equal(link.type, 'a');
  assert.match(link.props.href, /^https:\/\/apps\.aavso\.org\/exosite\/\?.*obscode=REAL/);
  assert.equal(link.props.target, '_blank');
});

test('observations lead with the same AAVSO submissions link for connected observers', () => {
  const d = dashboard({}, async () => {});
  const page = user => d.nodes(d.exports.index({ loading: false, user, jobs: [], onNew: () => {}, onSignIn: () => {} }));
  const header = page({ id: 'owner', observerCode: 'REAL' }).find(node => node.type === 'header');
  const submissions = d.nodes(header.props.children).find(node => node.type?.name === 'AavsoSubmissionsLink');
  assert.equal(submissions.props.observerCode, 'REAL');
  assert.equal(page({ id: 'owner', observerCode: null }).some(node => node.type?.name === 'AavsoSubmissionsLink'), false);
  assert.equal(page(null).some(node => node.type?.name === 'AavsoSubmissionsLink'), false);
});


test("a background submission returns promptly and only its matching outcome finalizes it", async () => {
  const r = route({ result: null });
  assert.equal((await r.post(true)).status, 202);
  assert.equal(r.job.submission.state, "submitting");
  assert.equal(r.input().attemptId, "attempt-123");
  r.progress({ percent: 100, message: "Verified", active: false, attempt_id: "other-attempt", result: { status: "submitted", message: "Wrong attempt", receipt_url: "https://apps.aavso.org/exosite/g/18650" } });
  await r.get();
  assert.equal(r.job.submission.state, "submitting");
  r.progress({ percent: 100, message: "Verified", active: false, attempt_id: "attempt-123", result: { status: "submitted", message: "Matching report", receipt_url: "https://apps.aavso.org/exosite/g/18650" } });
  await r.get();
  assert.equal(r.job.submission.state, "submitted");
  assert.equal(r.job.submission.receiptUrl, "https://apps.aavso.org/exosite/g/18650");
  assert.ok(r.calls.some(c => c.sql.includes("submission = $4::jsonb")));
});

test("checking an uncertain outcome never authorizes another upload or clears uncertainty on a negative result", async () => {
  const r = route({ submission: { state: "uncertain", attemptedAt: "earlier" }, result: null });
  assert.equal((await r.post(false, true)).status, 202);
  assert.equal(r.input().verifyOnly, true);
  assert.equal(r.job.submission.checking, true);
  r.progress({ percent: 100, message: "No exact report", active: false, attempt_id: "attempt-123", result: { status: "uncertain", message: "No exact report" } });
  await r.get();
  assert.equal(r.job.submission.state, "uncertain");
});

test("retrying an unconfirmed observation sends the reviewed report once without first resetting it", async () => {
  for (const attemptId of ["prior", undefined]) {
    const previous = { state: "uncertain", attemptId, attemptedAt: "2026-12-15T08:23:02.755Z" };
    const r = route({ submission: previous, result: null });
    r.job.artifacts[0].sha256 = "a".repeat(64);
    const job = { ...structuredClone(r.job), sourceName: "frames.zip" }, calls = [];
    const d = dashboard({ loading: false, activeJob: job, user: { id: "owner", observerCode: "REAL" } }, async (url, options) => {
      if (url === "/api/aavso/connection") return Response.json({ connected: true });
      calls.push([url, options.method]);
      const body = JSON.parse(options.body);
      const response = await r.post(body.consent, body.check, body.reportSha256, body.retryOf);
      return Response.json(response.body, { status: response.status });
    });
    const workbench = d.render().find(node => node.props?.value?.pages?.workbench).props.value.pages.workbench.props;
    const controls = d.nodes(d.exports.result({ job, connected: true, checkingSubmission: false,
      onRetrySubmission: () => workbench.onRetrySubmission(job), onCheckSubmission: workbench.onCheckSubmission }));
    const actions = controls.filter(node => node.props.className === "primary-button result-submit");
    assert.equal(actions.length, 1);
    const [retry] = actions;
    assert.ok(retry.props.children.includes("Resubmit"));
    assert.ok(!controls.some(node => /submission-record/.test(node.props.className ?? "")));
    await Promise.all([retry.props.onClick(), retry.props.onClick()]);
    assert.deepEqual(calls, [["/api/jobs/job/submit","POST"]]);
    assert.equal(r.sent(), 1);
    assert.equal(r.input().verifyOnly, false);
    assert.equal(r.job.submission.checking, false);
    assert.equal(d.states.jobs[0].submission.state, "submitting");
  }
});

test("an acknowledged upload only checks its receipt even after a missing listing or a stale Resubmit click", async () => {
  for (const legacy of [false, true]) {
    const submission = { state: "uncertain", attemptId: "old", attemptedAt: new Date().toISOString(),
      ...(legacy ? { message: "AAVSO accepted the upload, but its search has not listed the record yet." } : { uploadAcknowledged: true }) };
    const r = route({ submission, result: null });
    const d = dashboard({}, async () => assert.fail("No network requests while rendering"));
    const controls = d.nodes(d.exports.result({ job: { ...r.job, sourceName: "frames.zip" }, connected: true, checkingSubmission: false }));
    const actions = controls.filter(node => node.props.className === "primary-button result-submit");
    assert.equal(actions.length, 1);
    assert.ok(actions[0].props.children.includes("Check receipt"));
    await r.post(true, false, undefined, "old");
    assert.equal(r.input().verifyOnly, true);
    r.progress({ active: false, attempt_id: "attempt-123", result: { status: "uncertain", message: "No match" } });
    const result = (await r.get()).body.job.submission;
    assert.equal(result.state, "uncertain");
    assert.equal(result.uploadAcknowledged, true);
    assert.match(result.message, /accepted/);
  }
});

test("a delayed acknowledgement arriving just before a retry changes it to a receipt lookup", async () => {
  const r = route({ submission: { state: "uncertain", attemptId: "old", outcomePending: true }, result: null });
  r.progress({ active: false, attempt_id: "old", result: { status: "uncertain", upload_acknowledged: true, message: "Accepted" } });
  await r.post(true, false, undefined, "old");
  assert.equal(r.input().verifyOnly, true);
  assert.equal(r.job.submission.uploadAcknowledged, true);
});

test("a stale retry, a check or a changed report cannot authorize a new upload", async () => {
  const current = { state: "uncertain", attemptId: "new", attemptedAt: "older" };
  for (const args of [[true, false, undefined, "older"], [true, false, undefined, "other"], [true, true, undefined, "new"],
    [false, false, undefined, "new"], [true, false, "outdated", "new"]]) {
    const r = route({ submission: current, result: null });
    assert.ok((await r.post(...args)).status >= 400);
    assert.equal(r.sent(), 0);
    assert.equal(r.job.submission, current);
  }
  const r = route({ submission: current, result: null });
  const retry = () => r.post(true, false, undefined, "new");
  assert.deepEqual((await Promise.all([retry(), retry()])).map(response => response.status).sort(), [202, 409]);
  assert.equal(r.sent(), 1);
});

test("a check after timeout recovers the original service result without overwriting it or sending another report", async () => {
  for (const status of ["rejected", "submitted"]) {
    const r = route({ submission: { state: "submitting", attemptId: "original", expired: true } });
    r.progress(new Error("offline"));
    assert.equal((await r.get()).body.job.submission.outcomePending, true);
    r.progress({ active: true, attempt_id: "original" });
    assert.equal((await r.post(false, true)).status, 409);
    r.progress({ active: false, attempt_id: "original", result: { status, message: "Final outcome",
      ...(status === "submitted" ? { receipt_url: "https://apps.aavso.org/exosite/g/18650" } : { search_unavailable: true }) } });
    const recovered = await r.post(false, true);
    assert.equal(recovered.body.job.submission.state, status === "submitted" ? "submitted" : "failed");
    assert.equal(recovered.body.job.submission.outcomePending, undefined);
    assert.equal(r.sent(), 0);
  }
});

test("recent attempts and automatic checks never block a submission", async () => {
  const r = route();
  assert.equal((await r.post(true)).status, 200);
  assert.equal(r.sent(), 1);
  assert.ok(!r.calls.some(call => call.sql.includes("count(*)")), "No per-account attempt count is consulted");
});

test("an unavailable search never counts as an empty listing, including after background reconciliation", async () => {
  for (const deferred of [true, false]) {
    for (const previous of [null, "failed", "uncertain"]) {
      const result = { status: previous ? "uncertain" : "rejected", message: "AAVSO search is unavailable.", search_unavailable: true };
      const r = route({ submission: previous && { state: previous }, result: deferred ? null : result });
      await r.post(!previous, Boolean(previous));
      if (deferred) {
        r.progress({ percent: 100, message: result.message, active: false, attempt_id: "attempt-123", result });
        await r.get();
      }
      assert.equal(r.job.submission.state, previous ?? "failed");
      assert.equal(r.job.submission.message, result.message);
      assert.equal(r.job.submission.searchUnavailable, true);
      assert.equal(r.sent(), 1);
    }
  }
});

test("checking a never-uploaded attempt confirms a record or leaves it ready to submit", async () => {
  const { NO_MATCHING_RECORD } = compile("../src/lib/jobs.ts", {}, { Date });
  const r = route({ submission: { state: "failed", message: "Another AAVSO submission is in progress." }, result: null });
  assert.equal((await r.post(false, true)).status, 202);
  assert.equal(r.job.submission.checkedFrom, "failed");
  r.progress({ percent: 100, message: "No exact report", active: false, attempt_id: "attempt-123", result: { status: "uncertain", message: "No AAVSO record confirmed." } });
  await r.get();
  assert.equal(r.job.submission.state, "failed");
  assert.equal(r.job.submission.message, NO_MATCHING_RECORD);
  assert.equal((await r.post(true)).status, 202, "The observation can be submitted after a negative check");
  assert.equal(r.input().verifyOnly, false);
  //immediate service answer follows same rule
  for (const [result, state] of [[{ status: "uncertain", message: "No AAVSO record confirmed." }, "failed"],
    [{ status: "interaction_required", message: "Sign in to AAVSO again." }, "failed"],
    [{ status: "submitted", message: "Matching report", receipt_url: "https://apps.aavso.org/exosite/g/18650" }, "submitted"]]) {
    const immediate = route({ submission: { state: "failed" }, result });
    await immediate.post(false, true);
    assert.equal(immediate.job.submission.state, state, result.status);
  }
});

test("a check that ends without an answer keeps a never-uploaded attempt retryable", async () => {
  const jobs = compile("../src/lib/jobs.ts", {}, { Date });
  const attemptedAt = new Date(Date.now() - 30 * 60 * 1000).toISOString();
  const row = { id: "job", source_name: "frames.zip", source_size: 1, state: "succeeded", progress: 100, message: "", artifacts: [], quality: null,
    created_at: attemptedAt, updated_at: attemptedAt };
  const visible = state => jobs.serializeJob({ ...row, submission: { state: "submitting", checking: true, checkedFrom: state, attemptedAt } }).submission;
  assert.equal(visible("failed").state, "failed");
  assert.match(visible("failed").message, /Nothing was submitted/);
  assert.equal(visible("uncertain").state, "uncertain");
  const r = route({ submission: { state: "failed" }, result: null });
  await r.post(false, true);
  r.job.submission.attemptedAt = attemptedAt; r.job.submission.expired = true;
  await r.get();
  assert.equal(r.job.submission.state, "failed");
  assert.ok(r.calls.some(call => call.sql.startsWith("UPDATE submission_attempts") && call.values[1] === "uncertain"), "The attempt still records a status");
});

test("crossing a millisecond during admission cannot abandon a live search at three minutes", async () => {
  let now = Date.now();
  class Clock extends Date {
    constructor(value) { super(value ?? now++); }
    static now() { return now++; }
  }
  const r = route({ result: null, clock: Clock });
  assert.equal((await r.post(true)).status, 202);
  const attempt_id = r.job.submission.attemptId;
  r.progress({ active: true, attempt_id, percent: 40, message: "Checking AAVSO" });
  now += 180_500;
  assert.equal((await r.get()).body.job.submission.state, "submitting");
  assert.equal(Date.parse(r.job.submission.expiresAt) - Date.parse(r.job.submission.attemptedAt), 21 * 60_000);
  now += 67_000;
  r.progress({ active: false, attempt_id, result: { status: "rejected", message: "Nothing was uploaded.", search_unavailable: true } });
  const final = (await r.get()).body.job.submission;
  assert.equal(final.state, "failed");
  assert.equal(final.searchUnavailable, true);
  assert.equal(r.sent(), 1);
});

test("a pending CAPTCHA gets a bounded longer deadline without changing legacy expiry", () => {
  const jobs = compile("../src/lib/jobs.ts", {}, { Date });
  const attemptedAt = new Date(Date.now() - 4 * 60 * 1000).toISOString();
  assert.equal(jobs.submissionAttemptExpired({ state: "submitting", attemptedAt }), true);
  assert.equal(jobs.submissionAttemptExpired({ state: "submitting", attemptedAt, expiresAt: new Date(Date.now() + 16 * 60 * 1000).toISOString() }), false);
  assert.equal(jobs.submissionAttemptExpired({ state: "submitting", attemptedAt, expiresAt: new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString() }), true);
});


test("failure recording a check cannot make an existing uncertain upload retryable", async () => {
  const r = route({ submission: { state: "uncertain" }, insertFails: true });
  await r.post(false, true);
  assert.equal(r.job.submission.state, "uncertain");
  assert.equal(r.sent(), 0);
});

function reloadDashboard(savedJobs, { openJobId, verification = false, reconnect = false, resultState = 'uncertain', resultMessage = 'Checking saved report' } = {}) {
  const requests = [];
  let serverJobs = [...savedJobs];
  const user = { id: 'owner', observerCode: 'REAL' };
  const d = dashboard({ pathname: openJobId ? `/observations/${openJobId}` : '/observations' }, async (url, options) => {
    const method = options?.method ?? 'GET';
    requests.push({ url, method, body: options?.body && JSON.parse(options.body) });
    if (url === '/api/auth/session') return Response.json({ user });
    if (url === '/api/jobs' || url === '/api/jobs?snapshot=1') return Response.json({ jobs: serverJobs });
    if (url === '/api/gallery?view=cards') return Response.json({ contributions: [] });
    if (url === '/api/health') return Response.json({ checks: {} });
    const id = url.split('/')[3];
    const job = serverJobs.find(item => item.id === id);
    if (method === 'GET' && !url.endsWith('/submit')) return Response.json({ job });
    if (method === 'POST') {
      if (reconnect) return Response.json({ reconnect: true, error: 'Sign in again' }, { status: 428 });
      return Response.json({ job: { ...job, submission: { state: 'submitting', checking: true } } }, { status: 202 });
    }
    const state = verification ? 'submitting' : resultState;
    const checked = { ...job, submission: { state, checking: true, message: resultMessage } };
    //checks save outcome before later polls
    serverJobs = serverJobs.map(item => item.id === id ? checked : item);
    return Response.json({ job: checked, progress: { percent: 8, interaction_required: verification } });
  });
  const tick = async () => { d.render(); d.flushEffects(); await new Promise(resolve => setImmediate(resolve)); };
  return { d, requests, tick };
}

test('reload rechecks only unconfirmed submissions once, serially, without upload consent', async () => {
  const jobs = [
    { id: 'first', state: 'succeeded', submission: { state: 'uncertain' } },
    { id: 'second', state: 'succeeded', submission: { state: 'uncertain' } },
    { id: 'confirmed', state: 'succeeded', submission: { state: 'submitted' } },
    { id: 'new', state: 'succeeded', submission: null },
    { id: 'rejected', state: 'succeeded', submission: { state: 'failed' } },
  ];
  const r = reloadDashboard(jobs);
  await r.tick(); //load account and take reload snapshot
  await r.tick(); //start first read only check
  assert.deepEqual(r.requests.filter(request => request.method === 'POST').map(request => request.url), ['/api/jobs/first/submit']);
  await r.tick(); //poll check to end before next job
  await r.tick();
  await r.tick();
  for (let i = 0; i < 3; i++) await r.tick();
  const posts = r.requests.filter(request => request.method === 'POST');
  assert.deepEqual(posts.map(request => request.url), ['/api/jobs/first/submit', '/api/jobs/second/submit']);
  assert.ok(posts.every(request => request.body.check === true && !request.body.consent));
  assert.ok(r.requests.some(request => request.method === 'GET' && request.url === '/api/jobs/first/submit'), 'Checks finish even with no observation open');
  assert.equal(r.d.states.jobs.find(job => job.id === 'first').submission.state, 'uncertain');
  assert.equal(r.d.states.submissionBusy, false);
  const refreshed = reloadDashboard(jobs);
  await refreshed.tick(); await refreshed.tick();
  assert.equal(refreshed.requests.filter(request => request.method === 'POST').length, 1, 'A new page load permits a new check');
});

test('a reload check opens the owned verification screen if AAVSO needs the user', async () => {
  const r = reloadDashboard([{ id: 'job', state: 'succeeded', submission: { state: 'uncertain' } }], { verification: true });
  await r.tick(); await r.tick(); await r.tick();
  assert.equal(r.d.states.activeJob.id, 'job');
  assert.equal(r.d.states.view, 'workbench');
  assert.equal(r.d.states.submissionOpen, 'job');
  assert.equal(r.d.states.submissionChecking, true);
  assert.equal(r.d.states.submissionBusy, true);
});

test('an expired AAVSO session stops automatic checks and preserves saved uncertainty', async () => {
  const r = reloadDashboard(['first', 'second'].map(id => ({ id, state: 'succeeded', submission: { state: 'uncertain' } })), { reconnect: true });
  for (let i = 0; i < 5; i++) await r.tick();
  assert.equal(r.requests.filter(request => request.method === 'POST').length, 1);
  assert.match(r.d.states.toast, /Reconnect AAVSO/);
  assert.ok(r.d.states.jobs.every(job => job.submission.state === 'uncertain'));
  assert.equal(r.d.states.submissionBusy, false);
});

test('a matching reload check updates both the reopened observation and the submitted gallery', async () => {
  const r = reloadDashboard([{ id: 'job', state: 'succeeded', submission: { state: 'uncertain' } }], { openJobId: 'job', resultState: 'submitted' });
  await r.tick();
  assert.equal(r.requests.filter(request => request.url === '/api/gallery?view=cards').length, 0, 'Opening an observation should not load the unrelated gallery');
  for (let i = 0; i < 4; i++) await r.tick();
  assert.equal(r.d.states.activeJob.submission.state, 'submitted');
  assert.equal(r.d.states.jobs[0].submission.state, 'submitted');
  assert.equal(r.d.states.submissionBusy, false);
  assert.equal(r.requests.filter(request => request.url === '/api/gallery?view=cards').length, 1, 'A confirmed receipt still refreshes the gallery');
  assert.equal(r.requests.filter(request => request.method === 'POST').length, 1);
});

test('reload resumes an ongoing submission without starting a duplicate check', async () => {
  const r = reloadDashboard([{ id: 'job', state: 'succeeded', submission: { state: 'submitting', checking: true } }], { resultState: 'submitted' });
  for (let i = 0; i < 4; i++) await r.tick();
  assert.equal(r.d.states.jobs[0].submission.state, 'submitted');
  assert.equal(r.requests.filter(request => request.method === 'POST').length, 0);
  assert.ok(r.requests.some(request => request.url === '/api/jobs/job/submit'));
});

test('an AAVSO rejection stays next to submit after polling, toast expiry and reload', async () => {
  const message = 'AAVSO rejected the submission: Delete prior submissions of this data before retrying.';
  const job = { id: 'job', state: 'succeeded', sourceName: 'observation.zip', artifacts: [], submission: { state: 'submitting' } };
  const r = reloadDashboard([job], { openJobId: job.id, resultState: 'failed', resultMessage: message });
  for (let i = 0; i < 4; i++) await r.tick();
  assert.equal(r.d.states.submissionOpen, null);
  assert.equal(r.d.states.toast, '', 'Rejections use the persistent message instead of the fading toast');
  const verify = d => {
    const nodes = d.nodes(d.exports.result({ job: d.states.activeJob, connected: true, checkingSubmission: false }));
    const summary = nodes.find(node => node.props.className === 'result-summary');
    const children = summary.props.children.filter(Boolean);
    const alertIndex = children.findIndex(node => node.props?.role === 'alert');
    assert.ok(alertIndex >= 0);
    assert.equal(children[alertIndex].props.children, message);
    assert.match(children[alertIndex].props.className, /submission-state--error/);
    assert.equal(children[alertIndex + 1].type, 'button', 'Error is directly beside the submission action');
    assert.equal(children[alertIndex + 1].props.disabled, false, 'A confirmed rejection remains retryable');
  };
  r.d.states.toast = ''; //clearing notifications cannot remove rejection
  verify(r.d);
  const reloaded = reloadDashboard([r.d.states.activeJob], { openJobId: job.id });
  for (let i = 0; i < 3; i++) await reloaded.tick();
  verify(reloaded.d);
  assert.equal(reloaded.requests.filter(request => request.method === 'POST').length, 0, 'Reload never resubmits rejected data');
  const accepted = { ...reloaded.d.states.activeJob, submission: { state: 'submitted', message: 'Accepted' } };
  const acceptedNodes = reloaded.d.nodes(reloaded.d.exports.result({ job: accepted, connected: true, checkingSubmission: false }));
  assert.equal(acceptedNodes.some(node => node.props.role === 'alert'), false, 'A later acceptance replaces the error');
});

test('opening an observation with a stale status cannot interrupt its reload check', async () => {
  const job = { id: 'job', state: 'succeeded', submission: { state: 'uncertain' } };
  const r = reloadDashboard([job], { resultState: 'submitted' });
  await r.tick(); await r.tick();
  //concurrent fetch can bring pre check snapshot
  r.d.states.jobs = [job];
  r.d.navigate('/observations/job');
  await r.tick(); await r.tick();
  assert.equal(r.d.states.activeJob.submission.state, 'submitted');
  assert.equal(r.d.states.reloadCheckJobId, null);
  assert.equal(r.d.states.submissionBusy, false);
  assert.equal(r.requests.filter(request => request.method === 'POST').length, 1);
});

test('new reductions save files in the browser without making a server upload request', async () => {
  const staged = [], navigations = [], uploads = [];
  const d = dashboard({ loading:false, pathname:'/observations/new', user:{id:'owner',observerCode:'TEST'} }, async () => Response.json({}), {
    location: { pathname:'/observations/new', href:'https://example.test/observations/new' }, onNavigate: path => navigations.push(path),
    stageBrowserUpload: async (user,file) => { staged.push({user,file}); return {id:'browser-observation'}; },
    XMLHttpRequest: class { constructor() { uploads.push(this); } },
  });
  const workbench = d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.execution,'browser');
  workbench.props.onUpload({name:'observation.zip'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(staged.length,1);
  assert.equal(staged[0].user.id,'owner');
  assert.deepEqual(navigations,['/observations/browser-observation']);
  assert.equal(uploads.length,0);
});

test('with auto mode on, each ZIP is saved in the browser, queued in order and not opened', async () => {
  const staged = [], navigations = [], uploads = [];
  const mocks = {
    location: { pathname:'/observations/new', href:'https://example.test/observations/new' }, onNavigate: path => navigations.push(path),
    stageBrowserUpload: async (user,file) => { staged.push(file.name); return {id:`saved-${staged.length}`}; },
    XMLHttpRequest: class { constructor() { uploads.push(this); } },
    autoMode: true,
  };
  const d = dashboard({ loading:false, pathname:'/observations/new', user:{id:'owner',observerCode:'TEST'} }, async () => Response.json({}), mocks);
  const workbench = d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.queueing, true);
  await workbench.props.onUpload({name:'first.zip'});
  await workbench.props.onUpload({name:'second.zip'});
  assert.deepEqual(staged, ['first.zip','second.zip']);
  assert.equal(JSON.stringify(mocks.autoQueue.map(item => [item.id, item.name, item.state, item.execution])),
    JSON.stringify([['saved-1','first.zip','waiting','browser'],['saved-2','second.zip','waiting','browser']]));
  assert.deepEqual(navigations, []);
  assert.equal(uploads.length, 0);
});

test('with auto mode on, a report still opens for refitting and is not queued', async () => {
  const navigations = [];
  const mocks = {
    location: { pathname:'/observations/new', href:'https://example.test/observations/new' }, onNavigate: path => navigations.push(path),
    stageBrowserUpload: async () => ({id:'report'}), XMLHttpRequest: class {}, autoMode: true,
  };
  const d = dashboard({ loading:false, pathname:'/observations/new', user:{id:'owner',observerCode:'TEST'} }, async () => Response.json({}), mocks);
  const workbench = d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
  await workbench.props.onUpload({name:'AAVSO_report.txt'});
  assert.equal((mocks.autoQueue ?? []).length, 0);
  assert.deepEqual(navigations, ['/observations/report']);
});

test('server uploads require the explicit server choice', () => {
  const uploads=[];
  const d=dashboard({loading:false,pathname:'/observations/new',execution:'server',user:{id:'owner',observerCode:'TEST'}},async()=>Response.json({}),{
    XMLHttpRequest:class { constructor(){this.upload={};uploads.push(this);} open(...args){this.opened=args;} setRequestHeader(){} send(file){this.file=file;} },
  });
  const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
  workbench.props.onUpload({name:'observation.zip'});
  assert.equal(uploads.length,1);
  assert.deepEqual(uploads[0].opened,['POST','/api/jobs']);
});

test('existing server observations keep Server on direct navigation and explicit choices stay scoped',()=>{
  const first={id:'first',state:'ready',sourceName:'one.zip'},second={id:'second',state:'ready',sourceName:'two.zip'};
  const d=dashboard({loading:false,pathname:'/observations/second',jobs:[first,second],user:{id:'owner'},execution:'browser',executionChoices:{first:'browser'}},async()=>Response.json({}));
  const mode=()=>d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench.props.execution;
  assert.equal(mode(),'server');
  d.navigate('/observations/first');assert.equal(mode(),'browser');
  d.navigate('/observations/second');assert.equal(mode(),'server');
});

test('a failed server inspection stays on Server so its retry can run there',()=>{
  const job={id:'11111111-1111-4111-8111-111111111111',state:'failed',progress:1,sourceName:'large.zip',artifacts:[],error:'Inspection stopped'};
  const d=dashboard({loading:false,pathname:'/observations/'+job.id,jobs:[job],user:{id:'owner',observerCode:'TEST'}},async()=>Response.json({}));
  const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.execution,'server');
  assert.equal(workbench.props.browserView,false);
});

test('expired sources keep their observation and show recovery before browser startup or image requests',()=>{
  const job={id:'11111111-1111-4111-8111-111111111111',state:'ready',sourceName:'LCO-selected.zip',target:'WASP-12 b',artifacts:[]};
  const d=dashboard({loading:false,pathname:'/observations/'+job.id,jobs:[job],user:{id:'owner'},executionChoices:{[job.id]:'browser'}},async()=>Response.json({}),{
    inputs:{checking:false,inputs:{expired:true,restore:'archive'}},
  });
  const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.browserView,false);
  assert.equal(workbench.props.job.id,job.id);
  assert.equal(workbench.props.inputRecovery.type,'ObservationInputRecovery');
  const nodes=d.nodes(d.exports.workbench(workbench.props));
  assert.equal(nodes.some(node=>node.type==='ObservationInputRecovery'),true);
  assert.equal(nodes.some(node=>node.type==='ExecutionChoice' || node.type==='BrowserObservationWorkspace'),false);
  workbench.props.inputRecovery.props.onRestored({...job,state:'queued',execution:null});
  assert.equal(d.states.jobs[0].state,'queued');
  assert.equal(d.states.executionChoices[job.id],'server');
});

test('a failed archive import overrides its saved browser choice and keeps the import retry visible',()=>{
  const job={id:'11111111-1111-4111-8111-111111111111',state:'failed',progress:3,sourceName:'LCO-wasp-95-2025-10-10.zip',
    sourceSize:0,execution:null,artifacts:[],message:'Inspection failed',error:'29.3 GB needed; 29.1 GB available'};
  const d=dashboard({loading:false,pathname:'/observations/'+job.id,jobs:[job],user:{id:'owner',observerCode:'TEST'},
    executionChoices:{[job.id]:'browser'}},async()=>Response.json({}));
  const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.execution,'server');
  assert.equal(workbench.props.browserView,false);
  assert.equal(workbench.props.job.error,job.error);
  const nodes=d.nodes(d.exports.workbench(workbench.props));
  assert.equal(nodes.some(node=>node.type==='ExecutionChoice'),false);
  workbench.props.onExecution('browser');
  assert.equal(d.states.jobAction,null);
});

test('an early browser inspection failure can switch to a queued server inspection',async()=>{
  const id='11111111-1111-4111-8111-111111111111';
  const local={id,state:'failed',progress:1,sourceName:'large.zip',artifacts:[],error:'Browser size limit'};
  const server={...local,state:'queued',execution:null,error:null};
  const transfers=[];
  const workspace={jobs:new Map([[id,local]]),isBusy:()=>false,executionLocation:()=> 'browser',
    returnToServer:async job=>{transfers.push(job.id);local.serverMode=true;return server;}};
  const d=dashboard({loading:false,pathname:'/observations/'+id,user:{id:'owner',observerCode:'TEST'}},async()=>Response.json({}),{
    browserJobs:[local],workspace,location:{pathname:'/observations/'+id,href:'https://example.test/observations/'+id,search:''},history:{replaceState(){}},
  });
  const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.browserView,true);
  workbench.props.onExecution('server');
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(transfers,[id]);
  assert.equal(d.states.jobs[0].state,'queued');
  assert.equal(d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench.props.execution,'server');
});


test('a completed account result takes priority over a stale unsynced browser review',()=>{
  const job={id:'11111111-1111-4111-8111-111111111111',state:'succeeded',artifacts:[],submission:{state:'submitted'},createdAt:'2026-10-21'};
  const d=dashboard({loading:false,pathname:'/observations/'+job.id,user:{id:'owner',observerCode:'TEST'},jobs:[job]},async()=>Response.json({}),{
    browserJobs:[{...job,state:'failed',synced:false,submission:null}],
  });
  const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.job.state,'succeeded');
  assert.equal(workbench.props.browserView,false);
});

test('browsing archives keeps active job checks and slows full account refreshes', async () => {
  const user = { id: 'owner' }, intervals = new Map();
  const job = { id: 'active', state: 'running', execution: { kind: 'local', runtime: 'browser' }, progress: 40 };
  const d = dashboard({ loading: false, pathname: '/observations/new/archive', user, jobs: [job] }, async url => {
    if (url === '/api/auth/session') return Response.json({ user });
    if (url.startsWith('/api/jobs?') || url === '/api/jobs') return Response.json({ jobs: [job] });
    return Response.json({ job });
  }, { setInterval: (callback, delay) => { intervals.set(delay, callback); return delay; } });
  d.render();
  d.flushEffects();
  await new Promise(setImmediate);
  assert.ok(intervals.has(3500));
  assert.ok(intervals.has(30000));
  assert.ok(!intervals.has(5000));
});

test('a waiting local-only result discovers its uploaded server copy without acquiring the other tab lock', async () => {
  const local = { id: '11111111-1111-4111-8111-111111111111', state: 'succeeded', synced: false, artifacts: [], createdAt: '2026-10-21' };
  const server = { ...local, execution: { kind: 'local', runtime: 'browser', phase: 'complete' },
    artifacts: [{ kind: 'plot', path: 'output/plot.png' }] };
  const user = { id: 'owner', observerCode: 'TEST' }, intervals = new Map();
  let uploaded = false, opens = 0;
  const d = dashboard({ loading: false, pathname: '/observations/' + local.id, user, jobs: [],
    executionChoices: { [local.id]: 'browser' } }, async url => {
    if (url === '/api/auth/session') return Response.json({ user });
    if ((url === '/api/jobs' || url === '/api/jobs?snapshot=1')) return Response.json({ jobs: uploaded ? [server] : [] });
    return uploaded ? Response.json({ job: server }) : Response.json({ error: 'Not yet uploaded' }, { status: 404 });
  }, { browserJobs: [local], openBrowser: async () => { opens++; },
    setInterval: (callback, delay) => { intervals.set(delay, callback); return delay; } });
  let workbench = d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.browserView, true);
  d.flushEffects(); await new Promise(setImmediate);
  assert.equal(opens, 1); assert.equal(typeof intervals.get(5000), 'function');
  uploaded = true; intervals.get(5000)(); await new Promise(setImmediate);
  workbench = d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
  assert.equal(workbench.props.browserView, false);
  assert.equal(workbench.props.job.id, server.id);
  assert.equal(workbench.props.job.execution.phase, 'complete');
  assert.equal(workbench.props.job.artifacts[0].path, 'output/plot.png');
  d.flushEffects(); assert.equal(opens, 1, 'Reading uploaded results never opens the locked browser workspace');
});


test('an active server run takes priority over a stale idle browser checkpoint and locks execution',()=>{
  for(const state of ['queued','running','uploading','deleting']) {
    const job={id:'11111111-1111-4111-8111-111111111111',state,execution:null,artifacts:[],createdAt:'2026-10-21'};
    const d=dashboard({loading:false,pathname:'/observations/'+job.id,user:{id:'owner',observerCode:'TEST'},jobs:[job]},async()=>Response.json({}),{
      browserJobs:[{...job,state:'ready',synced:false}],
    });
    const workbench=d.render().find(node=>node.props.value?.pages?.workbench).props.value.pages.workbench;
    assert.equal(workbench.props.job.state,state);assert.equal(workbench.props.browserView,false);assert.equal(workbench.props.execution,'server');
    workbench.props.onExecution('browser');
    assert.equal(d.states.jobAction,null);
  }
});


test('request, archive and upload screens defer execution choice until the data is ready',()=>{
  const d=dashboard({loading:false},async()=>Response.json({}));
  for(const user of [null,{id:'owner'}]) for(const archiveView of [false,true]) for(const checkoutOpened of [false,true]) {
    const nodes=d.nodes(d.exports.workbench({job:null,user,archiveView,checkoutOpened,browserView:false,
      operationBusy:false,onActivity(){},browserSwitchBusy:false,execution:'browser',onExecution(){},jobAction:null}));
    assert.equal(nodes.some(node=>node.type==='ExecutionChoice'),false,'Getting data needs no execution choice');
  }
});

test('execution choice becomes available after inspection or an early failure, locked during active work',()=>{
  const d=dashboard({loading:false},async()=>Response.json({}));
  const stages=[['uploading',3,false],['queued',3,false],['running',3,false],['running',18,false],
    ['failed',3,true],['cancelled',18,true],['ready',18,true],['queued',19,true],['running',40,true],
    ['failed',40,true],['cancelled',40,true],['succeeded',100,false],['deleting',40,true]];
  for(const [state,progress,visible] of stages) {
    for(const browserView of [false,true]) for(const operationBusy of [false,true]) {
      const nodes=d.nodes(d.exports.workbench({job:{id:'job',state,progress,sourceName:'file.zip',artifacts:[]},user:{id:'owner'},browserView,
        operationBusy,onActivity(){},browserSwitchBusy:false,execution:'server',onExecution(){},jobAction:null}));
      const choice=nodes.find(node=>node.type==='ExecutionChoice');assert.equal(Boolean(choice),visible,`${state} at ${progress}%`);
      if(choice) assert.equal(choice.props.disabled,operationBusy||['queued','running','uploading','deleting'].includes(state),String(state));
    }
  }
});

test('a finished run offers Edit and run again unless it was submitted, is a report or is not on the account',()=>{
  const d=dashboard({loading:false},async()=>Response.json({}));
  let reopened=null;
  const offered=(job,held=true)=>{
    const nodes=d.nodes(d.exports.workbench({job:{id:'job',progress:100,sourceName:'night.zip',artifacts:[],...job},user:{id:'owner'},browserView:false,
      operationBusy:false,onActivity(){},browserSwitchBusy:false,execution:'server',onExecution(){},jobAction:null,onDelete(){},onReopen:value=>{reopened=value;},canReopen:()=>held}));
    return nodes.find(node=>node.type==='button'&&[].concat(node.props.children).includes('Edit and run again'));
  };
  const button=offered({state:'succeeded'});
  assert.ok(button);button.props.onClick();assert.equal(reopened.id,'job');
  assert.ok(offered({state:'succeeded',submission:{state:'failed'}}));
  for(const job of [{state:'succeeded',submission:{state:'submitted'}},{state:'succeeded',submission:{state:'submitting'}},
    {state:'succeeded',sourceName:'AAVSO_report.txt'},{state:'failed'},{state:'ready'},{state:'running'}]) assert.equal(offered(job),undefined,JSON.stringify(job));
  assert.equal(offered({state:'succeeded'},false),undefined);
});

test('Submit all offers only runs held by the account, not a copy left in this browser', () => {
  const run = id => ({ id, state: 'succeeded', progress: 100, sourceName: `${id}.zip`, artifacts: [{ kind: 'report' }], quality: {} });
  const d = dashboard({ loading: false }, async () => Response.json({}));
  const offered = account => d.exports.submitAllJobs([run('account'), run('browser-only')], account.map(run)).map(job => job.id);
  assert.deepEqual(offered(['account']), ['account']);
  assert.deepEqual(offered([]), []);
  //page holds button place and queue stays
  const page = d.nodes(d.exports.index({ loading: false, user: { id: 'owner', observerCode: 'ABC' }, jobs: [run('account')], onNew() {}, onSignIn() {}, onReconnect() {} }));
  assert.ok(page.some(node => node.props?.className === 'submit-all-slot'));
  assert.ok(!page.some(node => node.type === 'SubmitAll'));
});

test('dashboard polls coalesce submitted cleanup and back off on both success and outages', async () => {
  let now = 1_000_000, released = 0, removed = 0, fail = true, release;
  const gate = new Promise(resolve => { release = resolve; });
  const { cleanSubmittedInputs } = compile('../src/lib/aavso-submission-state.ts', {
    'server-only': {},
    '@/lib/worker': { releaseSubmittedInputs: async () => { released++; await gate; if (fail) throw Error('offline'); } },
    '@/lib/submitted-storage': { removeSubmittedArchive: async () => { removed++; } },
  }, { Date: class extends Date { static now() { return now; } }, console: { error() {} } });
  const job = { id: 'job', state: 'succeeded', submission: { state: 'submitted', receiptUrl: 'https://apps.aavso.org/exosite/g/123' } };
  const polls = Array.from({ length: 100 }, () => cleanSubmittedInputs(job));
  assert.equal(released, 1);
  release(); await Promise.all(polls);
  await cleanSubmittedInputs(job);
  assert.equal(released, 1); assert.equal(removed, 0);
  now += 60_001; fail = false;
  await cleanSubmittedInputs(job);
  await Promise.all(Array.from({ length: 100 }, () => cleanSubmittedInputs(job)));
  assert.equal(released, 2); assert.equal(removed, 1);
  now += 3600_001; await cleanSubmittedInputs(job);
  assert.equal(released, 3);
  await cleanSubmittedInputs({ ...job, submission: { ...job.submission, receiptUrl: 'https://apps.aavso.org/exosite/g/456' } });
  assert.equal(released, 4, 'A changed receipt is reconciled independently');
});

test('an account with many submissions sends the worker two releases at a time', async () => {
  let open = 0, most = 0;
  const finish = [];
  const { cleanSubmittedInputs } = compile('../src/lib/aavso-submission-state.ts', {
    'server-only': {},
    '@/lib/worker': { releaseSubmittedInputs: async () => { open++; most = Math.max(most, open); await new Promise(resolve => finish.push(resolve)); open--; } },
    '@/lib/submitted-storage': { removeSubmittedArchive: async () => {} },
    '@/lib/db': { query: async () => ({ rows: [] }) },
  }, { console: { error() {} } });
  const jobs = Array.from({ length: 30 }, (_, i) => ({ id: `job-${i}`, state: 'succeeded', submission: { state: 'submitted', receiptUrl: `https://apps.aavso.org/exosite/g/${i + 1}` } }));
  const all = Promise.all(jobs.map(job => cleanSubmittedInputs(job)));
  for (let i = 0; i < 30; i++) {
    await new Promise(setImmediate);
    assert.ok(open <= 2, `at most two at once, saw ${open}`);
    finish.shift()?.();
  }
  await all;
  assert.equal(most, 2);
});


test('a reconnect survives temporary read failures and only sends one report', async () => {
  const job = { id: 'job', state: 'succeeded', artifacts: [{kind:'report'}, {kind:'plot'}] };
  const calls = [];
  let now = 0;
  const d = dashboard({ loading:false, activeJob:job, user:{id:'owner',observerCode:'REAL'} }, async (url, options) => {
    calls.push(options.method ?? 'GET');
    if (url.endsWith('/submit')) return Response.json({job:{...job,submission:{state:'submitting'}}});
    if (calls.length === 1) throw new TypeError('Failed to fetch');
    if (calls.length === 2) return new Response('<html>Gateway timeout</html>', {status:504});
    if (calls.length === 3) return Response.json({state:'connecting', percent:65, message:'Connecting to AAVSO'});
    if (calls.length === 4) return Response.json({error:'Temporarily unavailable'}, {status:502});
    return Response.json({connected:true});
  }, {performance:{now:()=>now}});
  const flow = d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
  for (let i = 0; i < 4; i++) {
    await new Promise(setImmediate);
    assert.equal(d.states.submissionProgress.percent, i < 2 ? 1 : 65);
    assert.equal(d.states.toast, '');
    const delay = d.advanceTimer();
    assert.equal(delay, 1200);
    now += delay;
  }
  await flow;
  assert.deepEqual(calls, ['GET', 'GET', 'GET', 'GET', 'GET', 'POST']);
});

test('a suspended tab or cancellation between status checks cannot start a late upload', async () => {
  for (const cancel of [false, true]) {
    const job = { id:'job', state:'succeeded', artifacts:[{kind:'report'},{kind:'plot'}] };
    let now = 0, calls = 0;
    const d = dashboard({ loading:false, activeJob:job, user:{id:'owner',observerCode:'REAL'} },
      async () => Response.json(++calls === 1 ? {state:'connecting'} : {connected:true}), {performance:{now:()=>now}});
    const flow = d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
    await new Promise(setImmediate);
    if (cancel) d.render().find(node=>node.type==='button'&&node.props.children==='Cancel').props.onClick();
    else now = 220_000;
    d.advanceTimer();
    await flow;
    assert.equal(calls, 1);
    assert.equal(d.states.submissionOpen, null);
    if (cancel) assert.equal(d.states.toast, '');
    else assert.match(d.states.toast, /reconnection is still in progress/);
  }
});

test('connection preflight errors close the progress popup and leave a visible retry message',async()=>{
  const job={id:'job',state:'succeeded',artifacts:[{kind:'report'},{kind:'plot'}]};
  const calls=[];
  const d=dashboard({loading:false,activeJob:job,user:{id:'owner',observerCode:'REAL'}},async(url)=>{
    calls.push(url);
    return Response.json({error:'AAVSO is unavailable.'},{status:502});
  });
  const flow=d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
  for(let i=0;i<2;i++){await new Promise(setImmediate);d.advanceTimer();}
  await flow;
  assert.deepEqual(calls,Array(3).fill('/api/aavso/connection'));
  assert.equal(d.states.submissionOpen,null);
  assert.equal(d.states.submissionBusy,false);
  assert.equal(d.states.toast,'AAVSO is unavailable.');
});

test('connecting for an explicitly requested submission resumes it once without another Submit click',async()=>{
  const job={id:'job',state:'succeeded',artifacts:[{kind:'report'},{kind:'plot'}]};
  const user={id:'owner',observerCode:'REAL'};let connected=false;const posts=[];
  const d=dashboard({loading:false,activeJob:job,user},async(url,options)=>{
    if(url==='/api/auth/session')return Response.json({user});
    if((url==='/api/jobs'||url==='/api/jobs?snapshot=1'))return Response.json({jobs:[job]});
    if(url==='/api/aavso/connection')return Response.json(connected?{state:'connected',connected:true}:{state:'verification',connected:false});
    if(options?.method==='POST'){posts.push(url);return Response.json({job:{...job,submission:{state:'submitting'}}},{status:202});}
    return Response.json({});
  });
  await d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
  assert.equal(d.states.connectOpen,true);assert.equal(posts.length,0);
  connected=true;
  const modal=d.render().find(node=>node.props?.jobId==='job'&&typeof node.props.onConnected==='function');
  await modal.props.onConnected();
  assert.equal(d.states.connectOpen,false);assert.deepEqual(posts,['/api/jobs/job/submit']);
  await modal.props.onConnected();
  assert.equal(posts.length,1,'Repeated connection callbacks never authorize another report');
});

test('reconnecting never resumes an upload whose status or owning account changed',async()=>{
  for(const changed of ['uncertain','submitted','submitting','other-account']){
    const job={id:'job',state:'succeeded',synced:true,artifacts:[{kind:'report'},{kind:'plot'}]};
    const user={id:'owner',observerCode:'REAL'};const posts=[];
    const d=dashboard({loading:false,activeJob:job,user},async(url,options)=>{
      if(url==='/api/auth/session')return Response.json({user:changed==='other-account'?{id:'other',observerCode:'OTHER'}:user});
      if((url==='/api/jobs'||url==='/api/jobs?snapshot=1'))return Response.json({jobs:changed==='other-account'?[]:[{...job,submission:{state:changed}}]});
      if(options?.method==='POST')posts.push(url);
      return Response.json({state:'verification',connected:false});
    },{workspace:{jobs:new Map([['job',job]])}});
    await d.render().find(node=>node.props?.value?.pages?.workbench).props.value.pages.workbench.props.onSubmit(job);
    await d.render().find(node=>node.props?.jobId==='job'&&typeof node.props.onConnected==='function').props.onConnected();
    assert.deepEqual(posts,[],changed+' must not authorize another upload');
  }
});

 test('account originals wait for an explicit run location and Server avoids a local download', async () => {
  const job = { id: 'archive', state: 'ready', sourceName: 'LCO-night.zip', artifacts: [] };
  const opened = [], cancelled = [];
  const d = dashboard({ loading: false, pathname: '/observations/archive', jobs: [job], user: { id: 'owner' } }, async url => Response.json(url === '/api/auth/session' ? { user: { id: 'owner' } } : (url === '/api/jobs' || url === '/api/jobs?snapshot=1') ? { jobs: [job] } : { job }), {
    openBrowser: async id => opened.push(id), cancelOpening: async id => { cancelled.push(id); return null; },
    location: { pathname: '/observations/archive', href: 'https://example.test/observations/archive', search: '' }, history: { replaceState() {} },
  });
  const workbench = () => d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
  const first = workbench();
  assert.equal(first.props.browserContent.props.awaitingChoice, true);
  assert.equal(first.props.awaitingExecutionChoice, true);
  assert.equal(d.nodes(d.exports.workbench(first.props)).filter(node => node.type === 'ExecutionChoice').length, 0, 'The opening card already offers Local and Server');
  d.flushEffects();
  await new Promise(setImmediate);
  assert.deepEqual(opened, []);
  await workbench().props.onExecution('server');
  await new Promise(setImmediate);
  assert.equal(workbench().props.execution, 'server');
  assert.deepEqual(opened, []);
  assert.deepEqual(cancelled, ['archive']);
  assert.equal(d.nodes(d.exports.workbench(workbench().props)).filter(node => node.type === 'ExecutionChoice').length, 1, 'The execution selector remains available after choosing Server');
});

test('an observation the auto queue will run locally opens in this browser without asking where to run it', async () => {
  const job = { id: 'archive', state: 'ready', sourceName: 'LCO-night.zip', artifacts: [] };
  const queued = state => [{ id: 'archive', name: 'LCO-night.zip', addedAt: 1, state, execution: 'browser' }];
  const open = async (windowMocks) => {
    const opened = [];
    const d = dashboard({ loading: false, pathname: '/observations/archive', jobs: [job], user: { id: 'owner' } }, async url => Response.json(url === '/api/auth/session' ? { user: { id: 'owner' } } : (url === '/api/jobs' || url === '/api/jobs?snapshot=1') ? { jobs: [job] } : { job }), {
      openBrowser: async id => opened.push(id), location: { pathname: '/observations/archive', href: 'https://example.test/observations/archive', search: '' }, history: { replaceState() {} }, ...windowMocks,
    });
    const workbench = d.render().find(node => node.props.value?.pages?.workbench).props.value.pages.workbench;
    d.flushEffects();
    await new Promise(setImmediate);
    return { awaiting: workbench.props.awaitingExecutionChoice, card: workbench.props.browserContent.props.awaitingChoice, opened };
  };
  assert.deepEqual(await open({ autoMode: true, autoQueue: queued('waiting') }), { awaiting: false, card: false, opened: ['archive'] });
  assert.deepEqual(await open({ autoMode: true, autoQueue: queued('working') }), { awaiting: false, card: false, opened: ['archive'] });
  //stopped or server entry or auto off
  assert.deepEqual(await open({ autoMode: true, autoQueue: queued('review') }), { awaiting: true, card: true, opened: [] });
  assert.deepEqual(await open({ autoMode: true, autoQueue: [{ ...queued('waiting')[0], execution: 'server' }] }), { awaiting: true, card: true, opened: [] });
  assert.deepEqual(await open({ autoMode: false, autoQueue: queued('waiting') }), { awaiting: true, card: true, opened: [] });
});

test('auto mode drives the normal review page while it is open, and hands it back on request', () => {
  const job = { id: 'night', state: 'ready', sourceName: 'night.zip', artifacts: [] };
  const released = [], reported = [];
  const stage = windowMocks => {
    const d = dashboard({}, async () => Response.json({}), { releaseAutoItem: (...args) => released.push(args), reportAutoReview: (...args) => reported.push(args), ...windowMocks });
    return d.nodes(d.exports.stage({ job, observerCode: 'DOEJ', disabled: false, onConnect() {}, onStart: async () => {} }));
  };
  const review = tree => tree.find(node => node.props && 'onStart' in node.props && 'connected' in node.props);
  const text = tree => tree.map(node => typeof node.props?.children === 'string' ? node.props.children : Array.isArray(node.props?.children) ? node.props.children.filter(child => typeof child === 'string').join('') : '').join(' ');

  //not current queue observation so ordinary review
  const plain = stage({});
  assert.equal(review(plain).props.auto, false);
  assert.ok(plain.some(node => node.type === 'AutoHost' && node.props.id === 'night'), 'The page tells the queue its review is on screen');
  assert.doesNotMatch(text(plain), /Auto mode/);

  //queue turn with page open
  const driven = stage({ autoDriving: 'night', autoStage: { userId: 'user', elsewhere: false, lanes: [{ id: 'night', message: 'Excluding flagged frames', percent: null, reviewing: true, headless: false }] } });
  assert.equal(review(driven).props.auto, true);
  assert.notEqual(review(driven).props.headless, true);
  review(driven).props.onAuto({ state: 'working', message: 'Choosing stars' });
  assert.deepEqual(reported, [['user', 'night', { state: 'working', message: 'Choosing stars' }]]);
  assert.match(text(driven), /Auto mode is taking these steps\./);
  driven.find(node => node.type === 'button' && node.props.children === 'Review it myself').props.onClick();
  assert.deepEqual(released, [['user', 'night']]);

  //hidden copy holds review so no steps
  const handing = stage({ autoStage: { userId: 'user', elsewhere: false, lanes: [{ id: 'night', message: 'Checking frames', percent: null, reviewing: true, headless: true }, { id: 'other', message: 'Registered 4 of 75 frames', percent: 12, reviewing: false, headless: false }] } });
  assert.equal(review(handing), undefined);
  assert.ok(handing.some(node => node.type === 'AutoHost' && node.props.id === 'night'), 'The page still announces itself so the hidden copy lets go');
});

test('a deleted observation leaves the list at once, deletions do not wait for one another, and a failed one comes back', async () => {
  const run = id => ({ id, state: 'succeeded', progress: 100, sourceName: id === 'b' ? 'Liverpool-WASP-b-2026-11-04.zip' : `${id}.zip`, target: `WASP-${id} b`, createdAt: '2026-12-17T00:00:00Z', updatedAt: '2026-12-17T00:00:00Z', artifacts: [] });
  const requests = [], answers = {};
  const fetcher = (url, options = {}) => {
    if (options.method !== 'DELETE') return Promise.resolve(Response.json({ jobs: [] }));
    requests.push(String(url));
    //server answers deletions only when test says
    return new Promise(resolve => { answers[String(url)] = resolve; });
  };
  const d = dashboard({ jobs: [run('a'), run('b'), run('c')], user: { id: 'user', observerCode: 'DOEJ' }, loading: false }, fetcher);
  const index = () => d.render().find(node => node.props?.value?.pages?.observations).props.value.pages.observations;
  const listed = () => index().props.jobs.map(job => job.id);
  const turn = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };
  assert.deepEqual(listed(), ['a', 'b', 'c']);
  //row already gone before server answers
  index().props.onDelete(d.states.jobs[0]);
  await turn();
  assert.deepEqual(listed(), ['b', 'c']);
  assert.deepEqual(requests, ['/api/jobs/a']);
  assert.equal(d.states.jobAction, null, 'Nothing else on the page is held up');
  //second deletion starts while first runs
  index().props.onDelete(d.states.jobs[1]);
  await turn();
  assert.deepEqual(listed(), ['c']);
  assert.deepEqual(requests, ['/api/jobs/a', '/api/jobs/b?badData=true']);
  //repeat delete on running one sends nothing
  index().props.onDelete(d.states.jobs[0]);
  await turn();
  assert.equal(requests.length, 2);
  //list holding both restores neither
  assert.deepEqual(d.states.jobs.map(job => job.id), ['a', 'b', 'c']);
  assert.deepEqual(listed(), ['c']);
  //second finishes first and first row returns
  answers['/api/jobs/b?badData=true'](Response.json({ removed: true }));
  await turn();
  assert.deepEqual(d.states.jobs.map(job => job.id), ['a', 'c']);
  assert.match(d.states.toast, /Dataset marked as bad/);
  answers['/api/jobs/a'](Response.json({ error: 'Cancel the reduction before deleting it.' }, { status: 409 }));
  await turn();
  assert.deepEqual(listed(), ['a', 'c']);
  assert.equal(d.states.toast, 'WASP-a b: Cancel the reduction before deleting it.');
  //can delete again after refusal
  index().props.onDelete(d.states.jobs[0]);
  await turn();
  assert.deepEqual(listed(), ['c']);
  assert.equal(requests.length, 3);
});

test('a deletion the server refuses as busy is asked for again while its row stays out of the list', async () => {
  const run = id => ({ id, state: 'failed', progress: 100, sourceName: `Liverpool-HAT-P-1-2012-05-${id}.zip`, target: 'HAT-P-1', createdAt: '2026-12-17T00:00:00Z', updatedAt: '2026-12-17T00:00:00Z', artifacts: [] });
  const requests = [];
  //worker busy with storage upkeep
  const fetcher = (url, options = {}) => {
    if (options.method !== 'DELETE') return Promise.resolve(Response.json({ jobs: [] }));
    requests.push(String(url));
    return Promise.resolve(requests.length <= 3 ? Response.json({ error: 'The server is busy. Try deleting it again in a moment.' }, { status: 503 }) : Response.json({ removed: true }));
  };
  const d = dashboard({ jobs: [run('10'), run('keep')], user: { id: 'user', observerCode: 'DOEJ' }, loading: false }, fetcher);
  const index = () => d.render().find(node => node.props?.value?.pages?.observations).props.value.pages.observations;
  const listed = () => index().props.jobs.map(job => job.id);
  const turn = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };
  index().props.onDelete(d.states.jobs[0]);
  await turn();
  const pauses = [];
  for (let i = 0; i < 40 && requests.length < 4; i++) {
    const delay = d.advanceTimer();
    if (delay >= 5_000) pauses.push(delay);
    await turn();
    //row stays hidden while asked again
    assert.deepEqual(listed(), ['keep']);
  }
  assert.equal(requests.length, 4);
  assert.deepEqual(pauses, [5_000, 10_000, 20_000]);
  assert.deepEqual(d.states.jobs.map(job => job.id), ['keep']);
  assert.match(d.states.toast, /Dataset marked as bad/);
});

test('deleting many observations at once hides them all immediately and asks the account for four at a time', async () => {
  const run = id => ({ id, state: 'failed', progress: 100, sourceName: `Liverpool-HAT-P-1-2012-05-${id}.zip`, target: 'HAT-P-1', createdAt: '2026-12-17T00:00:00Z', updatedAt: '2026-12-17T00:00:00Z', artifacts: [] });
  const ids = ['10', '11', '12', '13', '14', '15', '16'];
  const requests = [], answers = {};
  const fetcher = (url, options = {}) => {
    if (options.method !== 'DELETE') return Promise.resolve(Response.json({ jobs: [] }));
    requests.push(String(url));
    return new Promise(resolve => { answers[String(url)] = resolve; });
  };
  const d = dashboard({ jobs: [...ids.map(run), { ...run('keep'), state: 'ready' }], user: { id: 'user', observerCode: 'DOEJ' }, loading: false }, fetcher);
  const index = () => d.render().find(node => node.props?.value?.pages?.observations).props.value.pages.observations;
  const listed = () => index().props.jobs.map(job => job.id);
  const turn = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };
  index().props.onDeleteAll(d.states.jobs.filter(job => job.id !== 'keep'));
  await turn();
  //rows vanish before account answers
  assert.deepEqual(listed(), ['keep']);
  assert.deepEqual(requests, ['10', '11', '12', '13'].map(id => `/api/jobs/${id}?badData=true`));
  //each answer lets next one start
  answers['/api/jobs/11?badData=true'](Response.json({ removed: true }));
  await turn();
  assert.equal(requests.at(-1), '/api/jobs/14?badData=true');
  assert.equal(requests.length, 5);
  //refused one returns and rest continue
  answers['/api/jobs/10?badData=true'](Response.json({ error: 'Could not delete this observation.' }, { status: 502 }));
  for (const id of ['12', '13', '14']) answers[`/api/jobs/${id}?badData=true`](Response.json({ removed: true }));
  await turn();
  for (const id of ['15', '16']) answers[`/api/jobs/${id}?badData=true`](Response.json({ removed: true }));
  await turn();
  assert.equal(requests.length, 7);
  assert.deepEqual(listed(), ['10', 'keep']);
  assert.deepEqual(d.states.jobs.map(job => job.id), ['10', 'keep']);
});

test('clearing exhausted runs skips archive flags and preserves a refused deletion in the queue', async () => {
  const requests = [];
  const jobs = ['offloaded', 'fit', 'saturated', 'refused'].map(id => ({ id, target: id, progress: 18,
    sourceName: 'LCO-night.zip', createdAt: '2026-12-17T00:00:00Z', state: id === 'fit' ? 'failed' : 'ready',
    ...(id === 'offloaded' ? { execution: { kind: 'local', runtime: 'browser' } } : {}) }));
  const mocks = { autoQueue: jobs.map(({ id }) => ({ id, state: 'failed',
    ...(id === 'saturated' ? { bad: 'Target saturated throughout' } : { exhausted: true, reviewReason: 'Too few usable frames' }) })),
    stopBrowser: async () => assert.fail('offloaded observations have no active browser workspace') };
  const d = dashboard({ jobs, user: { id: 'user', observerCode: 'DOEJ' }, loading: false }, async (url, options = {}) => {
    if (options.method !== 'DELETE') return Response.json({ jobs: [] });
    requests.push(String(url));
    return String(url).includes('refused') ? Response.json({ error: 'Busy' }, { status: 409 }) : Response.json({ removed: true });
  }, mocks);
  const index = d.render().find(node => node.props?.value?.pages?.observations).props.value.pages.observations;
  index.props.onDelete(jobs[0]);
  index.props.onDeleteAll(jobs.slice(1));
  for (let n = 0; n < 6; n++) await new Promise(setImmediate);
  assert.deepEqual(requests.sort(), ['/api/jobs/fit', '/api/jobs/offloaded', '/api/jobs/refused', '/api/jobs/saturated?badData=true']);
  assert.deepEqual(mocks.autoQueue.map(item => item.id), ['refused']);
  assert.deepEqual(d.states.jobs.map(job => job.id), ['refused']);
});

test('a failed observation back in the auto queue is opened as waiting to run again, and its row says so', () => {
  const queue = {};
  const d = dashboard({}, async () => Response.json({}), queue);
  const job = { id: 'night', state: 'failed', progress: 3, sourceName: 'MicroObservatory-WASP-50-2026-12-10.zip', createdAt: '2026-12-17T00:00:00Z', updatedAt: '2026-12-17T00:00:00Z', artifacts: [], message: 'Import failed', error: 'The observation archive does not exist.' };
  const step = () => d.nodes(d.exports.stage({ job, userId: 'user', observerCode: 'DOEJ', disabled: false, onConnect() {}, onStart: async () => {}, onRetry() {}, onReset() {} })).find(node => node.type?.name === 'FailureStep');
  const row = () => d.nodes(d.exports.index({ jobs: [job], browserJobIds: [], loading: false, user: { id: 'user' }, section: 'activity', onSection() {}, onNew() {}, onSignIn() {} }))
    .filter(node => node.type === 'small').map(node => node.props.children);
  assert.equal(step().props.queued, false);
  assert.ok(row().includes('Open for details'));
  queue.autoRetrying = new Set(['night']);
  queue.autoQueue = [{ id: 'night', state: 'waiting' }];
  //switch off means retry by hand
  assert.equal(step().props.queued, false);
  queue.autoMode = true;
  assert.equal(step().props.queued, true);
  //row reads same either way
  for (const on of [true, false]) {
    queue.autoMode = on;
    assert.ok(row().includes('Waiting to run again'));
    assert.equal(row().includes('Open for details'), false);
  }
});

test('failed measurements keep their diagnostics and invalid times stay separate', () => {
  const queue = {};
  const d = dashboard({}, async () => Response.json({}), queue);
  const row = job => {
    const tree = d.nodes(d.exports.index({ jobs: [job], browserJobIds: [], loading: false, user: { id: 'user' }, section: 'activity', onSection() {}, onNew() {}, onSignIn() {} }));
    const pill = tree.find(node => node.type === 'span' && String(node.props.className).startsWith('job-state'));
    if (pill.props.children === 'failed') assert.equal(pill.props.className, 'job-state job-state--failed');
    return [pill.props.children, pill.props.title, tree.find(node => node.type === 'AutoQueueRow').props.bad];
  };
  const failed = error => ({ id: 'night', state: 'failed', progress: 60, sourceName: 'night.zip', target: 'TRAPPIST-1 e', createdAt: '2026-12-17T00:00:00Z', updatedAt: '2026-12-17T00:00:00Z', artifacts: [], message: 'EXOTIC stopped', error });
  assert.deepEqual(row(failed('No usable target measurement was found in any retained frame.')), ['failed', 'Target not measurable', 'Target not measurable']);
  assert.deepEqual(row(failed('EXOTIC lost the target star in 12 of 60 frames.')), ['failed', 'Target lost', 'Target lost']);
  for (const [error, progress, label] of [
    ['QhullError: QH6154 Qhull precision error: Initial simplex is flat', 24, 'Limb darkening unavailable'],
    ['Failed to find a solution in 10000 loops', 76, 'Orbit fit failed'],
    ['Retained science frames have different GAIN; reduce each detector/filter group separately.', 19, 'Mixed detector gains'],
  ]) assert.deepEqual(row({ ...failed(error), progress }), ['failed', label, label]);
  assert.deepEqual(row(failed('Frame has invalid exposure timing metadata.')), ['bad data', 'Frame times unusable', 'Frame times unusable']);
  assert.deepEqual(row(failed('The browser science worker stopped. Retry to restore the observation.')), ['failed', undefined, null]);
  assert.deepEqual(row({ ...failed(null), state: 'ready' }), ['ready', undefined, null]);
  for (const stop of [{ state: 'review' }, { state: 'failed', exhausted: true }]) {
    queue.autoQueue = [{ id: 'night', ...stop }];
    assert.deepEqual(row({ ...failed(null), state: 'ready' }), ['bad data', undefined, null]);
    assert.deepEqual(row({ ...failed(null), state: 'succeeded' }), ['succeeded', undefined, null]);
  }
  queue.autoQueue = [];
  queue.autoMode = true;
  assert.deepEqual(row(failed('Service unavailable')), ['failed', undefined, null]);
  //back in queue so stops saying failed
  queue.autoRetrying = new Set(['night']);
  queue.autoQueue = [{ id: 'night', state: 'waiting' }];
  assert.deepEqual(row(failed('This complete sequence needs about 1.5 GB free for import, review and reduction; 1.4 GB is available.')), ['waiting', undefined, null]);
  assert.deepEqual(row({ ...failed(null), state: 'succeeded' }), ['succeeded', undefined, null]);
  //auto opening it so pill shows running
  queue.autoOpening = new Set(['night']);
  assert.deepEqual(row({ ...failed(null), state: 'ready' }), ['running', undefined, null]);
  assert.deepEqual(row(failed('The browser science worker stopped. Retry to restore the observation.')), ['running', undefined, null]);
  assert.deepEqual(row({ ...failed(null), state: 'succeeded' }), ['succeeded', undefined, null]);
});

test('a completed fit with no predicted transit in the frames shows a warning and can still be submitted', () => {
  const d = dashboard({}, async () => Response.json({}));
  const job = { id: 'qatar', state: 'succeeded', target: 'Qatar-1 b', sourceName: 'qatar.zip', updatedAt: '2026-11-12T05:00:00Z',
    artifacts: [{ kind: 'report', path: 'output/AAVSO_Qatar-1 b.txt' }, { kind: 'plot', path: 'output/FinalLightCurve_Qatar-1 b.png' }],
    quality: { radiusRatio: 0.14, radiusRatioUncertainty: 0.01, transitOutsideFrames: true } };
  const nodes = d.nodes(d.exports.result({ job, connected: true, checkingSubmission: false }));
  const caution = tree => { const { planet, transitOutsideFrames } = tree.find(node => node.type === 'ResultCaution').props; return [planet, transitOutsideFrames]; };
  assert.deepEqual(caution(nodes), ['Qatar-1 b', true]);
  assert.ok(nodes.some(node => node.type === 'ResultPlot'), 'The light curve is shown');
  assert.equal(nodes.find(node => node.props?.className === 'primary-button result-submit').props.disabled, false);
  const ordinary = d.nodes(d.exports.result({ job: { ...job, quality: { ...job.quality, transitOutsideFrames: false } }, connected: true, checkingSubmission: false }));
  assert.deepEqual(caution(ordinary), ['Qatar-1 b', false]);
});


test('a completed reduction shows the EXOTIC corner plot underneath the light curve', () => {
  const gallery = compile('../src/lib/gallery.ts', {});
  const d = dashboard({}, async () => Response.json({}), { gallery });
  const job = { id: 'qatar', state: 'succeeded', target: 'Qatar-1 b', sourceName: 'qatar.zip', updatedAt: '2026-11-12T06:00:00Z',
    artifacts: [{ kind: 'plot', path: 'output/FinalLightCurve_Qatar-1 b_2026-10-24.png', name: 'FinalLightCurve_Qatar-1 b_2026-10-24.png' },
      { kind: 'other', path: 'output/temp/Triangle_Qatar-1 b_2026-10-24.png', name: 'Triangle_Qatar-1 b_2026-10-24.png' },
      { kind: 'report', path: 'output/AAVSO_Qatar-1 b.txt', name: 'AAVSO_Qatar-1 b.txt' }] };
  const nodes = d.nodes(d.exports.result({ job, connected: true, checkingSubmission: false }));
  const plots = nodes.filter(node => node.type === 'ResultPlot');
  assert.deepEqual(plots.map(plot => plot.props.label), ['Light curve', 'Corner plot']);
  assert.match(decodeURIComponent(plots[1].props.url), /output\/temp\/Triangle_Qatar-1 b_2026-10-24\.png/);
  assert.equal(nodes.some(node => node.props?.className === 'record-tabs'), false, 'Both plots show without switching tabs');
  const lightOnly = d.nodes(d.exports.result({ job: { ...job, artifacts: job.artifacts.filter(item => !item.path.includes('Triangle')) }, connected: true, checkingSubmission: false }));
  assert.deepEqual(lightOnly.filter(node => node.type === 'ResultPlot').map(plot => plot.props.label), ['Light curve']);
});
