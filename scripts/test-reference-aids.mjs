import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

function moduleAt(path, mocks, globals = {}) {
  const exports = {};
  if (mocks.react) {
    mocks.react.useCallback ??= callback => callback;
    mocks.react.useContext ??= context => context.value;
    mocks['@/lib/execution-context'] ??= { ExecutionContext: { value: 'server' } };
    mocks['@/lib/execution-context'].useObservationFetch ??= () => globals.fetch;
  }
  //review debounces use worker timer when supplied
  mocks['@/lib/star-check-frames'] ??= { useSpreadFrames: forced => ({ spreadFrames: Boolean(forced), setSpreadFrames() {} }) };
  mocks['@/lib/background-timer'] ??= { backgroundTimeout: (callback, delay) => {
    const timer = (globals.setTimeout ?? setTimeout)(callback, delay);
    return () => (globals.clearTimeout ?? clearTimeout)(timer);
  } };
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
  const effects = [];
  let retry;
  const responses = [new Response('<!DOCTYPE html>', { status: 502 })];
  const jsx = (type, props) => ({ type, props });
  const Component = moduleAt('../src/components/reference-aids.tsx', {
    react: {
      useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = initial;
        return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
      },
      useRef: value => ({ current: value }), useLayoutEffect: () => {},
      useEffect: callback => { effects.push(callback); },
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
  const cleanup = effects[1]();
  await flush();
  assert.match(JSON.stringify(render()), /Service unavailable/);
  assert.match(JSON.stringify(render()), /Retry status/);
  assert.doesNotMatch(JSON.stringify(render()), /Reconnecting automatically|Configure Astrometry.net key/);
  const localOption = render().props.children[0].props.children[1].props.children[1].props.children[1];
  assert.equal(localOption.props.value, 'astap');
  assert.equal(localOption.props.disabled, false);
  //calibration request fails while status disconnected
  responses.push(new Response(JSON.stringify({ error: 'Calibration unavailable' }), { status: 502 }));
  await render().props.children[0].props.children[0].props.onClick();
  responses.push(new Response(JSON.stringify({ state: 'solving', configured: true,
    reference_file: 'frame', frame_review_revision: 'rev', planet_name: 'CoRoT-2 b' })));
  await retry();
  const recovered = JSON.stringify(render());
  assert.doesNotMatch(recovered, /Service unavailable|Retrying automatically/);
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

test('requested suggestions auto-add passing stars once and leave failed stars for manual review', async () => {
  const applied = [];
  let poll;
  const passed = { pixel: [40, 50], label: 'pass', source: 'Gaia', snr: 100, fwhm: 3, magnitude: null };
  const review = { pixel: [60, 70], label: 'review', reason: 'Repeated saturation' };
  let result = { ...solution('idle'), target: [20, 30], filter_name: 'V', method: 'hybrid', stars: [], rejected: [] };
  const props = { ...suggestionProps, target: [20, 30], autoRequest: null, selectedComparisons: [],
    onApply: pixels => applied.push(Array.from(pixels, point => Array.from(point))) };
  const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async (_url, options) => {
    if (options.method === 'POST') result = { ...result, state: 'queued' };
    return Response.json(result);
  }, {}, { setTimeout: callback => { poll = callback; return 1; }, clearTimeout() {} });
  let tree = await harness.settle();
  await nodes(tree).find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Suggest comparison stars')).props.onClick();
  await harness.settle();
  assert.deepEqual(applied, []);
  result = { ...result, state: 'succeeded', stars: [passed], rejected: [review] };
  await poll();
  tree = await harness.settle();
  assert.deepEqual(applied, [[[40, 50]]]);
  await harness.settle({ ...props, selectedComparisons: [passed.pixel] });
  await harness.settle(props);
  assert.equal(applied.length, 1, 'Manually removed stars stay removed');
  const manual = nodes(tree).find(node => node.type === 'button' && node.props.children === 'Add alternative');
  assert.ok(manual); assert.equal(manual.props.disabled, false);
  manual.props.onClick(); assert.deepEqual(applied[1], [[60, 70]]);
  harness.cleanup();
});

test('solve messages distinguish missing, hidden and partial catalog guides and preview mismatches', () => {
  const { plateSolutionMessage } = moduleAt('../src/lib/reference-aids.ts', {});
  const solution = {state:'succeeded',solver:'astap',catalog_state:'ready',chart_projection_version:3,calibrated:false,markers:[]};
  assert.match(plateSolutionMessage(solution,false,0), /no catalog positions fall inside/);
  assert.doesNotMatch(plateSolutionMessage(solution,false,0), /Check the catalog markers/);
  assert.match(plateSolutionMessage({...solution,calibrated:true},false,0), /Switch to that preview/);
  const markers=[{kind:'catalog-target'},{kind:'catalog-comparison'}];
  assert.match(plateSolutionMessage({...solution,markers},false,1), /1 catalog guide shown/);
  assert.doesNotMatch(plateSolutionMessage({...solution,markers},false,1), /positions mapped|represented by/);
  assert.match(plateSolutionMessage({...solution,markers:markers.slice(0,1),catalog_state:'partial'},false,1), /AAVSO comparisons unavailable/);
  assert.match(plateSolutionMessage({...solution,markers:markers.slice(0,1),catalog_state:'pending'},false,1), /Target located; loading comparison stars/);
  assert.match(plateSolutionMessage({...solution,catalog_state:'unavailable'},false,0), /Retry catalog lookup/);
});

test('status polling stops after six failures and offers an explicit retry', async () => {
  let retry, cursor=0, scheduled=0, requests=0;
  const effects=[];
  const states=[]; const jsx=(type,props)=>({type,props});
  const Component=moduleAt('../src/components/reference-aids.tsx',{
    react:{useState:initial=>{const index=cursor++; if(!(index in states))states[index]=initial; return[states[index],value=>states[index]=value];},useRef:value=>({current:value}),useLayoutEffect:()=>{},useEffect:callback=>{effects.push(callback);}},
    'react/jsx-runtime':{jsx,jsxs:jsx},'lucide-react':{},
    '@/lib/api-response':moduleAt('../src/lib/api-response.ts',{}, {Error}),
    '@/lib/reference-aids':moduleAt('../src/lib/reference-aids.ts',{}),
  },{AbortController,AbortSignal,URLSearchParams,Error,fetch:async()=>{requests++;return new Response('{}',{status:502});},setTimeout:callback=>{scheduled++;retry=callback;return 1;},clearTimeout:()=>{}}).ReferenceAids;
  const props={jobId:'job',planetName:'K2-31 b',disabled:false,reference:{reference_file:'frame',frame_review_revision:'rev',width:10,height:10,calibration:{available:false,counts:{},warnings:[]}},onPreview:()=>{},onSolution:()=>{}};
  const render=()=>{cursor=0;return Component(props);};
  render();const cleanup=effects[1](); await new Promise(resolve=>setImmediate(resolve));
  for(let i=0;i<5;i++)await retry();
  assert.equal(requests,6);assert.equal(scheduled,5);
  assert.match(JSON.stringify(render()), /Automatic retries stopped/);
  assert.match(JSON.stringify(render()), /Retry status/);
  cleanup();
});

//exercise effects and refs without local app
function hookHarness(path, props, fetch, mocks = {}, timers = {}) {
  const slots = [], pending = [];
  let cursor = 0, dirty = true, tree;
  const changed = (old, deps) => !old || deps.some((value, index) => !Object.is(value, old[index]));
  const react = {
    useState(initial) {
      const index = cursor++;
      slots[index] ??= { value: initial };
      return [slots[index].value, value => {
        const next = typeof value === 'function' ? value(slots[index].value) : value;
        if (!Object.is(next, slots[index].value)) { slots[index].value = next; dirty = true; }
      }];
    },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial }; },
    useEffectEvent(callback) { const index = cursor++; const slot = slots[index] ??= {}; slot.callback = callback; return (...args) => slot.callback(...args); },
    useCallback(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) slots[index] = { deps, callback };
      return slots[index].callback;
    },
    useEffect(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) {
        pending.push(() => { slots[index]?.cleanup?.(); slots[index] = { deps, cleanup: callback() }; });
      }
    },
    useLayoutEffect(callback, deps) { react.useEffect(callback, deps); },
  };
  const jsx = (type, props) => ({ type, props });
  const exports = moduleAt(path, {
    react, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
    '@/lib/fits-display': { pixelsForFrame: () => {} }, ...mocks,
  }, { fetch, AbortController, AbortSignal, URLSearchParams, Error,
    localStorage: { getItem: () => null }, setTimeout: (callback, delay) => {
      const timer = { cancelled: false };
      if (delay === 500) void Promise.resolve().then(() => { if (!timer.cancelled) callback(); });
      return timer;
    }, clearTimeout: timer => { if (timer) timer.cancelled = true; }, ...timers });
  const chart = exports.FinderChart?.(props).props.children;
  const Component = exports.ResultPlot ?? exports.ReferenceAids ?? exports.ComparisonSuggestions ?? exports.ComparisonDiagnostics ?? exports.AutoReview ?? chart?.type;
  if (chart) props = chart.props;
  return {
    async settle(nextProps) {
      if (nextProps) { props = nextProps; dirty = true; }
      for (let count = 0; count < 30; count++) {
        if (dirty) { dirty = false; cursor = 0; tree = Component(props); pending.splice(0).forEach(run => run()); }
        await new Promise(resolve => setImmediate(resolve));
        if (!dirty) return tree;
      }
      throw new Error('Effects did not settle');
    },
    cleanup() { slots.forEach(slot => slot?.cleanup?.()); },
  };
}

const aidReference = { reference_file: 'frame.fits', frame_review_revision: 'rev', width: 650, height: 500,
  calibration: { available: false, counts: { bias: 0, dark: 0, flat: 0 }, warnings: [] } };
const aidProps = { jobId: 'job', reference: aidReference, planetName: 'K2-31 b', disabled: false, autoStart: true,
  onPreview: () => {}, onSolution: () => {} };
const solution = state => ({ ...aidReference, state, planet_name: aidProps.planetName, configured: true, calibrated: false });
const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];

test('a service update pauses Auto review deadlines and leaves real data decisions intact', async () => {
  const timers = [], statuses = [];
  let updating = false;
  const props = { onStatus: status => statuses.push(status), decision: {
    kind: 'wait', message: 'Locating the target star', patience: 90_000, giveUp: 'Target not found' } };
  const harness = hookHarness('../src/components/auto-review.tsx', props, undefined, {
    '@/lib/auto-mode': { useSiteUpdating: () => updating },
    '@/lib/background-timer': { backgroundTimeout(callback, delay) {
      const timer = { callback, delay }; timers.push(timer);
      return () => { timer.cancelled = true; };
    } },
  });
  await harness.settle();
  updating = true;
  await harness.settle({ ...props });
  assert.ok(timers[0].cancelled);
  timers[0].callback();
  assert.equal(statuses.at(-1).message, 'Waiting for a site update');
  assert.equal(statuses.at(-1).state, 'working');
  updating = false;
  await harness.settle({ ...props });
  assert.ok(timers[1].cancelled);
  assert.equal(timers.at(-1).delay, 90_000);
  updating = true;
  await harness.settle({ ...props, decision: { kind: 'blocked', bad: 'Too few usable frames', message: 'No usable frames' } });
  assert.equal(statuses.at(-1).bad, 'Too few usable frames');
  assert.equal(statuses.at(-1).state, 'blocked');
  harness.cleanup();
});

test('Auto gives an active solve its full time and reports only the current failure', async () => {
  const timers = [], statuses = [];
  const wait = (patience, giveUp) => ({
    decision: { kind: 'wait', message: 'Plate solving the reference frame', patience, giveUp },
    onStatus: status => statuses.push(status),
  });
  const harness = hookHarness('../src/components/auto-review.tsx', wait(120_000, 'Idle'), undefined, {
    '@/lib/auto-mode': { useSiteUpdating: () => false },
    '@/lib/background-timer': { backgroundTimeout(callback, delay) {
      const timer = { callback, delay, cancelled: false };
      timers.push(timer);
      return () => { timer.cancelled = true; };
    } },
  });
  await harness.settle();
  await harness.settle(wait(1_800_000, 'Idle'));
  await harness.settle(wait(1_800_000, 'Idle'));
  assert.deepEqual(timers.map(timer => timer.delay), [120_000, 1_800_000]);
  assert.ok(timers[0].cancelled);
  timers[0].callback();
  assert.equal(statuses.at(-1).state, 'working');
  await harness.settle(wait(120_000, 'Idle'));
  await harness.settle(wait(120_000, 'Failed to match'));
  assert.equal(timers.length, 4);
  assert.ok(timers.slice(0, 3).every(timer => timer.cancelled));
  timers[3].callback();
  assert.equal(statuses.at(-1).message, 'Failed to match');
  harness.cleanup();
  assert.ok(timers[3].cancelled);
});

