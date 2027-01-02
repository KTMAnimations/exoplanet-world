import test from "node:test";
import assert from "node:assert/strict";
import { apiErrorMessage, conciseErrorMessage, readApiPayload, readApiResponse, ApiResponseError } from "../src/lib/api-response.ts";
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { autoStep } from '../src/lib/auto-queue.ts';

test("a confirmed tracking loss survives browser error formatting without rerunning the fit", () => {
  const log = [
    "PythonError: Traceback (most recent call last):",
    '  File "/science/engine.py", line 584, in reduce',
    "ValueError: EXOTIC reduction failed: LostTarget: EXOTIC lost the target star in 51 of 60 frames: it was measuring empty sky. The telescope drifted or the frames' sky coordinates are wrong, and EXOTIC's image alignment could not recover the star.",
  ].join("\n");
  const error = apiErrorMessage(new Error(log), "Local computation failed");
  assert.match(error, /^EXOTIC lost the target star in 51 of 60 frames\./);
  assert.equal(conciseErrorMessage(error), error);
  const step = autoStep({ execution: "browser", state: "working" }, { state: "failed", error });
  assert.equal(step.bad, "Target lost");
  assert.equal(autoStep({ execution: "browser", state: "working" }, {
    state: "failed", error: conciseErrorMessage(log + "\nRuntimeError: catalog unavailable")
  }).kind, "restore");
});

test("proxy HTML produces an actionable HTTP error", async () => {
  await assert.rejects(readApiResponse(new Response("<!DOCTYPE html><h1>Gateway Timeout</h1>", { status: 504 }), "Could not preview this frame"), error => {
    assert.equal(error.status, 504);
    assert.ok(error instanceof ApiResponseError);
    assert.match(error.message, /preview this frame.*timed out/);
    assert.doesNotMatch(error.message, /HTTP|html|Gateway/);
    assert.match(error.cause, /Gateway Timeout/);
    return true;
  });
});
test("API JSON errors keep their explanation", async () => {
  await assert.rejects(readApiResponse(Response.json({ error: "Observation not found." }, { status: 404 }), "Could not load"), /Observation not found/);
});
test("valid JSON reaches the caller", async () => {
  assert.deepEqual(await readApiResponse(Response.json({ file: "corot.fits" }), "Could not load"), { file: "corot.fits" });
});

test("oversized Local inputs offer Server without exposing byte counts", async () => {
  const raw = "Dataset is larger than this browser's 768 MiB limit (1503238553 bytes).";
  assert.equal(conciseErrorMessage(raw), "Dataset too large for Local. Use Server.");
  await assert.rejects(readApiResponse(Response.json({ error: raw }, { status: 413 }), "Could not switch"), error => {
    assert.equal(error.status, 413);
    assert.equal(error.message, "Dataset too large for Local. Use Server.");
    return true;
  });
});

test("transport failures show the action without browser exception jargon", () => {
  assert.match(apiErrorMessage(new DOMException("signal timed out", "TimeoutError"), "Could not calibrate"), /Could not calibrate.*timed out.*Try again/);
  assert.match(apiErrorMessage(new TypeError("Load failed"), "Could not upload"), /Could not upload.*connection/);
  assert.doesNotMatch(apiErrorMessage(new SyntaxError("Unexpected token '<'"), "Could not connect"), /Unexpected token|</);
  assert.equal(apiErrorMessage(new Error("Select a target first."), "Could not suggest"), "Select a target first.");
});

test("submission payload parsing preserves the durable state even on an HTTP error", async () => {
  const payload = { job: { submission: { state: "uncertain" } }, error: "Receipt unavailable." };
  assert.deepEqual(await readApiPayload(Response.json(payload, { status: 502 }), "Could not submit"), payload);
  await assert.rejects(readApiResponse(Response.json(payload, { status: 502 }), "Could not submit"), /Receipt unavailable/);
});

test('cancellation, timeout and a programming TypeError remain distinct', () => {
  assert.equal(apiErrorMessage(new DOMException('User left the page', 'AbortError'), 'Could not load'), 'Request cancelled.');
  assert.doesNotMatch(apiErrorMessage(new TypeError('Cannot read properties of undefined'), 'Could not load'), /connection|undefined/);
  assert.match(apiErrorMessage({ name: 'TimeoutError', message: 'Expired' }, 'Could not load.'), /load\. Request timed out/);
  assert.doesNotMatch(apiErrorMessage(new Error(), 'Could not load'), /\.\./);
});

test('HTML and plain-text authentication failures give the right recovery action', async () => {
  for (const response of [new Response('<html>Login</html>', { status: 401 }), new Response('Sign in to continue.', { status: 401 })]) {
    await assert.rejects(readApiResponse(response, 'Could not load'), error => error.status === 401 && /Sign in/.test(error.message) && !/unexpected|JSON|HTTP/.test(error.message));
  }
  await assert.rejects(readApiResponse(new Response('<html>Denied</html>', { status: 403 }), 'Could not load'), /Access denied/);
  await assert.rejects(readApiResponse(new Response('<html>Rate limited</html>', { status: 429 }), 'Could not load'), /Too many requests/);
  await assert.rejects(readApiResponse(new Response('', { status: 507 }), 'Could not upload'), /Storage is low/);
});

