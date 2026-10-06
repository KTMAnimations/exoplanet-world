import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

function moduleAt(path, mocks, globals = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], ...globals });
  return exports;
}

test('reload restores a saved calibrated preview without requiring a plate solution', async () => {
  const effects = [], requests = [], previews = [];
  const reference = { reference_file: 'frame', frame_review_revision: 'rev', width: 10, height: 10,
    calibration: { available: true, counts: {}, warnings: [] } };
  const jsx = (type, props) => ({ type, props });
  const Component = moduleAt('../src/components/reference-aids.tsx', {
    react: { useState: value => [value, () => {}], useRef: value => ({ current: value }),
      useLayoutEffect: () => {}, useEffect: callback => effects.push(callback) },
    'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
    '@/lib/fits-display': { pixelsForFrame: () => {} },
  }, {
    AbortController, AbortSignal, Error, localStorage: { getItem: () => 'calibrated' },
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return new Response(JSON.stringify({ ...reference, file: 'frame' }));
    },
  }).ReferenceAids;
  Component({ jobId: 'job', reference, planetName: '', disabled: false, onPreview: value => previews.push(value), onSolution: () => {} });
  const cleanup = effects[0]();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/jobs/job/selection/calibrate');
  assert.equal(requests[0].body.calibrated, true);
  assert.equal(previews.length, 1);
  assert.equal(previews[0].file, 'frame');
  cleanup();
});

test('status polling recovers from an HTML 502 without clearing action errors', async () => {
  const states = [];
  let cursor = 0;
  let effect;
  let retry;
  const responses = [new Response('<!DOCTYPE html>', { status: 502 })];
  const jsx = (type, props) => ({ type, props });
  const Component = moduleAt('../src/components/reference-aids.tsx', {
    react: {
      useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = initial;
        return [states[index], value => { states[index] = value; }];
      },
      useRef: value => ({ current: value }), useLayoutEffect: () => {},
      useEffect: callback => { effect = callback; },
    },
    'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
    '@/lib/fits-display': { pixelsForFrame: () => {} },
  }, {
    AbortController, AbortSignal, URLSearchParams, Error,
    fetch: async () => responses.shift(),
    setTimeout: callback => { retry = callback; return 1; }, clearTimeout: () => {},
  }).ReferenceAids;
  const props = {
    jobId: 'job', planetName: 'CoRoT-2 b', disabled: false,
    reference: { reference_file: 'frame', frame_review_revision: 'rev', width: 10, height: 10,
      calibration: { available: true, counts: { bias: 0, dark: 0, flat: 0 }, warnings: [] } },
    onPreview: () => {}, onSolution: () => {},
  };
  const render = () => { cursor = 0; return Component(props); };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  render();
  const cleanup = effect();
  await flush();
  assert.match(JSON.stringify(render()), /HTTP 502/);
  assert.match(JSON.stringify(render()), /Retry status/);
  assert.doesNotMatch(JSON.stringify(render()), /Reconnecting automatically|Configure Astrometry.net key/);
  const localOption = render().props.children[0].props.children[1].props.children[1].props.children[1];
  assert.equal(localOption.props.value, 'astap');
  assert.equal(localOption.props.disabled, false);
  // A separate calibration request fails while status is disconnected.
  responses.push(new Response(JSON.stringify({ error: 'Calibration unavailable' }), { status: 502 }));
  await render().props.children[0].props.children[0].props.onClick();
  responses.push(new Response(JSON.stringify({ state: 'solving', configured: true,
    reference_file: 'frame', frame_review_revision: 'rev', planet_name: 'CoRoT-2 b' })));
  await retry();
  const recovered = JSON.stringify(render());
  assert.doesNotMatch(recovered, /HTTP 502|Reconnecting automatically/);
  assert.match(recovered, /Calibration unavailable/);
  assert.match(recovered, /Plate solving…/);
  cleanup();
});

test('solved target uses only one in-frame marker for the current successful solution', () => {
  const { solvedTargetPixel } = moduleAt('../src/lib/reference-aids.ts', {});
  const reference = { reference_file: 'science.fits', frame_review_revision: 'rev', width: 650, height: 500 };
  const solution = { ...reference, state: 'succeeded', planet_name: 'K2-31 b',
    markers: [{ kind: 'catalog-target', pixel: [344.3, 35.5] }] };
  assert.deepEqual(Array.from(solvedTargetPixel(solution, reference, 'K2-31 b')), [344, 36]);
  for (const change of [
    { state: 'failed' }, { reference_file: 'other.fits' }, { frame_review_revision: 'old' },
    { planet_name: 'K2-295 b' }, { width: 500 }, { markers: [] },
    { markers: [{ kind: 'catalog-comparison', pixel: [344, 36] }] },
    { markers: [{ kind: 'catalog-target', pixel: [NaN, 36] }] },
    { markers: [{ kind: 'catalog-target', pixel: [-1, 36] }] },
    { markers: [{ kind: 'catalog-target', pixel: [650, 36] }] },
    { markers: [{ kind: 'catalog-target', pixel: [649.9, 36] }] },
    { markers: [...solution.markers, ...solution.markers] },
  ]) assert.equal(solvedTargetPixel({ ...solution, ...change }, reference, 'K2-31 b'), null);
});

