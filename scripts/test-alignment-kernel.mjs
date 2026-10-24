import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { build } from "esbuild";
import { createAlignmentMedian, alignmentMedianBytes, installAlignmentMedian } from "../services/worker/app/exotic_alignment_kernel.mjs";

function pixels(values) {
  const bytes = new Uint8Array(values.buffer, values.byteOffset, values.byteLength);
  const handle = { released: 0, acquired: 0, getBuffer(type) {
    assert.equal(type, "u8"); this.acquired++;
    return { data: bytes, release: () => this.released++ };
  } };
  return handle;
}

function expected(values, height, width) {
  const result = [];
  for (let y = 0; y < height - 4; y++) for (let x = 0; x < width - 4; x++) {
    const samples = [];
    for (let dy = 0; dy < 5; dy++) for (let dx = 0; dx < 5; dx++) samples.push(values[(y + dy) * width + x + dx]);
    const value = samples.sort((a, b) => a - b)[12];
    result.push(value === 0 ? 0 : value);
  }
  return new Uint8Array(new Float64Array(result).buffer);
}

test("SIMD and odd-width tail select the exact middle sample, including extreme finite values", async () => {
  const filter = await createAlignmentMedian(); assert.ok(filter);
  const extremes = [-0, 0, Number.MIN_VALUE, -Number.MIN_VALUE, Number.MAX_VALUE, -Number.MAX_VALUE, 1, -1];
  for (const [height, width] of [[5, 5], [5, 6], [7, 9], [28, 31], [36, 36]]) {
    const values = Float64Array.from({ length: height * width }, (_, i) => extremes[(i * 17 + Math.floor(i / width)) % extremes.length]);
    const before = values.slice(); const input = pixels(values);
    assert.deepEqual(filter(input, height, width), expected(values, height, width));
    assert.deepEqual(values, before); assert.equal(input.released, 1);
  }
  assert.equal(filter.statistics.calls, 5);
});

test("memory growth, later calls and caller mutations never alias returned results", async () => {
  const filter = await createAlignmentMedian();
  const height = 129, width = 130;
  const values = Float64Array.from({ length: height * width }, (_, i) => i);
  const source = pixels(values), first = filter(source, height, width), original = first.slice();
  const expectedValues = Float64Array.from({ length: (height - 4) * (width - 4) }, (_, i) => (Math.floor(i / (width - 4)) + 2) * width + i % (width - 4) + 2);
  assert.deepEqual(first, new Uint8Array(expectedValues.buffer));
  values.fill(-7); const next = filter(source, height, width); next.fill(0);
  assert.deepEqual(first, original); assert.equal(source.released, 2);
  filter.release();
  assert.deepEqual(filter(pixels(new Float64Array(25).fill(8)), 5, 5), new Uint8Array(new Float64Array([8]).buffer));
});

test("unsupported dimensions and mismatched buffers return the optional fallback", async () => {
  const filter = await createAlignmentMedian(); const input = pixels(new Float64Array(25));
  for (const dimensions of [[4, 5], [5, -1], [5.5, 5], [Infinity, 5], [4097, 4097]]) assert.equal(filter(input, ...dimensions), null);
  assert.equal(input.acquired, 0);
  assert.equal(filter(input, 6, 6), null); assert.equal(input.released, 1);
  assert.equal(filter.statistics.calls, 0);
});

test("corrupt bytes and unsupported SIMD never install another implementation", async t => {
  const bytes = alignmentMedianBytes(); bytes[bytes.length - 1] ^= 1;
  assert.equal(await createAlignmentMedian(bytes), null);
  assert.equal(await createAlignmentMedian(new Uint8Array(16385)), null);
  t.mock.method(WebAssembly, "validate", () => false);
  assert.equal(await createAlignmentMedian(), null);
});

test("optional allocation failure releases buffers and avoids repeated failures until cleanup", async t => {
  const filter = await createAlignmentMedian();
  const input = pixels(new Float64Array(129 * 130));
  const grow = t.mock.method(WebAssembly.Memory.prototype, "grow", () => { throw new RangeError("fixture allocation failure"); });
  assert.equal(filter(input, 129, 130), null); assert.equal(input.released, 1);
  assert.equal(filter(input, 129, 130), null); assert.equal(input.acquired, 1);
  assert.equal(filter.statistics.failures, 1);
  grow.mock.restore(); filter.release();
  assert.ok(filter(input, 129, 130)); assert.equal(input.released, 2);
});

test("cleanup failure cannot escape into a scientific call", async () => {
  const filter = await createAlignmentMedian(); const input = pixels(new Float64Array(25));
  input.getBuffer = () => ({ data: new Uint8Array(200), release() { throw new Error("fixture release failure"); } });
  assert.deepEqual(filter(input, 5, 5), new Uint8Array(8));
  assert.equal(filter(input, 5, 5), null); assert.equal(filter.statistics.failures, 1);
});

test("host installation configures only the optional median callback", async () => {
  const globals = new Map(), calls = [];
  const filter = await installAlignmentMedian({ globals: { set: (key, value) => globals.set(key, value) }, runPython: code => calls.push(code) });
  assert.ok(filter); assert.equal(globals.get("_host_alignment_median"), filter);
  assert.match(calls[0], /exotic_alignment\.host_median = _host_alignment_median/);
  assert.equal(await installAlignmentMedian({ globals: { set() { throw new Error("unavailable interpreter"); } } }), null);
});

test("the classic browser worker bundle uses the identical checked kernel", async () => {
  const result = await build({ entryPoints: ["services/worker/app/exotic_alignment_kernel.mjs"], bundle: true, minify: true,
    write: false, format: "iife", globalName: "AlignmentMedianKernel", platform: "browser", target: ["es2022"] });
  const context = vm.createContext({ Uint8Array, WebAssembly, crypto: globalThis.crypto, atob: globalThis.atob });
  vm.runInContext(new TextDecoder().decode(result.outputFiles[0].contents), context);
  const filter = await context.AlignmentMedianKernel.createAlignmentMedian(); assert.ok(filter);
  const values = Float64Array.from({ length: 35 }, (_, i) => (i * 17) % 11);
  assert.deepEqual(filter(pixels(values), 5, 7), expected(values, 5, 7));
});