test('invalid successful payloads fail explicitly while empty command responses are accepted', async () => {
  for (const value of [null, [], 'not an object']) await assert.rejects(readApiResponse(Response.json(value), 'Could not load'), /Invalid response/);
  assert.deepEqual(await readApiResponse(new Response(null, { status: 204 }), 'Could not delete'), {});
  await assert.rejects(readApiResponse(Response.json({ detail: [{ loc: ['body', 'target'], msg: 'Field required' }] }, { status: 422 }), 'Could not start'), /target: Field required/);
  await assert.rejects(readApiResponse(Response.json({ error: '' }, { status: 503 }), 'Could not load'), /Service unavailable/);
});

test('runtime failures stay concise without changing the original diagnostic', () => {
  const raw = 'EXOTIC reduction failed: MemoryError: Unable to allocate 797. MiB for an array with shape (2044, 2044, 25) and data type float64';
  const error = new Error(raw);
  assert.equal(apiErrorMessage(error, 'Reduction failed'), 'Not enough memory to finish this operation.');
  assert.equal(error.message, raw);
  assert.match(apiErrorMessage(new DOMException('Site quota exceeded', 'QuotaExceededError'), 'Could not save'), /Browser storage is full/);
  assert.equal(conciseErrorMessage('EXOTIC reduction failed: ValueError: Select a target first.'), 'Select a target first.');
  assert.equal(conciseErrorMessage('Traceback (most recent call last):\n  File "/private/path.py", line 2\nValueError: Invalid target coordinates.'), 'Invalid target coordinates.');
});

test('an entirely unmeasurable target has a concise message without its Python class', () => {
  const raw = 'EXOTIC reduction failed: NonFiniteReferenceStar: No usable target measurement was found in any retained frame. The selected target cores are masked or cannot be fitted; review the target and data quality.';
  const error = new Error(raw);
  assert.equal(apiErrorMessage(error, 'Reduction failed'), 'EXOTIC could not measure the selected target in any frame. Check the target selection or use another dataset.');
  assert.equal(error.message, raw);
  assert.equal(conciseErrorMessage('EXOTIC reduction failed: NonFiniteReferenceStar: Review this comparison.'), 'Review this comparison.');
});

test('a catalog fit-setup failure shows its explanation without the Python class name', () => {
  const raw = "EXOTIC reduction failed: FitSetupError: The catalog has no mid-transit time uncertainty for this planet, so EXOTIC can't set a fitting range for it. This observation can't be reduced automatically without it.";
  assert.equal(conciseErrorMessage(raw), "The catalog has no mid-transit time uncertainty for this planet, so EXOTIC can't set a fitting range for it. This observation can't be reduced automatically without it.");
  assert.equal(conciseErrorMessage('EXOTIC reduction failed: CandidateFitError: Fewer than six usable measurements remain.'), 'Fewer than six usable measurements remain.');
});

function worker(fetch) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL('../src/lib/worker.ts', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => name === '@/lib/api-response' ? { readApiPayload, apiErrorMessage } : {},
    fetch, Response, Error, AbortSignal, URLSearchParams, Blob, process: { env: {} }, setTimeout });
  return exports;
}

test('plate solving forwards only the reference bytes without retaining a Blob copy', async () => {
  const image = Buffer.from([1, 0, 255, 128, 2]).subarray(1, 4);
  const context = { reference_file: 'science/sample.fits', revision: 'a'.repeat(64) };
  const methods = [];
  const api = worker(async (url, init) => {
    methods.push(init.method);
    const target = new URL(url);
    assert.equal(target.pathname, '/browser/jobs/night/solve');
    assert.deepEqual(JSON.parse(target.searchParams.get('context')), context);
    assert.equal(init.headers['Content-Type'], 'application/fits');
    assert.equal(init.cache, 'no-store');
    if (init.method === 'POST') {
      assert.equal(init.body, image);
      assert.deepEqual([...new Uint8Array(await new Request(url, init).arrayBuffer())], [0, 255, 128]);
    } else assert.equal(init.body, undefined);
    return Response.json({ state: 'queued' });
  });
  for (const method of ['POST', 'GET', 'DELETE']) {
    const response = await api.browserPlateSolve('night', context, method, method === 'POST' ? image : undefined);
    assert.equal(response.state, 'queued');
  }
  assert.deepEqual(methods, ['POST', 'GET', 'DELETE']);
});

