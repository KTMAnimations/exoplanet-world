import test from "node:test";
import assert from "node:assert/strict";
import { frameWarnings } from "../src/lib/frame-review.ts";

const frame = (changes = {}) => ({path:"science.fits", name:"science.fits", width:120, height:100, observed_at:null, error:null, warning:null, ...changes});

test("unreadable frames and pixel warnings are visible without opening a preview", () => {
  assert.deepEqual(frameWarnings(frame({error:"Invalid timestamp"})), ["EXOTIC cannot use this frame: Invalid timestamp"]);
  assert.deepEqual(frameWarnings(frame({warning:"No finite image pixels."})), ["No finite image pixels."]);
});

test("dimension flags follow the chosen first retained frame", () => {
  const large = frame(), small = frame({width:60,height:50});
  assert.deepEqual(frameWarnings(large, large), []);
  assert.deepEqual(frameWarnings(small, small), []);
  assert.match(frameWarnings(small, large)[0], /120 × 100/);
  assert.match(frameWarnings(large, small)[0], /60 × 50/);
});

test("unreadable dimensions do not masquerade as a geometry conflict", () => {
  assert.equal(frameWarnings(frame({error:"Cannot read",width:0,height:0}), frame()).length, 1);
  assert.deepEqual(frameWarnings(frame(), frame({error:"Cannot read",width:0,height:0})), []);
});

test("flagging preserves the observation and combines independent reasons", () => {
  const original = frame({warning:"Flat-looking image",width:60});
  const before = structuredClone(original);
  assert.equal(frameWarnings(original, frame()).length, 2);
  assert.deepEqual(original, before);
  assert.equal("excluded" in original, false);
  const {warning, ...legacy} = frame();
  assert.equal(warning, null);
  assert.deepEqual(frameWarnings(legacy, frame()), []);
});
