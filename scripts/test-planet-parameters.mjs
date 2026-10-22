import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import * as parameters from '../src/lib/planet-parameters.ts';
import { reductionFailure } from '../src/lib/reduction-failure.ts';

const fixture = JSON.parse(readFileSync(new URL('../services/worker/tests/fixtures/candidate-parameters.json', import.meta.url)));
const planet = fixture['Planet Name'];

test('saved candidate parameter failures explain missing information without classifying images as bad', () => {
  const old = { target: 'TOI 7094', message: 'Reduction failed', error: 'NASA catalog lookup failed: NASA recognizes the selected identity but has no transiting-planet parameter row for this reduction.' };
  for (const job of [old, { ...old, error: parameters.candidateParametersRequired }]) {
    const failure = reductionFailure(job);
    assert.equal(failure.title, 'Insufficient candidate information');
    assert.equal(failure.action, 'Review fit parameters');
    assert.match(failure.message, /stellar and orbital information/);
    assert.match(failure.message, /images may still be usable/);
    assert.doesNotMatch(failure.message, /NASA catalog lookup failed/);
  }
  for (const error of ['NASA catalog lookup failed: NASA timed out.', 'FITS image has no finite pixels.']) {
    const failure = reductionFailure({ ...old, error });
    assert.equal(failure.needsParameters, false);
    assert.equal(failure.message, error);
    assert.equal(failure.action, 'Retry this upload');
  }
});

test('candidate JSON imports only matching fit parameters and preserves all numeric values', () => {
  const data = parameters.importPlanetParameters({ planetary_parameters: fixture, user_info: { 'Directory with FITS files': '/untrusted' } }, planet);
  assert.equal(data['Orbital Period (days)'], fixture['Orbital Period (days)']);
  assert.equal(data['Star Effective Temperature (-) Uncertainty'], 100);
  assert.equal(data['Orbital Eccentricity (0 if null)'], 0);
  assert.equal(data.user_info, undefined);
  for (const name of ['TOI-999999.02', 'TOI-999998.01', 'WASP-12 b']) assert.throws(() => parameters.importPlanetParameters(fixture, name), /selected candidate exactly/);
  const coords = parameters.importPlanetParameters({ ...fixture, 'Target Star RA': '22:34:24', 'Target Star Dec': '+53:36:00' }, planet);
  assert.equal(coords['Target Star RA'], 338.6);
  assert.equal(coords['Target Star Dec'], 53.6);
});

test('every required parameter and uncertainty must be present, finite and in range', () => {
  for (const field of parameters.parameterFields.filter(field => !field.optional)) {
    for (const value of [null, true, NaN, Infinity, 'missing']) assert.throws(() => parameters.validatePlanetParameters({ ...fixture, [field.name]: value }, planet), /Missing or invalid/);
  }
  for (const [name, value] of [['Orbital Eccentricity (0 if null)', 1], ['Orbital Period Uncertainty', 0], ['Target Star RA', '24:00:00'], ['Target Star Dec', '90:00:01']]) {
    assert.throws(() => parameters.validatePlanetParameters({ ...fixture, [name]: value }, planet), /Missing or invalid/);
  }
  const template = parameters.planetParameterTemplate(planet);
  assert.equal(template.planetary_parameters['Planet Name'], planet);
  assert.ok(parameters.parameterFields.every(field => template.planetary_parameters[field.name] === null));
});

function harness() {
  const slots = [], changes = [];
  let cursor = 0, cleanup;
  const react = {
    useState(initial) { const index = cursor++; slots[index] ??= { value: initial }; return [slots[index].value, value => { slots[index].value = value; }]; },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial }; },
    useEffect(callback) { const index = cursor++; if (!slots[index]) { slots[index] = {}; cleanup = callback(); } },
  };
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL('../src/components/candidate-parameters.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mocks = { react, 'react/jsx-runtime': { jsx, jsxs: jsx }, '@/lib/planet-parameters': parameters, './observation-settings.module.css': { default: {} } };
  vm.runInNewContext(source, { exports, require: name => mocks[name], Error, JSON });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
  const render = () => { cursor = 0; return exports.CandidateParameters({ planet, disabled: false, onChange: value => changes.push(value) }); };
  return { changes, render, cleanup: () => cleanup?.(),
    upload(text, size = 1000) { const input = nodes(render()).find(node => node.type === 'input'); return input.props.onChange({ target: { files: [{ size, text }], value: 'file' } }); } };
}

test('the actual file input accepts valid JSON, shows missing values and rejects oversized inputs', async () => {
  const ui = harness();
  await ui.upload(async () => JSON.stringify({ planetary_parameters: fixture }));
  assert.equal(ui.changes.at(-1)['Planet Name'], planet);
  await ui.upload(async () => JSON.stringify({ planetary_parameters: { 'Planet Name': planet } }));
  assert.equal(ui.changes.at(-1), null);
  assert.match(JSON.stringify(ui.render()), /Missing or invalid fit parameters/);
  await ui.upload(async () => assert.fail('Oversized file must not be read'), 65537);
  assert.match(JSON.stringify(ui.render()), /smaller than 64 KB/);
  ui.cleanup();
});

test('a late or unmounted file import cannot replace a newer parameter choice', async () => {
  const ui = harness();
  let finish;
  const first = ui.upload(() => new Promise(resolve => { finish = resolve; }));
  await ui.upload(async () => JSON.stringify({ ...fixture, 'Orbital Period (days)': 3.2 }));
  finish(JSON.stringify(fixture)); await first;
  assert.equal(ui.changes.at(-1)['Orbital Period (days)'], 3.2);
  const pending = ui.upload(() => new Promise(resolve => { finish = resolve; }));
  const count = ui.changes.length;
  ui.cleanup(); finish(JSON.stringify(fixture)); await pending;
  assert.equal(ui.changes.length, count);
});