test('Retry plot uses the observation transport and shows saved bytes without a page refresh', async () => {
  const calls = [], blobs = [], revoked = [];
  const url = '/api/jobs/job/artifacts/output/plot.png?v=saved';
  const localFetch = async (url, options) => {
    calls.push({ url, options });
    return calls.length === 1 ? new Response(null, { status: 404 }) : new Response(new Uint8Array([137, 80, 78, 71]));
  };
  const harness = hookHarness('../src/components/result-plot.tsx', { url, label: 'Light curve', target: 'HAT-P-32 b' },
    async () => { throw Error('Local plots must not fetch from the server'); },
    { '@/lib/execution-context': { useObservationFetch: () => localFetch } }, {
      window: { setTimeout: () => 1, clearTimeout() {} },
      URL: { createObjectURL: blob => { blobs.push(blob); return 'blob:restored'; }, revokeObjectURL: url => revoked.push(url) },
    });
  let tree = await harness.settle();
  nodes(tree).find(node => node.type === 'img').props.onError();
  tree = await harness.settle();
  assert.equal(calls.length, 1); assert.match(JSON.stringify(tree), /Retry plot/);
  nodes(tree).find(node => node.type === 'button').props.onClick();
  tree = await harness.settle();
  assert.deepEqual(calls.map(call => call.url), [url, url]);
  assert.ok(calls.every(call => call.options.cache === 'no-store' && call.options.signal instanceof AbortSignal));
  assert.deepEqual(new Uint8Array(await blobs[0].arrayBuffer()), new Uint8Array([137, 80, 78, 71]));
  const image = nodes(tree).find(node => node.type === 'img');
  assert.equal(image.props.src, 'blob:restored'); image.props.onLoad();
  tree = await harness.settle();
  assert.equal(nodes(tree).find(node => node.type === 'img').props.hidden, false);
  assert.doesNotMatch(JSON.stringify(tree), /Retry plot|Loading light curve/);
  harness.cleanup(); assert.deepEqual(revoked, ['blob:restored']);
});

test('leaving a plot aborts its retry and discards a late response without revoking workspace URLs', async () => {
  let finish, signal;
  const created = [], revoked = [];
  const harness = hookHarness('../src/components/result-plot.tsx', { url: 'blob:workspace-owned', label: 'Light curve', target: 'Target' },
    async (_url, options) => { signal = options.signal; return new Promise(resolve => { finish = resolve; }); }, {}, {
      window: { setTimeout: () => 1, clearTimeout() {} },
      URL: { createObjectURL: blob => { created.push(blob); return 'blob:retry'; }, revokeObjectURL: url => revoked.push(url) },
    });
  nodes(await harness.settle()).find(node => node.type === 'img').props.onError();
  harness.cleanup(); assert.equal(signal.aborted, true);
  finish(new Response('saved plot')); await new Promise(setImmediate);
  assert.deepEqual(created, []); assert.deepEqual(revoked, []);
});

const checkComparisons = async tree => {
  const button = nodes(tree).find(node => node.type === 'button' && node.props?.['aria-label'] === 'Check comparisons across frames');
  assert.ok(button, 'The manual comparison check is available');
  await button.props.onClick();
};

test('a successful status check clears a failed solve request after the solver accepted it', async () => {
  let finishRequest, finishStatus, posted = false;
  const requestGate = new Promise(resolve => { finishRequest = resolve; });
  const statusGate = new Promise(resolve => { finishStatus = resolve; });
  const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, autoStart: false }, async (_url, options) => {
    if (options.method === 'POST') { posted = true; return requestGate; }
    return posted ? statusGate : Response.json(solution('idle'));
  });
  const initial = await harness.settle();
  const button = nodes(initial).find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Plate solve'));
  const request = button.props.onClick();
  await harness.settle();
  finishRequest(Response.json({ error: 'The browser is computing. Wait for this operation to finish.' }, { status: 422 }));
  await request;
  assert.match(JSON.stringify(await harness.settle()), /The browser is computing/);
  finishStatus(Response.json(solution('succeeded')));
  const recovered = JSON.stringify(await harness.settle());
  assert.doesNotMatch(recovered, /The browser is computing/);
  assert.match(recovered, /Plate solve again/);
  harness.cleanup();
});

test('a larger browser reference upload can finish after ninety seconds without timing out', async () => {
  const deadlines=[];let finishUpload;
  const h=hookHarness('../src/components/reference-aids.tsx',{...aidProps,autoStart:false},async(_url,options)=>{
    if(options.method==='POST')return new Promise((resolve,reject)=>{
      finishUpload=()=>resolve(Response.json(solution('queued')));
      options.signal.addEventListener('abort',()=>reject(options.signal.reason),{once:true});
    });
    return Response.json(solution('idle'));
  },{'@/lib/execution-context':{ExecutionContext:{value:'browser'}}},{AbortSignal:{
    timeout:ms=>{const controller=new AbortController();deadlines.push({ms,controller});return controller.signal;},any:AbortSignal.any,
  }});
  const tree=await h.settle();
  const upload=nodes(tree).find(n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Plate solve')).props.onClick();
  await h.settle();
  for(const {ms,controller} of deadlines)if(ms<=95_000)controller.abort(new DOMException('Upload expired','TimeoutError'));
  const pending=await h.settle();
  assert.doesNotMatch(JSON.stringify(pending),/expired|timed out/);
  assert.ok(nodes(pending).some(n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Plate solving…')&&n.props.disabled));
  finishUpload();await upload;
  assert.doesNotMatch(JSON.stringify(await h.settle()),/expired|timed out/);
  h.cleanup();
});

test('an unverified header preview cannot erase an actual plate-solving error', async () => {
  let finishRequest,finishStatus,posted=false;
  const requestGate=new Promise(resolve=>{finishRequest=resolve;});
  const statusGate=new Promise(resolve=>{finishStatus=resolve;});
  const h=hookHarness('../src/components/reference-aids.tsx',{...aidProps,autoStart:false},async(_url,options)=>{
    if(options.method==='POST'){posted=true;return requestGate;}
    return posted?statusGate:Response.json({...solution('succeeded'),solver:'header'});
  });
  const tree=await h.settle();
  const request=nodes(tree).find(n=>n.type==='button'&&JSON.stringify(n.props.children).includes('Plate solve')).props.onClick();
  await h.settle();
  finishRequest(Response.json({error:'The reference solve timed out. Retry.'},{status:502}));await request;
  assert.match(JSON.stringify(await h.settle()),/reference solve timed out/);
  finishStatus(Response.json({...solution('succeeded'),solver:'header'}));
  assert.match(JSON.stringify(await h.settle()),/reference solve timed out/);
  h.cleanup();
});

test('restoring a prepared calibrated preview clears an earlier calibration error', async () => {
  let prepared = false;
  const reference = { ...aidReference, calibration: { ...aidReference.calibration, available: true } };
  const props = { ...aidProps, reference, autoStart: false };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async (_url, options) => options.method === 'POST'
    ? Response.json({ error: 'The browser is computing. Wait for this operation to finish.' }, { status: 422 })
    : Response.json({ ...solution('succeeded'), calibrated: prepared }), {}, { localStorage: { getItem: () => 'calibrated' } });
  assert.match(JSON.stringify(await harness.settle()), /The browser is computing/);
  prepared = true;
  const recovered = JSON.stringify(await harness.settle({ ...props,
    preparedPreview: { ...reference, file: reference.reference_file } }));
  assert.doesNotMatch(recovered, /The browser is computing/);
  assert.match(recovered, /Reference image calibration/);
  harness.cleanup();
});

test('browser and server plate solving share automatic start and neutral action labels', async () => {
  const requests = [];
  const harness = hookHarness('../src/components/reference-aids.tsx', aidProps, async (url, options) => {
    requests.push({url, ...options});
    return Response.json(solution(options.method === 'POST' ? 'queued' : 'idle'));
  }, {'@/lib/execution-context': {ExecutionContext: {value: 'browser'}}});
  const tree = await harness.settle();
  assert.equal(requests.filter(request => request.method === 'POST').length, 1);
  assert.doesNotMatch(JSON.stringify(tree), /on server|in this browser|uploads one reference/);
  assert.ok(nodes(tree).find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Plate solving')));
  const posts = requests.filter(request => request.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].keepalive, false, 'The single-frame upload must not inherit the 64 KiB keepalive limit');
  assert.equal(JSON.parse(posts[0].body).calibrated, false);
  harness.cleanup();
});

test('only superseded browser failures trigger a fresh automatic solve on restore', async () => {
  for (const superseded of [true, false]) {
    let posts = 0;
    const harness = hookHarness('../src/components/reference-aids.tsx', aidProps, async (url, options) => {
      if (options.method === 'POST') posts++;
      return Response.json({ ...solution('failed'), solver:'local-astrometry.net', superseded:superseded && !posts });
    }, { '@/lib/execution-context': { ExecutionContext:{value:'browser'} } });
    await harness.settle();
    await harness.settle();
    assert.equal(posts, Number(superseded));
    harness.cleanup();
  }
});

test('auto mode retries a restored local failure once without replacing a live submission', async () => {
  for (const [state, submission_id, expected] of [
    ['failed', null, 1], ['failed', 14, 0], ['running', null, 0], ['cancelled', null, 0], ['succeeded', null, 0],
  ]) {
    let posts = 0;
    const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, auto: true }, async (_url, options) => {
      if (options.method === 'POST') posts++;
      return Response.json({ ...solution(state), solver: 'local-astrometry.net', submission_id, chart_projection_version: 3 });
    }, { '@/lib/execution-context': { ExecutionContext: { value: 'browser' } } });
    await harness.settle();
    await harness.settle();
    assert.equal(posts, expected, state);
    harness.cleanup();
  }
});

test('star selection reuses a verified review solve and promotes an unsuccessful attempt to foreground solving once', async () => {
  for (const earlyMatch of [true, false]) {
    const posts = [], gets = [];
    let state = 'idle';
    const props = { ...aidProps, preparingDuringReview:true };
    const harness = hookHarness('../src/components/reference-aids.tsx', props, async (url, options) => {
      if (options.method === 'POST') {
        const body = JSON.parse(options.body); posts.push(body);
        state = body.background && !earlyMatch ? 'idle' : 'succeeded';
      } else gets.push(url);
      return Response.json({ ...solution(state), solver:state === 'succeeded' ? 'gaia-pattern' : 'auto', chart_projection_version:3 });
    }, { '@/lib/execution-context': { ExecutionContext:{value:'browser'} } });
    await harness.settle();
    assert.deepEqual(posts.map(body => body.background), [true]);
    assert.ok(gets.every(url => url.includes('background=true')));
    await harness.settle({ ...props, preparingDuringReview:false });
    assert.deepEqual(posts.map(body => !!body.background), earlyMatch ? [true] : [true, false]);
    assert.ok(gets.some(url => !url.includes('background=true')));
    harness.cleanup();
  }
});

test('idle frame review hydrates the local catalog and warms the comparison check for the saved exclusions', async () => {
  const posts = [];
  const props = { ...aidProps, preparingDuringReview: true, suggestDuringReview: false, filterName: 'V', excludedFrames: [] };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async (url, options) => {
    if (options.method === 'POST') posts.push([url, JSON.parse(options.body)]);
    const light = url.includes('background=true');
    return Response.json({ ...solution('succeeded'), solver: 'gaia-pattern', wcs_sha256: 'wcs', chart_projection_version: 3,
      catalog_state: light ? 'pending' : 'ready', reference_status_only: light, markers: light ? [] : [{ kind: 'catalog-target', pixel: [344, 36] }] });
  }, { '@/lib/execution-context': { ExecutionContext: { value: 'browser' } } });
  await harness.settle();
  assert.equal(posts.length, 0);
  const idle = { ...props, suggestDuringReview: true };
  await harness.settle(idle);
  await harness.settle({ ...idle });
  assert.equal(posts.length, 1);
  assert.ok(posts[0][0].endsWith('/suggestions'));
  assert.equal(posts[0][1].wcs_digest, 'wcs');
  assert.deepEqual(posts[0][1].target, [344, 36]);
  await harness.settle({ ...idle, excludedFrames: ['other.fits'] });
  assert.equal(posts.length, 2);
  harness.cleanup();
});

test('manual browser plate solving forwards the entered image scale', async () => {
  const requests = [];
  const props = { ...aidProps, autoStart: false, pixelScale: 1.23 };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async (_url, options) => {
    if (options.method === 'POST') requests.push(JSON.parse(options.body));
    return Response.json(solution(options.method === 'POST' ? 'queued' : 'idle'));
  }, {'@/lib/execution-context': {ExecutionContext: {value: 'browser'}}});
  const tree = await harness.settle();
  assert.equal(requests.length, 0);
  const button = nodes(tree).find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Plate solve'));
  await button.props.onClick();
  assert.equal(requests[0].pixel_scale, 1.23);
  harness.cleanup();
});

test('unavailable calibration ignores saved calibrated choices and starts solving uploaded pixels', async () => {
  for (const preparedPreview of [null, { ...aidReference, file: aidReference.reference_file }]) {
    const requests = [];
    const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, preparedPreview }, async (url, options) => {
      requests.push({ url, method: options.method ?? 'GET', body: options.body && JSON.parse(options.body) });
      return new Response(JSON.stringify(solution('idle')));
    }, {}, { localStorage: { getItem: () => 'calibrated' } });
    const tree = await harness.settle();
    const calibrationButton = nodes(tree).find(node => node.type === 'button' && node.props.title === 'No compatible calibration available');
    assert.equal(calibrationButton.props.disabled, true);
    assert.equal(requests.some(request => request.url.endsWith('/calibrate')), false);
    const solves = requests.filter(request => request.method === 'POST');
    assert.equal(solves.length, 1);
    assert.equal(solves[0].body.calibrated, false);
    harness.cleanup();
  }
});

test('a failed automatic calibration still proceeds to solve uploaded pixels', async () => {
  const requests = [];
  const reference = { ...aidReference, calibration: { ...aidReference.calibration, available: true } };
  const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, reference }, async (url, options) => {
    if (options.method === 'POST') requests.push({ url, body: JSON.parse(options.body) });
    return url.endsWith('/calibrate') ? new Response(JSON.stringify({ error: 'Calibration failed' }), { status: 422 })
      : new Response(JSON.stringify(solution('idle')));
  });
  await harness.settle();
  assert.deepEqual(requests.map(request => request.url.split('/').at(-1)), ['calibrate', 'solve']);
  assert.equal(requests[1].body.calibrated, false);
  harness.cleanup();
});

