import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { decodeFitsPixels, displayByte, displayLimits, displayRgba, fitsPixelAt, pixelsForFrame, fitsClickPixel, fitsMarkerPosition, fitsPointerDragged } from "../src/lib/fits-display.ts";

const encode = (values) => {
  const bytes = Buffer.alloc(values.length * 8);
  values.forEach((value, index) => bytes.writeDoubleLE(value, index * 8));
  return bytes.toString("base64");
};

test("raw FITS values retain their precision, negatives and NaNs", () => {
  const values = [-1234.5, 4095.12500000001, NaN, 1 / 17];
  const pixels = decodeFitsPixels(encode(values), 2, 2);
  assert.deepEqual([...pixels], values);
});

test("returning to a loaded frame reuses its decoded pixels", () => {
  const frame = { width: 2, height: 1, pixels: { dtype: "float64-le", encoding: "base64", data: encode([-1234.5, 4095.12500000001]) } };
  const first = pixelsForFrame(frame);
  const other = { ...frame, pixels: { ...frame.pixels, data: encode([280, 1800]) } };
  pixelsForFrame(other);
  assert.strictEqual(pixelsForFrame(frame), first);
  assert.deepEqual([...first], [-1234.5, 4095.12500000001]);
});

test("field exposure steps are decoded into FITS row order so the viewer draws them upright", () => {
  // Top row first, as the asteroid worker emits them: 0 marks no data, 1 is the minimum, 65535 the maximum.
  const frame = { width: 2, height: 2, steps: { values: new Uint16Array([1, 65535, 0, 32768]), minimum: 10, maximum: 20 } };
  const pixels = pixelsForFrame(frame);
  assert.ok(pixels instanceof Float64Array);
  assert.deepEqual([...pixels.slice(0, 2)].map(v => Number.isNaN(v) ? "nan" : v), ["nan", 10 + 32767 * (10 / 65534)]);
  assert.deepEqual([...pixels.slice(2)], [10, 20]);
  assert.strictEqual(pixelsForFrame(frame), pixels);
  // The viewer flips rows back when drawing, so the first step row ends up at the top of the canvas.
  const rgba = displayRgba(pixels, 2, 2, 10, 20, "linear", false);
  assert.deepEqual([rgba[0], rgba[4], rgba[8], rgba[12]], [0, 255, 0, 128]);
  assert.throws(() => pixelsForFrame({ width: 2, height: 2, steps: { values: new Uint16Array(3), minimum: 0, maximum: 1 } }), /Incomplete/);
});

test("unsupported pixel formats do not enter the decoded cache", () => {
  const frame = { width: 1, height: 1, pixels: { dtype: "uint8", encoding: "base64", data: encode([123]) } };
  assert.throws(() => pixelsForFrame(frame), /Unsupported/);
});

test("invalid dimensions and truncated buffers are rejected", () => {
  assert.throws(() => decodeFitsPixels(encode([1]), 2, 2), /Incomplete/);
  for (const width of [0, -1, 1.5, Infinity]) assert.throws(() => decodeFitsPixels("", width, 2), /dimensions/);
});

