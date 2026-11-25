import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FramePreviewCache, framePreviewBytes, framePreviewKey, framePreloadIndices, allFramePreloadIndices } from "../src/lib/frame-preview-cache.ts";
import { catalogHost, validateAidReference } from "../src/lib/reference-aids.ts";

const frame = (index) => ({
  index, file: `frame-${index}.fits`, width: 1, height: 1,
  pixels: { encoding: "base64", dtype: "float64-le", data: Buffer.alloc(8).toString("base64") },
});

test("swapping loaded frames fetches each only once and keeps the same payload objects", async () => {
  const cache = new FramePreviewCache();
  const first = frame(0), second = frame(1);
  let fetches = 0;
  const load = (key, value) => cache.load(key, async () => { fetches++; return value; });
  await load("a", first); await load("b", second);
  for (let count = 0; count < 5; count++) {
    assert.strictEqual(await load("a", first), first);
    assert.strictEqual(await load("b", second), second);
  }
  assert.equal(fetches, 2);
});

test("cache keys isolate observations, review revisions, retries and indices", () => {
  const baseline = framePreviewKey("job-a", "revision-a", 0, 1);
  for (const key of [framePreviewKey("job-b", "revision-a", 0, 1), framePreviewKey("job-a", "revision-b", 0, 1),
    framePreviewKey("job-a", "revision-a", 1, 1), framePreviewKey("job-a", "revision-a", 0, 2), framePreviewKey("job-a", "revision-a", 0, 1, "calibrated"),
    framePreviewKey("job-a", "revision-a", 0, 1, "uploaded", "preview")]) assert.notEqual(key, baseline);
});

test("the memory budget evicts the least recently viewed frame", async () => {
  const a = frame(0), b = frame(1), c = frame(2);
  const cache = new FramePreviewCache(framePreviewBytes(a) * 2);
  await cache.load("a", async () => a); await cache.load("b", async () => b);
  assert.strictEqual(cache.get("a"), a);
  await cache.load("c", async () => c);
  assert.equal(cache.get("b"), undefined);
  assert.strictEqual(cache.get("a"), a);
  assert.strictEqual(cache.get("c"), c);
});

test("an oversized current frame is still reusable, without retaining older frames", async () => {
  const cache = new FramePreviewCache(1);
  const a = frame(0), b = frame(1);
  await cache.load("a", async () => a);
  assert.strictEqual(cache.get("a"), a);
  await cache.load("b", async () => b);
  assert.equal(cache.get("a"), undefined);
  assert.strictEqual(cache.get("b"), b);
});

test("failed and aborted loads can be retried instead of caching an error", async () => {
  const cache = new FramePreviewCache();
  await assert.rejects(cache.load("a", async () => { throw new Error("Aborted"); }), /Aborted/);
  assert.equal(cache.get("a"), undefined);
  const a = frame(0);
  assert.strictEqual(await cache.load("a", async () => a), a);
});

test("retry clears frames and rejects stale in-flight cache writes", async () => {
  const cache = new FramePreviewCache();
  await cache.load("a", async () => frame(0));
  let resolve;
  const pending = new Promise((complete) => { resolve = complete; });
  const load = cache.load("b", () => pending);
  cache.clear();
  resolve(frame(1));
  await load;
  assert.equal(cache.get("a"), undefined);
  assert.equal(cache.get("b"), undefined);
});

test("prefetch and navigation share an in-flight preview request", async () => {
  const cache = new FramePreviewCache();
  let resolve, fetches = 0;
  const pending = new Promise(done => { resolve = done; });
  const prefetch = cache.load("next", async () => { fetches++; return pending; });
  const navigation = cache.load("next", async () => { fetches++; return frame(1); });
  await Promise.resolve();
  assert.equal(fetches, 1);
  const next = frame(1); resolve(next);
  assert.strictEqual(await prefetch, next);
  assert.strictEqual(await navigation, next);
  assert.strictEqual(cache.get("next"), next);
});

test("scrubbing cancels obsolete requests without cancelling the retained preload", async () => {
  const cache = new FramePreviewCache();
  const signals = [], finish = [];
  const load = key => cache.load(key, signal => new Promise(resolve => { signals.push(signal); finish.push(resolve); }));
  const old = load("old"), next = load("next");
  await Promise.resolve();
  cache.retainRequests(["next"]);
  assert.equal(signals[0].aborted, true);
  assert.equal(signals[1].aborted, false);
  finish[0](frame(0)); finish[1](frame(1)); await Promise.all([old, next]);
  assert.equal(cache.get("old"), undefined);
  assert.equal(cache.get("next").index, 1);
  const replacement = await cache.load("old", async () => frame(2));
  assert.equal(replacement.index, 2);
});