test('entering Select stars restores status then starts Automatic once without forcing a new solve', async () => {
  const requests = [];
  //idle after post proves no restart loop
  const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, autoStart: false }, async (url, options) => {
    requests.push({ url, method: options.method ?? 'GET', body: options.body && JSON.parse(options.body) });
    return new Response(JSON.stringify(solution('idle')));
  });
  await harness.settle();
  assert.equal(requests.filter(r => r.method === 'POST').length, 0);
  await harness.settle(aidProps);
  const posts = requests.filter(r => r.method === 'POST');
  assert.equal(requests[0].method, 'GET');
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].body, { reference_file: 'frame.fits', revision: 'rev', calibrated: false,
    planet_name: 'K2-31 b', solver: 'auto', force: false });
  await harness.settle({ ...aidProps, disabled: true, autoStart: false });
  await harness.settle(aidProps);
  assert.equal(requests.filter(r => r.method === 'POST').length, 1);
  harness.cleanup();
});

test('automatic LCO review promotes failed installed matching to the normal foreground solver', async () => {
  const reference = { ...aidReference, reference_file: 'science/coj1m003-fa19-20240202-0001-e91.fits.fz' };
  const props = { ...aidProps, reference, auto: true, preparingDuringReview: true, suggestDuringReview: true };
  const posts = [], gets = [];
  let state = 'succeeded', solver = 'header';
  const h = hookHarness('../src/components/reference-aids.tsx', props, async (url, options) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      posts.push(body);
      state = body.review_idle ? 'failed' : 'succeeded';
      solver = body.review_idle ? 'astap' : 'gaia-pattern';
    } else gets.push(url);
    return Response.json({ ...solution(state), ...reference, solver, chart_projection_version: 4 });
  }, { '@/lib/execution-context': { ExecutionContext: { value: 'browser' } } });
  await h.settle();
  assert.ok(gets.length && gets.every(url => url.includes('automatic_lco=true')));
  assert.ok(gets.every(url => url.includes('warm_comparisons=true')));
  assert.equal(posts.length, 1);
  assert.equal(posts[0].automatic_lco, true);
  assert.equal(posts[0].warm_comparisons, true);
  assert.equal(posts[0].review_idle, true);
  await h.settle({ ...props, preparingDuringReview: false, suggestDuringReview: false });
  assert.deepEqual(posts.map(body => Boolean(body.background)), [true, false]);
  h.cleanup();
});

test('header-coordinate previews start a verified solve once and never claim a completed solve', async () => {
  const requests=[];
  const h=hookHarness('../src/components/reference-aids.tsx',{...aidProps,autoStart:false},async(_url,options)=>{
    requests.push({method:options.method??'GET',body:options.body&&JSON.parse(options.body)});
    return Response.json({...solution(options.method==='POST'?'queued':'succeeded'),solver:options.method==='POST'?'gaia-pattern':'header'});
  });
  let tree=await h.settle();
  assert.match(JSON.stringify(tree),/FITS header coordinates only/);
  assert.match(JSON.stringify(tree),/Target not verified/);
  assert.doesNotMatch(JSON.stringify(tree),/Plate solve again/);
  await h.settle(aidProps);await h.settle(aidProps);
  const posts=requests.filter(r=>r.method==='POST');
  assert.equal(posts.length,1);assert.equal(posts[0].body.force,false);
  h.cleanup();
});

test('resolving a host-only name to a verified planet starts the waiting automatic solver', async () => {
  const requests = [];
  const props = { ...aidProps, planetName: 'WASP-52' };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async (url, options) => {
    requests.push({ url, method: options.method ?? 'GET', body: options.body && JSON.parse(options.body) });
    return Response.json({ ...solution(options.method === 'POST' ? 'queued' : 'idle'), planet_name: 'WASP-52 b' });
  });
  await harness.settle(); assert.equal(requests.length, 0);
  await harness.settle({ ...props, planetName: 'WASP-52 b' });
  const posts = requests.filter(request => request.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.planet_name, 'WASP-52 b');
  assert.equal(posts[0].body.force, false);
  harness.cleanup();
});

test('automatic entry preserves completed, running, failed and stopped solves and waits for valid status', async () => {
  for (const state of ['succeeded', 'queued', 'uploading', 'solving', 'failed', 'cancelled', 'disconnected', 'unconfigured']) {
    let posts = 0;
    const harness = hookHarness('../src/components/reference-aids.tsx', aidProps, async (_url, options) => {
      if (options.method === 'POST') posts++;
      return state === 'disconnected' ? new Response('{}', { status: 502 })
        : new Response(JSON.stringify({ ...solution(state === 'unconfigured' ? 'idle' : state), configured: state !== 'unconfigured', chart_projection_version: 3 }));
    });
    await harness.settle();
    assert.equal(posts, 0, state);
    harness.cleanup();
  }
});

test('a solved target is selected automatically and requests frame-bound suggestions without a button', async () => {
  const Suggestions = () => {};
  let target = null;
  const props = { ...aidProps, autoStart: false, onApplyTarget: pixel => { target = Array.from(pixel); }, onApplySuggestions: () => {} };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async () => new Response(JSON.stringify({
    ...solution('succeeded'), wcs_sha256: 'wcs', markers: [{ kind: 'catalog-target', pixel: [344.3, 35.5] }],
  })), { './comparison-suggestions': { ComparisonSuggestions: Suggestions } });
  let tree = await harness.settle();
  assert.equal(nodes(tree).some(node => node.type === 'button' && /Use solved target|Target selected/.test(JSON.stringify(node.props.children))), false);
  assert.deepEqual(target, [344, 36]);
  tree = await harness.settle({ ...props, target });
  const request = nodes(tree).find(node => node.type === Suggestions).props.autoRequest;
  assert.deepEqual(JSON.parse(JSON.stringify(request)), { reference_file: 'frame.fits', frame_review_revision: 'rev',
    planet_name: 'K2-31 b', calibrated: false, wcsDigest: 'wcs', target: [344, 36] });
  nodes(tree).find(node => node.type === Suggestions).props.onApply([[100, 100]]);
  await harness.settle({ ...props, target, selectedComparisons: [[100, 100]], preparingDuringReview: true, excludedFrames: ['b.fits'] });
  tree = await harness.settle({ ...props, target, selectedComparisons: [], excludedFrames: ['b.fits'] });
  assert.equal(nodes(tree).find(node => node.type === Suggestions).props.autoRequest, null, 'Do not replay an applied suggestion after reviewing frames');
  harness.cleanup();
});

test('auto mode preserves a saved target when resuming an interrupted comparison check', async () => {
  const Suggestions = () => {};
  const props = { ...aidProps, auto: true, target: [343, 37], selectedComparisons: [],
    onApplyTarget: () => assert.fail('The existing target must stay selected'), onApplySuggestions() {} };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async () => Response.json({
    ...solution('succeeded'), wcs_sha256: 'saved', chart_projection_version: 3,
    markers: [{ kind: 'catalog-target', pixel: [344.3, 35.5] }],
  }), { './comparison-suggestions': { ComparisonSuggestions: Suggestions } });
  const tree = await harness.settle();
  const request = nodes(tree).find(node => node.type === Suggestions).props.autoRequest;
  assert.deepEqual(Array.from(request.target), props.target);
  assert.equal(request.wcsDigest, 'saved');
  harness.cleanup();
});

test('a target catalog outage retries once without restarting the plate solve or replacing a scheduled retry', async () => {
  for (const [auto, scheduled, expected] of [[true, false, 1], [false, false, 0], [true, true, 0]]) {
    const timers = [], posts = [];
    const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, auto }, async (url, options) => {
      if (options.method === 'POST') posts.push(url);
      return Response.json({ ...solution('succeeded'), wcs_sha256: 'fixed', catalog_state: 'unavailable', chart_projection_version: 3,
        catalog_retry_at: scheduled ? Date.now() / 1000 + 60 : 0 });
    }, { '@/lib/background-timer': { backgroundTimeout(callback, delay) {
      const timer = { callback, delay }; timers.push(timer); return () => { timer.cancelled = true; };
    } } });
    await harness.settle();
    for (let i = 0; i < 3; i++) {
      const timer = timers.find(row => !row.cancelled && !row.fired && row.delay === 3000);
      if (!timer) break;
      timer.fired = true;
      timer.callback();
      await harness.settle();
    }
    assert.equal(posts.length, expected);
    if (expected) assert.match(posts[0], /selection\/catalog$/);
    harness.cleanup();
  }
});

test('reopening a saved target and comparisons does not automatically request suggestions again', async () => {
  const Suggestions = () => {};
  const harness = hookHarness('../src/components/reference-aids.tsx', {
    ...aidProps, target:[344,36], selectedComparisons:[[100,100]], onApplyTarget() {}, onApplySuggestions() {},
  }, async () => Response.json({ ...solution('succeeded'), wcs_sha256:'wcs', catalog_state:'partial', chart_projection_version:3,
    markers:[{kind:'catalog-target', pixel:[344.3,35.5]}],
  }), { './comparison-suggestions': { ComparisonSuggestions: Suggestions } });
  const tree = await harness.settle();
  assert.equal(nodes(tree).find(node => node.type === Suggestions).props.autoRequest, null);
  harness.cleanup();
});

test('a successful plate solve preserves a manually chosen target', async () => {
  const applied = [];
  const props = { ...aidProps, autoStart: false, target: [100, 100], onApplyTarget: pixel => applied.push(pixel) };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async () => new Response(JSON.stringify({
    ...solution('succeeded'), wcs_sha256: 'wcs', markers: [{ kind: 'catalog-target', pixel: [344.3, 35.5] }],
  })));
  await harness.settle();
  assert.deepEqual(applied, []);
  harness.cleanup();
});

test('hidden calibration bounds only the preview and checks the source dimensions before solving', async () => {
  for (const sourceWidth of [650, 649]) {
    const reference = { ...aidReference, calibration: { ...aidReference.calibration, available: true } };
    const posts = [];
    let state = 'idle';
    const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, reference, auto: true, compactPreview: true },
      async (url, options) => {
        if (options.method === 'POST') {
          posts.push(JSON.parse(options.body));
          if (url.endsWith('/calibrate')) return Response.json({ ...reference, resolution: 'preview',
            source_width: sourceWidth, source_height: 500, width: 325, height: 250 });
          state = 'queued';
        }
        return Response.json({ ...solution(state), ...reference, calibrated: state !== 'idle' && sourceWidth === 650 });
      }, { '@/lib/execution-context': { ExecutionContext: { value: 'browser' } } });
    await harness.settle();
    assert.equal(posts[0].resolution, 'preview');
    assert.equal(posts[1].calibrated, sourceWidth === 650);
    assert.equal(posts[1].resolution, undefined);
    harness.cleanup();
  }
});

test('new reference frames calibrate automatically before solving when compatible calibration exists', async () => {
  for (const file of ['frame.fits', 'another-frame.fits']) {
    const requests = [];
    const reference = { ...aidReference, reference_file: file, calibration: { ...aidReference.calibration, available: true } };
    let serverState = 'idle';
    const props = { ...aidProps, reference };
    const harness = hookHarness('../src/components/reference-aids.tsx', props, async (url, options) => {
      if (options.method === 'POST') {
        requests.push({ url, body: JSON.parse(options.body) });
        if (url.endsWith('/calibrate')) return new Response(JSON.stringify({ ...reference, file, calibration: reference.calibration }));
        serverState = 'queued';
      }
      return new Response(JSON.stringify({ ...solution(serverState), ...reference, calibrated: serverState !== 'idle' }));
    });
    await harness.settle();
    assert.equal(requests.length, 2);
    assert.match(requests[0].url, /calibrate$/);
    assert.match(requests[1].url, /solve$/);
    assert.equal(requests[1].body.calibrated, true);
    assert.equal(requests[1].body.reference_file, file);
    harness.cleanup();
  }
});

test('switching calibrated to raw and back automatically replaces the mismatched solve', async () => {
  const solves = [];
  let calibrated = false, state = 'idle';
  const reference = { ...aidReference, calibration: { ...aidReference.calibration, available: true } };
  const harness = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, reference }, async (url, options) => {
    if (options.method === 'POST' && url.endsWith('/calibrate')) return new Response(JSON.stringify({ ...reference, file: reference.reference_file }));
    if (options.method === 'POST') { const body = JSON.parse(options.body); solves.push(body); calibrated = body.calibrated; state = 'queued'; }
    return new Response(JSON.stringify({ ...solution(state), ...reference, calibrated }));
  });
  let tree = await harness.settle();
  nodes(tree).find(node => node.type === 'button' && node.props.children === 'Raw').props.onClick();
  tree = await harness.settle();
  nodes(tree).find(node => node.type === 'button' && node.props.children === 'Calibrated').props.onClick();
  await harness.settle();
  assert.deepEqual(solves.map(body => body.calibrated), [true, false, true]);
  assert.ok(solves.every(body => body.force === false));
  harness.cleanup();
});

test('quick frame browsing cancels delayed solves and submits only the final reference', async () => {
  const scheduled = [], solves = [];
  const harness = hookHarness('../src/components/reference-aids.tsx', aidProps, async (url, options) => {
    if (options.method === 'POST') { solves.push(JSON.parse(options.body)); return new Response(JSON.stringify(solution('queued'))); }
    const file = new URL(url, 'https://example.test').searchParams.get('reference_file');
    return new Response(JSON.stringify({ ...solution('idle'), reference_file: file }));
  }, {}, { setTimeout: (callback, delay) => { const timer = { callback, delay, cancelled: false }; scheduled.push(timer); return timer; },
    clearTimeout: timer => { if (timer) timer.cancelled = true; } });
  await harness.settle();
  for (const file of ['second.fits', 'third.fits']) await harness.settle({ ...aidProps, reference: { ...aidReference, reference_file: file } });
  assert.deepEqual(solves, []);
  const pending = scheduled.filter(timer => timer.delay === 500 && !timer.cancelled);
  assert.equal(pending.length, 1);
  pending[0].callback(); await harness.settle();
  assert.equal(solves.length, 1);
  assert.equal(solves[0].reference_file, 'third.fits');
  harness.cleanup();
});

