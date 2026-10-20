import test from "node:test";
import assert from "node:assert/strict";
import { decodeFitsPixels, displayByte, displayRgba, fitsPixelAt, pixelsForFrame, fitsClickPixel, fitsMarkerPosition, fitsPointerDragged } from "../src/lib/fits-display.ts";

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

test("unsupported pixel formats do not enter the decoded cache", () => {
  const frame = { width: 1, height: 1, pixels: { dtype: "uint8", encoding: "base64", data: encode([123]) } };
  assert.throws(() => pixelsForFrame(frame), /Unsupported/);
});

test("invalid dimensions and truncated buffers are rejected", () => {
  assert.throws(() => decodeFitsPixels(encode([1]), 2, 2), /Incomplete/);
  for (const width of [0, -1, 1.5, Infinity]) assert.throws(() => decodeFitsPixels("", width, 2), /dimensions/);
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
  assert.throws(() => pixelsForFrame({ ...frame, resolution: undefined }), /Unsupported/);
  assert.throws(() => pixelsForFrame({ ...frame, width: 3 }), /Incomplete/);
});