test("the integrated review retains manual selection and optional image tools", () => {
  const review = readFileSync(new URL("../src/components/observation-selection.tsx", import.meta.url), "utf8");
  const viewer = readFileSync(new URL("../src/components/fits-frame-viewer.tsx", import.meta.url), "utf8");
  assert.ok(review.includes("<FitsFrameViewer"));
  assert.ok(review.includes("<ReferenceAids"));
  assert.ok(review.includes("excluded_frames: excluded"));
  assert.ok(review.includes("setTargetInputs([\"\", \"\"])"));
  assert.ok(review.includes("setComparisons([])"));
  assert.ok(viewer.includes('aria-label="Black display cutoff"'));
  assert.ok(viewer.includes('aria-label="White display cutoff"'));
  assert.ok(!review.includes("solution.state !=="));
  assert.ok(!review.includes("calibrated: showCalibrated"));
});

test("catalog identity follows the selected full planet name without guessing a suffix", () => {
  assert.equal(catalogHost("  WASP-12 b  "), "WASP-12");
  assert.equal(catalogHost("WASP-12 c"), "WASP-12");
  assert.equal(catalogHost("WASP-12"), null);
  assert.equal(catalogHost(""), null);
});

test("a late guide response for the old planet is rejected even on the same reference frame", () => {
  const reference = { reference_file: "reference.fits", frame_review_revision: "revision", width: 10, height: 10, planet_name: "WASP-12 b" };
  assert.throws(() => validateAidReference({ ...reference, planet_name: "WASP-10 b" }, reference), /planet changed/);
  assert.doesNotThrow(() => validateAidReference({ ...reference }, reference));
  const { planet_name, ...previewReference } = reference;
  assert.equal(planet_name, "WASP-12 b");
  assert.doesNotThrow(() => validateAidReference(previewReference, previewReference));
});

test("the preload window prioritizes nearby frames, wraps and never duplicates the current frame", () => {
  assert.deepEqual(framePreloadIndices(0, 20), [1, 2, 3, 4, 5, 6, 7, 8, 19, 18, 17]);
  assert.deepEqual(framePreloadIndices(0, 3), [1, 2]);
  assert.deepEqual(framePreloadIndices(0, 2), [1]);
  assert.deepEqual(framePreloadIndices(1, 2), [0]);
  assert.deepEqual(framePreloadIndices(0, 1), []);
});

test("full-sequence preloading covers every frame once, starting at the next frame", () => {
  assert.deepEqual(allFramePreloadIndices(2, 6), [3, 4, 5, 0, 1, 2]);
  assert.deepEqual(allFramePreloadIndices(-1, 3), [0, 1, 2]);
  assert.deepEqual(allFramePreloadIndices(0, 0), []);
});

test("preloaded frames survive memory eviction without another image request", async () => {
  const disk = new Map();
  const storage = {get: async key => structuredClone(disk.get(key)), put: async (key, frame) => {disk.set(key, structuredClone(frame));}, clear: async () => disk.clear()};
  const cache = new FramePreviewCache(framePreviewBytes(frame(0)) * 2, storage);
  let requests = 0;
  for (let index = 0; index < 200; index++) await cache.load(String(index), async () => {requests++; return frame(index);});
  assert.equal(cache.get('0'), undefined);
  assert.equal(disk.size, 200);
  for (let index = 0; index < 200; index++) {
    const value = await cache.load(String(index), async () => {throw new Error('Playback went back to the server');});
    assert.equal(value.index, index);
  }
  assert.equal(requests, 200);
  cache.clear();
  assert.equal(disk.size, 0);
});

test("a failed disk write is retryable and never marks an evictable frame as preloaded", async () => {
  const disk = new Map(); let fail = true;
  const cache = new FramePreviewCache(1, {get: async key => disk.get(key), clear: async () => disk.clear(),
    put: async (key, value) => {if (fail) throw new Error('Storage full'); disk.set(key, value);}});
  await assert.rejects(cache.load('first', async () => frame(0)), /Storage full/);
  assert.equal(cache.get('first'), undefined);
  fail = false;
  assert.equal((await cache.load('first', async () => frame(0))).index, 0);
});

test("a preloaded frame evicted from memory is restored from disk without a request", async () => {
  const disk = new Map();
  const storage = {get: async key => structuredClone(disk.get(key)), put: async (key, value) => {disk.set(key, structuredClone(value));}, clear: async () => disk.clear()};
  const cache = new FramePreviewCache(framePreviewBytes(frame(0)), storage);
  await cache.load('first', async () => frame(0));
  await cache.load('second', async () => frame(1));
  assert.equal(cache.get('first'), undefined, 'The first frame left memory');
  assert.equal((await cache.stored('first')).index, 0);
  assert.equal(cache.get('first').index, 0, 'The restored frame is shown immediately afterwards');
  assert.equal(await cache.stored('never-loaded'), undefined);
});