test('the waits before the automatic solve and the target check keep their length in a hidden tab', async () => {
  //hidden tab waits paced from worker
  const worker = [], page = [], solves = [];
  const background = { backgroundTimeout: (callback, delay) => {
    const timer = { callback, delay, cancelled: false }; worker.push(timer);
    return () => { timer.cancelled = true; };
  } };
  const harness = hookHarness('../src/components/reference-aids.tsx', aidProps, async (url, options) => {
    if (options.method === 'POST') { solves.push(JSON.parse(options.body)); return new Response(JSON.stringify(solution('queued'))); }
    return new Response(JSON.stringify(solution('idle')));
  }, { '@/lib/background-timer': background }, { setTimeout: (callback, delay) => { page.push(delay); return page.length; }, clearTimeout() {} });
  await harness.settle();
  assert.deepEqual(worker.filter(timer => !timer.cancelled).map(timer => timer.delay), [500]);
  assert.equal(page.includes(500), false, 'No page timer stands between the restored status and the solve');
  assert.deepEqual(solves, []);
  worker.find(timer => !timer.cancelled).callback(); await harness.settle();
  assert.equal(solves.length, 1);
  //changing reference withdraws pending solve
  const before = worker.length;
  await harness.settle({ ...aidProps, reference: { ...aidReference, reference_file: 'second.fits' } });
  const second = worker.slice(before).filter(timer => !timer.cancelled);
  assert.deepEqual(second.map(timer => timer.delay).sort((a, b) => a - b), [500, 6000]);
  assert.equal(page.includes(6000), false, 'A stale response also retries from the worker');
  await harness.settle({ ...aidProps, reference: { ...aidReference, reference_file: 'third.fits' } });
  assert.ok(second.every(timer => timer.cancelled));
  harness.cleanup();

  const effects = [], delays = [];
  let cancelled = 0, requests = 0;
  const check = moduleAt('../src/components/reference-target-check.tsx', {
    react: { useEffect: callback => effects.push(callback), useState: value => [value, () => {}] },
    'react/jsx-runtime': { jsx: () => null, jsxs: () => null },
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/target-check': moduleAt('../src/lib/target-check.ts', {}),
    '@/lib/background-timer': { backgroundTimeout: (callback, delay) => { delays.push(delay); return () => { cancelled++; }; } },
  }, { fetch: async () => { requests++; return Response.json({}); }, AbortController, AbortSignal, Error,
    setTimeout: () => assert.fail('The target check must not wait on a page timer'), clearTimeout() {} }).ReferenceTargetCheck;
  check({ jobId: 'job', reference: 'frame.fits.fz', revision: 'a'.repeat(64), target: [1112, 1209], paused: false, disabled: false, onCheck() {} });
  const cleanup = effects[0]();
  assert.deepEqual(delays, [350]);
  assert.equal(requests, 0);
  cleanup();
  assert.equal(cancelled, 1);
});

test('a catalog outage does not claim that a successfully solved frame is missing its target', async () => {
  const props = { ...aidProps, autoStart: false, target: null, onApplyTarget: () => assert.fail('No coordinates may be invented') };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async () => Response.json({
    ...solution('succeeded'), solver: 'astap', catalog_state: 'unavailable', chart_projection_version: 3, markers: [],
  }));
  const tree = await harness.settle();
  assert.doesNotMatch(JSON.stringify(tree), /Target not located/);
  assert.match(JSON.stringify(tree), /ASTAP solved this frame\. Catalog positions unavailable/);
  assert.ok(nodes(tree).find(node => node.type === 'button' && node.props.children === 'Retry catalog lookup'));
  harness.cleanup();
});

test('a solved frame without a located target shows an explicit error and catalog retry', async () => {
  const props = { ...aidProps, autoStart: false, target: null, onApplyTarget: () => assert.fail('No coordinates may be invented') };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async () => new Response(JSON.stringify({
    ...solution('succeeded'), catalog_state: 'ready', chart_projection_version: 3, markers: [],
  })));
  const tree = await harness.settle();
  assert.match(JSON.stringify(tree), /Target not located/);
  assert.ok(nodes(tree).find(node => node.type === 'button' && node.props.children === 'Retry catalog lookup'));
  harness.cleanup();
});

const suggestionRequest = { reference_file: 'frame.fits', frame_review_revision: 'rev', planet_name: 'K2-31 b',
  calibrated: false, wcsDigest: 'wcs', target: [344, 36] };
const suggestionProps = { jobId: 'job', reference: aidReference, planetName: 'K2-31 b', target: null,
  filterName: 'V', calibrated: false, ready: true, disabled: false, wcsDigest: 'wcs', autoRequest: suggestionRequest };

test('only unattended selection skips mostly masked comparisons with two alternatives', async () => {
  for (const [auto, count] of [[true, 3], [false, 3], [true, 2]]) {
    const applied = [];
    const props = { ...suggestionProps, target: suggestionRequest.target, auto,
      onApply: pixels => applied.push(JSON.parse(JSON.stringify(pixels))) };
    const stars = Array.from({ length: count }, (_, i) => ({ pixel: [200 + i * 20, 100], label: String(i + 1),
      source: 'AAVSO', magnitude: null, masked_majority: i === 0 }));
    const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async () =>
      Response.json({ ...solution('succeeded'), target: props.target, filter_name: 'V', method: 'hybrid', stars }));
    await harness.settle();
    assert.deepEqual(applied, [stars.slice(auto && count >= 3 ? 1 : 0).map(star => star.pixel)]);
    harness.cleanup();
  }
});

test('selected suggestion buttons remove stars at the selection limit and rejected candidates stay collapsed', async () => {
  const removed = [], added = [];
  const selected = Array.from({ length: 10 }, (_, index) => [200 + index * 10, 100]);
  const props = { ...suggestionProps, autoRequest: null, target: [344, 36], selectedComparisons: selected,
    comparisonLabels: ['C7', ...Array.from({ length: 9 }, (_, index) => `C${index + 8}`)],
    onRemove: pixel => removed.push(Array.from(pixel)), onApply: pixels => added.push(JSON.parse(JSON.stringify(pixels))) };
  const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async () => new Response(JSON.stringify({
    ...solution('succeeded'), target: props.target, filter_name: 'V', method: 'hybrid',
    stars: [{ pixel: [200, 100], label: '70', source: 'AAVSO', snr: 100, fwhm: 3, magnitude: null }],
    rejected: [{ pixel: [210, 100], label: 'Gaia 123', reason: 'Known variable star' }],
    warnings: ['Target signal could not be validated. Confirm the target position and exposure before reduction.'],
  })));
  let tree = await harness.settle();
  const remove = nodes(tree).find(node => node.type === 'button' && node.props.children === 'Remove C7');
  assert.equal(remove.props.disabled, false);
  assert.equal(remove.props['aria-pressed'], true);
  remove.props.onClick();
  assert.deepEqual(removed, [[200, 100]]);
  assert.equal(nodes(tree).find(node => node.type === 'details').props.open, undefined);
  assert.match(JSON.stringify(tree), /Target signal could not be validated/);
  nodes(tree).find(node => node.type === 'button' && node.props.children === 'Remove C8').props.onClick();
  assert.deepEqual(removed[1], [210, 100]);
  tree = await harness.settle({ ...props, selectedComparisons: [], comparisonLabels: [] });
  nodes(tree).find(node => node.type === 'button' && node.props.children === 'Add').props.onClick();
  nodes(tree).find(node => node.type === 'button' && node.props.children === 'Add alternative').props.onClick();
  assert.deepEqual(added, [[[200, 100]], [[210, 100]]]);
  harness.cleanup();
});

test('preparation activity follows the current solve and catalog state and clears when disabled or unmounted', async () => {
  for (const result of [solution('solving'), { ...solution('succeeded'), catalog_state: 'pending', chart_projection_version: 3 },
    { ...solution('succeeded'), catalog_state: 'ready', chart_projection_version: 3 }]) {
    const activities = [];
    const props = { ...aidProps, autoStart: false, onActivity: activity => activities.push(activity) };
    const harness = hookHarness('../src/components/reference-aids.tsx', props, async () => new Response(JSON.stringify(result)));
    await harness.settle();
    const last = activities.at(-1);
    if (result.state === 'solving') { assert.match(last.message, /Plate solving/); assert.equal(last.blocking, true); }
    else if (result.catalog_state === 'pending') { assert.match(last.message, /catalog stars/); assert.equal(last.blocking, false); }
    else assert.equal(last, null);
    await harness.settle({ ...props, disabled: true });
    assert.equal(activities.at(-1), null);
    harness.cleanup();
    assert.equal(activities.at(-1), null);
  }
});

test('restoring a completed solve never reports preparation or a scheduled catalog retry as running', async () => {
  for (const catalog_state of ['ready', 'partial']) {
    const activities = [];
    let restore;
    const response = new Promise(resolve => { restore = resolve; });
    const harness = hookHarness('../src/components/reference-aids.tsx', {
      ...aidProps, onActivity: activity => activities.push(activity),
    }, async () => response);
    await harness.settle();
    assert.ok(activities.every(activity => activity === null));
    restore(Response.json({ ...solution('succeeded'), catalog_state, chart_projection_version: 3,
      catalog_retry_at: catalog_state === 'partial' ? Date.now() / 1000 + 60 : 0 }));
    await harness.settle();
    assert.ok(activities.every(activity => activity === null));
    harness.cleanup();
  }
});

test('restoring saved comparison measurements does not announce a running check', async () => {
  const activities = [];
  const props = { jobId:'job', reference:'frame.fits', revision:'rev', target:[20,20], comparisons:[[30,30]], excluded:[], disabled:false,
    onActivity:activity => activities.push(activity) };
  let restore;
  const response = new Promise(resolve => { restore = resolve; });
  const harness = hookHarness('../src/components/comparison-diagnostics.tsx', props, async () => response);
  await harness.settle();
  assert.ok(activities.every(activity => activity === null));
  restore(Response.json({state:'succeeded', stars:[], points:[]}));
  await harness.settle();
  assert.ok(activities.every(activity => activity === null));
  harness.cleanup();
});

test('repeat solving remains available during optional comparison checks and sends a fresh solve', async () => {
  const requests = [], activities = [];
  const props = { ...aidProps, onApplySuggestions() {}, onActivity: activity => activities.push(activity) };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async (url, options) => {
    requests.push({ url, method: options.method ?? 'GET', body: options.body && JSON.parse(options.body) });
    return new Response(JSON.stringify({ ...solution('succeeded'), catalog_state: 'ready', chart_projection_version: 3 }));
  }, { './comparison-suggestions': { ComparisonSuggestions: 'ComparisonSuggestions' } });
  let tree = await harness.settle();
  nodes(tree).find(node => node.type === 'ComparisonSuggestions').props.onActivity({ message: 'Checking comparison stars…', completed: 0, total: 918, blocking: false });
  tree = await harness.settle();
  assert.equal(activities.at(-1).message, 'Checking comparison stars…');
  assert.equal(activities.at(-1).blocking, false);
  assert.equal(activities.at(-1).completed, 0);
  assert.equal(activities.at(-1).total, 918);
  nodes(tree).find(node => node.type === 'ComparisonSuggestions').props.onActivity({ message: 'Checking comparison stars…', completed: 459, total: 918, blocking: false });
  tree = await harness.settle();
  assert.equal(activities.at(-1).completed, 459);
  const repeat = nodes(tree).find(node => node.type === 'button' && [node.props.children].flat().includes('Plate solve again'));
  assert.equal(repeat.props.disabled, false);
  await repeat.props.onClick();
  await harness.settle();
  const posts = requests.filter(request => request.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.force, true);
  assert.equal(posts[0].body.solver, 'auto');
  harness.cleanup();
});

test('comparison suggestion polling reports measured frame progress and clears it on completion', async () => {
  const activities = [];
  let poll;
  let result = { ...aidReference, planet_name: aidProps.planetName, target: [20, 30], filter_name: 'V',
    calibrated: false, method: 'hybrid', state: 'solving', stars: [], message: 'Querying Gaia DR3…', started_at: 1794800000 };
  const harness = hookHarness('../src/components/comparison-suggestions.tsx', {
    jobId: 'job', reference: aidReference, planetName: aidProps.planetName, target: [20, 30],
    filterName: 'V', calibrated: false, ready: true, disabled: false, onApply() {},
    onActivity: activity => activities.push(activity),
  }, async () => Response.json(result), {}, { setTimeout: callback => { poll = callback; return 1; }, clearTimeout() {} });
  await harness.settle();
  assert.equal(activities.at(-1).message, 'Querying Gaia DR3…');
  assert.equal(activities.at(-1).total, undefined);
  assert.equal(activities.at(-1).startedAt, 1794800000000);
  result = { ...result, completed_frames: 0, total_frames: 918 };
  await poll(); await harness.settle();
  assert.equal(activities.at(-1).completed, 0);
  assert.equal(activities.at(-1).total, 918);
  result = { ...result, completed_frames: 459 };
  await poll(); await harness.settle();
  assert.equal(activities.at(-1).completed, 459);
  assert.equal(activities.at(-1).message, 'Checking comparison stars…');
  assert.equal(activities.at(-1).startedAt, 1794800000000);
  result = { ...result, completed_frames: undefined, total_frames: undefined, message: 'Saving comparison-star results…' };
  await poll(); await harness.settle();
  assert.equal(activities.at(-1).message, result.message);
  assert.equal(activities.at(-1).total, undefined);
  assert.equal(activities.at(-1).startedAt, 1794800000000);
  result = { ...result, state: 'succeeded', completed_frames: 918 };
  await poll(); await harness.settle();
  assert.equal(activities.at(-1), null);
  harness.cleanup();
});

