import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import * as parameters from '../src/lib/planet-parameters.ts';
import { reductionFailure } from '../src/lib/reduction-failure.ts';
import { apiErrorMessage } from '../src/lib/api-response.ts';

const fixture = JSON.parse(readFileSync(new URL('../services/worker/tests/fixtures/candidate-parameters.json', import.meta.url)));
const planet = fixture['Planet Name'];

test('saved candidate parameter failures explain missing information without classifying images as bad', () => {
  const old = { target: 'TOI 7094', message: 'Reduction failed', error: 'NASA catalog lookup failed: NASA recognizes the selected identity but has no transiting-planet parameter row for this reduction.' };
  for (const job of [old, { ...old, error: parameters.candidateParametersRequired }]) {
    const failure = reductionFailure(job);
    assert.equal(failure.title, 'Insufficient candidate information');
    assert.equal(failure.action, 'Review fit parameters');
    assert.match(failure.message, /Stellar or orbital parameters/);
    assert.equal(failure.needsParameters, true);
    assert.doesNotMatch(failure.message, /NASA catalog lookup failed/);
  }
  for (const error of ['NASA catalog lookup failed: NASA timed out.', 'FITS image has no finite pixels.']) {
    const failure = reductionFailure({ ...old, error });
    assert.equal(failure.needsParameters, false);
    assert.equal(failure.message, error);
    assert.equal(failure.action, 'Try again');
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

function harness({fetcher = async () => Response.json({planet,values:{"Planet Name":planet},sources:{},warnings:[]}), saved, parameters: initialParameters} = {}) {
  const slots = [], changes = [], effects = [];
  let cursor = 0, currentParameters = initialParameters, currentDraft = saved;
  const react = {
    useState(initial) { const index = cursor++; slots[index] ??= { value: typeof initial === 'function' ? initial() : initial }; return [slots[index].value, value => { slots[index].value = typeof value === 'function' ? value(slots[index].value) : value; }]; },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial }; },
    useCallback(callback, deps) { const index = cursor++; const old=slots[index]; if(!old || deps.some((v,i)=>v!==old.deps[i])) slots[index]={callback,deps}; return slots[index].callback; },
    useEffect(callback, deps) { const index = cursor++; const old=slots[index]; if(!old || deps.some((v,i)=>v!==old.deps[i])) { slots[index]={deps,cleanup:old?.cleanup}; effects.push(()=>{slots[index].cleanup?.();slots[index].cleanup=callback();}); } },
  };
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL('../src/components/candidate-parameters.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mocks = { react, 'react/jsx-runtime': { jsx, jsxs: jsx }, '@/lib/planet-parameters': parameters,
    '@/lib/execution-context': {useObservationFetch:()=>fetcher},
    '@/lib/api-response': {apiErrorMessage,readApiResponse:async response=>{const body=await response.json();if(!response.ok)throw new Error(body.error);return body;}}, './observation-settings.module.css': { default: {} } };
  vm.runInNewContext(source, { exports, require: name => mocks[name], Error, JSON, Number, Set, Object, URLSearchParams, AbortController, AbortSignal, setTimeout, clearTimeout, fetch:fetcher });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
  const render = () => { cursor = 0; const tree=exports.CandidateParameters({ planet, value:currentParameters, draft:currentDraft, disabled: false, onChange: (value,draft) => {changes.push(value);currentParameters=value;currentDraft=draft;} }); while(effects.length)effects.shift()();return tree; };
  const ui = { changes, render, nodes:()=>nodes(render()), draft:()=>currentDraft,
    cleanup:()=>{for(const slot of slots)slot?.cleanup?.();},
    upload(text, size = 1000) { const input = ui.nodes().find(node => node.type === 'input' && node.props.type==='file'); return input.props.onChange({ target: { files: [{ size, text }], value: 'file' } }); },
    edit(name,value){const input=ui.nodes().find(node=>node.type==='input'&&node.props['aria-label']===name);assert.ok(input,name);input.props.onChange({target:{value}});},
    retry(){return ui.nodes().find(node=>node.type==='button'&&node.props.children==='Retry catalog lookup').props.onClick();},
  };
  return ui;
}
const tick=()=>new Promise(resolve=>setTimeout(resolve,5));

test('the actual file input accepts valid JSON and preserves values when an invalid replacement is rejected', async () => {
  const ui = harness();
  await ui.upload(async () => JSON.stringify({ planetary_parameters: fixture }));
  assert.equal(ui.changes.at(-1)['Planet Name'], planet);
  await ui.upload(async () => JSON.stringify({ planetary_parameters: { 'Planet Name': planet } }));
  assert.equal(ui.changes.at(-1)['Planet Name'], planet);
  assert.match(JSON.stringify(ui.render()), /Fit-parameter file is incomplete or invalid/);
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

test('automatic lookup fills published values, keeps edits made during lookup, and preserves partial drafts', async()=>{
  let finish;const ui=harness({fetcher:()=>new Promise(resolve=>{finish=resolve;})});
  ui.render();await tick();
  ui.edit('Orbital Period (days)','8.25');
  finish(Response.json({planet,values:{...fixture,'Orbital Period (days)':3.2,'Star Metallicity ([FE/H])':null},sources:{},warnings:[]}));await tick();
  assert.equal(ui.draft().values['Orbital Period (days)'],8.25);
  assert.equal(ui.changes.at(-1),null);
  assert.match(JSON.stringify(ui.render()),/1 still needed/);
  ui.edit('Star Metallicity ([FE/H])','0.15');
  assert.equal(ui.changes.at(-1)['Star Metallicity ([FE/H])'],0.15);
  assert.equal(ui.changes.at(-1)['Orbital Period (days)'],8.25);
  ui.cleanup();
  const restored=harness({saved:ui.draft(),parameters:ui.changes.at(-1),fetcher:()=>assert.fail('Saved parameters must not be fetched again')});
  restored.render();await tick();restored.cleanup();
});

test('lookup failures are retryable and late catalog responses cannot overwrite an imported file', async()=>{
  let finish;const ui=harness({fetcher:()=>new Promise(resolve=>{finish=resolve;})});
  ui.render();await tick();
  await ui.upload(async()=>JSON.stringify(fixture));
  finish(Response.json({planet,values:{...fixture,'Orbital Period (days)':999},sources:{},warnings:[]}));await tick();
  assert.equal(ui.changes.at(-1)['Orbital Period (days)'],fixture['Orbital Period (days)']);ui.cleanup();
  let calls=0;const retry=harness({fetcher:async()=>++calls===1?Response.json({error:'Catalog offline'},{status:503}):Response.json({planet,values:fixture,sources:{},warnings:[]})});
  retry.render();await tick();assert.match(JSON.stringify(retry.render()),/Catalog offline/);
  retry.retry();await tick();assert.equal(retry.changes.at(-1)['Planet Name'],planet);retry.cleanup();
});

test('a predicted transit outside the frames explains the cause and offers to review fit parameters', () => {
  const job = { target: 'Kepler-47 b', message: 'Reduction failed', progress: 84,
    error: "EXOTIC reduction failed: EXOTIC's predicted mid-transit is outside these frames, so it could not fit a transit. Check the planet, or correct its mid-transit time and period." };
  const failure = reductionFailure(job);
  assert.equal(failure.title, 'Transit outside these frames');
  assert.equal(failure.needsParameters, true);
  assert.equal(failure.action, 'Review fit parameters');
  assert.match(failure.message, /^EXOTIC's predicted mid-transit is outside these frames/);
  assert.doesNotMatch(failure.message, /EXOTIC reduction failed|Buffer/);
});

test('failed fits point to the relevant review without suggesting unrelated uploads', () => {
  for (const [progress, error, title, action] of [
    [24, 'QhullError: QH6154 Qhull precision error: Initial simplex is flat', 'Limb darkening unavailable', 'Review fit parameters'],
    [75, 'Failed to find a solution in 10000 loops', 'Orbit fit failed', 'Review fit parameters'],
    [19, 'Retained science frames have different GAIN; reduce each detector/filter group separately.', 'Mixed detector gains', 'Review frames'],
    [19, 'Could not align the star-selection frame with the earliest retained frame.', 'Reference alignment failed', 'Review frames'],
  ]) {
    const failure = reductionFailure({ state: 'failed', message: 'EXOTIC stopped', error, progress });
    assert.equal(failure.title, title);
    assert.equal(failure.action, action);
    assert.equal(failure.needsUpload, false);
  }
});
