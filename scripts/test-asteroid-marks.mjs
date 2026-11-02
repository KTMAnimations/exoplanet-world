import test from "node:test";
import assert from "node:assert/strict";
import { objectPosition } from "../src/lib/asteroid-marks.ts";

const frames = [0, 10, 20, 40].map((minutes, index) => ({ index, date_utc: `2020-10-21T00:${String(minutes).padStart(2, "0")}:00` }));

test("a marked frame returns its own position", () => {
  assert.deepEqual(objectPosition([{ index: 0, x: .2, y: .5 }, { index: 3, x: .6, y: .5 }], frames, 3), { x: .6, y: .5 });
});

test("unmarked frames interpolate in time, not by frame count", () => {
  const marks = [{ index: 0, x: .2, y: .4 }, { index: 3, x: .6, y: .8 }];
  const quarter = objectPosition(marks, frames, 1), half = objectPosition(marks, frames, 2);
  assert.ok(Math.abs(quarter.x - .3) < 1e-9 && Math.abs(quarter.y - .5) < 1e-9);
  assert.ok(Math.abs(half.x - .4) < 1e-9 && Math.abs(half.y - .6) < 1e-9);
});

test("nothing is drawn outside the marked span or without frame times", () => {
  assert.equal(objectPosition([{ index: 1, x: .2, y: .4 }, { index: 2, x: .3, y: .4 }], frames, 3), null);
  assert.equal(objectPosition([{ index: 0, x: .2, y: .4 }, { index: 3, x: .6, y: .8 }], [], 1), null);
  assert.equal(objectPosition([{ index: 0, x: .2, y: .4 }], frames, 2), null);
});