test('elapsed time uses the operation start, survives progress rerenders and catches up after a delayed tick', () => {
  const states = [], effects = [];
  let cursor = 0, now = 10_000, tick, cleared;
  const jsx = (type, props) => ({ type, props });
  const Component = moduleAt('../src/components/activity-elapsed.tsx', {
    react: {
      useState(initial) { const index = cursor++; if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial;
        return [states[index], value => { states[index] = value; }]; },
      useEffect(callback) { effects.push(callback); },
    }, 'react/jsx-runtime': { jsx, jsxs: jsx },
  }, { Date: class extends Date { static now() { return now; } },
    setInterval(callback) { tick = callback; return 7; }, clearInterval(id) { cleared = id; } }).ActivityElapsed;
  const render = props => { cursor = 0; return Component(props); };
  const text = node => node.props.children.join('');
  const props = { label: 'Elapsed', startedAt: 1000 };
  assert.equal(text(render(props)), 'Elapsed · 0:09');
  const cleanup = effects[0]();
  now = 70_000; tick();
  assert.equal(text(render(props)), 'Elapsed · 1:09');
  assert.equal(text(render({ ...props, className: 'star-preparation__elapsed' })), 'Elapsed · 1:09');
  assert.equal(text(render({ ...props, startedAt: now })), 'Elapsed · 0:00');
  cleanup(); assert.equal(cleared, 7);
});

test('suggestions start once after the solved target is accepted and passing stars are added once', async () => {
  const posts = [], added = [];
  const props = { ...suggestionProps, onApply: pixels => added.push(pixels) };
  const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async (_url, options) => {
    const body = options.body && JSON.parse(options.body);
    if (body) posts.push(body);
    return new Response(JSON.stringify({ ...solution(body ? 'succeeded' : 'idle'), target: [344, 36], filter_name: 'V', method: 'hybrid',
      stars: [{ pixel: [200, 100], label: '70', source: 'AAVSO', snr: 100, fwhm: 3, magnitude: 12, magnitude_band: 'V' }] }));
  });
  await harness.settle();
  assert.equal(posts.length, 0);
  const accepted = { ...props, target: [344, 36] };
  await harness.settle(accepted);
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].target, [344, 36]);
  assert.equal(posts[0].method, 'hybrid');
  assert.deepEqual(JSON.parse(JSON.stringify(added)), [[[200, 100]]]);
  await harness.settle({ ...accepted, disabled: true });
  await harness.settle(accepted);
  assert.equal(posts.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(added)), [[[200, 100]]]);
  harness.cleanup();
});

test('opening Select stars joins or restores the warmed comparison check and applies passing stars once', async () => {
  for (const initialState of ['solving', 'succeeded']) {
    const applied = [], calls = [];
    let state = initialState, poll;
    const props = { ...suggestionProps, target: suggestionRequest.target, onApply: pixels => applied.push(pixels) };
    const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async (url, options) => {
      calls.push([url, options.method ?? 'GET']);
      return Response.json({ ...solution(state), target: props.target, filter_name: 'V', method: 'hybrid',
        stars: state === 'succeeded' ? [{ pixel: [200, 100], label: '70', source: 'AAVSO', magnitude: null }] : [] });
    }, {}, { setTimeout: callback => { poll = callback; return 1; }, clearTimeout() {} });
    await harness.settle();
    if (state === 'solving') {
      assert.equal(applied.length, 0);
      state = 'succeeded';
      await poll();
    }
    await harness.settle();
    await harness.settle({ ...props, selectedComparisons: [[200, 100]] });
    assert.ok(calls.length > 0 && calls.every(([url, method]) => method === 'GET' && url.includes('wcs_digest=wcs')));
    assert.deepEqual(JSON.parse(JSON.stringify(applied)), [[[200, 100]]]);
    harness.cleanup();
  }
});

test('an unattended comparison check recovers a busy worker and applies passing stars once', async () => {
  const timers = [], applied = [], activity = [];
  let attempts = 0, state = 'idle';
  const props = { ...suggestionProps, target: suggestionRequest.target, auto: true,
    onApply: pixels => applied.push(pixels), onActivity: next => activity.push(next) };
  const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async (_url, options) => {
    if (options.method === 'POST') {
      if (++attempts === 1) return Response.json({ error: 'Another browser operation is running.' }, { status: 409 });
      state = 'succeeded';
    }
    return Response.json({ ...solution(state), target: props.target, filter_name: 'V', method: 'hybrid',
      stars: state === 'succeeded' ? [{ pixel: [200, 100], label: '70', source: 'AAVSO', magnitude: null }] : [] });
  }, { '@/lib/background-timer': { backgroundTimeout(callback, delay) {
    const timer = { callback, delay }; timers.push(timer);
    return () => { timer.cancelled = true; };
  } } });
  await harness.settle();
  assert.equal(attempts, 1);
  assert.match(activity.at(-1).message, /Retrying comparison/);
  timers.find(timer => !timer.cancelled && timer.delay === 3000).callback();
  await harness.settle();
  assert.equal(attempts, 2);
  assert.deepEqual(JSON.parse(JSON.stringify(applied)), [[[200, 100]]]);
  harness.cleanup();
});

test('a failed comparison request never counts as a measured empty star field', async () => {
  for (const [state, warnings, outcome] of [['failed', [], 'failed'], ['succeeded', [], 'empty'],
    ['succeeded', ['Gaia lookup failed; Gaia color and quality checks are unavailable.'], 'failed']]) {
    let posts = 0;
    const timers = [], activity = [];
    const props = { ...suggestionProps, target: suggestionRequest.target, auto: true,
      onApply: () => assert.fail('No stars passed'), onActivity: next => activity.push(next) };
    const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async (_url, options) => {
      if (options.method === 'POST') posts++;
      return Response.json({ ...solution(state), target: props.target, filter_name: 'V', method: 'hybrid', warnings,
        message: state === 'failed' ? 'Worker stopped' : 'No stars passed', stars: [] });
    }, { '@/lib/background-timer': { backgroundTimeout(callback, delay) {
      const timer = { callback, delay }; timers.push(timer);
      return () => { timer.cancelled = true; };
    } } });
    await harness.settle();
    for (let i = 0; i < 4; i++) {
      const timer = timers.find(row => !row.cancelled && !row.fired);
      if (!timer) break;
      timer.fired = true;
      timer.callback();
      await harness.settle();
    }
    assert.equal(posts, state === 'failed' ? 3 : 0);
    assert.equal(activity.at(-1)?.comparison, outcome);
    harness.cleanup();
  }
});

test('auto suggestions wait for filter/readiness and reject stale frame, planet, preview, WCS or target requests', async () => {
  for (const change of [
    { autoRequest: null }, { target: [1, 2] }, { planetName: 'K2-295 b' }, { calibrated: true }, { wcsDigest: 'other' },
    { reference: { ...aidReference, reference_file: 'other.fits' } }, { reference: { ...aidReference, frame_review_revision: 'other' } },
    { disabled: true }, { ready: false }, { filterName: '' },
  ]) {
    let posts = 0;
    const props = { ...suggestionProps, target: [344, 36], onApply: () => {}, ...change };
    const harness = hookHarness('../src/components/comparison-suggestions.tsx', props, async (url, options) => {
      if (options.method === 'POST') posts++;
      return new Response(JSON.stringify({ ...solution('idle'), ...props.reference, planet_name: props.planetName,
        target: props.target, filter_name: options.body ? JSON.parse(options.body).filter_name : new URL(url, 'https://example.test').searchParams.get('filter_name'), calibrated: props.calibrated, method: 'hybrid', stars: [] }));
    });
    await harness.settle();
    assert.equal(posts, 0, JSON.stringify(change));
    if (change.filterName === '') {
      await harness.settle({ ...props, filterName: 'V' });
      assert.equal(posts, 1, 'starts when the missing filter is provided');
    }
    harness.cleanup();
  }
});

test('an open page keeps checking a saved timeout until the final no-match result', async () => {
  let retry, requests = 0;
  const base = { ...aidReference, planet_name: 'K2-31 b', configured: true, state: 'failed', submission_id: 123 };
  const responses = [{ ...base, error_stage: 'submission_status', status_recovery_attempts: 3,
    message: 'Image uploaded, but status could not be checked.' },
    { ...base, error_stage: null, message: 'No matching star field found.' }];
  const harness = hookHarness('../src/components/reference-aids.tsx', {
    jobId: 'job', reference: aidReference, planetName: 'K2-31 b', disabled: false,
    onPreview: () => {}, onSolution: () => {},
  }, async () => { requests++; return new Response(JSON.stringify(responses.shift())); }, {}, {
    setTimeout: callback => { retry = callback; return 1; }, clearTimeout: () => {},
  });
  await harness.settle();
  assert.equal(typeof retry, 'function');
  await retry();
  const tree = await harness.settle();
  assert.equal(requests, 2);
  assert.match(JSON.stringify(tree), /No matching star field found/);
  assert.doesNotMatch(JSON.stringify(tree), /status could not be checked/);
  harness.cleanup();
});

test('comparison diagnostics stay idle until requested and keep issues separate', async () => {
  const calls=[];
  const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[30,30]],excluded:[],disabled:false};
  let cached=false;
  const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async(url)=>{
    calls.push(url);
    if(url.includes('status=true'))return new Response(JSON.stringify(cached ? {state:'succeeded',stars:[],points:[]} : {state:'idle'}));
    cached=true;
    return new Response(JSON.stringify({state:'succeeded',stars:[],points:[{file:'frame.fits',stars:[{error:'Tracking failed'}]}]}));
  });
  let tree=await harness.settle();
  assert.equal(calls.filter(url=>!url.includes('status=true')).length,0);
  await checkComparisons(tree);
  tree=await harness.settle();
  assert.equal(calls.filter(url=>!url.includes('status=true')).length,1);
  const details=tree.props.children.flatMap(child=>child?.props?.children ?? []).filter(child=>child?.type==='details');
  assert.equal(details.length,2);
  assert.equal(details[0].props.children[0].props.children,'Measurement details');
  assert.match(JSON.stringify(details[1]),/Frame issues|Tracking failed/);
  await harness.settle({...props,comparisonLabels:['S1']});
  assert.equal(calls.filter(url=>!url.includes('status=true')).length,1);
  await harness.settle({...props,comparisons:[[40,40]]});
  assert.equal(calls.filter(url=>!url.includes('status=true')).length,1);
  harness.cleanup();
});

test('saved suggestion measurements appear without starting another scan', async () => {
  const calls = [];
  const props = { jobId:'job', reference:'frame.fits', revision:'rev', target:[20,20], comparisons:[[30,30]], excluded:[], disabled:false };
  const harness = hookHarness('../src/components/comparison-diagnostics.tsx', props, async (url) => {
    calls.push(url);
    return Response.json({ state:'succeeded', source:'suggestions', stars:[diagnosticStar('C1')], points:[] });
  });
  const tree = await harness.settle();
  assert.deepEqual(calls.filter(url => !url.includes('status=true')), []);
  const row = nodes(tree).find(node => node.type === 'tbody').props.children[0];
  assert.equal(row.props.children[1].props.children.join(''), '6/6');
  assert.equal(row.props.children[2].props.children, '1.00%');
  assert.match(JSON.stringify(tree), /Measured while suggesting these stars/);
  const checked = nodes(tree).find(node => node.type === 'button' && node.props?.['aria-label'] === 'Checked comparisons across frames');
  assert.equal(checked.props.disabled, true);
  harness.cleanup();
});

test('rapid comparison selections leave only the latest group available for a manual check', async () => {
  const calls = [], scheduled = [];
  const props = { jobId: 'job', reference: 'frame.fits', revision: 'rev', target: [20, 20], comparisons: [], excluded: [], disabled: false };
  const harness = hookHarness('../src/components/comparison-diagnostics.tsx', props, async (url, options) => {
    calls.push({ url, selection: JSON.parse(options.body) });
    return Response.json(url.includes('status=true') ? { state: 'idle' } : { state: 'solving', completed_frames: 0, total_frames: 6 });
  }, {}, { setTimeout(callback, delay) {
    const timer = { callback, delay, cancelled: false }; scheduled.push(timer); return timer;
  }, clearTimeout(timer) { if (timer) timer.cancelled = true; } });
  await harness.settle();
  const comparisons = [[30, 30], [40, 40], [50, 50]];
  for (let count = 1; count <= comparisons.length; count++) await harness.settle({ ...props, comparisons: comparisons.slice(0, count) });
  assert.equal(calls.length, 0, 'No requests should start while rapid edits are pending');
  const pending = scheduled.filter(timer => timer.delay === 500 && !timer.cancelled);
  assert.equal(pending.length, 1);
  pending[0].callback(); const tree=await harness.settle();
  assert.equal(calls.length, 1, 'Reading status must not start a scan');
  await checkComparisons(tree); await harness.settle();
  assert.equal(calls.length, 2);
  assert.equal(calls.filter(call => !call.url.includes('status=true')).length, 1);
  assert.deepEqual(calls.map(call => call.selection.comparisons), [comparisons, comparisons]);
  harness.cleanup();
});

const diagnosticStar = label => ({label,measured_frames:6,total_frames:6,relative_frames:6,relative_scatter_percent:1,
  median_fwhm:3,median_snr:40,saturated_frames:0,unknown_saturation_frames:0,relative_flux:[]});

