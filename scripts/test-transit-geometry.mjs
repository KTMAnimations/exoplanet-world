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

test("opening the visualizer fetches NASA geometry without a button click", async () => {
  const { readFileSync } = await import("node:fs");
  const { default: vm } = await import("node:vm");
  const { default: ts } = await import("typescript");
  const effects = [], values = [], calls = [];
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/components/transit-visualizer.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, {
    exports, URLSearchParams, AbortController, AbortSignal, Error,
    require: name => ({
      react: { useState: initial => [initial, value => values.push(typeof value === "function" ? value({u1:.3,u2:.2}) : value)],
        useEffect: callback => effects.push(callback), useId: () => "gradient", useMemo: callback => callback() },
      "react/jsx-runtime": { jsx, jsxs: jsx },
      "@/lib/transit-geometry": { transitPosition, validTransitGeometry },
      "@/lib/reference-aids": { catalogHost: name => name.endsWith(" b") },
      "@/lib/api-response": { readApiResponse: response => response.json() },
    })[name],
    fetch: async (url, options) => { calls.push({url,options}); return new Response(JSON.stringify({radiusRatio:.15,scaledAxis:7,inclination:88})); },
  });
  const tree = exports.TransitVisualizer({jobId:"job",planetName:"K2-31 b"});
  assert.equal(tree.props.open, true);
  const controls = tree.props.children[1].props.children;
  controls.type(controls.props);
  assert.equal(calls.length, 0);
  const cleanups = effects.map(callback => callback());
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /transit-model.*planet_name=K2-31/);
  assert.ok(values.some(value => value?.radiusRatio === .15 && value?.scaledAxis === 7));
  cleanups.forEach(cleanup => cleanup?.());
  assert.equal(calls[0].options.signal.aborted, true);
});