test("native and fallback Base64 decoding preserve identical pixel bits and buffer validation", () => {
  const source = ts.transpileModule(readFileSync(new URL("../src/lib/fits-display.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText;
  let nativeCalls = 0, fallbackCalls = 0;
  class NativeBytes extends Uint8Array {
    static fromBase64(encoded) {
      nativeCalls++;
      const raw = Buffer.from(atob(encoded), "binary");
      const padded = new Uint8Array(raw.length + 6);
      padded.set(raw, 3);
      return padded.subarray(3, 3 + raw.length);
    }
  }
  class LegacyBytes extends Uint8Array { static fromBase64 = undefined; }
  const decode = (Bytes, fallback) => {
    const exports = {};
    vm.runInNewContext(source, { exports, Uint8Array: Bytes, DataView, Float64Array, atob: fallback });
    return exports.decodeFitsPixels;
  };
  const native = decode(NativeBytes, () => { throw Error("Native decoding must not allocate a binary string"); });
  const legacy = decode(LegacyBytes, value => { fallbackCalls++; return atob(value); });
  for (const size of [4, 8]) {
    const values = [-0, 0, -12.375, NaN, Infinity, -Infinity, 1 / 17, 1e-30];
    const raw = Buffer.alloc(values.length * size);
    values.forEach((value, index) => size === 4 ? raw.writeFloatLE(value, index * size) : raw.writeDoubleLE(value, index * size));
    const encoded = raw.toString("base64");
    assert.deepEqual(Buffer.from(native(encoded, 4, 2, size).buffer), Buffer.from(legacy(encoded, 4, 2, size).buffer));
    for (const fn of [native, legacy]) {
      assert.throws(() => fn(encoded, 2, 2, size), /Incomplete/);
      assert.throws(() => fn("!invalid", 2, 2, size));
    }
  }
  assert.equal(nativeCalls, 6);
  assert.equal(fallbackCalls, 6);
});

test("black and white cutoffs clip the display, not the original values", () => {
  const pixels = new Float64Array([0, 10, 15, 20, 100]);
  assert.deepEqual([...displayRgba(pixels, 5, 1, 10, 20, "linear", false)].filter((_, i) => i % 4 === 0), [0, 0, 128, 255, 255]);
  assert.deepEqual([...pixels], [0, 10, 15, 20, 100]);
});

test("a narrower display window reveals intensity differences hidden in the full range", () => {
  assert.equal(displayByte(101, 0, 65535, "linear", false), displayByte(102, 0, 65535, "linear", false));
  assert.notEqual(displayByte(101, 100, 110, "linear", false), displayByte(102, 100, 110, "linear", false));
});

test("stretch functions map black and white correctly and enhance intermediate intensities", () => {
  for (const stretch of ["linear", "sqrt", "log", "asinh"]) {
    assert.equal(displayByte(0, 0, 100, stretch, false), 0);
    assert.equal(displayByte(100, 0, 100, stretch, false), 255);
  }
  for (const stretch of ["sqrt", "log", "asinh"]) assert.ok(displayByte(10, 0, 100, stretch, false) > displayByte(10, 0, 100, "linear", false));
});

test("only the rendered rows are flipped to match bottom-left FITS coordinates", () => {
  const pixels = new Float64Array([0, 100, 50, 25]);
  const image = displayRgba(pixels, 2, 2, 0, 100, "linear", false);
  assert.deepEqual([image[0], image[4], image[8], image[12]], [128, 64, 0, 255]);
  assert.deepEqual([...pixels], [0, 100, 50, 25]);
  assert.deepEqual(fitsPixelAt(pixels, 2, 2, 0, 0), { x: 0, y: 1, value: 50 });
  assert.deepEqual(fitsPixelAt(pixels, 2, 2, 1, 1), { x: 1, y: 0, value: 100 });
});

test("constant and nonfinite images render safely; inversion never modifies pixels", () => {
  assert.equal(displayByte(4095, 4095, 4095, "linear", false), 0);
  assert.equal(displayByte(NaN, 0, 1, "log", true), 0);
  assert.equal(displayByte(Infinity, 0, 1, "linear", false), 0);
  assert.equal(displayByte(0, 0, 100, "linear", true), 255);
  assert.equal(displayByte(100, 0, 100, "linear", true), 0);
});

test("star clicks map through the displayed image bounds after zoom and pan", () => {
  const pixels = Float64Array.from({ length: 400 * 300 }, (_, index) => index);
  // Zoomed image starts outside the scroll viewport; bounds are the image, not its viewport.
  const bounds = { left: -120, top: -80, width: 800, height: 600 };
  assert.deepEqual(fitsClickPixel(pixels, 400, 300, bounds, 481, 419), { x: 300, y: 50, value: 20300 });
  assert.deepEqual(fitsClickPixel(pixels, 400, 300, { left: 10, top: 20, width: 200, height: 150 }, 160.25, 144.75), { x: 300, y: 50, value: 20300 });
});

test("clicking outside the image does not select a clamped edge pixel", () => {
  const pixels = new Float64Array([1, 2, 3, 4]);
  const bounds = { left: 10, top: 20, width: 100, height: 100 };
  for (const [x, y] of [[9, 30], [110, 30], [20, 19], [20, 120], [NaN, 30]]) {
    assert.equal(fitsClickPixel(pixels, 2, 2, bounds, x, y), null);
  }
  assert.equal(fitsClickPixel(pixels, 2, 2, { ...bounds, width: 0 }, 10, 20), null);
});

test("panning is distinguished from a star click", () => {
  const start = { x: 10, y: 20 };
  assert.equal(fitsPointerDragged(start, 11, 22), false);
  assert.equal(fitsPointerDragged(start, 10, 25), true);
  assert.equal(fitsPointerDragged(start, 80, 100), true);
});

test("markers align with pixel centers and the display-only FITS row flip", () => {
  assert.deepEqual(fitsMarkerPosition([0, 0], 4, 2), { left: "12.5%", top: "75%" });
  assert.deepEqual(fitsMarkerPosition([3, 1], 4, 2), { left: "87.5%", top: "25%" });
});


test("compact float32 playback halves bytes while full-resolution pixels retain float64 precision", () => {
  const values = [190.300870901639, 377.762807377049, NaN, -12.375];
  const bytes = Buffer.alloc(values.length * 4);
  values.forEach((value, i) => bytes.writeFloatLE(value, i * 4));
  const frame = { width: 2, height: 2, resolution: "preview", pixels: { dtype: "float32-le", encoding: "base64", data: bytes.toString("base64") } };
  const pixels = pixelsForFrame(frame);
  assert.ok(Math.abs(pixels[0] - values[0]) < .00002);
  assert.ok(Math.abs(pixels[1] - values[1]) < .00002);
  assert.ok(Number.isNaN(pixels[2]));
  assert.equal(pixels[3], values[3]);
  assert.strictEqual(pixelsForFrame(frame), pixels);
  assert.deepEqual(pixelsForFrame({ ...frame, resolution: undefined }), pixels);
  assert.throws(() => pixelsForFrame({ ...frame, width: 3 }), /Incomplete/);
});

test("lossless full-detail float32 transport preserves exact values, signs and coordinates", () => {
  const values = [0, -0, 12345.125, -12.375, Infinity, NaN];
  const bytes = Buffer.alloc(values.length * 4);
  values.forEach((value, index) => bytes.writeFloatLE(value, index * 4));
  const frame = { width: 3, height: 2, pixels: { dtype: "float32-le", encoding: "base64", data: bytes.toString("base64") } };
  const pixels = pixelsForFrame(frame);
  assert.ok(pixels instanceof Float64Array);
  assert.deepEqual([...pixels], values);
  assert.deepEqual(fitsPixelAt(pixels, 3, 2, .9, .9), { x: 2, y: 0, value: values[2] });
});

function viewerHarness(preview) {
  const slots = [];
  let index = 0, tree;
  const jsx = (type, props) => ({ type, props });
  const react = {
    useState(initial) {
      const slot = index++;
      if (!(slot in slots)) slots[slot] = initial;
      return [slots[slot], value => { slots[slot] = typeof value === "function" ? value(slots[slot]) : value; }];
    },
    useRef(initial) { return slots[index++] ??= { current: initial }; },
    useMemo: callback => callback(), useEffect() {}, useLayoutEffect() {},
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/fits-frame-viewer.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  const mocks = { react, "react/jsx-runtime": { jsx, jsxs: jsx }, "lucide-react": {},
    "@/lib/fits-display": { pixelsForFrame, displayLimits, displayRgba, fitsClickPixel, fitsPointerDragged, fitsMarkerPosition } };
  vm.runInNewContext(source, { exports, require: name => mocks[name] });
  const props = { preview, display: { mode: "auto", limits: null, stretch: "linear", inverted: false, zoom: 1 },
    onDisplayChange() {}, frameCount: 1, frameIndex: 0, onFrame() {}, disabled: false, excluded: false, loading: false, loadError: "" };
  const walk = node => Array.isArray(node) ? node.flatMap(walk)
    : node && typeof node === "object" ? [node, ...walk(node.props?.children)] : [];
  const nodes = () => walk(tree);
  const render = changes => {
    Object.assign(props, changes); index = 0; tree = exports.FitsFrameViewer(props);
    nodes().find(node => node.type === "canvas").props.ref.current = {
      getBoundingClientRect: () => ({ left: 10, top: 20, width: 100, height: 100 }),
    };
  };
  render();
  return { render, nodes, canvas: () => nodes().find(node => node.type === "canvas"),
    readout: () => nodes().filter(node => node.type === "output").slice(0, 3).map(node => node.props.children) };
}

const viewerPreview = { file: "frame", index: 0, width: 2, height: 2, minimum: 1, maximum: 4,
  auto_limits: [1, 4], mean: 2.5, histogram: { counts: [1, 1, 1, 1] },
  pixels: { dtype: "float64-le", encoding: "base64", data: encode([1, 2, 3, 4]) } };

test("averaged frame overviews never claim exact source-pixel values when the pointer moves", () => {
  const harness = viewerHarness({ ...viewerPreview, resolution: "preview", sample_method: "mean", sample_stride: 4 });
  harness.canvas().props.onPointerEnter({ clientX: 35, clientY: 45 }); harness.render();
  assert.deepEqual(harness.readout(), ["—", "—", "—"]);
  harness.canvas().props.onPointerMove({ clientX: 85, clientY: 95 }); harness.render();
  assert.deepEqual(harness.readout(), ["—", "—", "—"]);
  harness.render({ preview: viewerPreview });
  assert.deepEqual(harness.readout(), ["—", "—", "—"]);
  harness.canvas().props.onPointerMove({ clientX: 85, clientY: 95 }); harness.render();
  assert.deepEqual(harness.readout(), [1, 0, "2"]);
  harness.canvas().props.onPointerLeave(); harness.render();
  assert.deepEqual(harness.readout(), ["—", "—", "—"]);
});

test("exact pixel readouts reset while loading and when a frame is replaced under a stationary pointer", () => {
  const harness = viewerHarness(viewerPreview);
  harness.canvas().props.onPointerEnter({ clientX: 35, clientY: 45 }); harness.render();
  assert.deepEqual(harness.readout(), [0, 1, "3"]);
  for (const unavailable of [{ loading: true }, { loading: false, loadError: "Could not load frame" },
    { loadError: "", preview: { ...viewerPreview, file: "next" } }]) {
    harness.render(unavailable);
    assert.deepEqual(harness.readout(), ["—", "—", "—"]);
  }
  harness.canvas().props.onPointerMove({ clientX: 35, clientY: 45 }); harness.render();
  assert.deepEqual(harness.readout(), [0, 1, "3"]);
  harness.render({ preview: { ...viewerPreview, pixels: { ...viewerPreview.pixels, data: encode([10, 20, 30, 40]) } } });
  assert.deepEqual(harness.readout(), ["—", "—", "—"]);
  harness.canvas().props.onPointerMove({ clientX: 35, clientY: 45 }); harness.render();
  assert.deepEqual(harness.readout(), [0, 1, "30"]);
});