test('Use solved target adds the projected pixel only when clicked', () => {
  const reference = { reference_file: 'frame', frame_review_revision: 'rev', width: 650, height: 500,
    calibration: { available: false, counts: { bias: 0, dark: 0, flat: 0 }, warnings: [] } };
  const solved = { ...reference, state: 'succeeded', configured: true, planet_name: 'K2-31 b', markers: [{ kind: 'catalog-target', pixel: [344.3, 35.5] }] };
  let cursor = 0;
  const jsx = (type, props) => ({ type, props });
  const Component = moduleAt('../src/components/reference-aids.tsx', {
    react: { useState: initial => [cursor++ === 4 ? solved : initial, () => {}], useRef: value => ({ current: value }), useLayoutEffect: () => {}, useEffect: () => {} },
    'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
  }).ReferenceAids;
  const applied = [];
  const props = { jobId: 'job', reference, planetName: 'K2-31 b', disabled: false, onPreview: () => {}, onSolution: () => {}, onApplyTarget: pixel => applied.push(Array.from(pixel)) };
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
  const button = nodes(Component(props)).find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Use solved target'));
  assert.ok(button); assert.equal(button.props.disabled, false); assert.deepEqual(applied, []);
  button.props.onClick(); assert.deepEqual(applied, [[344, 36]]);
  cursor = 0;
  const selected = nodes(Component({ ...props, target: [344, 36] })).find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Target selected'));
  assert.equal(selected.props.disabled, true);
});

test('solve messages distinguish missing, hidden and partial catalog guides and preview mismatches', () => {
  const { plateSolutionMessage } = moduleAt('../src/lib/reference-aids.ts', {});
  const solution = {state:'succeeded',solver:'astap',catalog_state:'ready',chart_projection_version:3,calibrated:false,markers:[]};
  assert.match(plateSolutionMessage(solution,false,0), /no catalog positions fall inside/);
  assert.doesNotMatch(plateSolutionMessage(solution,false,0), /Check the catalog markers/);
  assert.match(plateSolutionMessage({...solution,calibrated:true},false,0), /Switch to that preview/);
  const markers=[{kind:'catalog-target'},{kind:'catalog-comparison'}];
  assert.match(plateSolutionMessage({...solution,markers},false,1), /1 catalog guide shown/);
  assert.match(plateSolutionMessage({...solution,markers},false,1), /hidden behind selected or suggested/);
  assert.match(plateSolutionMessage({...solution,markers:markers.slice(0,1),catalog_state:'partial'},false,1), /target position comes from NASA/);
  assert.match(plateSolutionMessage({...solution,catalog_state:'unavailable'},false,0), /Retry catalog lookup/);
});

test('status polling stops after six failures and offers an explicit retry', async () => {
  let effect, retry, cursor=0, scheduled=0, requests=0;
  const states=[]; const jsx=(type,props)=>({type,props});
  const Component=moduleAt('../src/components/reference-aids.tsx',{
    react:{useState:initial=>{const index=cursor++; if(!(index in states))states[index]=initial; return[states[index],value=>states[index]=value];},useRef:value=>({current:value}),useLayoutEffect:()=>{},useEffect:callback=>{effect=callback;}},
    'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{},
    '@/lib/api-response':moduleAt('../src/lib/api-response.ts',{}, {Error}),
    '@/lib/reference-aids':moduleAt('../src/lib/reference-aids.ts',{}),
  },{AbortController,AbortSignal,URLSearchParams,Error,fetch:async()=>{requests++;return new Response('{}',{status:502});},setTimeout:callback=>{scheduled++;retry=callback;return 1;},clearTimeout:()=>{}}).ReferenceAids;
  const props={jobId:'job',planetName:'K2-31 b',disabled:false,reference:{reference_file:'frame',frame_review_revision:'rev',width:10,height:10,calibration:{available:false,counts:{},warnings:[]}},onPreview:()=>{},onSolution:()=>{}};
  const render=()=>{cursor=0;return Component(props);};
  render();const cleanup=effect(); await new Promise(resolve=>setImmediate(resolve));
  for(let i=0;i<5;i++)await retry();
  assert.equal(requests,6);assert.equal(scheduled,5);
  assert.match(JSON.stringify(render()), /Automatic status retries stopped/);
  assert.match(JSON.stringify(render()), /Retry status/);
  cleanup();
});