test('removing a measured comparison refreshes its summary without restarting the checking indicator', async () => {
  const calls=[], activities=[];
  const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[30,30],[40,40],[50,50]],comparisonLabels:['C1','C2','C3'],excluded:[],disabled:false,
    onActivity:activity=>activities.push(activity)};
  let measured=false;
  const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async(url,options)=>{
    const selection=JSON.parse(options.body); calls.push({url,selection});
    if(url.includes('status=true')&&!measured)return Response.json({state:'idle'});
    measured=true;
    return Response.json({state:'succeeded',completed_frames:6,total_frames:6,stars:selection.comparisons.map((_,i)=>diagnosticStar(`C${i+1}`)),points:[]});
  });
  await checkComparisons(await harness.settle()); await harness.settle(); activities.length=0;
  const tree=await harness.settle({...props,comparisons:[[30,30],[50,50]],comparisonLabels:['C1','C3']});
  assert.equal(calls.filter(call=>!call.url.includes('status=true')).length,1);
  assert.ok(activities.every(activity=>activity===null),'A removal must not show another full-frame check');
  const rows=nodes(tree).filter(node=>node.type==='tbody').flatMap(node=>node.props.children);
  assert.deepEqual(rows.map(row=>row.props.children[0].props.children),['C1','C3']);
  await harness.settle({...props,comparisons:[]});
  assert.equal(calls.length,3,'Removing the last comparison stops diagnostic requests');
  harness.cleanup();
});

test('removal while checking keeps the original progress and does not launch another scan', async () => {
  const calls=[],activities=[];
  const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[30,30],[40,40]],excluded:[],disabled:false,
    onActivity:activity=>activities.push(activity)};
  let measured=false;
  const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async(url)=>{
    calls.push(url);
    if(url.includes('status=true')&&!measured)return Response.json({state:'idle'});
    measured=true; return Response.json({state:'solving',completed_frames:4,total_frames:6});
  });
  await checkComparisons(await harness.settle()); await harness.settle(); activities.length=0;
  await harness.settle({...props,comparisons:[[40,40]]});
  assert.equal(calls.filter(url=>!url.includes('status=true')).length,1);
  assert.ok(activities.every(activity=>activity===null||activity.completed===4),'Existing progress must not reset');
  const count=calls.length;
  await harness.settle({...props,comparisons:[]});
  assert.equal(activities.at(-1),null,'Removing the last star must clear the progress indicator');
  assert.equal(calls.length,count);
  harness.cleanup();
});

test('new comparison stars and changed measurement inputs wait for a manual check', async () => {
  for(const change of [{comparisons:[[50,50]]},{reference:'different.fits'},{revision:'new-revision'},{target:[25,25]},{excluded:['other.fits']},{jobId:'other-job'}]) {
    const calls=[];
    const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[30,30]],excluded:[],disabled:false};
    const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async(url)=>{
      calls.push(url);
      return Response.json(url.includes('status=true')?{state:'idle'}:{state:'succeeded',stars:[],points:[]});
    });
    await harness.settle();
    const tree=await harness.settle({...props,...change});
    assert.equal(calls.filter(url=>!url.includes('status=true')).length,0,JSON.stringify(change));
    await checkComparisons(tree); await harness.settle();
    assert.equal(calls.filter(url=>!url.includes('status=true')).length,1,JSON.stringify(change));
    harness.cleanup();
  }
});

test('key configuration help is limited to key failures, including local fallback setup', () => {
  const { needsAstrometryKey } = moduleAt('../src/lib/reference-aids.ts', {});
  for (const message of ['Astrometry.net API key was not accepted.', 'Add an astrometry.net API key to plate solve this image.', 'Could not read your Astrometry.net key. Save it again in your account settings.', 'ASTAP failed. Add your Astrometry.net key in Setup to enable fallback.']) assert.equal(needsAstrometryKey(message), true);
  for (const message of ['Invalid reference image.', 'Plate solver is busy. Try again shortly.', 'Astrometry.net rejected this request. Try again.', 'Astrometry.net has not finished after 15 minutes.', 'The request timed out. Try again.']) assert.equal(needsAstrometryKey(message), false);
});


test('across-frame checks cull a completed exact selection once and retain the best fallback', async () => {
  const calls = [], culls = [];
  const comparisons = [[30,30], [40,40], [50,50]];
  const props = { jobId:'job', reference:'frame.fits', revision:'rev', target:[20,20], comparisons, excluded:[], disabled:false,
    onCull: retained => culls.push(JSON.parse(JSON.stringify(retained))) };
  const harness = hookHarness('../src/components/comparison-diagnostics.tsx', props, async (_url, options) => {
    const selected = JSON.parse(options.body).comparisons; calls.push(selected);
    return Response.json({state:'succeeded', stars:selected.map((_,i)=>diagnosticStar(`C${i+1}`)), points:[],
      screening:{retained:[[40,40]],removed:selected.filter(point=>point[0]!==40).map(pixel=>({label:'C',pixel,reason:'Saturated in 8/10 tracked frames'})),warnings:['Kept best fallback']}});
  });
  await harness.settle();
  assert.deepEqual(culls, [[[40,40]]]);
  await harness.settle({...props, comparisonLabels:['S1','S2','S3']});
  assert.equal(culls.length, 1, 'Rerenders must not repeatedly apply culling');
  const tree = await harness.settle({...props, comparisons:[[40,40]]});
  assert.equal(culls.length, 1, 'A retained fallback must not be removed');
  assert.match(JSON.stringify(tree), /Automatic selection/);
  assert.equal(calls.length, 2, 'The subset summary reuses server measurements');
  harness.cleanup();
});

test('culling ignores an empty or foreign retained set and a disabled selection', async () => {
  for (const [retained, disabled] of [[[],false], [[[999,999]],false], [[[30,30]],true]]) {
    const culls=[];
    const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[30,30],[40,40]],excluded:[],disabled,
      onCull: stars=>culls.push(stars)};
    const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async()=>Response.json({state:'succeeded',stars:[],points:[],
      screening:{retained,removed:[{label:'C2',pixel:[40,40],reason:'failed'}],warnings:[]}}));
    await harness.settle(); assert.deepEqual(culls,[]); harness.cleanup();
  }
});

test('a late across-frame result cannot cull a newly selected group', async () => {
  const culls=[]; let release;
  const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[30,30],[40,40]],excluded:[],disabled:false,
    onCull: stars=>culls.push(stars)};
  const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async(_url,options)=>{
    const pixels=JSON.parse(options.body).comparisons;
    if(pixels[0][0]===30) await new Promise(resolve=>{release=resolve;});
    return Response.json({state:'succeeded',stars:[],points:[],screening:{retained:[pixels[0]],removed:[{label:'C2',pixel:pixels[1],reason:'failed'}],warnings:[]}});
  });
  await harness.settle();
  await harness.settle({...props,comparisons:[[60,60],[70,70]],disabled:true});
  release(); await harness.settle(); assert.deepEqual(culls,[]); harness.cleanup();
});

test('fallback warnings keep the retained comparison label after a subset is renumbered on the server', async () => {
  const props={jobId:'job',reference:'frame.fits',revision:'rev',target:[20,20],comparisons:[[40,40]],comparisonLabels:['C8'],excluded:[],disabled:false};
  const harness=hookHarness('../src/components/comparison-diagnostics.tsx',props,async()=>Response.json({state:'succeeded',stars:[diagnosticStar('C1')],points:[],
    screening:{retained:[[40,40]],removed:[],warnings:['No candidate passed. Kept C1 as the best available fallback.']}}));
  const tree=await harness.settle();
  assert.match(JSON.stringify(tree),/Kept C8 as the best available fallback/);
  harness.cleanup();
});


test('a comparison-catalog outage does not describe a verified target as unavailable', () => {
  const { plateSolutionMessage } = moduleAt('../src/lib/reference-aids.ts', {});
  const message = plateSolutionMessage({ state: 'succeeded', solver: 'local-astrometry.net', catalog_state: 'unavailable',
    calibrated: false, markers: [{ kind: 'catalog-target', pixel: [2, 3] }] }, false, 1);
  assert.doesNotMatch(message, /target.*(?:missing|not located)/i);
  assert.match(message, /comparison catalog unavailable/);
  assert.match(message, /Target verified/);
});

const finderPayload = { host: 'WASP-52', chart_id: 'X1', image_url: '/api/finder-chart?planet_name=WASP-52+b' };

