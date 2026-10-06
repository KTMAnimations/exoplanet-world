import test from "node:test";
import assert from "node:assert/strict";
import { uniformTransitFlux, limbDarkenedFlux, transitPosition, validTransitGeometry } from "../src/lib/transit-geometry.ts";

test("uniform overlap has exact central depth and no loss outside contact", () => {
  assert.equal(uniformTransitFlux(0, .1), .99);
  assert.equal(uniformTransitFlux(1.1, .1), 1);
  assert.equal(uniformTransitFlux(0, 1), 0);
  assert.ok(uniformTransitFlux(1, .1) > .99 && uniformTransitFlux(1, .1) < 1);
});
test("limb darkening increases a central transit depth and remains symmetric", () => {
  assert.ok(limbDarkenedFlux(0,.1,.3,.2) < .99);
  const model = { radiusRatio: .1, scaledAxis: 8, inclination: 89, u1: .3, u2: .2 };
  assert.ok(validTransitGeometry(model));
  assert.equal(transitPosition(.02,model).flux, transitPosition(-.02,model).flux);
  assert.equal(transitPosition(.5,model).flux, 1);
  assert.ok(!validTransitGeometry({ ...model, u1: .9, u2: .9 }));
});