test('review handoff requires ownership and explicit non-preparing requests', async () => {
  const calls = [], exports = {}, older = { frames: [], calibrations: {}, filters: [] };
  const api = worker(async url => { calls.push(url.slice(url.indexOf('/jobs/'))); return Response.json(older); });
  const source = ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/review/route.ts', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(source, { exports, Response, URL, require: name => ({
    'next/server': { NextResponse: Response },
    '@/lib/worker': api,
    '@/lib/session': { requireUser: async () => ({ id: 'owner' }) },
    '@/lib/db': { query: async (_sql, [id, owner]) => ({ rows: id === 'mine' && owner === 'owner' ? [{}] : [] }) },
  })[name] });
  const read = (params, id = 'mine') => exports.GET(new Request('https://example.test/review' + params), { params: Promise.resolve({ id }) });
  assert.equal((await read('?prepare=false&handoff=true', 'other')).status, 404);
  for (const query of ['', '?handoff=true', '?prepare=false', '?prepare=false&handoff=true']) {
    const response = await read(query);
    assert.equal(response.headers.get('cache-control'), 'private, no-store');
    assert.deepEqual(await response.json(), older);
  }
  assert.deepEqual(calls, ['', '', '?prepare=false', '?prepare=false&handoff=true'].map(query => '/jobs/mine/review' + query));
});

test('worker adapters reject malformed successful replies instead of returning an empty observation', async () => {
  const api = worker(async () => new Response('<html>Not JSON</html>'));
  for (const call of [() => api.getWorkerReview('job'), () => api.workerWorkspace('job'), () => api.workerAction('job', 'report', 'GET')]) {
    const error = await call().then(() => null, error => error);
    assert.ok(error instanceof Response);
    assert.equal(error.status, 502);
    assert.match(await error.text(), /Invalid response/);
  }
});

test('safe worker reads recover from a service blip and discard the failed response body', async () => {
  let calls = 0, cancelled = 0;
  const api = worker(async () => ++calls === 1 ? new Response(new ReadableStream({ cancel() { cancelled++; } }), { status: 503 })
    : Response.json({ expired: false, restore: 'upload', expires_at: null }));
  assert.equal((await api.observationInputs('job')).expired, false);
  assert.equal(calls, 2); assert.equal(cancelled, 1);
});

test('a retry using a saved manifest preserves a busy account response', async () => {
  const detail = "Waiting for your other download to finish.";
  const api = worker(async () => Response.json({ detail }, { status: 409 }));
  const response = await api.createWorkerJob({ jobId: "night", inspectOnly: true }).catch(error => error);
  assert.ok(response instanceof Response);
  assert.equal(response.status, 409);
  assert.equal(await response.text(), detail);
});

test('only confirmed unstarted archive imports take the busy retry path', async () => {
  const request = { jobId: "night", archiveRun: "run", archiveProvider: "noirlab", inspectOnly: true };
  const lookup = () => Response.json({detail: "Archive unavailable."}, {status: 503, headers: {"X-Archive-Retry": "lookup"}});
  let calls = 0;
  const first = worker(async () => { calls++; return lookup(); });
  await assert.rejects(first.createWorkerJob(request), error => error instanceof Response && error.status === 409);
  assert.equal(calls, 1);
  const storage = worker(async () => Response.json({ detail: "Storage is low. Try again when space is available." },
    { status: 503, headers: { "X-Archive-Retry": "capacity" } }));
  await assert.rejects(storage.createWorkerJob(request), error => error instanceof Response && error.status === 409);
  const uncertain = worker(async () => {
    if (++calls === 2) throw new TypeError("Connection closed");
    return lookup();
  });
  await assert.rejects(uncertain.createWorkerJob(request), error => error instanceof Response && error.status === 502);
  assert.equal(calls, 4);
});

test('worker mutations are not replayed after an uncertain response', async () => {
  let calls = 0;
  const api = worker(async () => { calls++; return new Response('<html>Unavailable</html>', { status: 503 }); });
  await assert.rejects(api.workerAction('job', 'refit', 'POST', {}), error => error instanceof Response && error.status === 502);
  assert.equal(calls, 1);
});

test('internal worker authentication failures do not tell a signed-in user to sign in again', async () => {
  const api = worker(async () => Response.json({ detail: 'Worker authentication failed' }, { status: 401 }));
  const error = await api.getWorkerReview('job').then(() => null, error => error);
  assert.equal(error.status, 502);
  const message = await error.text();
  assert.match(message, /Processing service unavailable/);
  assert.doesNotMatch(message, /sign in|authentication|401/i);
});

test('an observation-list outage is reported without clearing saved observations', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const loadAccount = useCallback');
  const end = source.indexOf('\n  const loadGallery', start);
  const body = ts.transpileModule(source.slice(start, end), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const context = { useCallback: callback => callback, readApiResponse,
    fetch: async path => path === '/api/auth/session' ? Response.json({ user: { id: 'owner' } })
      : Response.json({ error: 'Observations unavailable.' }, { status: 503 }),
    setUser() {}, setJobs() { assert.fail('An outage must preserve the existing list'); },
    restoredAccount: { current: 'owner' }, reloadRechecks: { current: new Set() } };
  vm.createContext(context); vm.runInContext(body + '\nglobalThis.load = loadAccount;', context);
  await assert.rejects(context.load(), /Observations unavailable/);
});