function finderHarness(fetch) {
  const timers = new Map();
  let nextTimer = 0;
  const preloads = [];
  const harness = hookHarness('../src/components/finder-chart.tsx', { jobId: 'job', planetName: 'WASP-52 b' }, fetch, {
    'react-dom': { preload: url => preloads.push(url) }, 'next/image': { default: 'img' }, './finder-chart.module.css': { default: {} },
    '@/lib/finder-chart': moduleAt('../src/lib/finder-chart.ts', {}, { Error, URL, URLSearchParams, AbortSignal }),
  }, {
    setTimeout(callback, delay) { const id = ++nextTimer; timers.set(id, { callback, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
  });
  return { ...harness, timers, preloads,
    async next() {
      const [id, timer] = timers.entries().next().value ?? [];
      assert.ok(timer, 'Expected a scheduled chart request or retry');
      timers.delete(id); await timer.callback(); return harness.settle();
    },
  };
}

test('finder charts recover from temporary request failures without a Retry chart click', async () => {
  for (const failure of [() => Response.json({ error: 'Temporary outage' }, { status: 502 }),
    () => new Response('<h1>Bad gateway</h1>', { status: 502 }),
    () => { throw new TypeError('Connection reset'); }]) {
    let calls = 0;
    const harness = finderHarness(async () => ++calls === 1 ? failure() : Response.json(finderPayload));
    await harness.settle();
    let tree = await harness.next();
    assert.equal(calls, 1);
    assert.doesNotMatch(JSON.stringify(tree), /Retry chart/);
    tree = await harness.next();
    assert.equal(calls, 2);
    const image = nodes(tree).find(node => node.type === 'img');
    assert.equal(image.props.src, finderPayload.image_url);
    assert.equal(harness.preloads[0], image.props.src);
    assert.equal(nodes(tree).find(node => 'aria-busy' in node.props).props['aria-busy'], true);
    image.props.onLoad(); tree = await harness.settle();
    assert.equal(nodes(tree).find(node => 'aria-busy' in node.props).props['aria-busy'], false);
    assert.equal(harness.timers.size, 0);
    harness.cleanup();
  }
});

test('finder-chart authentication and target failures do not retry automatically', async () => {
  for (const status of [401, 403, 404, 422]) {
    let calls = 0;
    const harness = finderHarness(async () => { calls++; return Response.json({ error: 'Sign in or check the target' }, { status }); });
    await harness.settle(); const tree = await harness.next();
    assert.match(JSON.stringify(tree), /Retry chart/);
    assert.equal(calls, 1);
    assert.equal(harness.timers.size, 0);
    harness.cleanup();
  }
});

test('finder-chart retries are bounded and manual retry can recover after an outage', async () => {
  let calls = 0;
  const harness = finderHarness(async () => ++calls <= 3 ? Response.json({ error: 'Down' }, { status: 503 }) : Response.json(finderPayload));
  await harness.settle(); await harness.next(); await harness.next();
  let tree = await harness.next();
  assert.equal(calls, 3);
  assert.match(JSON.stringify(tree), /Retry chart/);
  assert.equal(harness.timers.size, 0);
  nodes(tree).find(node => node.type === 'button').props.onClick();
  await harness.settle(); tree = await harness.next();
  assert.equal(nodes(tree).find(node => node.type === 'img').props.src, finderPayload.image_url);
  harness.cleanup();
});

test('finder-chart image failures retry a fresh image URL and keep the loading state until success', async () => {
  let calls = 0;
  const harness = finderHarness(async () => { calls++; return Response.json(finderPayload); });
  await harness.settle(); let tree = await harness.next();
  let image = nodes(tree).find(node => node.type === 'img');
  const urls = [image.props.src];
  for (let i = 0; i < 2; i++) {
    image.props.onError(); tree = await harness.settle();
    assert.doesNotMatch(JSON.stringify(tree), /Retry chart/);
    tree = await harness.next(); image = nodes(tree).find(node => node.type === 'img'); urls.push(image.props.src);
  }
  assert.equal(new Set(urls).size, 3, 'Failed image responses must not be reused from the cache');
  assert.ok(urls.every(url => new URL(url, 'https://exoplanet.world').pathname === '/api/finder-chart'));
  assert.equal(calls, 1, 'Image retries reuse the verified chart metadata');
  image.props.onLoad(); tree = await harness.settle();
  assert.equal(nodes(tree).find(node => 'aria-busy' in node.props).props['aria-busy'], false);
  assert.equal(nodes(tree).find(node => node.props['aria-label']?.startsWith('Enlarge finder chart')).props.href, image.props.src);
  assert.equal(harness.timers.size, 0);
  harness.cleanup();
});

test('changing detector orientation updates the enlarged image and caption without a catalog reload', async () => {
  let calls = 0;
  const h = finderHarness(async () => { calls++; return Response.json(finderPayload); });
  await h.settle(); let tree = await h.next();
  const standard = nodes(tree).find(node => node.type === 'img');
  standard.props.onLoad(); tree = await h.settle();
  assert.match(JSON.stringify(tree), /Standard orientation/);
  const orientation = '0,-1,1,0';
  tree = await h.settle({jobId:'job', planetName:'WASP-52 b', host:'WASP-52', active:true, orientation});
  const image = nodes(tree).find(node => node.type === 'img');
  assert.equal(new URL(image.props.src, 'https://example.test').searchParams.get('orientation'), orientation);
  assert.doesNotMatch(JSON.stringify(tree), /Image orientation · 56.4′ field/);
  image.props.onLoad(); tree = await h.settle();
  assert.equal(nodes(tree).find(node => node.props['aria-label']?.startsWith('Enlarge finder chart')).props.href, image.props.src);
  assert.match(JSON.stringify(tree), /Image orientation · 56.4′ field/);
  assert.equal(calls, 1);
  h.cleanup();
});

test('LT chart and enlargement share the field of the displayed frame, and nominal pointing is identified', async () => {
  const h = finderHarness(async () => Response.json(finderPayload));
  await h.settle(); await h.next();
  const props = {jobId:'job', planetName:'WASP-52 b', host:'WASP-52', active:true, orientation:'0,-1,1,0', field:'9.52,34.73,9.13,9.09', nominal:true};
  await h.settle(props);
  let tree = await h.next();
  const img = nodes(tree).find(node => node.type === 'img');
  assert.equal(new URL(img.props.src,'https://example.test').searchParams.get('field'),props.field);
  img.props.onLoad(); tree = await h.settle();
  assert.match(JSON.stringify(tree), /Approximate telescope pointing · 9.1′ × 9.1′/);
  const solved = {...props, nominal:false, field:'9.52,34.73,9.13,9.09|{"A_ORDER":2}'};
  await h.settle(solved); tree = await h.next();
  const exact = nodes(tree).find(node => node.type === 'img');
  assert.equal(new URL(exact.props.src,'https://example.test').searchParams.get('field'),solved.field);
  exact.props.onLoad(); tree = await h.settle();
  assert.match(JSON.stringify(tree), /Image field · 9.1′ × 9.1′/);
  assert.equal(nodes(tree).find(node => node.props['aria-label']?.startsWith('Enlarge finder chart')).props.href, exact.props.src);
  h.cleanup();
});

test('persistent finder-chart image failures expose manual recovery after two retries', async () => {
  const harness = finderHarness(async () => Response.json(finderPayload));
  await harness.settle(); let tree = await harness.next();
  for (let i = 0; i < 2; i++) {
    nodes(tree).find(node => node.type === 'img').props.onError(); await harness.settle(); tree = await harness.next();
  }
  nodes(tree).find(node => node.type === 'img').props.onError(); tree = await harness.settle();
  assert.match(JSON.stringify(tree), /Retry chart/);
  assert.equal(harness.timers.size, 0);
  nodes(tree).find(node => node.type === 'button').props.onClick(); await harness.settle(); tree = await harness.next();
  nodes(tree).find(node => node.type === 'img').props.onError(); await harness.settle();
  assert.equal(harness.timers.size, 1, 'Manual retry resets the automatic image retry budget');
  harness.cleanup(); assert.equal(harness.timers.size, 0);
});

test('leaving the review cancels scheduled finder-chart retries', async () => {
  let calls = 0;
  const harness = finderHarness(async () => { calls++; return Response.json({}, { status: 502 }); });
  await harness.settle(); await harness.next();
  assert.equal(harness.timers.size, 1);
  harness.cleanup();
  assert.equal(harness.timers.size, 0);
  assert.equal(calls, 1);
});

function targetCheckHarness(fetch, { timeoutSignal, now } = {}) {
  const effects = [], updates = [], timers = [], notifications = [];
  const lib = moduleAt('../src/lib/target-check.ts', {});
  const component = moduleAt('../src/components/reference-target-check.tsx', {
    react: { useEffect: callback => effects.push(callback), useState: value => [value, update => updates.push(update)] },
    'react/jsx-runtime': { jsx: () => null, jsxs: () => null },
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/target-check': lib,
  }, { fetch, AbortController, AbortSignal: timeoutSignal ? { any:AbortSignal.any, timeout:()=>timeoutSignal } : AbortSignal,
    Error, ...(now ? { Date: { now } } : {}), setTimeout: callback => { timers.push(callback); return timers.length; }, clearTimeout: () => {} }).ReferenceTargetCheck;
  const props = { jobId: 'job', reference: 'frame.fits.fz', revision: 'a'.repeat(64), target: [1112, 1209],
    paused: false, disabled: false, onCheck: notice => notifications.push(notice) };
  return { component, effects, updates, timers, notifications, props, lib };
}

test('NextFinder stays linked beside the drawn chart while backups appear only until it loads', async () => {
  const harness = finderHarness(async () => Response.json(finderPayload));
  const link = (tree, text) => nodes(tree).find(node => node.type === 'a' && JSON.stringify(node.props.children).includes(text));
  let tree = await harness.settle();
  assert.equal(link(tree, 'Open NextFinder').props.href, '/api/jobs/job/chart?planet_name=WASP-52+b&source=nextfinder');
  assert.equal(link(tree, 'Open NextFinder').props.target, '_blank');
  assert.ok(link(tree, 'Open MAST sky viewer'));
  tree = await harness.next();
  nodes(tree).find(node => node.type === 'img').props.onLoad();
  tree = await harness.settle();
  assert.ok(link(tree, 'Open NextFinder'));
  assert.equal(link(tree, 'Open MAST sky viewer'), undefined);
  assert.equal(link(tree, 'Open NASA SkyView'), undefined);
  harness.cleanup();
});

test('MAST backup is available while AAVSO loads and uses verified coordinates after an outage', async () => {
  const mast='https://mast.stsci.edu/portal/Mashup/Clients/Mast/Portal.html?searchQuery='+encodeURIComponent(JSON.stringify({service:'CAOMDB',inputText:'31 -46 r=1m'}));
  const h=finderHarness(async()=>Response.json({error:'Unavailable',mast_url:mast},{status:503}));
  const backup=tree=>nodes(tree).find(n=>n.type==='a'&&JSON.stringify(n.props.children).includes('Open MAST sky viewer'));
  assert.ok(backup(await h.settle()));
  await h.next();await h.next();await h.next();
  assert.equal(backup(await h.settle()).props.href,mast);
  h.cleanup();
});

test('MAST backup remains target-specific when the chart endpoint is unreachable', async () => {
  const h=finderHarness(async()=>{throw new TypeError('Failed to fetch');});
  await h.settle();await h.next();await h.next();await h.next();
  const tree=await h.settle();
  const link=nodes(tree).find(n=>n.type==='a'&&JSON.stringify(n.props.children).includes('Open MAST sky viewer'));
  assert.ok(link);assert.equal(link.props.target,'_blank');
  const url=new URL(link.props.href);
  assert.equal(url.hostname,'mast.stsci.edu');
  assert.deepEqual(JSON.parse(url.searchParams.get('searchQuery')),{service:'CAOMDB',inputText:'WASP-52 r=1m'});
  h.cleanup();
});

test('target check reports pending and saturated states to startup validation', async () => {
  const requests = [];
  const h = targetCheckHarness(async (url, options) => {
    requests.push({ url, body: JSON.parse(options.body) });
    return Response.json({ state: 'warning', scope: 'reference', blocking: false, reference_file: 'frame.fits.fz', revision: 'a'.repeat(64),
      target: [1112, 1209], reason: 'saturated', message: 'EXOTIC could not initialize this target; LCO flags saturated pixels.',
      measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: false, parameters: Array(7).fill(null) } });
  });
  h.component(h.props); const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  const state = h.updates.at(-1);
  assert.match(state.message, /saturated/);
  assert.equal(state.state, 'warning');
  assert.equal(h.notifications[0].state, 'checking');
  assert.equal(h.notifications[0].message, 'Checking target star…');
  assert.equal(h.notifications.at(-1).state, 'warning');
  assert.equal(requests[0].url, '/api/jobs/job/selection/target-check');
  assert.deepEqual(requests[0].body.target, [1112, 1209]);
  cleanup();
});

test('a completed target check cannot restore an obsolete result after changing target', async () => {
  let resolve;
  const h = targetCheckHarness(() => new Promise(done => { resolve = done; }));
  h.component(h.props); const cleanup = h.effects[0](); h.timers.shift()();
  cleanup();
  resolve(Response.json({ state: 'clear', scope: 'reference', blocking: false, reference_file: h.props.reference, revision: h.props.revision, target: h.props.target }));
  await new Promise(done => setImmediate(done));
  assert.deepEqual(h.notifications.map(notice => notice.state), ['checking']);
});

test('a busy browser worker retries a target check without showing a computation error', async () => {
  const h = targetCheckHarness(async () => Response.json({ retry: true }, { status: 409 }));
  h.component(h.props); const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.updates.some(update => update.state === 'error'), false);
  assert.equal(h.timers.length, 1);
  cleanup();
});

test('an unavailable target check requires an explicit unverified-start decision', async () => {
  let calls = 0;
  const h = targetCheckHarness(async () => { calls++; throw new Error('Target check unavailable.'); });
  h.component(h.props); const cleanup = h.effects[0]();
  //retry transient failure quietly three times
  for (let attempt = 0; attempt < 4; attempt++) {
    assert.equal(h.notifications.at(-1).state, 'checking');
    assert.equal(h.timers.length, 1);
    h.timers.shift()();
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.equal(calls, 4);
  assert.equal(h.notifications.at(-1).state, 'error');
  assert.doesNotMatch(h.updates.at(-1).message, /You can still run EXOTIC/);
  //decision stays while one attempt remains
  assert.equal(h.timers.length, 1);
  h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls, 5);
  assert.deepEqual(h.notifications.map(notice => notice.state), ['checking', 'error'], 'A repeated failure is not announced again');
  assert.equal(h.timers.length, 1);
  cleanup();
});

test('a target check that failed clears itself when a later attempt succeeds', async () => {
  let calls = 0;
  const h = targetCheckHarness(async () => {
    if (++calls <= 4) throw new Error('Target check unavailable.');
    return Response.json({ state: 'clear', scope: 'reference', blocking: false, reference_file: 'frame.fits.fz', revision: 'a'.repeat(64),
      target: [1112, 1209], measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: true } });
  });
  h.component(h.props); const cleanup = h.effects[0]();
  for (let attempt = 0; attempt < 5; attempt++) { h.timers.shift()(); await new Promise(resolve => setImmediate(resolve)); }
  assert.deepEqual(h.notifications.map(notice => notice.state), ['checking', 'error', 'clear']);
  assert.equal(h.timers.length, 0, 'An answer ends the attempts');
  cleanup();
});

test('a target saturated in most frames sampled across the night is warned about before the run', async () => {
  //l 98-59 b night with saturated target
  const frames = Array.from({ length: 11 }, (_, index) => ({ file: `science/${index}.fits.fz`, saturated: index !== 3, masked: index !== 3 }));
  const h = targetCheckHarness(async () => Response.json({ state: 'clear', scope: 'reference', blocking: false, reference_file: 'frame.fits.fz', revision: 'a'.repeat(64),
    target: [1112, 1209], message: 'EXOTIC can initialize the target on this reference frame.', frames,
    measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: true, parameters: Array(7).fill(1) } }));
  h.component(h.props); const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  const warned = h.notifications.at(-1);
  assert.equal(warned.state, 'warning');
  assert.equal(warned.message, 'LCO flags the target as saturated in 10 of 11 frames sampled across the night. EXOTIC cannot measure the target in those frames, so the light curve will have few points.');
  cleanup();
  const { nightTargetNotice, targetFrameFlags } = h.lib;
  const answer = { identity: 'check', state: 'clear', message: 'EXOTIC can initialize the target on this reference frame.', frames };
  //excluded saturated frames are counted
  const saturatedFiles = frames.filter(frame => frame.saturated).map(frame => frame.file);
  assert.match(nightTargetNotice(answer, saturatedFiles.slice(0, 6)).message, /saturated in 4 of 5 frames/);
  assert.deepEqual({ ...nightTargetNotice(answer, saturatedFiles) }, { identity: 'check', state: 'clear', message: answer.message });
  //too few sampled frames decide nothing
  assert.equal(nightTargetNotice({ ...answer, frames: frames.slice(0, 3) }, []).state, 'clear');
  assert.equal(nightTargetNotice({ ...answer, frames: frames.map(frame => ({ ...frame, saturated: false, masked: frame.file.endsWith('1.fits.fz') })) }, []).state, 'clear');
  assert.match(nightTargetNotice({ ...answer, frames: frames.map(frame => ({ ...frame, saturated: false })) }, []).message, /^LCO flags invalid pixels at the target in 10 of 11 frames/);
  //auto mode stops on unmeasurable target
  const { unmeasurableTarget } = h.lib;
  assert.equal(unmeasurableTarget(nightTargetNotice(answer, [])), 'Target saturated');
  assert.equal(unmeasurableTarget(nightTargetNotice({ ...answer, frames: frames.map(frame => ({ ...frame, saturated: false })) }, [])), 'Target not measurable');
  assert.equal(unmeasurableTarget(nightTargetNotice(answer, saturatedFiles.slice(0, 6))), 'Target saturated');
  assert.equal(unmeasurableTarget(nightTargetNotice(answer, saturatedFiles.slice(0, 8))), null);
  assert.equal(unmeasurableTarget(nightTargetNotice(answer, saturatedFiles)), null);
  assert.equal(unmeasurableTarget(null), null);
  assert.equal(nightTargetNotice({ ...answer, state: 'not_applicable' }, []).state, 'not_applicable');
  assert.equal(targetFrameFlags([{ file: 'a', saturated: true, masked: true }, { file: 1 }, null, { file: 'b', saturated: 'yes', masked: false }]).length, 1);
  assert.equal(targetFrameFlags(undefined).length, 0);
});

test('a clear result with an unusable measurement cannot authorize startup', async () => {
  const h = targetCheckHarness(async () => Response.json({ state: 'clear', scope: 'reference', blocking: false,
    reference_file: 'frame.fits.fz', revision: 'a'.repeat(64), target: [1112,1209],
    measurement: { method:'EXOTIC fit_centroid',runtime:'wasm',available:false } }));
  h.component(h.props); const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.notifications.at(-1).state, 'error');
  cleanup();
});

test('a long busy wait asks for a decision and keeps waiting for the engine', async () => {
  let clock = 0;
  const h = targetCheckHarness(async()=>Response.json({retry:true},{status:409}), {now:()=>clock});
  h.component(h.props);const cleanup=h.effects[0]();h.timers.shift()();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.notifications.at(-1).state,'checking');
  clock = 211_000;
  h.timers.shift()();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.notifications.at(-1).state,'error');
  assert.match(h.notifications.at(-1).message,/timed out/);
  assert.equal(h.timers.length,1);cleanup();
});

test('settled frame review prequeries comparisons once on Local and Server', async () => {
  const run = async (execution, extra = {}) => {
    const states = [], refs = [], requests = [];
    let cursor = 0, refCursor = 0, effects = [];
    const jsx = (type, props) => ({ type, props });
    const reference = { reference_file: 'frame', frame_review_revision: 'rev', width: 10, height: 10,
      calibration: { available: false, counts: { bias: 0, dark: 0, flat: 0 }, warnings: [] } };
    const solved = { ...reference, state: 'succeeded', configured: true, planet_name: 'CoRoT-2 b', solver: 'astap',
      calibrated: false, catalog_state: 'ready', chart_projection_version: 3, wcs_sha256: 'w',
      markers: [{ kind: 'catalog-target', pixel: [4, 5] }] };
    const Component = moduleAt('../src/components/reference-aids.tsx', {
      react: {
        useState: initial => {
          const index = cursor++;
          if (!(index in states)) states[index] = initial;
          return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
        },
        useRef: value => { const index = refCursor++; refs[index] ??= { current: value }; return refs[index]; },
        useContext: () => execution,
        useLayoutEffect: () => {}, useEffect: callback => { effects.push(callback); },
      },
      'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
      '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
      '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
      '@/lib/fits-display': { pixelsForFrame: () => {} },
    }, {
      AbortController, AbortSignal, URLSearchParams, Error, localStorage: { getItem: () => 'raw', setItem: () => {} },
      fetch: async (url, options = {}) => {
        requests.push({ url, method: options.method ?? 'GET', body: options.body ? JSON.parse(options.body) : null });
        return new Response(JSON.stringify(solved));
      },
      setTimeout: () => 1, clearTimeout: () => {},
    }).ReferenceAids;
    const props = { jobId: 'job', planetName: 'CoRoT-2 b', disabled: false, autoStart: true, preparingDuringReview: true,
      suggestDuringReview: true, filterName: 'V', reference, onPreview: () => {}, onSolution: () => {}, ...extra };
    const render = () => { cursor = 0; refCursor = 0; effects = []; return Component(props); };
    const flush = () => new Promise(resolve => setImmediate(resolve));
    render(); effects[0](); effects[1]();
    await flush(); await flush();
    render(); effects.at(-1)();
    render(); effects.at(-1)();
    await flush();
    return requests.filter(request => request.method === 'POST' && request.url.endsWith('/selection/suggestions'));
  };
  const started = await run('server');
  assert.equal(started.length, 1, 'One request per solved reference');
  assert.deepEqual(started[0].body, { reference_file: 'frame', revision: 'rev', planet_name: 'CoRoT-2 b',
    target: [4, 5], filter_name: 'V', calibrated: false, method: 'hybrid' });
  assert.equal((await run('server', { suggestDuringReview: false })).length, 0);
  assert.equal((await run('server', { selectedComparisons: [[1, 2]] })).length, 0, 'Chosen comparisons are left alone');
  const local = await run('browser');
  assert.equal(local.length, 1);
  assert.deepEqual(local[0].body, { ...started[0].body, wcs_digest: 'w' });
  assert.equal((await run('browser', { suggestDuringReview: false })).length, 0);
  assert.equal((await run('browser', { selectedComparisons: [[1, 2]] })).length, 0);
});

test('a verified solution stays shown when the calibrated preview replaces the uploaded one', async () => {
  const states = [], refs = [], requests = [], solutions = [], timers = [];
  let cursor = 0, refCursor = 0, effects = [];
  const jsx = (type, props) => ({ type, props });
  const reference = { reference_file: 'frame', frame_review_revision: 'rev', width: 10, height: 10,
    calibration: { available: true, counts: { bias: 0, dark: 1, flat: 0 }, warnings: [] } };
  const solved = { ...reference, state: 'succeeded', configured: true, planet_name: 'CoRoT-2 b', solver: 'astap',
    calibrated: false, geometry_preserved: true, catalog_state: 'ready', chart_projection_version: 3,
    markers: [{ kind: 'catalog-target', pixel: [4, 5] }] };
  const Component = moduleAt('../src/components/reference-aids.tsx', {
    react: {
      useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = initial;
        return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
      },
      useRef: value => { const index = refCursor++; refs[index] ??= { current: value }; return refs[index]; },
      useLayoutEffect: () => {}, useEffect: callback => { effects.push(callback); },
    },
    'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
    '@/lib/fits-display': { pixelsForFrame: () => {} },
  }, {
    AbortController, AbortSignal, URLSearchParams, Error, localStorage: { getItem: () => 'calibrated', setItem: () => {} },
    fetch: async (url, options = {}) => {
      requests.push({ url, method: options.method ?? 'GET', body: options.body ? JSON.parse(options.body) : null });
      if (url.includes('/calibrate')) return new Response(JSON.stringify({ ...reference, file: 'frame' }));
      //server reuses transform and relabels for preview
      return new Response(JSON.stringify(options.method === 'POST' ? { ...solved, calibrated: true } : solved));
    },
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; }, clearTimeout: () => {},
  }).ReferenceAids;
  const activities = [];
  const props = { jobId: 'job', planetName: 'CoRoT-2 b', disabled: false, autoStart: true, reference,
    onPreview: () => {}, onSolution: value => solutions.push(value), onApplyTarget: () => {},
    onActivity: value => activities.push(value) };
  const render = () => { cursor = 0; refCursor = 0; effects = []; return Component(props); };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  render();
  effects[0](); effects[1]();
  await flush(); await flush();
  render();
  //effects in source order
  effects[3](); effects[4]();
  const automatic = timers.find(timer => timer.delay === 500);
  assert.ok(automatic, 'The displayed preview requests the calibrated label');
  await automatic.callback();
  await flush();
  const shown = JSON.stringify(render());
  effects[4]();
  const solve = requests.find(request => request.method === 'POST' && request.url.endsWith('/selection/solve'));
  assert.equal(solve.body.calibrated, true);
  assert.equal(solve.body.force, false, 'A reusable transform is not solved again');
  assert.ok(!solutions.includes(null), 'The solved result is never cleared from the page');
  assert.equal(solutions.at(-1).calibrated, true);
  assert.ok(!activities.some(activity => activity?.message === 'Plate solving reference frame…'), shown);
});

test('browser plate solving shows live output and Stop before POST finishes, and ignores its late reply', async () => {
  let finish, posted = false, stopped = false; const applied = [], methods = [];
  const h = hookHarness('../src/components/reference-aids.tsx', { ...aidProps, autoStart: false, onSolution: value => applied.push(value) }, async (_url, options) => {
    methods.push(options?.method ?? 'GET');
    if (options?.method === 'POST') { posted = true; return new Promise(resolve => { finish = () => resolve(Response.json(solution('succeeded'))); }); }
    if (options?.method === 'DELETE') { stopped = true; return Response.json(solution('cancelled')); }
    return Response.json({ ...solution(stopped ? 'cancelled' : posted ? 'solving' : 'idle'),
      ...(posted ? { started_at: 1, last_checked_at: 5, solver: 'gaia-pattern', solver_log: 'Matching stars live' } : {}) });
  }, { '@/lib/execution-context': { ExecutionContext: { value: 'browser' } } });
  const initial = await h.settle();
  const post = nodes(initial).find(n => n.type === 'button' && JSON.stringify(n.props.children).includes('Plate solve')).props.onClick();
  const running = await h.settle();
  assert.ok(methods.slice(methods.indexOf('POST') + 1).includes('GET'));
  assert.ok(nodes(running).some(n => n.type === 'pre' && n.props.children === 'Matching stars live'));
  const stop = nodes(running).find(n => n.type === 'button' && n.props.children === 'Stop');
  assert.ok(stop && !stop.props.disabled);
  await stop.props.onClick(); await h.settle();
  finish(); await post; await h.settle();
  assert.equal(applied.at(-1).state, 'cancelled');
  assert.equal(methods.filter(method => method === 'POST').length, 1);
  h.cleanup();
});

test('reopening star selection reuses the restored calibrated image without another blocking restore', async () => {
  const reference = { ...aidReference, calibration: { ...aidReference.calibration, available: true } };
  const activities = [], previews = [];
  let calibrations = 0;
  const props = { ...aidProps, reference, autoStart: false,
    onActivity: value => activities.push(value), onPreview: value => previews.push(value) };
  const harness = hookHarness('../src/components/reference-aids.tsx', props, async (_url, options) => {
    if (options.method === 'POST') {
      calibrations++;
      return Response.json({ ...reference, file: reference.reference_file });
    }
    return Response.json({ ...solution('succeeded'), calibrated: true, catalog_state: 'ready', chart_projection_version: 3 });
  }, {}, { localStorage: { getItem: () => 'calibrated' } });
  await harness.settle();
  assert.equal(calibrations, 1);
  assert.equal(previews.length, 1);
  await harness.settle({ ...props, disabled: true });
  activities.length = 0;
  await harness.settle(props);
  assert.equal(calibrations, 1);
  assert.equal(previews.length, 1);
  assert.ok(activities.every(value => !value?.blocking));
  harness.cleanup();
});

test('a displayed solved reference stays interactive while its raw image or calibration restores', () => {
  const source = readFileSync(new URL('../src/components/observation-selection.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const solvedReferenceReady =');
  const end = source.indexOf('  const frameActivity:', start);
  const code = ts.transpileModule(source.slice(start, end) + '\nglobalThis.result = preparation;',
    { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const context = { displayedPreview: {}, isReference: true, solution: { state: 'succeeded', reference_file: 'ref', frame_review_revision: 'rev', planet_name: 'K2-31 b' },
    referencePath: 'ref', review: { revision: 'rev' }, settings: { planet_name: 'K2-31 b' }, step: 'stars', exclusionSaving: false,
    frameError: '', frame: { error: null }, referenceActivity: { message: 'Restoring calibrated reference frame…', blocking: true } };
  vm.runInNewContext(code, context);
  assert.equal(context.result, null);
  vm.runInNewContext(code, { ...context, displayedPreview: null, solution: null, result: undefined });
  const missing = { ...context, displayedPreview: null };
  vm.runInNewContext(code, missing);
  assert.match(missing.result.message, /Loading reference frame/);
  const saving = { ...context, exclusionSaving: true };
  vm.runInNewContext(code, saving);
  assert.match(saving.result.message, /Saving frame exclusions/);
});

test('full target checks preserve long sequences and reject incomplete or duplicate evidence', async () => {
  const frames = Array.from({ length: 210 }, (_, index) => ({ file: String(index), saturated: index < 130, masked: index < 130 }));
  const h = targetCheckHarness(async (url, init) => {
    assert.equal(JSON.parse(init.body).verify_sequence, true);
    return Response.json({ state: 'warning', reason: 'saturated', scope: 'reference', blocking: false, reference_file: 'frame.fits.fz',
      revision: 'a'.repeat(64), target: [1112, 1209], sequence_checked: true, frames,
      measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: false, parameters: [] } });
  });
  h.component({ ...h.props, verifySequence: true });
  const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  const { targetMaskSelection } = h.lib;
  const sequence = h.notifications.at(-1).sequence;
  const files = frames.map(frame => frame.file);
  const mixed = targetMaskSelection(files, sequence);
  assert.equal(mixed.saturated, false);
  assert.equal(mixed.rejected.size, 130);
  assert.equal(targetMaskSelection(files.slice(0, 130), sequence).saturated, true);
  assert.equal(targetMaskSelection(files, sequence.slice(0, -1)), null);
  assert.equal(targetMaskSelection(files, [...sequence, sequence[0]]), null);
  cleanup();
});

test('a saturated reference needs a mask check even with twelve clean samples', async () => {
  const h = targetCheckHarness(async () => Response.json({ state: 'warning', reason: 'saturated', scope: 'reference',
    blocking: false, reference_file: 'frame.fits.fz', revision: 'a'.repeat(64), target: [1112, 1209],
    frames: Array.from({ length: 12 }, (_, i) => ({ file: String(i), saturated: false, masked: false })),
    measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: false, parameters: [] } }));
  h.component(h.props);
  const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.lib.unmeasurableTarget(h.notifications.at(-1)), 'Target saturated');
  cleanup();
});

test('alignment answers are limited to the requested files and selection', async () => {
  const h = targetCheckHarness(async (url, init) => {
    assert.deepEqual(JSON.parse(init.body).check_alignment, ['a', 'b']);
    return Response.json({ state: 'clear', scope: 'reference', blocking: false, reference_file: 'frame.fits.fz',
      revision: 'a'.repeat(64), target: [1112, 1209], aligned: ['b', 'other'],
      measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: true, parameters: [] } });
  });
  h.component({ ...h.props, alignmentFiles: ['a', 'b'] });
  const cleanup = h.effects[0](); h.timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual([...h.notifications.at(-1).aligned], ['b']);
  cleanup();
});

test('a proposed reference must be a later requested frame from an empty registration', async () => {
  for (const [name, aligned, planet, expected] of [['b', [], 'K2-31 b', 'b'], ['b', [], undefined, undefined],
    ['outside', [], 'K2-31 b', undefined], ['frame.fits.fz', [], 'K2-31 b', undefined], ['b', ['b'], 'K2-31 b', undefined]]) {
    const h = targetCheckHarness(async () => Response.json({
      state: 'clear', scope: 'reference', blocking: false, reference_file: 'frame.fits.fz', revision: 'a'.repeat(64),
      target: [1112, 1209], aligned, alternate_reference: name,
      measurement: { method: 'EXOTIC fit_centroid', runtime: 'wasm', available: true, parameters: [] },
    }));
    h.component({ ...h.props, alignmentFiles: ['frame.fits.fz', 'b'], registrationPlanet: planet });
    const cleanup = h.effects[0](); h.timers.shift()();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.notifications.at(-1).alternateReference, expected);
    cleanup();
  }
});
