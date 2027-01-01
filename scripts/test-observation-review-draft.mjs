import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { importPlanetParameters } from '../src/lib/planet-parameters.ts';
import { targetCheckIdentity } from '../src/lib/target-check.ts';
import { draftFromSelection, loadReviewDraft, saveReviewDraft, reviewDraftKey, clearObservationDrafts, assignComparisonLabels, saveReviewSession, restoreReviewSession, seedReviewSession } from '../src/lib/observation-review-draft.ts';

test('comparison labels survive removal, re-addition and reloading without renumbering other stars', () => {
  const original = assignComparisonLabels([[20, 30], [40, 50]]);
  const labels = assignComparisonLabels([[40, 50], [60, 70]], original);
  assert.deepEqual(labels, { '20,30': 'C1', '40,50': 'C2', '60,70': 'C3' });
  assert.deepEqual(assignComparisonLabels([[20, 30]], labels), labels);
  assert.deepEqual(original, { '20,30': 'C1', '40,50': 'C2' });
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  const review = { frames: [{ path: 'frame', width: 100, height: 100, error: null }], settings: { planet_name: '' } };
  const draft = { step: 'stars', reference: 'frame', index: 0, targetInputs: ['10', '10'], comparisonInputs: ['', ''],
    comparisons: [[40, 50], [60, 70]], comparisonLabels: labels, settings: { planet_name: 'K2-31 b' } };
  saveReviewDraft('labels', draft);
  assert.deepEqual(loadReviewDraft('labels', review, []), draft);
  for (const invalid of [{ '40,50': 'C2', '60,70': 'C2' }, { '100,50': 'C1' }, { '40,50': 'bad' }, ['C1']]) {
    saveReviewDraft('labels', { ...draft, comparisonLabels: invalid });
    assert.equal(loadReviewDraft('labels', review, []), null);
  }
});

test('reload restores the star tab, later frame, coordinates and entered planet', () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  const review = { frames: ['a', 'b', 'c'].map(path => ({ path, width: 100, height: 100, error: null })), settings: { planet_name: '', latitude: null } };
  const draft = { step: 'stars', reference: 'c', index: 2, targetInputs: ['20', '30'], comparisonInputs: ['', ''], comparisons: [[40, 50]], settings: { planet_name: 'CoRoT-2 b', latitude: 31.68 } };
  const key = reviewDraftKey('job', 'revision');
  saveReviewDraft(key, draft);
  assert.deepEqual(loadReviewDraft(key, review, ['b']), draft);
  assert.equal(loadReviewDraft(reviewDraftKey('other-job', 'revision'), review, []), null);
  assert.equal(loadReviewDraft(reviewDraftKey('job', 'changed'), review, []), null);
  assert.equal(loadReviewDraft(key, review, ['c']), null);
  saveReviewDraft(key, { ...draft, comparisons: [[200, 20]] });
  assert.equal(loadReviewDraft(key, review, []), null);
  saveReviewDraft(key, { ...draft, step: 'frames' });
  assert.equal(loadReviewDraft(key, review, []).step, 'frames');
});

test('removal clears all observation draft revisions while preserving other observations and account settings', () => {
  const values = new Map([['observation-review:job:old', '{}'], ['observation-review:job:new', '{}'],
    ['frame-exclusions:job:rev', '[]'], ['observation-review:other:rev', '{}'], ['account-settings', '{}']]);
  globalThis.localStorage = { get length() { return values.size; }, key: index => [...values.keys()][index] ?? null, removeItem: key => values.delete(key) };
  clearObservationDrafts('job');
  assert.deepEqual([...values.keys()], ['observation-review:other:rev', 'account-settings']);
});

test('reload preserves comparison mode', async () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) };
  const review = { frames: [{ path: 'frame', width: 100, height: 100, error: null }], settings: { planet_name: '', latitude: null } };
  const draft = { step: 'stars', mode: 'comparison', reference: 'frame', index: 0, targetInputs: ['20', '30'], comparisonInputs: ['', ''], comparisons: [[40, 50]], settings: { planet_name: 'K2-295 b', latitude: 31.68 } };
  const key = reviewDraftKey('job', 'revision');
  saveReviewDraft(key, draft);
  assert.deepEqual(loadReviewDraft(key, review, []), draft);
});

const selectionReview = {
  revision: 'rev', frames: ['a', 'b', 'c'].map(path => ({ path, name: `${path}.fits`, width: 10, height: 10, error: null, warning: null })),
  excluded_frames: [], telescope: 'Telescope', calibrations: { darks: false, flats: false, biases: false }, filters: ['V'],
  settings: { planet_name: 'K2-31 b', pixel_binning: '1x1', filter_name: 'V', latitude: 31.68, longitude: -110, elevation: 1000, filter_min_nm: null, filter_max_nm: null },
};
const selectionDraft = {
  step: 'stars', mode: 'comparison', reference: 'a', index: 0, targetInputs: ['2', '3'], comparisonInputs: ['8', '8'],
  comparisons: [[4, 5], [6, 7]], comparisonLabels: { '4,5': 'C1', '6,7': 'C3' }, settings: selectionReview.settings,
};

test('documented filter bounds fill old empty drafts and preserve manual values and other filters', () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, filter_name: 'Na_D', filter_min_nm: 586, filter_max_nm: 592.2 } };
  for (const saved of [
    { filter_name: 'Na_D', filter_min_nm: null, filter_max_nm: null },
    { filter_name: 'Na_D', filter_min_nm: 587, filter_max_nm: 593 },
    { filter_name: 'Other', filter_min_nm: null, filter_max_nm: null },
  ]) {
    const values = new Map();
    globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
    saveReviewDraft('bounds', { ...selectionDraft, settings: { ...selectionReview.settings, ...saved } });
    const restored = loadReviewDraft('bounds', review, []);
    assert.deepEqual([restored.settings.filter_min_nm, restored.settings.filter_max_nm], saved.filter_name === 'Na_D' && saved.filter_min_nm === null ? [586, 592.2] : [saved.filter_min_nm, saved.filter_max_nm]);
    assert.deepEqual(restored.comparisons, selectionDraft.comparisons);
  }
});

test('legacy LCO V drafts select Johnson V automatically while keeping explicit custom passbands', () => {
  const review = { ...selectionReview, filters: ['Johnson V'], settings_sources: { filter_name: { kind: 'header', detail: 'FITS FILTER: V', aliases: ['V'] } }, settings: { ...selectionReview.settings,
    filter_name: 'Johnson V', filter_min_nm: 502.8, filter_max_nm: 586.8 } };
  for (const saved of [
    { filter_name: 'V', filter_min_nm: null, filter_max_nm: null },
    { filter_name: 'V', filter_min_nm: 505, filter_max_nm: 590 },
    { filter_name: 'Other', filter_min_nm: null, filter_max_nm: null },
  ]) {
    const values = new Map();
    globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
    saveReviewDraft('v-band', { ...selectionDraft, settings: { ...selectionReview.settings, ...saved } });
    const restored = loadReviewDraft('v-band', review, []);
    const upgraded = saved.filter_name === 'V' && saved.filter_min_nm === null;
    assert.equal(restored.settings.filter_name, upgraded ? 'Johnson V' : saved.filter_name);
    assert.deepEqual([restored.settings.filter_min_nm, restored.settings.filter_max_nm], upgraded ? [502.8, 586.8] : [saved.filter_min_nm, saved.filter_max_nm]);
    assert.deepEqual(restored.comparisons, selectionDraft.comparisons);
  }
});

test('every audited LCO filter code can update an empty legacy draft without replacing a different filter', () => {
  const catalog = JSON.parse(readFileSync(new URL('../services/worker/app/lco-filters.json', import.meta.url), 'utf8'));
  for (const band of catalog.filters) {
    for (const alias of band.aliases) {
      const values = new Map();
      globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
      const review = { ...selectionReview, settings_sources: { filter_name: { kind: 'header', detail: 'FITS FILTER', aliases: band.aliases } },
        settings: { ...selectionReview.settings, filter_name: band.name, filter_min_nm: band.bounds_nm[0], filter_max_nm: band.bounds_nm[1] } };
      saveReviewDraft('catalog', { ...selectionDraft, settings: { ...selectionReview.settings, filter_name: alias } });
      const restored = loadReviewDraft('catalog', review, []);
      assert.equal(restored.settings.filter_name, band.name);
      assert.deepEqual([restored.settings.filter_min_nm, restored.settings.filter_max_nm], band.bounds_nm);
      assert.deepEqual(restored.comparisons, selectionDraft.comparisons);
      saveReviewDraft('catalog', { ...selectionDraft, settings: { ...selectionReview.settings, filter_name: 'Other' } });
      assert.equal(loadReviewDraft('catalog', review, []).settings.filter_name, 'Other');
    }
  }
});
const selectionNodes = tree => Array.isArray(tree) ? tree.flatMap(selectionNodes)
  : tree && typeof tree === 'object' ? [tree, ...selectionNodes(tree.props?.children)] : [];
const plain = value => JSON.parse(JSON.stringify(value));
class ReviewControl {
  constructor(ancestors = []) { this.ancestors = ancestors; }
  closest(selector) {
    return selector === '[data-review-ui]' ? this.ancestors.find(node => 'data-review-ui' in node.props) ?? null : this;
  }
}

//real review effects with image tools stubbed
function selectionHarness(values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(selectionDraft)]]), { review = selectionReview, frameResponse, planetResponse, timingResponse, publishedResponse, candidateResponse, jobTarget, jobSourceName, reviewedBy, execution = "server", autoTargetCheck = true, auto = false, headless = false, recoverLiverpool = false, recheckFrames = false, recovery, parallelSolve = false } = {}) {
  const slots = [], effects = [], requests = [], starts = [], modes = [], confirmations = [], timers = new Map();
  let now = 0, nextTimer = 0;
  let cursor = 0, dirty = true, tree, acceptReferenceChange = false;
  let checkedTargetIdentity;
  const changed = (previous, deps) => !previous || deps.some((value, i) => !Object.is(value, previous[i]));
  const react = {
    useContext(context) { return context.value; },
    useState(initial) {
      const index = cursor++;
      slots[index] ??= { value: typeof initial === 'function' ? initial() : initial };
      return [slots[index].value, value => {
        const next = typeof value === 'function' ? value(slots[index].value) : value;
        if (!Object.is(next, slots[index].value)) { slots[index].value = next; dirty = true; }
      }];
    },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial }; },
    useMemo(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) slots[index] = { deps, value: callback() };
      return slots[index].value;
    },
    useCallback(callback, deps) { return react.useMemo(() => callback, deps); },
    useEffect(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) effects.push(() => {
        slots[index]?.cleanup?.(); slots[index] = { deps, cleanup: callback() };
      });
    },
    useLayoutEffect(callback, deps) { react.useEffect(callback, deps); },
  };
  const jsx = (type, props, key) => ({ type, props, key });
  const child = name => ({ [name]: name });
  const mocks = {
    react, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'react-dom': { createPortal: (children, root) => {
      assert.equal(root, globals.document.body);
      return children;
    } }, 'lucide-react': {},
    '@/components/comparison-diagnostics': child('ComparisonDiagnostics'), '@/components/transit-visualizer': child('TransitVisualizer'),
    '@/components/candidate-parameters': child('CandidateParameters'),
    '@/components/auto-review': child('AutoReview'),
    '@/components/result-caution': child('EclipsingBinaryNote'),
    '@/components/reference-target-check': child('ReferenceTargetCheck'),
    '@/components/fits-frame-viewer': child('FitsFrameViewer'), '@/components/frame-playback': child('FramePlayback'), '@/components/reference-aids': child('ReferenceAids'),
    '@/components/frame-review': child('FrameReviewList'), '@/components/frame-review-confirmation': child('FrameReviewConfirmation'),
    '@/components/finder-chart': child('FinderChart'), '@/components/finder-chart.module.css': { default: {} }, './observation-settings.module.css': { default: {} },
    '@/lib/fits-display': { pixelsForFrame: () => {} },
    '@/lib/frame-preview-storage': { FramePreviewDiskStorage: class {
      frames = new Map();
      async get(key) { return this.frames.get(key); }
      async put(key, frame) { this.frames.set(key, frame); }
      async clear() { this.frames.clear(); }
    } },
    '@/lib/activity-client': { track: () => {} },
    '@/lib/local-compute-budget': { coresPerObservation: () => 8 },
    '@/lib/execution-context': { ExecutionContext: { value:execution }, ObservationLoadingContext: { value: "" }, useObservationFetch: () => globals.fetch, useObservationActivity() {} },
    '@/components/activity-elapsed': child('ActivityElapsed'), '@/components/keep-running': child('KeepRunningAction'),
    //review debounces run on test clock
    '@/lib/background-timer': { backgroundTimeout: (callback, delay) => { const id = globals.setTimeout(callback, delay); return () => globals.clearTimeout(id); } },
  };
  const globals = {
    document: { body: {} },
    ...(parallelSolve ? { navigator: { deviceMemory: 8 } } : {}),
    AbortController, AbortSignal, TextEncoder, Element: ReviewControl, URLSearchParams, URL, DOMException,
    setTimeout: (callback, delay) => { const id = ++nextTimer; timers.set(id, { callback, at: now + delay }); return id; }, clearTimeout: id => timers.delete(id),
    setInterval: (callback, delay) => { const id = ++nextTimer; timers.set(id, { callback, at: now + delay, interval: delay }); return id; }, clearInterval: id => timers.delete(id),
    localStorage: { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) },
    window: Object.assign(new EventTarget(), { confirm: message => { confirmations.push(message); return acceptReferenceChange; }, scrollTo() {} }),
    requestAnimationFrame: callback => callback(),
    fetch: async (url, options = {}) => {
      requests.push(url);
      if (url.startsWith('/api/planet-identity?')) return planetResponse
        ? planetResponse(new URL(url, 'https://example.test').searchParams.get('name'), options)
        : Response.json({ planets: [] });
      if (url === '/api/planet-transit-window') return timingResponse ? timingResponse(JSON.parse(options.body),options) : Response.json({planet:null,reason:'Timing is incomplete.',candidates:[]});
      if (url.startsWith('/api/published-transit?')) return publishedResponse ? publishedResponse() : Response.json({ events: [] });
      if (url.startsWith('/api/candidate-parameters?')) return candidateResponse(new URL(url, 'https://example.test').searchParams);
      if (url.endsWith('/review') || url.endsWith('/review?check_gains=1')) return Response.json(review);
      if (url.includes('/review/preparation')) return Response.json(review.frame_preparation);
      const index = Number(url.match(/frames\/(\d+)/)[1]);
      if (frameResponse) return frameResponse(index, new URL(url, 'https://example.test').searchParams.get('view'), new URL(url, 'https://example.test').searchParams.get('resolution'));
      return Response.json({ index, file: review.frames[index].path, frame_review_revision: 'rev', width: review.frames[index].width, height: review.frames[index].height,
        calibration: { available: false }, pixels: { data: 'pixels' } });
    },
  };
  const load = path => {
    const exports = {};
    const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2017 },
    }).outputText;
    vm.runInNewContext(source, { exports, require: name => mocks[name], ...globals });
    return exports;
  };
  mocks['../../services/worker/app/planet-parameter-fields.json'] = { default: JSON.parse(readFileSync(new URL('../services/worker/app/planet-parameter-fields.json', import.meta.url))) };
  for (const name of ['draft-storage', 'api-response', 'frame-preview-cache', 'frame-exclusion-draft', 'frame-review', 'reference-aids', 'finder-chart', 'planet-parameters', 'observation-review-draft', 'target-check', 'transit-window', 'planet-recommendation', 'archive-providers']) {
    mocks[`@/lib/${name}`] = load(`../src/lib/${name}.ts`);
    mocks[`./${name}.ts`] = mocks[`@/lib/${name}`];
  }
  const Component = load('../src/components/observation-selection.tsx').ObservationSelection;
  const props = { auto, headless, recoverLiverpool, recheckFrames, recovery, job: { id: 'job', target: jobTarget, sourceName: jobSourceName, reviewedBy }, connected: true, disabled: false, onConnect() {}, onStart: async (selection, mode) => { starts.push(plain(selection)); modes.push(mode); } };
  return {
    values, requests, starts, modes, confirmations,
    pagehide() { globals.window.dispatchEvent(new Event("pagehide")); },
    acceptReferenceChange(value) { acceptReferenceChange = value; },
    async settle() {
      for (let count = 0; count < 30; count++) {
        if (dirty) { dirty = false; cursor = 0; tree = Component(props); }
        effects.splice(0).forEach(run => run());
        const check = selectionNodes(tree).find(node => node.type === 'ReferenceTargetCheck')?.props;
        if (autoTargetCheck && check?.target) {
          const identity = targetCheckIdentity(check.jobId, check.reference, check.revision, check.target);
          if (identity !== checkedTargetIdentity) {
            checkedTargetIdentity = identity;
            check.onCheck({ identity, state:'clear', message:'Target can be measured.' });
          }
        }
        await new Promise(resolve => setImmediate(resolve));
        if (!dirty) return tree;
      }
      throw new Error('Review effects did not settle');
    },
    renderBeforeEffects() { dirty = false; cursor = 0; tree = Component(props); },
    async tick(milliseconds) {
      const end = now + milliseconds;
      for (;;) {
        const next = [...timers].sort((a, b) => a[1].at - b[1].at).find(([, timer]) => timer.at <= end);
        if (!next) break;
        now = next[1].at;
        if (next[1].interval) next[1].at += next[1].interval; else timers.delete(next[0]);
        next[1].callback(); await this.settle();
      }
      now = end; await this.settle();
    },
    node(type) { return selectionNodes(tree).find(node => node.type === type); },
    button(label) { return selectionNodes(tree).find(node => node.type === 'button' && (node.props['aria-label'] === label || [node.props.children].flat().some(child => typeof child === 'string' && child.trim() === label))); },
    nodes() { return selectionNodes(tree); },
    capture(name, key, target = new ReviewControl()) {
      const event = { target, key, prevented: false, stopped: false,
        preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
      selectionNodes(tree).find(node => node.props[name]).props[name](event);
      return { prevented: event.prevented, stopped: event.stopped };
    },
    draft() { return JSON.parse(values.get(reviewDraftKey('job', 'rev'))); },
    cleanup() { slots.forEach(slot => slot?.cleanup?.()); },
  };
}

test('hidden browser reviews use small previews with the original CTIO coordinate system', async () => {
  const review = { ...selectionReview, frames: selectionReview.frames.map(frame => ({ ...frame, width: 4058, height: 4064 })) };
  for (const [headless, execution, compact] of [[true, 'browser', true], [false, 'browser', false], [true, 'server', false]]) {
    const ui = selectionHarness(undefined, { auto: true, headless, execution, review,
      frameResponse: (index, view, resolution) => Response.json({
        index, file: review.frames[index].path, frame_review_revision: 'rev', calibration: { available: false }, pixels: { data: 'pixels' },
        ...(resolution === 'preview' ? { resolution, width: 508, height: 508, source_width: 4058, source_height: 4064 } : { width: 4058, height: 4064 }),
      }) });
    await ui.settle();
    const requests = ui.requests.filter(url => url.includes('/frames/'));
    assert.ok(requests.length);
    assert.equal(requests.some(url => url.includes('resolution=full')), !compact);
    const aids = ui.node('ReferenceAids').props;
    assert.equal(aids.compactPreview, compact);
    assert.deepEqual([aids.reference.width, aids.reference.height], [4058, 4064]);
    assert.equal(typeof aids.onApplyTarget, 'function');
    ui.cleanup();
  }
});

test('hidden reviews reject a preview from a different image size', async () => {
  const ui = selectionHarness(undefined, { auto: true, headless: true, execution: 'browser',
    planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }),
    frameResponse: index => Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev',
      resolution: 'preview', width: 5, height: 5, source_width: 11, source_height: 10, calibration: {}, pixels: { data: 'pixels' } }) });
  await ui.settle();
  await ui.tick(1000);
  assert.equal(ui.node('ReferenceAids'), undefined);
  assert.match(ui.node('AutoReview').props.decision.message, /reference frame changed/);
  ui.cleanup();
});

test('changing standard bands fills their bounds and custom renaming preserves measured bounds', async () => {
  const review = { ...selectionReview, filters: ['Johnson V', 'Johnson B'], filter_passbands: { 'Johnson V': [502.8, 586.8], 'Johnson B': [391.6, 480.6] },
    settings: { ...selectionReview.settings, filter_name: 'Johnson V', filter_min_nm: 502.8, filter_max_nm: 586.8 } };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings: review.settings })]]);
  const harness = selectionHarness(values, { review });
  await harness.settle();
  const select = () => harness.nodes().find(node => node.type === 'select' && node.props.children?.[0]?.props?.value === 'custom');
  select().props.onChange({ target: { value: 'Johnson B' } }); await harness.settle();
  assert.deepEqual([harness.draft().settings.filter_min_nm, harness.draft().settings.filter_max_nm], [391.6, 480.6]);
  select().props.onChange({ target: { value: 'custom' } }); await harness.settle();
  assert.deepEqual([harness.draft().settings.filter_min_nm, harness.draft().settings.filter_max_nm], [null, null]);
  const name = () => harness.nodes().find(node => node.type === 'label' && node.props.children?.[0] === 'Custom filter name').props.children[1];
  name().props.onChange({ target: { value: 'Measured' } }); await harness.settle();
  let bounds = harness.nodes().filter(node => node.type === 'input' && node.props.min === 200 && node.props.max === 4000);
  bounds[0].props.onChange({ target: { value: '380' } }); await harness.settle();
  bounds = harness.nodes().filter(node => node.type === 'input' && node.props.min === 200 && node.props.max === 4000);
  bounds[1].props.onChange({ target: { value: '386' } }); await harness.settle();
  name().props.onChange({ target: { value: 'Measured Skymapper' } }); await harness.settle();
  assert.deepEqual([harness.draft().settings.filter_min_nm, harness.draft().settings.filter_max_nm], [380, 386]);
  harness.cleanup();
});

test('the observation planet repairs matching host-only drafts without another catalog request', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: 'WASP-52' } };
  const draft = { ...selectionDraft, settings: { ...review.settings, elevation: 1234 } };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]);
  const harness = selectionHarness(values, { review, jobTarget: 'WASP-52 b', planetResponse: () => assert.fail('The planet is already known') });
  await harness.settle(); await harness.tick(1000);
  assert.equal(harness.node('ReferenceAids').props.planetName, 'WASP-52 b');
  assert.equal(harness.node('ReferenceAids').props.autoStart, true);
  assert.equal(harness.draft().settings.planet_name, 'WASP-52 b');
  assert.equal(harness.draft().settings.elevation, 1234);
  assert.deepEqual(harness.draft().comparisons, draft.comparisons);
  harness.cleanup();
});

test('browser star selection auto-starts plate solving and passes the entered image scale', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, pixel_scale: 1.23 } };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings: review.settings })]]);
  const harness = selectionHarness(values, { review, execution: 'browser' });
  await harness.settle();
  const aids = harness.node('ReferenceAids').props;
  assert.equal(aids.autoStart, true);
  assert.equal(aids.pixelScale, 1.23);
  harness.cleanup();
});

test('a saved observation planet cannot replace a complete manual designation or another FITS host', async () => {
  for (const name of ['WASP-52 c', 'WASP-11', 'WASP-52 B']) {
    const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: name } };
    const harness = selectionHarness(new Map(), { review, jobTarget: 'WASP-52 b' });
    await harness.settle();
    assert.equal(harness.draft().settings.planet_name, name);
    harness.cleanup();
  }
});

test('verified host aliases recover the already selected planet in a multi-planet system', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: 'HATP-10' } };
  const harness = selectionHarness(new Map(), { review, jobTarget: 'WASP-11 c', planetResponse: () => Response.json({
    planets: [{ name: 'WASP-11 b', aliases: ['HAT-P-10 b'] }, { name: 'WASP-11 c', aliases: ['HAT-P-10 c'] }],
  }) });
  await harness.settle(); await harness.tick(500);
  assert.equal(harness.draft().settings.planet_name, 'WASP-11 c');
  harness.cleanup();
});

test('a host-only saved review resolves a unique NASA planet and enables automatic star selection', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: 'WASP-52' } };
  const draft = { ...selectionDraft, settings: { ...review.settings, pixel_binning: '2x2', elevation: 1234 } };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]);
  const queries = [];
  const harness = selectionHarness(values, { review, planetResponse: name => {
    queries.push(name); return Response.json({ planets: [{ name: 'WASP-52 b' }] });
  } });
  await harness.settle();
  await harness.tick(249); assert.equal(queries.length, 0);
  await harness.tick(1);
  assert.deepEqual(queries, ['WASP-52']);
  assert.equal(harness.node('ReferenceAids').props.planetName, 'WASP-52 b');
  assert.equal(harness.node('ReferenceAids').props.autoStart, true);
  assert.equal(harness.draft().settings.planet_name, 'WASP-52 b');
  assert.equal(harness.draft().settings.pixel_binning, '2x2');
  assert.equal(harness.draft().settings.elevation, 1234);
  assert.deepEqual(harness.draft().comparisons, draft.comparisons);
  assert.equal(review.settings.planet_name, 'WASP-52', 'FITS source metadata stays intact');
  await harness.tick(20_000); assert.equal(queries.length, 1);
  harness.cleanup();
});

test('host systems with tied planets automatically select a low-confidence guess', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: 'Example' } };
  const harness = selectionHarness(new Map(), { review,
    planetResponse: () => Response.json({ planets: [{ name: 'Example c' }, { name: 'Example b' }] }) });
  await harness.settle(); harness.button('Continue to star selection').props.onClick();
  await harness.settle(); await harness.tick(500);
  assert.equal(harness.draft().settings.planet_name, 'Example b');
  assert.equal(harness.button('Confirm Example b'),undefined);
  const select = harness.nodes().find(node => node.props['aria-label'] === 'Planet in this system');
  assert.ok(select);
  select.props.onChange({ target: { value: 'Example c' } });
  await harness.settle();
  assert.equal(harness.draft().settings.planet_name, 'Example c');
  harness.cleanup();
});

test('a slow host lookup cannot overwrite a manually entered planet', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: 'WASP-52' } };
  let complete;
  const harness = selectionHarness(new Map(), { review,
    planetResponse: () => new Promise(resolve => { complete = resolve; }) });
  await harness.settle(); harness.button('Continue to star selection').props.onClick();
  await harness.settle(); await harness.tick(500);
  const input = harness.nodes().find(node => node.props.id === 'observation-planet-name');
  input.props.onChange({ target: { value: 'WASP-11 b' } }); await harness.settle();
  complete(Response.json({ planets: [{ name: 'WASP-52 b' }] })); await harness.settle();
  assert.equal(harness.draft().settings.planet_name, 'WASP-11 b');
  harness.cleanup();
});

test('unavailable or invalid host lookups keep the source name and leave manual designation available', async () => {
  for (const response of [Response.json({ error: 'Unavailable' }, { status: 503 }), Response.json({ planets: [] }),
    Response.json({ planets: [{ name: 'WASP-52' }] })]) {
    const review = { ...selectionReview, settings: { ...selectionReview.settings, planet_name: 'WASP-52' } };
    const harness = selectionHarness(new Map(), { review, planetResponse: () => response });
    await harness.settle(); harness.button('Continue to star selection').props.onClick();
    await harness.settle(); await harness.tick(500);
    assert.equal(harness.draft().settings.planet_name, 'WASP-52');
    assert.ok(harness.nodes().some(node => node.props.children === 'Could not verify this host. Enter the full planet designation to continue.'));
    harness.nodes().find(node => node.props.id === 'observation-planet-name').props.onChange({ target: { value: 'WASP-52 b' } });
    await harness.settle(); assert.equal(harness.draft().settings.planet_name, 'WASP-52 b');
    harness.cleanup();
  }
});

test('browsing via arrows, dropdown and viewer keeps stars, labels, calibrated reference and active checks', async () => {
  const harness = selectionHarness();
  await harness.settle();
  const originalAids = harness.node('ReferenceAids');
  const calibrated = { ...harness.node('FitsFrameViewer').props.preview, pixels: { data: 'calibrated-pixels' } };
  originalAids.props.onPreview(calibrated);
  harness.node('ComparisonDiagnostics').props.onActivity({ message: 'Checking comparison stars across frames…', completed: 2, total: 3 });
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  const originalDiagnostics = harness.node('ComparisonDiagnostics').props;
  const assertPreserved = () => {
    const aids = harness.node('ReferenceAids');
    assert.strictEqual(aids.props.reference, originalAids.props.reference);
    assert.equal(aids.key, originalAids.key);
    assert.equal(aids.props.autoStart, true);
    assert.equal(aids.props.disabled, false);
    const diagnostics = harness.node('ComparisonDiagnostics').props;
    for (const name of ['reference', 'target', 'comparisons', 'comparisonLabels', 'excluded']) assert.deepEqual(plain(diagnostics[name]), plain(originalDiagnostics[name]));
    assert.deepEqual(harness.draft(), { ...selectionDraft, index: harness.draft().index, frameFilter: "selected", frameView: "calibrated", framesReviewed: true });
    assert.equal(harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.checked, true);
    assert.equal(harness.nodes().find(node => node.props.role === 'progressbar').props['aria-valuenow'], 66);
  };
  harness.button('Next frame').props.onClick();
  await harness.settle(); assertPreserved();
  assert.equal(harness.draft().index, 1);
  assert.deepEqual(plain(harness.node('FitsFrameViewer').props.markers), []);
  assert.equal(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
  assert.equal(harness.node('FitsFrameViewer').props.preview.file, 'b');
  assert.equal(harness.nodes().find(node => node.props.className === 'review-frame-nav').props['data-review-ui'], true);
  assert.equal(harness.button('Use this frame as reference').props.disabled, false);
  harness.button('Previous frame').props.onClick();
  await harness.settle(); assertPreserved();
  assert.strictEqual(harness.node('FitsFrameViewer').props.preview, calibrated);
  assert.deepEqual(plain(harness.node('FitsFrameViewer').props.markers.map(marker => marker.label)), ['Target', 'C1', 'C3']);
  harness.nodes().find(node => node.type === 'select' && typeof node.props.value === 'number').props.onChange({ target: { value: '2' } });
  await harness.settle(); assertPreserved();
  harness.node('FitsFrameViewer').props.onFrame(1);
  await harness.settle(); assertPreserved();
  harness.button('Return to reference frame').props.onClick();
  await harness.settle(); assertPreserved();
  assert.equal(harness.draft().index, 0);
  assert.equal(harness.confirmations.length, 0);
  harness.cleanup();
});

test('comparison checks fill the green banner from frame counts and omit bars for unmeasured operations', async () => {
  const harness = selectionHarness();
  await harness.settle();
  const report = harness.node('ReferenceAids').props.onActivity;
  for (const completed of [0, 459, 917, 918]) {
    report({ message: 'Checking comparison stars…', completed, total: 918, blocking: false, startedAt: 1794800000000 });
    await harness.settle();
    const progress = harness.nodes().find(node => node.props.role === 'progressbar');
    assert.equal(progress.props['aria-valuenow'], Math.floor(completed / 918 * 100));
    assert.equal(progress.props.children.props.style.width, `${completed / 918 * 100}%`);
    assert.equal(progress.props.children.props.className, undefined);
    assert.match(JSON.stringify(harness.nodes().find(node => node.props.className === 'star-preparation')), new RegExp(`${completed}.*of.*918.*frames`));
    assert.equal(harness.node('ActivityElapsed').props.startedAt, 1794800000000);
    assert.equal(harness.node('ActivityElapsed').props.label, 'Elapsed');
  }
  report({ message: 'Saving comparison-star results…', blocking: false, startedAt: 1794800000000 });
  await harness.settle();
  assert.equal(harness.node('ActivityElapsed').props.startedAt, 1794800000000);
  assert.equal(harness.nodes().find(node => node.props.role === 'progressbar'), undefined);
  for (const counts of [{ completed: NaN, total: 918 }, { completed: 1, total: Infinity }, { completed: -1, total: 918 }]) {
    report({ message: 'Checking comparison stars…', ...counts, blocking: false }); await harness.settle();
    assert.equal(harness.nodes().find(node => node.props.role === 'progressbar'), undefined);
  }
  report({ message: 'Plate solving reference frame…', blocking: true });
  await harness.settle();
  const progress = harness.nodes().find(node => node.props.role === 'progressbar');
  assert.equal(progress, undefined);
  assert.ok(harness.node('ActivityElapsed'));
  report(null); await harness.settle();
  assert.equal(harness.nodes().some(node => node.props.role === 'progressbar'), false);
  harness.cleanup();
});

test('browsed frames never replace the reference in a saved draft, reload or EXOTIC input', async () => {
  const harness = selectionHarness();
  await harness.settle();
  harness.button('Next frame').props.onClick(); await harness.settle();
  const restored = selectionHarness(harness.values);
  await restored.settle();
  assert.equal(restored.node('FitsFrameViewer').props.preview.file, 'a');
  assert.deepEqual(restored.draft().comparisons, selectionDraft.comparisons);
  assert.deepEqual(restored.draft().comparisonLabels, selectionDraft.comparisonLabels);
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  await harness.nodes().find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Start EXOTIC')).props.onClick();
  assert.equal(harness.starts.length, 1);
  assert.equal(harness.starts[0].reference_frame, 'a');
  assert.deepEqual(harness.starts[0].target, [2, 3]);
  assert.deepEqual(harness.starts[0].comparisons, selectionDraft.comparisons);
  harness.cleanup(); restored.cleanup();
});

test('changing reference requires an explicit action and clearing selections can be cancelled', async () => {
  const harness = selectionHarness();
  await harness.settle();
  harness.button('Next frame').props.onClick(); await harness.settle();
  harness.button('Use this frame as reference').props.onClick(); await harness.settle();
  assert.equal(harness.confirmations.length, 1);
  assert.match(harness.confirmations[0], /clears your target and comparison stars/);
  assert.equal(harness.draft().reference, 'a');
  assert.deepEqual(harness.draft().comparisons, selectionDraft.comparisons);
  harness.acceptReferenceChange(true);
  harness.button('Use this frame as reference').props.onClick(); await harness.settle();
  assert.equal(harness.draft().reference, 'b');
  assert.deepEqual(harness.draft().targetInputs, ['', '']);
  assert.deepEqual(harness.draft().comparisons, []);
  assert.deepEqual(harness.draft().comparisonLabels, {});
  assert.equal(harness.node('ReferenceAids').props.reference.reference_file, 'b');
  assert.notEqual(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
  harness.cleanup();
});

test('sky brightness alone does not interrupt review or disqualify the central MicroObservatory reference', async () => {
  const review = { ...selectionReview, frames: selectionReview.frames.map((frame, index) => ({ ...frame,
    screening: { sequence_warning: index === 1 ? 'Unusual sky background' : null } })) };
  const harness = selectionHarness(new Map(), { review, jobSourceName: 'MicroObservatory-WASP-50' });
  await harness.settle();
  harness.nodes().find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Continue to star selection')).props.onClick();
  await harness.settle();
  assert.equal(harness.nodes().some(node => node.type === 'FrameReviewConfirmation'), false);
  assert.equal(harness.draft().reference, 'b');
  assert.equal(harness.node('ReferenceAids').props.reference.reference_file, 'b');
  assert.equal(harness.node('ReferenceAids').props.autoStart, true);
  harness.cleanup();
});

test('a corrected Liverpool field resets only a matching superseded Auto selection', async () => {
  const review = { ...selectionReview, frames: selectionReview.frames.map(frame => ({ ...frame, width: 2048, height: 2056 })) };
  const draft = { ...selectionDraft, targetInputs: ['1124', '879'], comparisonInputs: ['', ''],
    comparisons: [[1120, 900], [200, 213]], comparisonLabels: { '1120,900': 'C6', '200,213': 'C2' } };
  const solution = { state: 'succeeded', solver: 'gaia-pattern', reference_file: 'a', frame_review_revision: 'rev',
    planet_name: 'K2-31 b', ioo_validation_version: 1, superseded_wcs_sha256: 'a'.repeat(64), wcs_sha256: 'b'.repeat(64),
    width: 2048, height: 2056, superseded_target: [1124, 879], markers: [{ kind: 'catalog-target', pixel: [1121.2, 900.8] }] };
  for (const [options, change, retry] of [
    [{}, {}, true], [{ auto: false }, {}], [{ headless: false }, {}], [{ recoverLiverpool: false }, {}],
    [{ execution: 'server' }, {}], [{ jobSourceName: 'other.zip' }, {}], [{}, { solver: 'astap' }],
    [{}, { frame_review_revision: 'old' }], [{}, { reference_file: 'b' }], [{}, { height: 2048 }],
    [{}, { wcs_sha256: 'a'.repeat(64) }], [{}, { superseded_target: [1125, 879] }],
    [{}, { markers: [] }], [{}, { markers: [...solution.markers, ...solution.markers] }],
  ]) {
    const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]);
    const harness = selectionHarness(values, { review, jobSourceName: 'Liverpool-night.zip', execution: 'browser',
      auto: true, headless: true, recoverLiverpool: true, ...options });
    await harness.settle();
    harness.node('ReferenceAids').props.onSolution({ ...solution, ...change });
    await harness.settle();
    assert.deepEqual(harness.draft().targetInputs, retry ? ['1121', '901'] : draft.targetInputs);
    assert.deepEqual(harness.draft().comparisons, retry ? [] : draft.comparisons);
    assert.deepEqual(harness.draft().comparisonLabels, retry ? {} : draft.comparisonLabels);
    harness.cleanup();
  }
});

test('a failed solve on an empty MicroObservatory first frame retries from the central frame', async () => {
  const draft = { ...selectionDraft, targetInputs: ['', ''], comparisonInputs: ['', ''], comparisons: [], comparisonLabels: {} };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]);
  const harness = selectionHarness(values, { jobSourceName: 'MicroObservatory-WASP-50' });
  await harness.settle();
  harness.node('ReferenceAids').props.onSolution({ state: 'failed', reference_file: 'a', frame_review_revision: 'rev',
    planet_name: 'K2-31 b', message: 'Local Astrometry.net did not finish within its time limit.' });
  await harness.settle();
  assert.equal(harness.draft().reference, 'b');
  assert.equal(harness.node('ReferenceAids').props.reference.reference_file, 'b');
  assert.equal(harness.node('ReferenceAids').props.autoStart, true);
  harness.cleanup();
});

test('Liverpool retries a timed out first reference once only during unattended selection', async () => {
  for (const [auto, saved, expected] of [[true, false, 'b'], [false, false, 'a'], [true, true, 'a']]) {
    const draft = saved ? selectionDraft : { ...selectionDraft, targetInputs: ['', ''], comparisonInputs: ['', ''], comparisons: [], comparisonLabels: {} };
    const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]);
    const harness = selectionHarness(values, { auto, execution: 'browser', jobSourceName: 'Liverpool-GJ436.zip' });
    await harness.settle();
    for (const reference_file of ['a', expected]) {
      harness.node('ReferenceAids').props.onSolution({ state: 'failed', reference_file, frame_review_revision: 'rev',
        planet_name: 'K2-31 b', message: 'Local Astrometry.net did not finish within its time limit.' });
      await harness.settle();
      assert.equal(harness.node('ReferenceAids').props.reference.reference_file, expected);
    }
    harness.cleanup();
  }
});

test('mixed detector gains stop auto before star selection and respect exclusions', async () => {
  for (const step of ['frames', 'stars']) {
    for (const [groups, excluded, mixed] of [
      [[{ a: 0, b: 1, c: 0 }], [], true],
      [[{ a: 0, b: 1, c: 0 }], ['b'], false],
      [[{ b: 0, c: 1 }], [], true],
      [[{ b: 0, c: 1 }], ['a'], true],
      [undefined, [], false],
    ]) {
      const review = { ...selectionReview, gain_groups: groups, excluded_frames: excluded };
      const draft = { ...selectionDraft, step, reference: excluded.includes('a') ? 'b' : 'a', index: excluded.includes('a') ? 1 : 0 };
      const ui = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]), { review,
        auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip',
        planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }) });
      try {
        await ui.settle();
        await ui.tick(250);
        const decision = ui.node('AutoReview').props.decision;
        assert.equal(decision.message === 'Select frames with the same detector gain before retrying.', mixed, JSON.stringify(decision));
        if (mixed) {
          assert.equal(decision.kind, 'blocked');
          assert.equal(ui.node('ReferenceAids')?.props.autoStart ?? false, false);
        }
        assert.deepEqual(ui.starts, []);
      } finally { ui.cleanup(); }
    }
  }
});

test('manual gain review identifies included frame numbers without excluding them', async () => {
  for (const excluded of [[], ['b']]) {
    const review = { ...selectionReview, gain_groups: [{ a: 0, b: 1, c: 0 }], excluded_frames: excluded };
    const ui = selectionHarness(undefined, { review });
    try {
      await ui.settle();
      const notes = ui.nodes().filter(node => node.props.role === 'alert').map(node => [node.props.children].flat().join(''));
      assert.equal(notes.some(note => note.includes('Detector gain differs from the first included frame on frame 2.')), !excluded.length);
      assert.deepEqual(ui.starts, []);
    } finally { ui.cleanup(); }
  }
});

test('LCO missing target tries one clean reference after a completed catalog lookup', async () => {
  const options = { auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip',
    planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }) };
  const empty = { ...selectionDraft, targetInputs: ['', ''], comparisonInputs: ['', ''], comparisons: [], comparisonLabels: {} };
  const open = async (changes = {}, draft = empty) => {
    const ui = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]), { ...options, ...changes });
    await ui.settle();
    await ui.tick(250);
    return ui;
  };
  const report = async (ui, changes = {}) => {
    const aids = ui.node('ReferenceAids').props;
    aids.onSolution({ ...aids.reference, state: 'succeeded', solver: 'local-astrometry.net', planet_name: 'K2-31 b',
      catalog_state: 'ready', markers: [], ...changes });
    await ui.settle();
    return ui.node('AutoReview').props.decision;
  };
  const ui = await open();
  try {
    for (const changes of [{ catalog_state: 'pending' }, { catalog_state: 'partial' }, { catalog_state: 'unavailable' },
      { catalog_retry_at: 1234 }, { width: 12 }, { solver: 'header' }, { superseded: true }, { calibrated: true },
      { markers: [{ kind: 'catalog-target', pixel: [2, 3] }] }]) {
      assert.equal((await report(ui, changes)).kind, 'wait');
    }
    const retry = await report(ui);
    assert.equal(retry.step, 'realign', JSON.stringify(retry));
    ui.node('AutoReview').props.onStep(retry.step);
    await ui.settle();
    assert.equal(ui.node('ReferenceAids').props.reference.reference_file, 'b');
    assert.equal(ui.node('ReferenceAids').props.autoStart, true);
    assert.equal((await report(ui, { reference_file: 'a' })).kind, 'wait');
    const second = await report(ui);
    assert.equal(second.kind, 'blocked');
    assert.match(second.message, /target star was not located/);
    assert.deepEqual(ui.starts, []);
    assert.deepEqual(ui.confirmations, []);
  } finally { ui.cleanup(); }
  for (const clean of [true, false]) {
    const review = { ...selectionReview, frames: selectionReview.frames.map(frame =>
      frame.path === 'a' || clean && frame.path === 'c' ? frame : { ...frame, warning: 'Clouds' }) };
    const next = await open({ review });
    try {
      const decision = await report(next);
      if (!clean) {
        assert.equal(decision.kind, 'blocked');
        assert.equal(next.node('ReferenceAids').props.reference.reference_file, 'a');
        continue;
      }
      assert.equal(decision.step, 'realign');
      next.node('AutoReview').props.onStep(decision.step);
      await next.settle();
      const aids = next.node('ReferenceAids').props;
      assert.equal(aids.reference.reference_file, 'c');
      await report(next, { markers: [{ kind: 'catalog-target', pixel: [4, 6] }] });
      next.node('ReferenceAids').props.onApplyTarget([4, 6]);
      await next.settle();
      assert.deepEqual(next.draft().targetInputs, ['4', '6']);
      assert.deepEqual(next.starts, []);
    } finally { next.cleanup(); }
  }
  for (const [changes, draft] of [[{ reviewedBy: 'person' }], [{ headless: false }], [{ execution: 'server' }],
    [{ jobSourceName: 'NOIRLab-night.zip' }], [{}, { ...empty, comparisonInputs: ['4', ''] }],
    [{}, { ...empty, comparisons: [[3, 4]] }]]) {
    const kept = await open(changes, draft);
    try {
      assert.equal((await report(kept)).kind, 'wait');
      assert.equal(kept.node('ReferenceAids').props.reference.reference_file, 'a');
    } finally { kept.cleanup(); }
  }
});

test('LCO target recovery solves once on a different clean reference and clears obsolete pixels', async () => {
  const options = { auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip', reviewedBy: 'auto',
    recovery: 'reference', planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }) };
  const ui = selectionHarness(undefined, options);
  const driver = () => ui.node('AutoReview').props;
  await ui.settle();
  await ui.tick(250);
  for (const step of ['frames', 'realign', 'stars']) {
    assert.equal(driver().decision.step, step, JSON.stringify(driver().decision));
    driver().onStep(step);
    await ui.settle();
  }
  assert.equal(ui.node('ReferenceAids').props.reference.reference_file, 'b');
  assert.equal(ui.node('ReferenceAids').props.autoStart, true);
  assert.equal(ui.node('ReferenceTargetCheck').props.verifySequence, true);
  assert.notEqual(driver().decision.step, 'frames');
  ui.pagehide();
  const saved = JSON.parse(ui.values.get(reviewDraftKey('job', 'rev')));
  assert.deepEqual(saved.targetInputs, ['', '']);
  assert.deepEqual(saved.comparisons, []);
  assert.deepEqual(ui.confirmations, []);
  assert.deepEqual(ui.starts, []);
  ui.cleanup();
  for (const change of [{ reviewedBy: 'person' }, { recovery: undefined }, { jobSourceName: 'other.zip' }]) {
    const kept = selectionHarness(undefined, { ...options, ...change });
    await kept.settle();
    await kept.tick(250);
    assert.equal(kept.node('ReferenceAids').props.reference.reference_file, 'a');
    assert.notEqual(kept.node('AutoReview').props.decision.step, 'frames');
    kept.cleanup();
  }
});

test('a saved LCO transit stop can recover cloud-only exclusions while retaining hard exclusions', async () => {
  const name = 'K2-31 b', center = Date.parse('2026-12-22T10:00:00Z'), mid = center / 86400000 + 2440587.5;
  const frames = Array.from({ length: 61 }, (_, i) => ({ ...selectionReview.frames[0], path: 's' + i,
    observed_at: new Date(center + (i - 30) * 300000).toISOString(),
    ...(i >= 15 ? { screening: { star_warning: "Stars 80% fainter than this night's clearest frames; cloud is likely.",
      star_signal_adu: 300, background_noise_adu: 7 } } : {}), ...(i === 20 ? { warning: 'Bad frame' } : {}) }));
  const review = { ...selectionReview, frames, excluded_frames: ['s0', ...frames.slice(15).map(f => f.path)] };
  const options = { auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip', review, recovery: 'coverage',
    planetResponse: () => Response.json({ planets: [{ name }] }),
    timingResponse: () => Response.json({ planet: name, candidates: [{ name, status: 'overlap', windows: [[mid - .078, mid + .078]] }],
      ephemerides: { [name]: { period: 1.09, tranmid: mid - 109, duration: 3 } } }) };
  const ui = selectionHarness(new Map(), options);
  const driver = () => ui.node('AutoReview').props;
  await ui.settle();
  await ui.tick(1000);
  assert.equal(driver().decision.step, 'restore-coverage', JSON.stringify(driver().decision));
  driver().onStep('restore-coverage');
  await ui.settle();
  await ui.tick(1000);
  if (driver().decision.step === 'siblings') { driver().onStep('siblings'); await ui.settle(); }
  assert.equal(driver().decision.step, 'stars', JSON.stringify(driver().decision));
  driver().onStep('stars');
  await ui.settle();
  assert.equal(ui.node('ReferenceAids').props.reference.reference_file, 's1');
  assert.notEqual(driver().decision.step, 'frames');
  assert.deepEqual(ui.starts, []);
  ui.cleanup();
  for (const change of [{ recovery: undefined }, { reviewedBy: 'person' }, { jobSourceName: 'Liverpool-night.zip' }]) {
    const kept = selectionHarness(new Map(), { ...options, ...change });
    await kept.settle();
    await kept.tick(1000);
    assert.notEqual(kept.node('AutoReview').props.decision.step, 'restore-coverage');
    kept.cleanup();
  }
});

test('restored MicroObservatory Auto stars return to updated frame checks before reduction', async () => {
  const review = { ...selectionReview, frames: selectionReview.frames.map(frame => frame.path === 'c'
    ? { ...frame, screening: { star_warning: 'Stars 99% fainter' } } : frame) };
  const opts = { auto: true, execution: 'browser', headless: true, recheckFrames: true, jobSourceName: 'MicroObservatory-night.zip', review,
    planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }) };
  const ui = selectionHarness(undefined, opts);
  const driver = () => ui.node('AutoReview').props;
  await ui.settle();
  await ui.tick(250);
  assert.equal(driver().decision.step, 'frames', JSON.stringify(driver().decision));
  driver().onStep('frames');
  await ui.settle();
  assert.equal(driver().decision.step, 'exclude', JSON.stringify(driver().decision));
  driver().onStep('exclude');
  await ui.settle();
  assert.equal(driver().decision.step, 'stars', JSON.stringify(driver().decision));
  driver().onStep('stars');
  await ui.settle();
  assert.notEqual(driver().decision.step, 'frames');
  assert.deepEqual(ui.starts, []);
  ui.cleanup();
  for (const override of [{ headless: false }, { recheckFrames: false }, { jobSourceName: 'LCO-night.zip' }, { review: selectionReview }]) {
    const untouched = selectionHarness(undefined, { ...opts, ...override });
    await untouched.settle();
    await untouched.tick(250);
    assert.notEqual(untouched.node('AutoReview').props.decision.step, 'frames');
    untouched.cleanup();
  }
});

test('a restored NOIRLab Auto review waits for screening and keeps saved exclusions and stars', async () => {
  const review = { ...selectionReview, excluded_frames: ['b'], frames: selectionReview.frames.map(frame => frame.path === 'c'
    ? { ...frame, screening: { star_warning: 'Stars 99% fainter' } } : frame) };
  const opts = { auto: true, execution: 'browser', headless: true, recheckFrames: true, jobSourceName: 'NOIRLab-night.zip', review,
    planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }) };
  const ui = selectionHarness(undefined, opts);
  const driver = () => ui.node('AutoReview').props;
  await ui.settle();
  await ui.tick(250);
  for (const step of ['frames', 'exclude', 'stars']) {
    assert.equal(driver().decision.step, step, JSON.stringify(driver().decision));
    driver().onStep(step);
    await ui.settle();
  }
  assert.notEqual(driver().decision.step, 'frames');
  assert.deepEqual(JSON.parse(ui.values.get('observation-session:job')).excluded, ['b', 'c']);
  for (const key of ['reference', 'targetInputs', 'comparisons', 'settings']) assert.deepEqual(ui.draft()[key], selectionDraft[key]);
  assert.deepEqual(ui.starts, []);
  ui.cleanup();

  const preparing = selectionHarness(undefined, { ...opts, review: { ...selectionReview, frame_preparation:
    { revision: 'rev', state: 'preparing', completed: 1, total: 3, frames: {} } } });
  await preparing.settle();
  await preparing.tick(250);
  const first = preparing.node('AutoReview').props;
  assert.equal(first.decision.step, 'frames');
  first.onStep('frames');
  await preparing.settle();
  assert.match(preparing.node('AutoReview').props.decision.message, /Checking frames/);
  preparing.cleanup();

  const flagged = selectionHarness(undefined, { ...opts, review: { ...selectionReview, frames: selectionReview.frames.map(frame =>
    frame.path === 'a' ? { ...frame, screening: { star_warning: 'Stars 99% fainter' } } : frame) } });
  await flagged.settle();
  await flagged.tick(250);
  flagged.node('AutoReview').props.onStep('frames');
  await flagged.settle();
  const blocked = flagged.node('AutoReview').props.decision;
  assert.equal(blocked.kind, 'blocked');
  assert.match(blocked.message, /reference frame is flagged/);
  assert.equal(blocked.bad, undefined);
  assert.deepEqual(flagged.draft().comparisons, selectionDraft.comparisons);
  flagged.cleanup();

  for (const override of [{ headless: false }, { recheckFrames: false }, { execution: 'server' }, { reviewedBy: 'person' },
    { manual: true }, { review: selectionReview }]) {
    const saved = override.manual ? { ...selectionDraft, planetChoice: { name: 'K2-31 b', source: 'manual' } } : selectionDraft;
    const untouched = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(saved)]]), { ...opts, ...override });
    await untouched.settle();
    await untouched.tick(250);
    assert.notEqual(untouched.node('AutoReview').props.decision.step, 'frames');
    assert.equal(untouched.draft().step, 'stars');
    untouched.cleanup();
  }
});

test('Auto skips star selection only for verified archive timing misses', async () => {
  const name = 'K2-31 b', start = Date.parse('2023-09-23T01:00:00Z');
  const frames = Array.from({ length: 12 }, (_, i) => ({ ...selectionReview.frames[0], path: 's' + i,
    observed_at: new Date(start + i * 300000).toISOString() }));
  const first = start / 86400000 + 2440587.5, last = first + 55 / 1440;
  const period = 3, cycles = 100, periodUncertainty = 1e-8, tranmidUncertainty = 1e-5;
  const edge = last + 80 / 1440 + 35 * (tranmidUncertainty + cycles * periodUncertainty);
  const prep = { revision: 'rev', state: 'succeeded', completed: frames.length, total: frames.length, frames: {} };
  const noEvents = verifiedEphemeris => Response.json({ events: [], paired: null, verifiedEphemeris });
  const check = async ({ midpoint = last + .3, timing = {}, candidate = {}, publication = noEvents, options = {},
    flagged = false, excluded_frames = [], preparation = prep, companion = false, late = false } = {}) => {
    const extra = late ? [-1, 0, 1].map(i => ({ ...frames[0], path: 'late' + i,
      observed_at: new Date((midpoint - 2440587.5) * 86400000 + i * 300000).toISOString() })) : [];
    const all = [...frames, ...extra];
    const excluded = [...excluded_frames, ...extra.map(frame => frame.path)];
    const review = { ...selectionReview, frame_preparation: late ? { ...prep, completed: all.length, total: all.length } : preparation,
      excluded_frames: excluded, frames: flagged ? [{ ...all[0], screening: { star_warning: 'Stars 99% fainter' } }, ...all.slice(1)] : all };
    const ephemeris = { period, tranmid: midpoint - period * cycles, duration: 2, periodUncertainty, tranmidUncertainty, ...timing };
    const draft = { ...selectionDraft, reference: 's0', step: flagged ? 'stars' : 'frames' };
    const ui = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]), {
      auto: true, headless: true, execution: 'browser', jobSourceName: 'NOIRLab-night.zip', recheckFrames: true, review,
      planetResponse: () => Response.json({ planets: [{ name }] }), publishedResponse: () => publication(ephemeris),
      timingResponse: () => Response.json({ planet: name, candidates: [{ name, status: 'outside', windows: [], ...candidate },
        ...(companion ? [{ name: 'K2-31 c', status: 'uncertain', windows: null }] : [])], ephemerides: { [name]: ephemeris } }), ...options });
    const driver = () => ui.node('AutoReview').props;
    await ui.settle();
    await ui.tick(1000);
    for (const step of ['frames', 'siblings']) {
      if (driver().decision.step === step) {
        driver().onStep(step);
        await ui.settle();
      }
    }
    const { decision } = driver();
    assert.deepEqual(ui.draft().targetInputs, selectionDraft.targetInputs);
    assert.deepEqual(ui.draft().comparisons, selectionDraft.comparisons);
    assert.deepEqual(JSON.parse(ui.values.get('observation-session:job')).excluded, excluded);
    assert.deepEqual(ui.starts, []);
    ui.cleanup();
    return decision;
  };
  for (const input of [{}, { flagged: true }, { midpoint: edge + 1 / 86400 },
    { options: { jobSourceName: 'LCO-night.zip' } }, { midpoint: first - .2 },
    { late: true, candidate: { status: 'overlap', windows: [[last + .2, last + .4]] } }]) {
    const result = await check(input);
    assert.equal(result.bad, input.late ? 'No transit in these frames' : 'Transit outside observing window', JSON.stringify([input, result]));
  }
  for (const input of [{ midpoint: edge - 1 / 86400 }, { midpoint: last + 30 / 1440 }, { midpoint: first - 30 / 1440 },
    { midpoint: last - 15 / 1440 }, { candidate: { status: 'uncertain', windows: null } }, { companion: true },
    { timing: { published: null } }, { timing: { periodUncertainty: 0 } }, { timing: { duration: null } },
    { late: true, candidate: { status: 'overlap', windows: [[last, last + .4]] } }, { preparation: { ...prep, completed: 11 } },
    { options: { headless: false } }, { options: { reviewedBy: 'person' } }, { options: { jobSourceName: 'uploaded.zip' } },
    { publication: () => new Response(null, { status: 503 }) }, { publication: () => Response.json({ events: [] }) },
    { publication: () => noEvents(null) }, { publication: () => noEvents(undefined) },
    ...['period', 'tranmid', 'duration', 'periodUncertainty', 'tranmidUncertainty'].map(key =>
      ({ publication: ephemeris => noEvents({ ...ephemeris, [key]: ephemeris[key] + 1e-6 }) })),
    { publication: () => Response.json({ events: [{ midpoint: last, uncertainty: .0001 }], source: 'forecast', paired: null }) }]) {
    const result = await check(input);
    assert.equal(result.step, 'stars', JSON.stringify([input, result]));
  }
  const guarded = await check({ flagged: true, candidate: { status: 'uncertain', windows: null } });
  assert.equal(guarded.bad, undefined);
  assert.match(guarded.message, /reference frame is flagged/);
  const offline = await check({ flagged: true, publication: () => noEvents(null) });
  assert.equal(offline.bad, undefined);
  assert.match(offline.message, /reference frame is flagged/);
});

test('Auto skips confirmed empty transit windows for archive observations only', async () => {
  const name = 'K2-31 b', center = Date.parse('2010-11-25T03:54:08Z'), mid = center / 86400000 + 2440587.5;
  const ephemeris = { period: 3, tranmid: mid + 1200, duration: 3.5, periodUncertainty: 4.5e-7, tranmidUncertainty: 0.00015 };
  for (const source of ['NOIRLab', 'LCO', 'ESO', 'MicroObservatory', 'Liverpool', 'uploaded']) {
    const frames = [-170, -169, -168, 169, 170, 171].map((offset, i) => ({ ...selectionReview.frames[0], path: 's' + i,
      observed_at: new Date(center + offset * 60000).toISOString() }));
    const review = { ...selectionReview, frames, excluded_frames: [] };
    const ui = selectionHarness(new Map(), { auto: true, execution: 'browser', headless: true, jobSourceName: source + '-night.zip', review,
      planetResponse: () => Response.json({ planets: [{ name }] }),
      publishedResponse: () => Response.json({ events: [], paired: null, verifiedEphemeris: ['NOIRLab', 'uploaded'].includes(source) ? ephemeris : null }),
      timingResponse: () => Response.json({ planet: null, candidates: [{ name, status: 'outside', windows: [] }],
        ephemerides: { [name]: ephemeris } }) });
    await ui.settle();
    await ui.tick(1000);
    const { decision } = ui.node('AutoReview').props;
    assert.equal(decision.bad, source === 'uploaded' ? undefined : source === 'NOIRLab' ? 'Transit between observing blocks' : 'Too little transit coverage', JSON.stringify(decision));
    ui.cleanup();
  }
});

test('Auto distinguishes a screened transit gap from uncertain timing and usable partial coverage', async () => {
  const name = 'K2-31 b', center = Date.parse('2026-12-22T10:00:00Z'), mid = center / 86400000 + 2440587.5;
  const ephemeris = { period: 1.09, tranmid: mid - 109, duration: 3, periodUncertainty: 1e-8, tranmidUncertainty: 0.00004 };
  for (const [status, keep, blocked] of [['overlap', false, true], ['uncertain', false, false], ['overlap', true, false]]) {
    const frames = Array.from({ length: 101 }, (_, i) => ({ ...selectionReview.frames[0], path: 's' + i,
      observed_at: new Date(center + (i - 50) * 180000).toISOString() }));
    const review = { ...selectionReview, frames, excluded_frames: frames.slice(11, keep ? 70 : 90).map(f => f.path) };
    const ui = selectionHarness(new Map(), { auto: true, execution: 'browser', headless: true, jobSourceName: 'MicroObservatory-night.zip', review,
      planetResponse: () => Response.json({ planets: [{ name }] }),
      timingResponse: () => Response.json({ planet: name, candidates: [{ name, status, windows: [[mid - .078, mid + .078]] }],
        ephemerides: { [name]: ephemeris } }) });
    await ui.settle();
    await ui.tick(1000);
    const { decision } = ui.node('AutoReview').props;
    assert.equal(decision.bad, blocked ? 'Too little transit coverage' : undefined, JSON.stringify(decision));
    if (!blocked) assert.equal(decision.kind, 'act', JSON.stringify(decision));
    ui.cleanup();
  }
});

test('fresh Liverpool Auto chooses the retained time midpoint only after failed RISE profiles', async () => {
  const frames = ['a', 'b', 'c', 'd', 'e', 'f'].map((path, i) => ({
    ...selectionReview.frames[0], path, name: path, width: 513, height: 513,
    observed_at: new Date(Date.UTC(2010, 5, 19, 20, [0, 1, 2, 3, 55, 101][i])).toISOString(),
    screening: { rise_screening: 1, ...(i === 0 ? { rise_warning: 'No stellar profiles', star_warning: 'No stellar profiles' } : {}) },
  }));
  const review = { ...selectionReview, telescope: 'Liverpool Telescope', frames };
  const jobSourceName = 'Liverpool-GJ436.zip';
  for (const [options, expected] of [
    [{}, 'e'],
    [{ jobSourceName: 'other.zip' }, 'b'],
    [{ review: { ...review, frames: [{ ...frames[0], screening: { star_warning: 'Clouds' } }, ...frames.slice(1)] } }, 'b'],
    [{ review: { ...review, frames: frames.map(item => item.path === 'e' ? { ...item, observed_at: null } : item) } }, 'b'],
    [{ review: { ...review, frames: frames.map(item => item.path === 'e' ? { ...item, observed_at: frames[2].observed_at } : item) } }, 'b'],
    [{ review: { ...review, frames: frames.map(item => ({ ...item, width: 512 })) } }, 'b'],
  ]) {
    const harness = selectionHarness(new Map(), { auto: true, execution: 'browser', jobSourceName, review, ...options });
    await harness.settle();
    harness.node('AutoReview').props.onStep('exclude');
    await harness.settle();
    assert.equal(harness.draft().reference, expected);
    harness.cleanup();
  }
  const manual = selectionHarness(new Map(), { jobSourceName, review });
  await manual.settle();
  manual.node('FrameReviewList').props.onExclusions(['a']);
  await manual.settle();
  assert.equal(manual.draft().reference, 'b');
  manual.cleanup();
  const saved = { ...selectionDraft, step: 'frames', index: 3, reference: 'd' };
  const draft = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(saved)]]);
  const restored = selectionHarness(draft, { auto: true, execution: 'browser', jobSourceName, review });
  await restored.settle();
  restored.node('AutoReview').props.onStep('exclude');
  await restored.settle();
  assert.equal(restored.draft().reference, 'd');
  assert.deepEqual(restored.draft().targetInputs, saved.targetInputs);
  assert.deepEqual(restored.draft().comparisons, saved.comparisons);
  restored.cleanup();
});

test('only speculative Auto solves wait for the first RISE profile', async () => {
  const frames = selectionReview.frames.map(item => ({ ...item, width: 513, height: 513 }));
  const settings = { ...selectionReview.settings, filter_name: 'Liverpool RISE OG515+KG5' };
  const preparing = { state: 'preparing', revision: 'rev', completed: 1, total: 3, frames: { a: { view: 'uploaded' } } };
  const pending = { ...preparing, first_rise_failed: true };
  const reviewed = { ...preparing, state: 'succeeded', completed: 3,
    frames: { a: { view: 'uploaded', screening: { rise_warning: 'No profiles', star_warning: 'No profiles' } } } };
  for (const [frame_preparation, overrides, expected] of [
    [{ ...preparing, completed: 0, frames: {} }, {}, false],
    [pending, {}, false],
    [reviewed, {}, false],
    [preparing, {}, true],
    [{ ...pending, state: 'failed' }, {}, true],
    [{ ...preparing, state: 'succeeded', completed: 3 }, {}, true],
    [undefined, {}, true],
    [pending, { auto: false }, true],
    [pending, { execution: 'server' }, true],
    [pending, { jobSourceName: 'other.zip' }, true],
  ]) {
    const review = { ...selectionReview, frames, settings, frame_preparation };
    const harness = selectionHarness(new Map(), { auto: true, execution: 'browser', jobSourceName: 'Liverpool-GJ436.zip',
      review, parallelSolve: true, ...overrides });
    await harness.settle();
    assert.equal(harness.node('ReferenceAids').props.autoStart, expected);
    harness.cleanup();
  }
});

test('background comparison checks leave image selection, removal and form controls usable', async () => {
  const harness = selectionHarness();
  await harness.settle();
  harness.node('ComparisonDiagnostics').props.onActivity({ message: 'Checking comparison stars across frames…', completed: 2, total: 3 });
  await harness.settle();
  assert.equal(harness.nodes().find(node => node.props.onClickCapture).props['aria-busy'], false);
  const progress = harness.nodes().find(node => node.props.role === 'progressbar');
  assert.equal(progress.props['aria-label'], 'Comparison-star check');
  assert.equal(progress.props['aria-valuenow'], 66);
  for (const [name, key] of [['onClickCapture'], ['onChangeCapture'], ['onKeyDownCapture', 'Enter']]) {
    assert.deepEqual(harness.capture(name, key), { prevented: false, stopped: false });
  }
  harness.node('FitsFrameViewer').props.onSelectPixel([8, 1]); await harness.settle();
  harness.node('FitsFrameViewer').props.onSelectPixel([1, 8]); await harness.settle();
  assert.deepEqual(harness.draft().comparisons, [...selectionDraft.comparisons, [8, 1], [1, 8]]);
  assert.equal(harness.button('Remove comparison star C1').props.disabled, false);
  harness.button('Remove comparison star C1').props.onClick(); await harness.settle();
  assert.deepEqual(harness.draft().comparisons, [[6, 7], [8, 1], [1, 8]]);
  harness.node('ComparisonDiagnostics').props.onActivity(null); await harness.settle();
  assert.equal(harness.nodes().some(node => node.props.role === 'progressbar'), false);
  assert.notEqual(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
  harness.cleanup();
});

test('calibration and plate solving keep selection locked until the reference is ready', async () => {
  const harness = selectionHarness();
  await harness.settle();
  harness.node('ComparisonDiagnostics').props.onActivity({ message: 'Checking comparison stars across frames…', completed: 1, total: 3 });
  for (const message of ['Calibrating reference frame…', 'Plate solving reference frame…']) {
    harness.node('ReferenceAids').props.onActivity({ message }); await harness.settle();
    assert.equal(harness.nodes().find(node => node.props.onClickCapture).props['aria-busy'], true);
    assert.equal(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
    assert.equal(harness.nodes().find(node => node.props.role === 'progressbar'), undefined);
    for (const [name, key] of [['onClickCapture'], ['onChangeCapture'], ['onKeyDownCapture', 'Enter']]) {
      assert.deepEqual(harness.capture(name, key), { prevented: true, stopped: true });
    }
    assert.deepEqual(harness.capture('onKeyDownCapture', 'Tab'), { prevented: false, stopped: false });
    harness.node('ReferenceAids').props.onActivity(null); await harness.settle();
    assert.equal(harness.nodes().find(node => node.props.onClickCapture).props['aria-busy'], false);
    assert.notEqual(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
    assert.equal(harness.nodes().find(node => node.props.role === 'progressbar').props['aria-label'], 'Comparison-star check');
  }
  harness.cleanup();
});

test('post-solve catalog and suggestion activity leaves manual selection and repeat actions usable', async () => {
  const harness = selectionHarness();
  await harness.settle();
  for (const message of ['Looking up target and catalog stars…', 'Checking comparison stars…']) {
    harness.node('ReferenceAids').props.onActivity({ message, blocking: false });
    await harness.settle();
    assert.equal(harness.nodes().find(node => node.props.onClickCapture).props['aria-busy'], false);
    assert.notEqual(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
    assert.match(JSON.stringify(harness.nodes().find(node => node.props.role === 'status')), new RegExp(message));
    for (const [name, key] of [['onClickCapture'], ['onChangeCapture'], ['onKeyDownCapture', 'Enter']]) {
      assert.deepEqual(harness.capture(name, key), { prevented: false, stopped: false });
    }
  }
  harness.node('FitsFrameViewer').props.onSelectPixel([8, 1]);
  await harness.settle();
  assert.deepEqual(harness.draft().comparisons, [...selectionDraft.comparisons, [8, 1]]);
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  const start = harness.nodes().find(node => node.type === 'button' && JSON.stringify(node.props.children).includes('Start EXOTIC'));
  assert.equal(start.props.disabled, false);
  await start.props.onClick();
  assert.equal(harness.starts.length, 1);
  assert.deepEqual(harness.starts[0].comparisons, [...selectionDraft.comparisons, [8, 1]]);
  harness.cleanup();
});

test('frame and star review do not mount the result geometry visualizer', async () => {
  const harness = selectionHarness();
  await harness.settle();
  assert.equal(harness.node('TransitVisualizer'), undefined);
  for (const message of ['Loading reference frame…', 'Calibrating reference frame…', 'Checking comparison stars…']) {
    harness.node('ReferenceAids').props.onActivity({ message });
    await harness.settle();
    assert.equal(harness.node('TransitVisualizer'), undefined);
  }
  harness.node('ReferenceAids').props.onActivity(null);
  await harness.settle();
  harness.button('1. Exclude frames').props.onClick();
  await harness.settle();
  assert.equal(harness.node('TransitVisualizer'), undefined);
  harness.cleanup();
});

test('review navigation skips exclusions on reload and shares retained indices with playback while allowing explicit inspection', async () => {
  const review = {...selectionReview, excluded_frames:['b']};
  const saved = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({...selectionDraft, step:'frames', index:1})]]);
  const harness = selectionHarness(saved, {review});
  await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.frameIndex, 2, 'An excluded draft frame is not reopened automatically');
  assert.deepEqual(plain(harness.node('FramePlayback').props.frameIndices), [0,2]);
  harness.button('Previous frame').props.onClick(); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.frameIndex, 0);
  harness.button('Next frame').props.onClick(); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.frameIndex, 2);
  harness.node('FrameReviewList').props.onFrame(1); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.excluded, true);
  assert.deepEqual(plain(harness.node('FramePlayback').props.frameIndices), [0,2]);
  harness.button('Next frame').props.onClick(); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.frameIndex, 2);
  harness.node('FrameReviewList').props.onExclusions([]); await harness.settle();
  assert.deepEqual(plain(harness.node('FramePlayback').props.frameIndices), [0,1,2]);
  harness.cleanup();
});

test('frame playback displays preloaded previews and manual navigation, filtering and exclusions pause it', async () => {
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]));
  await harness.settle();
  let playback = harness.node('FramePlayback').props;
  assert.equal(playback.index, 0); assert.equal(playback.ready, true);
  const preview = await playback.loadFrame(1);
  playback.onAdvance(1, preview); await harness.settle();
  assert.strictEqual(harness.node('FitsFrameViewer').props.preview, preview);
  assert.equal(harness.node('FramePlayback').props.pauseKey, playback.pauseKey);
  assert.deepEqual(harness.draft().comparisons, selectionDraft.comparisons);
  harness.node('FramePlayback').props.onFrame(0); await harness.settle();
  assert.equal(harness.node('FramePlayback').props.index, 0);
  assert.notEqual(harness.node('FramePlayback').props.pauseKey, playback.pauseKey);
  playback = harness.node('FramePlayback').props;
  harness.node('FrameReviewList').props.onFilter('flagged'); await harness.settle();
  assert.notEqual(harness.node('FramePlayback').props.pauseKey, playback.pauseKey);
  playback = harness.node('FramePlayback').props;
  harness.node('FrameReviewList').props.onExclusions(['c']); await harness.settle();
  assert.notEqual(harness.node('FramePlayback').props.pauseKey, playback.pauseKey);
  harness.cleanup();
});

test('manual seeking remains available before the first preview and ignores a late preview from an earlier seek', async () => {
  const pending = new Map();
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), {
    frameResponse: index => new Promise(resolve => pending.set(index, resolve)),
  });
  await harness.settle();
  assert.equal(harness.node('FitsFrameViewer'), undefined);
  assert.equal(harness.node('FramePlayback').props.ready, false);
  assert.equal(harness.node('FramePlayback').props.disabled, false);
  harness.node('FramePlayback').props.onFrame(2); await harness.settle();
  assert.equal(harness.node('FramePlayback').props.index, 2);
  assert.equal(harness.node('FramePlayback').props.disabled, false);
  const response = index => Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev',
    width: 10, height: 10, calibration: { available: false }, pixels: { data: 'pixels' } });
  pending.get(2)(response(2)); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.file, 'c');
  pending.get(0)(response(0)); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.file, 'c');
  assert.equal(harness.node('FramePlayback').props.ready, true);
  harness.cleanup();
});

test('seeking keeps the viewer mounted through loading, failed requests and dimension changes without exposing old star markers', async () => {
  let finish;
  const response = index => Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev',
    width: index === 2 ? 20 : 10, height: index === 2 ? 5 : 10, calibration: { available: false }, pixels: { data: 'pixels' } });
  const harness = selectionHarness(undefined, { frameResponse: index => index === 2 ? new Promise(resolve => { finish = resolve; }) : response(index) });
  await harness.settle();
  const original = harness.node('FitsFrameViewer').props.preview;
  harness.node('FitsFrameViewer').props.onFrame(2); await harness.settle();
  let viewer = harness.node('FitsFrameViewer').props;
  assert.strictEqual(viewer.preview, original);
  assert.equal(viewer.loading, true);
  assert.equal(viewer.viewportAspectRatio, 1);
  assert.deepEqual(plain(viewer.markers), []);
  assert.equal(viewer.onSelectPixel, undefined);
  finish(Response.json({ error: 'Frame unavailable' }, { status: 503 })); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.loading, true);
  await harness.tick(350);
  finish(Response.json({ error: 'Frame unavailable' }, { status: 503 })); await harness.settle();
  viewer = harness.node('FitsFrameViewer').props;
  assert.strictEqual(viewer.preview, original);
  assert.equal(viewer.loading, false);
  assert.match(viewer.loadError, /Frame unavailable/);
  viewer.onFrame(2); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.loading, true);
  finish(response(2)); await harness.settle();
  viewer = harness.node('FitsFrameViewer').props;
  assert.equal(viewer.preview.file, 'c');
  assert.equal(viewer.preview.width / viewer.preview.height, 4);
  assert.equal(viewer.viewportAspectRatio, 1);
  assert.equal(viewer.loading, false);
  assert.equal(viewer.loadError, '');
  harness.cleanup();
});

test('unreadable frames preserve the viewer and timeline layout during manual seeking and playback', async () => {
  const review = { ...selectionReview, frames: selectionReview.frames.map((frame, i) => i === 2 ? { ...frame, error: 'Unreadable FITS frame' } : frame) };
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), { review });
  await harness.settle();
  for (const navigate of [() => harness.node('FramePlayback').props.onFrame(2), () => harness.node('FramePlayback').props.onAdvance(2, null)]) {
    const original = harness.node('FitsFrameViewer').props.preview;
    navigate(); await harness.settle();
    const viewer = harness.node('FitsFrameViewer').props;
    assert.strictEqual(viewer.preview, original);
    assert.equal(viewer.loadError, 'Unreadable FITS frame');
    assert.equal(viewer.loading, false);
    assert.equal(harness.node('FramePlayback').props.ready, false);
    assert.equal(harness.node('FramePlayback').props.index, 2);
    harness.node('FramePlayback').props.onFrame(0); await harness.settle();
  }
  harness.cleanup();
});

test('calibrated frame review keeps uploaded and reduction views separate, preserves navigation and shares the selected reference', async () => {
  const calibration = { engine: 'CCDProc', available: true, applied: ['bias', 'dark', 'flat'], full_calibration: true,
    counts: { bias: 1, dark: 1, flat: 1 }, warnings: [], display_only: true, cache_key: 'prepared' };
  const preparation = { state: 'succeeded', revision: 'rev', completed: 3, total: 3,
    frames: Object.fromEntries(selectionReview.frames.map(frame => [frame.path, { view: 'calibrated', calibration, warning: null,
      screening: { pixel_basis: 'calibrated', background_adu: 100, background_noise_adu: 2, background_group_count: 3, background_deviation: null, sequence_warning: null } }])) };
  const review = { ...selectionReview, frame_preparation: preparation };
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), {
    review, frameResponse: (index, view) => Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev', width: 10, height: 10,
      calibration, preview_view: view, pixels: { data: `${view}-pixels` } }),
  });
  await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.pixels.data, 'calibrated-pixels');
  assert.equal(harness.node('FrameReviewList').props.checksPending, false);
  assert.equal(harness.node('FramePlayback').props.disabled, false);
  assert.equal(harness.capture('onChangeCapture').prevented, false);
  const changeView = view => harness.nodes().find(node => node.props['aria-label'] === 'Frame pixel view').props.onChange({ target: { value: view } });
  const prepared = harness.node('FitsFrameViewer').props.preview;
  changeView('uploaded'); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.pixels.data, 'uploaded-pixels');
  assert.equal(harness.node('FrameReviewList').props.frames[0].screening.pixel_basis, 'calibrated');
  changeView('calibrated'); await harness.settle();
  assert.strictEqual(harness.node('FitsFrameViewer').props.preview, prepared);
  assert.equal(harness.requests.filter(url => url.includes('/frames/0?') && url.includes('view=calibrated')).length, 1);
  harness.button('Continue to star selection').props.onClick(); await harness.settle();
  assert.strictEqual(harness.node('ReferenceAids').props.preparedPreview, prepared);
  assert.deepEqual(harness.draft().comparisons, selectionDraft.comparisons);
  harness.cleanup();
});

test('late frame warnings stay in frame review without repeating its prompt or blocking confirmed star selection', async () => {
  const frames = Array.from({ length: 720 }, (_, index) => selectionReview.frames[index]
    ?? { ...selectionReview.frames[0], path: `frame-${index}`, name: `${index}.fits` });
  const calibration = { available: true, applied: ['bias'], cache_key: 'prepared', warnings: [] };
  const preparation = { state: 'preparing', revision: 'rev', completed: 112, total: 720,
    message: 'Preparing frames 112 / 720…',
    frames: Object.fromEntries(frames.slice(0, 112).map(frame => [frame.path, { view: 'calibrated', calibration, warning: null }])) };
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), {
    review: { ...selectionReview, frames, frame_preparation: preparation },
    frameResponse: index => Response.json({ index, file: frames[index].path, frame_review_revision: 'rev', width: 10, height: 10,
      calibration, preview_view: 'calibrated', pixels: { data: 'pixels' } }),
  });
  await harness.settle();
  assert.equal(harness.node('FrameReviewList').props.checksPending, true);
  assert.equal(harness.button('Continue to star selection').props.disabled, false);
  harness.button('Continue to star selection').props.onClick(); await harness.settle();
  assert.equal(harness.draft().step, 'stars');
  assert.equal(typeof harness.node('FitsFrameViewer').props.onSelectPixel, 'function');
  assert.ok(harness.node('ReferenceAids'));
  assert.equal(harness.nodes().some(node => node.props.role === 'progressbar'), false, 'Bulk preparation stays in the frame review tab');
  harness.node('ComparisonDiagnostics').props.onActivity({ message: 'Checking comparison stars across frames…', completed: 12, total: 720 });
  harness.node('ReferenceAids').props.onActivity({ message: 'Plate solving reference frame…', blocking: true });
  await harness.settle();
  let progress = harness.nodes().find(node => node.props.role === 'progressbar');
  assert.equal(progress, undefined, 'The frame or comparison count must not be reused for a plate solve');
  assert.equal(harness.node('FitsFrameViewer').props.onSelectPixel, undefined);
  harness.node('ReferenceAids').props.onActivity(null); await harness.settle();
  progress = harness.nodes().find(node => node.props.role === 'progressbar');
  assert.equal(progress.props['aria-label'], 'Comparison-star check');
  harness.node('ComparisonDiagnostics').props.onActivity(null); await harness.settle();
  assert.equal(harness.nodes().some(node => node.props.role === 'progressbar'), false);
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  assert.equal(harness.button('Start EXOTIC').props.disabled, false, 'Optional preparation does not gate EXOTIC');
  preparation.state = 'succeeded'; preparation.completed = 720;
  preparation.frames = Object.fromEntries(frames.map(frame => [frame.path, { view: 'calibrated', calibration, warning: null }]));
  preparation.frames.b.warning = 'Unusually bright background';
  await harness.tick(1000);
  assert.equal(harness.button('Start EXOTIC').props.disabled, false, 'Late advisory warnings must not repeat completed frame review');
  assert.equal(harness.button('Review frame warnings'), undefined);
  assert.equal(harness.node('FrameReviewConfirmation'), undefined);
  assert.equal(harness.draft().step, 'stars');
  harness.button('Start EXOTIC').props.onClick(); await harness.settle();
  assert.equal(harness.starts.length, 1);
  assert.equal(harness.node('FrameReviewConfirmation'), undefined);
  harness.button('1. Exclude frames').props.onClick(); await harness.settle();
  assert.equal(harness.draft().step, 'frames');
  assert.equal(harness.node('FrameReviewList').props.frames.find(frame => frame.path === 'b').warning, 'Unusually bright background');
  assert.equal(harness.draft().targetInputs.join(','), selectionDraft.targetInputs.join(','));
  assert.deepEqual(harness.draft().comparisons, selectionDraft.comparisons);
  harness.button('Continue to star selection').props.onClick(); await harness.settle();
  assert.equal(harness.node('FrameReviewConfirmation').props.count, 1, 'Advisory warnings remain available in frame review');
  harness.cleanup();
});

test('EXOTIC starts with confirmed stars while optional frame preparation is still running', async () => {
  const preparation = { state: 'preparing', revision: 'rev', completed: 1, total: 3, frames: {} };
  const harness = selectionHarness(undefined, { review: { ...selectionReview, frame_preparation: preparation } });
  await harness.settle();
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  assert.equal(harness.button('Start EXOTIC').props.disabled, false);
  await harness.button('Start EXOTIC').props.onClick(); await harness.settle();
  assert.equal(harness.starts.length, 1);
  assert.deepEqual(harness.starts[0].comparisons, selectionDraft.comparisons);
  harness.cleanup();
});

test('known frame errors still block advancing while frame preparation is in progress', async () => {
  const frames = selectionReview.frames.map((frame, index) => index === 1 ? { ...frame, error: 'Unreadable FITS image' } : frame);
  const preparation = { state: 'preparing', revision: 'rev', completed: 1, total: 3,
    frames: { a: { view: 'uploaded', calibration: { available: false } } } };
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), {
    review: { ...selectionReview, frames, frame_preparation: preparation },
  });
  await harness.settle();
  assert.equal(harness.button('Continue to star selection').props.disabled, true);
  harness.button('Continue to star selection').props.onClick(); await harness.settle();
  assert.equal(harness.draft().step, 'frames');
  assert.equal(harness.starts.length, 0);
  harness.cleanup();
});

test('a saved reduction-image choice cannot request calibration when this ZIP has none', async () => {
  const preparation = { state: 'preparing', revision: 'rev', completed: 0, total: 3, frames: {} };
  const review = { ...selectionReview, frame_preparation: preparation, on_demand_calibration: true,
    calibration_review: { counts: { biases: 0, darks: 0, flats: 0 }, skipped: [] } };
  const draft = { ...selectionDraft, step: 'frames', frameView: 'calibrated' };
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]), { review });
  await harness.settle();
  const selector = harness.nodes().find(node => node.props['aria-label'] === 'Frame pixel view');
  assert.equal(harness.node('FramePlayback').props.preloadable, undefined, 'Uploaded pixels are available before preparation');
  assert.equal(selector.props.value, 'uploaded');
  assert.equal(selector.props.disabled, true);
  assert.deepEqual(harness.nodes().filter(node => node.type === 'option' && node.props.value === 'calibrated'), []);
  assert.ok(harness.requests.some(url => url.includes('/frames/0?view=uploaded')));
  assert.equal(harness.requests.some(url => url.includes('view=calibrated')), false);
  harness.cleanup();
});

test('buffered previews render immediately, cold scrubs coalesce, and zoomed detail never replaces a newer selection', async () => {
  const pendingFull = new Map();
  const payload = (index, resolution) => ({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev',
    width: resolution === 'preview' ? 2 : 10, height: resolution === 'preview' ? 2 : 10,
    ...(resolution === 'preview' ? {resolution:'preview', sample_stride:5, source_width:10, source_height:10} : {}),
    calibration: {available:false}, pixels:{data:resolution} });
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({...selectionDraft,step:'frames'})]]), {
    frameResponse: (index, view, resolution) => resolution === 'full' ? new Promise(resolve => pendingFull.set(index, resolve)) : Response.json(payload(index, resolution)),
  });
  await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.resolution, 'preview');
  await harness.node('FramePlayback').props.loadFrame(1);
  harness.node('FramePlayback').props.onFrame(1); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.file, 'b');
  assert.equal(harness.node('FitsFrameViewer').props.loading, false);
  assert.equal(harness.requests.filter(url => url.includes('/frames/1?')).length, 1);
  await harness.tick(5000); assert.deepEqual([...pendingFull.keys()], [0], 'Only the selected reference preloads at full resolution');
  const viewer = harness.node('FitsFrameViewer').props;
  viewer.onDisplayChange({ ...viewer.display, zoom: 2 }); await harness.settle();
  assert.equal(pendingFull.has(1), true, 'Zoom immediately requests detail for the displayed image');
  harness.node('FramePlayback').props.onFrame(2); await harness.settle();
  await harness.tick(59);
  assert.equal(harness.requests.some(url => url.includes('/frames/2?')), false);
  harness.node('FramePlayback').props.onFrame(0); await harness.settle();
  await harness.tick(60);
  assert.equal(harness.requests.some(url => url.includes('/frames/2?')), false, 'A crossed cold frame is never fetched');
  pendingFull.get(1)(Response.json(payload(1,'full'))); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.file, 'a');
  await harness.tick(690); assert.equal(pendingFull.has(0), true);
  pendingFull.get(0)(Response.json(payload(0,'full'))); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.resolution, undefined);
  assert.equal(harness.node('FitsFrameViewer').props.preview.width, 10);
  harness.cleanup();
});

test('review preloads the exact reference and finder chart, and reuses the frame when star selection opens', async () => {
  for (const execution of ['browser', 'server']) {
    const h = selectionHarness(new Map(), { execution, jobSourceName:'MicroObservatory-Test.zip',
      frameResponse: index => Response.json({index, file:selectionReview.frames[index].path, frame_review_revision:'rev',
        width:10, height:10, calibration:{available:false}, pixels:{data:'pixels'}, chart_orientation: index === 0 ? '-1,0,0,1' : null}) });
    await h.settle();
    assert.equal(h.node('FinderChart').props.active, true);
    const early = h.node('ReferenceAids').props;
    assert.equal(early.preparingDuringReview, true);
    assert.equal(early.reference.reference_file, 'b');
    assert.equal(early.autoStart, true);
    assert.equal(early.onApplyTarget, undefined);
    early.onActivity({message:'Plate solving reference frame…', blocking:true});
    early.onSolution({state:'succeeded', planet_name:early.planetName, reference_file:'b', frame_review_revision:'rev', chart_orientation:'0,-1,1,0'});
    await h.settle();
    assert.equal(h.node('FitsFrameViewer').props.preview.file, 'a');
    assert.equal(h.node('FinderChart').props.orientation, '-1,0,0,1');
    h.button('Continue to star selection').props.onClick(); await h.settle();
    assert.equal(h.node('ReferenceAids').props.preparingDuringReview, false);
    assert.equal(h.node('FitsFrameViewer').props.preview.file, 'b');
    assert.equal(h.node('FinderChart').props.orientation, '0,-1,1,0');
    assert.equal(h.requests.filter(url => url.includes('/frames/1?') && url.includes('resolution=full')).length, 1);
    h.cleanup();
  }
});

test('compact pixels cannot enable star picking or become a scientific reference preview', async () => {
  let full;
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({...selectionDraft,step:'frames'})]]), {
    frameResponse: (index, view, resolution) => resolution === 'preview'
      ? Response.json({index,file:selectionReview.frames[index].path,frame_review_revision:'rev',resolution:'preview',width:2,height:2,
          source_width:10,source_height:10,sample_stride:5,calibration:{available:false},pixels:{data:'compact'}})
      : new Promise(resolve => { full = resolve; }),
  });
  await harness.settle();
  harness.button('Continue to star selection').props.onClick(); await harness.settle();
  let viewer = harness.node('FitsFrameViewer').props;
  assert.equal(viewer.loading, true); assert.equal(viewer.onSelectPixel, undefined);
  assert.equal(harness.node('ReferenceAids'), undefined);
  full(Response.json({index:0,file:'a',frame_review_revision:'rev',width:10,height:10,calibration:{available:false},pixels:{data:'full'}}));
  await harness.settle();
  viewer = harness.node('FitsFrameViewer').props;
  assert.equal(viewer.loading, false); assert.equal(typeof viewer.onSelectPixel, 'function');
  assert.equal(viewer.preview.pixels.data, 'full');
  assert.equal(harness.requests.filter(url => url.includes('resolution=full')).length, 1);
  harness.cleanup();
});

test('the first switch to star selection retries a temporary full-image server failure without switching tabs', async () => {
  let fullAttempts = 0;
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), {
    frameResponse: (index, view, resolution) => {
      if (resolution === 'full' && ++fullAttempts === 1) return new Response('<html>Bad gateway</html>', { status: 502 });
      return Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev',
        width: 10, height: 10, ...(resolution === 'preview' ? { resolution: 'preview' } : {}), calibration: { available: false }, pixels: { data: resolution } });
    },
  });
  await harness.settle();
  harness.button('Continue to star selection').props.onClick(); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.loading, true);
  assert.equal(harness.node('FitsFrameViewer').props.loadError, '');
  await harness.tick(350);
  assert.equal(fullAttempts, 2);
  assert.equal(harness.node('FitsFrameViewer').props.loading, false);
  assert.equal(harness.node('FitsFrameViewer').props.loadError, '');
  assert.equal(harness.node('FitsFrameViewer').props.preview.pixels.data, 'full');
  assert.ok(harness.node('ReferenceAids'));
  harness.cleanup();
});

test('persistent image failures stop retrying and can be retried directly in star selection', async () => {
  let fail = true, attempts = 0;
  const harness = selectionHarness(new Map(), {
    frameResponse: (index, view, resolution) => {
      attempts++;
      return fail ? Response.json({ error: 'Image service unavailable' }, { status: 503 })
        : Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev', width: 10, height: 10,
          ...(resolution === 'preview' ? { resolution: 'preview' } : {}), calibration: { available: false }, pixels: { data: resolution } });
    },
  });
  await harness.settle(); await harness.tick(350);
  assert.equal(attempts, 2);
  assert.ok(harness.button('Retry loading frame'));
  fail = false;
  harness.button('Retry loading frame').props.onClick(); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.loadError, '');
  assert.equal(harness.node('FitsFrameViewer').props.loading, false);
  harness.cleanup();
});

test('switching pixel views covers the old image until the requested calibration is ready', async () => {
  const calibration = {available:true, applied:['bias'], cache_key:'prepared', warnings:[]};
  const preparation = {state:'succeeded',revision:'rev',frames:Object.fromEntries(selectionReview.frames.map(frame => [frame.path,{view:'calibrated',calibration}]))};
  let finishUploaded;
  const harness = selectionHarness(new Map([[reviewDraftKey('job','rev'),JSON.stringify({...selectionDraft,step:'frames'})]]), {
    review:{...selectionReview,frame_preparation:preparation},
    frameResponse:(index,view) => view === 'uploaded' ? new Promise(resolve => {finishUploaded=resolve;})
      : Response.json({index,file:selectionReview.frames[index].path,frame_review_revision:'rev',width:10,height:10,preview_view:'calibrated',calibration,pixels:{data:'calibrated'}}),
  });
  await harness.settle();
  const changeView = view => harness.nodes().find(node=>node.props['aria-label']==='Frame pixel view').props.onChange({target:{value:view}});
  changeView('uploaded'); await harness.settle();
  let viewer = harness.node('FitsFrameViewer').props;
  assert.equal(viewer.loading,true);
  assert.equal(viewer.preserveWhileLoading,false,'The old pixel view cannot remain visible under the new view label');
  finishUploaded(Response.json({index:0,file:'a',frame_review_revision:'rev',width:10,height:10,calibration,pixels:{data:'uploaded'}}));
  await harness.settle();
  viewer=harness.node('FitsFrameViewer').props;
  assert.equal(viewer.loading,false); assert.equal(viewer.preview.pixels.data,'uploaded');
  changeView('calibrated'); await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.pixels.data,'calibrated');
  harness.cleanup();
});

test('playback returning to a full image never flashes its compact preview', async () => {
  let finishFull;
  const harness = selectionHarness(new Map([[reviewDraftKey('job','rev'),JSON.stringify({...selectionDraft,step:'frames'})]]), {
    frameResponse:(index,view,resolution) => resolution === 'full' ? new Promise(resolve => {finishFull=resolve;})
      : Response.json({index,file:selectionReview.frames[index].path,frame_review_revision:'rev',resolution:'preview',width:2,height:2,
          sample_method:'mean',sample_stride:5,source_width:10,source_height:10,calibration:{available:false},pixels:{data:'compact'}}),
  });
  await harness.settle();
  const compact = harness.node('FitsFrameViewer').props.preview;
  const viewer = harness.node('FitsFrameViewer').props;
  viewer.onDisplayChange({ ...viewer.display, zoom: 2 }); await harness.settle();
  await harness.tick(750);
  finishFull(Response.json({index:0,file:'a',frame_review_revision:'rev',width:10,height:10,calibration:{available:false},pixels:{data:'full'}}));
  await harness.settle();
  const full = harness.node('FitsFrameViewer').props.preview;
  const next = await harness.node('FramePlayback').props.loadFrame(1);
  harness.node('FramePlayback').props.onAdvance(1,next); await harness.settle();
  harness.node('FramePlayback').props.onAdvance(0,compact);
  harness.renderBeforeEffects();
  assert.strictEqual(harness.node('FitsFrameViewer').props.preview,full,'The first render must already use full detail');
  await harness.settle();
  assert.strictEqual(harness.node('FitsFrameViewer').props.preview,full);
  harness.cleanup();
});

test('toggling the preview stays in the active frame filter and pauses playback', async () => {
  for (const [filter, excluded, nextExcluded, expected] of [
    ['selected', [], ['a'], 1],
    ['flagged', [], ['a'], 0],
    ['excluded', ['a', 'c'], ['c'], 2],
  ]) {
    const review = { ...selectionReview, excluded_frames: excluded,
      frames: selectionReview.frames.map(item => ({ ...item, warning: item.path === 'b' ? null : 'Check this frame' })) };
    const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]), { review });
    await harness.settle();
    harness.node('FrameReviewList').props.onFilter(filter); await harness.settle();
    harness.node('FrameReviewList').props.onFrame(0); await harness.settle();
    const pauseKey = harness.node('FramePlayback').props.pauseKey;
    harness.node('FrameReviewList').props.onExclusions(nextExcluded); await harness.settle();
    assert.equal(harness.node('FrameReviewList').props.index, expected, filter);
    assert.notEqual(harness.node('FramePlayback').props.pauseKey, pauseKey);
    harness.cleanup();
  }
});

test('verified target guides render on the FITS frame while comparison catalogs are pending, unavailable or partial', async () => {
  for (const catalog_state of ['pending', 'unavailable', 'partial']) {
    const draft = { ...selectionDraft, targetInputs: ['', ''] };
    const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify(draft)]]));
    await harness.settle();
    const aids = harness.node('ReferenceAids').props;
    const reference = aids.reference;
    aids.onSolution({ state: 'succeeded', planet_name: selectionReview.settings.planet_name,
      reference_file: reference.reference_file, frame_review_revision: reference.frame_review_revision,
      width: reference.width, height: reference.height, calibrated: false, catalog_state,
      markers: [{ kind: 'catalog-target', label: 'Target', pixel: [2.2, 3.1] }] });
    aids.onActivity({ message: 'Loading comparison stars…', blocking: false });
    await harness.settle();
    const viewer = harness.node('FitsFrameViewer').props;
    assert.ok(viewer.markers.some(marker => marker.kind === 'catalog-target' && marker.label === 'Target'));
    assert.equal(typeof viewer.onSelectPixel, 'function');
    assert.equal(harness.node('ReferenceAids').props.visibleGuideCount, 1);
    harness.node('ReferenceAids').props.onApplyTarget([2, 3]);
    await harness.settle();
    const targets = harness.node('FitsFrameViewer').props.markers.filter(marker => ['target', 'catalog-target'].includes(marker.kind));
    assert.deepEqual(plain(targets), [{ pixel: [2, 3], label: 'Target', kind: 'target' }]);
    assert.equal(harness.node('ReferenceAids').props.visibleGuideCount, 0);
    harness.cleanup();
  }
});

test('a distinct catalog target remains visible when the selected target differs', async () => {
  const harness = selectionHarness();
  await harness.settle();
  const aids = harness.node('ReferenceAids').props;
  aids.onSolution({ state: 'succeeded', planet_name: selectionReview.settings.planet_name,
    ...aids.reference, calibrated: false, catalog_state: 'ready',
    markers: [{ kind: 'catalog-target', label: 'Target', pixel: [9, 9] }] });
  await harness.settle();
  const targets = harness.node('FitsFrameViewer').props.markers.filter(marker => ['target', 'catalog-target'].includes(marker.kind));
  assert.deepEqual(plain(targets), [
    { pixel: [2, 3], label: 'Target', kind: 'target' },
    { pixel: [9, 9], label: 'Target', kind: 'catalog-target' },
  ]);
  assert.equal(harness.node('ReferenceAids').props.visibleGuideCount, 1);
  harness.cleanup();
});

test('numeric NASA designations can start a reduction without adding a planet b suffix', async () => {
  const fixture = JSON.parse(readFileSync(new URL('../services/worker/tests/fixtures/candidate-parameters.json', import.meta.url)));
  const parameters = importPlanetParameters({ ...fixture, 'Planet Name': 'TOI-836.01' }, 'TOI-836.01');
  const settings = { ...selectionReview.settings, planet_name: 'TOI-836.01', planetary_parameters: parameters };
  const review = { ...selectionReview, settings };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings })]]);
  const harness = selectionHarness(values, { review });
  await harness.settle();
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  await harness.button('Start EXOTIC').props.onClick();
  assert.equal(harness.starts.length, 1);
  assert.equal(harness.starts[0].planet_name, 'TOI-836.01');
  assert.deepEqual(harness.starts[0].planetary_parameters, parameters);
  harness.cleanup();
});

test('a candidate needs complete fit parameters before Run and retains imported parameters on reload', async () => {
  const fixture = JSON.parse(readFileSync(new URL('../services/worker/tests/fixtures/candidate-parameters.json', import.meta.url)));
  const settings = { ...selectionReview.settings, planet_name: fixture['Planet Name'] };
  const review = { ...selectionReview, settings };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings })]]);
  const harness = selectionHarness(values, { review });
  await harness.settle();
  await harness.button('Start EXOTIC').props.onClick();
  let tree = await harness.settle();
  assert.equal(harness.starts.length, 0);
  assert.match(JSON.stringify(tree), /Insufficient candidate information/);
  const parameters = importPlanetParameters(fixture, settings.planet_name);
  harness.node('CandidateParameters').props.onChange(parameters);
  await harness.settle();
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  await harness.button('Start EXOTIC').props.onClick();
  assert.equal(harness.starts.length, 1);
  assert.deepEqual(harness.starts[0].planetary_parameters, parameters);
  harness.cleanup();
  const reopened = selectionHarness(values, { review });
  await reopened.settle();
  assert.deepEqual(plain(reopened.node('CandidateParameters').props.value), parameters);
  reopened.nodes().find(node => node.props.id === 'observation-planet-name').props.onChange({ target: { value: 'TOI-999998.01' } });
  await reopened.settle();
  assert.equal(reopened.draft().settings.planetary_parameters, undefined);
  reopened.cleanup();
});

test('a numeric candidate alias that is confirmed adopts its verified name without requiring manual priors', async () => {
  const settings = { ...selectionReview.settings, planet_name: 'EPIC 201110617.01' };
  const review = { ...selectionReview, settings };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings })]]);
  const harness = selectionHarness(values, { review, planetResponse: () => Response.json({ planets: [
    { name: 'K2-156 b', aliases: ['EPIC 201110617.01'] },
  ] }) });
  await harness.settle(); await harness.tick(500);
  assert.equal(harness.draft().settings.planet_name, 'K2-156 b');
  assert.equal(harness.node('CandidateParameters'), undefined);
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  await harness.button('Start EXOTIC').props.onClick();
  assert.equal(harness.starts.length, 1);
  harness.cleanup();
});


test('automatic playback coalesces draft writes and keeps the displayed position on pause, page exit and unmount', async () => {
  const harness = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]));
  await harness.settle();
  const advance = async index => {
    const playback = harness.node('FramePlayback').props;
    playback.onAdvance(index, await playback.loadFrame(index)); await harness.settle();
  };
  const play = async active => { harness.node('FramePlayback').props.onPlayingChange(active); await harness.settle(); };
  await play(true); await advance(1); await advance(2);
  assert.equal(harness.draft().index, 0);
  await harness.tick(2000); assert.equal(harness.draft().index, 2);
  await advance(1); harness.pagehide(); assert.equal(harness.draft().index, 1);
  await advance(0); await play(false); assert.equal(harness.draft().index, 0);
  await play(true); await advance(1); harness.cleanup(); assert.equal(harness.draft().index, 1);
});

test('slow playback and pausing stay compact until the user zooms in', async () => {
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, step: 'frames' })]]);
  let finishFull;
  const harness = selectionHarness(values, {
    frameResponse: (index, view, resolution) => resolution === 'full' ? (index === 0
      ? Response.json({index,file:'a',frame_review_revision:'rev',width:10,height:10,calibration:{available:false},pixels:{data:'full'}})
      : new Promise(resolve => { finishFull = resolve; }))
      : Response.json({ index, file: selectionReview.frames[index].path, frame_review_revision: 'rev', resolution: 'preview',
        width: 2, height: 2, sample_stride: 5, source_width: 10, source_height: 10, calibration: { available: false }, pixels: { data: 'compact' } }),
  });
  await harness.settle();
  const playback = harness.node('FramePlayback').props;
  playback.onPlayingChange(true); await harness.settle();
  await harness.tick(5000);
  assert.equal(harness.requests.some(url => url.includes('resolution=full') && !url.includes('/frames/0?')), false);
  const next = await playback.loadFrame(1);
  playback.onAdvance(1, next); await harness.settle(); await harness.tick(5000);
  assert.equal(harness.requests.some(url => url.includes('resolution=full') && !url.includes('/frames/0?')), false);
  assert.equal(harness.node('FitsFrameViewer').props.preview.file, 'b');
  harness.node('FramePlayback').props.onPlayingChange(false); await harness.settle();
  await harness.tick(5000); assert.equal(finishFull, undefined);
  const viewer = harness.node('FitsFrameViewer').props;
  viewer.onDisplayChange({ ...viewer.display, zoom: 2 }); await harness.settle();
  assert.equal(typeof finishFull, 'function');
  finishFull(Response.json({ index: 1, file: 'b', frame_review_revision: 'rev', width: 10, height: 10, calibration: { available: false }, pixels: { data: 'full' } }));
  await harness.settle();
  assert.equal(harness.node('FitsFrameViewer').props.preview.width, 10);
  harness.cleanup();
});

test('custom filter wavelength fields include EXOTIC reference and LCO profiles for Na_D', async () => {
  const review = { ...selectionReview, settings: { ...selectionReview.settings, filter_name: 'Na_D' } };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings: review.settings })]]);
  const harness = selectionHarness(values, { review }); await harness.settle();
  const links = harness.nodes().filter(node => node.type === 'a').map(node => node.props.href);
  assert.ok(links.includes('https://github.com/rzellem/EXOTIC/blob/main/exotic/api/filters.py'));
  assert.ok(links.includes('https://lco.global/observatory/instruments/muscat/'));
  harness.cleanup();
});


test('switching execution preserves the excluded list, current excluded frame, settings and star choices across review revisions', async () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key,value) => values.set(key,value) };
  const server = { ...selectionReview, revision: 'server-revision', frames: selectionReview.frames.map(frame => ({ ...frame, path: 'archive/'+frame.path, observed_at: '2026-10-21T00:00:00' })) };
  const browser = { ...selectionReview, frames: [...server.frames].reverse().map(frame => ({ ...frame, path: frame.path.slice(8) })) };
  const draft = { ...selectionDraft, step: 'frames', reference: 'archive/a', index: 1, frameFilter: 'excluded', frameView: 'uploaded', framesReviewed: true };
  saveReviewSession('job', server, draft, ['archive/b']);
  const restored = restoreReviewSession('job', browser);
  assert.deepEqual(restored.excluded, ['b']);
  assert.deepEqual(restored.draft, { ...draft, reference:'a' });
  values.set(reviewDraftKey('job','rev'), JSON.stringify(selectionDraft));
  const harness = selectionHarness(values, { review: browser, execution: "browser" });
  await harness.settle();
  assert.equal(harness.node('FrameReviewList').props.filter, 'excluded');
  assert.equal(harness.node('FrameReviewList').props.index, 1);
  assert.equal(harness.node('FitsFrameViewer').props.excluded, true);
  assert.deepEqual(plain(harness.draft().comparisons), selectionDraft.comparisons);
  harness.cleanup();
  const remounted = selectionHarness(values, { review: { ...browser, excluded_frames: ["b"] }, execution: "browser" });
  await remounted.settle();
  assert.equal(remounted.node('FrameReviewList').props.filter, 'excluded');
  assert.equal(remounted.node('FitsFrameViewer').props.frameIndex, 1);
  remounted.cleanup();
});

test('cross-runtime restoration rejects changed frames, ambiguous extraction paths and invalid coordinates', () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key,value) => values.set(key,value) };
  const review = { ...selectionReview, frames: selectionReview.frames.map(frame => ({...frame,observed_at:'2026-10-21'})) };
  saveReviewSession('job',review,selectionDraft,['b']);
  for (const frames of [review.frames.slice(1), review.frames.map((frame,i)=>i===0?{...frame,width:20}:frame), review.frames.map((frame,i)=>i===0?{...frame,observed_at:'2026-10-22'}:frame), review.frames.map(frame=>({...frame,path:'different/'+frame.path+'/unknown'}))]) {
    assert.equal(restoreReviewSession('job',{...review,frames}),null);
  }
  saveReviewSession('job',review,{...selectionDraft,comparisons:[[100,100]]},['b']);
  assert.equal(restoreReviewSession('job',review),null);
  seedReviewSession('other',{...review,excluded_frames:['b']});
  assert.deepEqual(restoreReviewSession('other',review).excluded,['b']);
  assert.equal(restoreReviewSession('different-id',review),null);
});


test('same-runtime reload respects newly saved exclusions instead of replaying an older session',()=>{
  const values = new Map();
  globalThis.localStorage = { getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,value) };
  saveReviewSession('job',selectionReview,selectionDraft,[], 'browser');
  assert.deepEqual(restoreReviewSession('job',{...selectionReview,excluded_frames:['b']},'browser').excluded,['b']);
  assert.deepEqual(restoreReviewSession('job',{...selectionReview,excluded_frames:['b']},'server').excluded,[]);
});


test('changing archive extraction folders preserves the selected frame, stars and excluded list',()=>{
  const values=new Map();globalThis.localStorage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,value)};
  const source={...selectionReview,frames:selectionReview.frames.map(frame=>({...frame,path:'original/science/'+frame.path}))};
  const destination={...selectionReview,frames:selectionReview.frames.map(frame=>({...frame,path:'export/science/'+frame.path}))};
  saveReviewSession('different-roots',source,{...selectionDraft,reference:'original/science/a',index:1,frameFilter:'excluded'},['original/science/b'],'server');
  const restored=restoreReviewSession('different-roots',destination,'browser');
  assert.equal(restored.draft.reference,'export/science/a');assert.equal(restored.draft.index,1);
  assert.deepEqual(restored.excluded,['export/science/b']);assert.deepEqual(restored.draft.comparisons,selectionDraft.comparisons);
});

test('adding optional image scale preserves an older review through server/local handoff', () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  const review = {frames:['a','b','c'].map(path=>({path,width:100,height:100,error:null,observed_at:'2026-01-01'})),settings:{planet_name:'WASP-12 b'},excluded_frames:['b']};
  const draft = {step:'frames',frameFilter:'excluded',frameView:'uploaded',framesReviewed:true,reference:'a',index:1,
    targetInputs:['20','30'],comparisonInputs:['',''],comparisons:[[40,50]],settings:{planet_name:'WASP-12 b'}};
  saveReviewSession('job',review,draft,['b'],'server');
  const local = {...review,settings:{...review.settings,pixel_scale:1.37}};
  const restored = restoreReviewSession('job',local,'browser');
  assert.deepEqual(restored,{draft:{...draft,settings:{...draft.settings,pixel_scale:1.37}},excluded:['b']});
  saveReviewSession('job',local,restored.draft,restored.excluded,'browser');
  const back = restoreReviewSession('job',local,'server');
  assert.equal(back.draft.index,1);assert.equal(back.draft.frameFilter,'excluded');assert.equal(back.draft.settings.pixel_scale,1.37);
});

test('auto review waits for candidate values on a fresh import and after reopening a partial draft', async () => {
  const { candidateCatalogParameters } = await import('../src/lib/candidate-catalog.ts');
  const fit = await candidateCatalogParameters('TOI-406.01');
  const settings = { ...selectionReview.settings, planet_name: fit.planet };
  const review = { ...selectionReview, settings };
  for (const headless of [true, false]) {
    const saved = new Map();
    if (headless) {
      const partial = { ...fit, loaded: true, values: { 'Orbital Period (days)': 13.1757294 } };
      saved.set(reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings: { ...settings, candidate_parameter_draft: partial } }));
    }
    const ui = selectionHarness(saved, { review, auto: true, headless, execution: 'browser',
      planetResponse: () => Response.json({ planets: [{ name: fit.planet }] }) });
    await ui.settle();
    await ui.tick(500);
    const editor = ui.node('CandidateParameters').props;
    assert.ok(!editor.draft?.loaded);
    assert.equal(ui.node('AutoReview').props.decision.message, 'Checking candidate fit parameters');
    editor.onChange(fit.values, { ...fit, loaded: true });
    await ui.settle();
    assert.equal(ui.node('CandidateParameters').props.value['Orbital Period (days)'], 13.175682);
    assert.doesNotMatch(ui.node('AutoReview').props.decision.message, /candidate/i);
    ui.cleanup();
  }
});

test('auto switches an incomplete numeric draft to the matching confirmed fit without making up priors', async () => {
  const planet = 'TOI-1410.01';
  const settings = { ...selectionReview.settings, planet_name: planet };
  const review = { ...selectionReview, settings, frames: selectionReview.frames.map((frame, i) => ({
    ...frame, observed_at: new Date(Date.UTC(2026, 8, 6, 4, i)).toISOString(),
  })) };
  const data = { planet, loaded: true, values: { 'Orbital Period (days)': 1.21687 }, warnings: [],
    sources: { 'Orbital Period (days)': { label: 'NASA', column: 'pl_orbper', url: 'https://exoplanetarchive.ipac.caltech.edu/', retrieved_at: '2026-12-31T00:00:00Z' } } };
  const run = async (response, draft = data, options = {}) => {
    const saved = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings })]]);
    const ui = selectionHarness(saved, { review, execution: 'browser', auto: true, jobTarget: planet,
      planetResponse: () => Response.json({ planets: [{ name: planet, aliases: [planet] }] }),
      candidateResponse: params => {
        assert.equal(params.get('name'), planet);
        assert.equal(params.get('auto'), 'true');
        return response();
      }, ...options });
    await ui.settle();
    await ui.tick(500);
    ui.node('CandidateParameters').props.onChange(null, draft);
    await ui.settle();
    await ui.tick(600);
    return ui;
  };
  const success = () => Response.json({ ready: true, published: planet });
  const ui = await run(success);
  assert.equal(ui.node('CandidateParameters'), undefined);
  assert.ok(ui.requests.some(path => path.startsWith('/api/published-transit?')));
  assert.doesNotMatch(ui.node('AutoReview').props.decision.message, /candidate/i);
  ui.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await ui.settle();
  await ui.button('Start EXOTIC').props.onClick();
  assert.equal(ui.starts.length, 1);
  assert.equal(ui.starts[0].planet_name, planet);
  assert.equal(ui.starts[0].planetary_parameters, null);
  assert.equal(ui.starts[0].candidate_parameter_draft, undefined);
  ui.cleanup();
  for (const [response, draft, options] of [
    [() => Response.json({ ready: true, published: 'TOI-1410.02' })],
    [() => Response.json({ ready: true })],
    [() => Response.json({ ready: false, published: planet })],
    [() => Response.json({ temporary: true }, { status: 409 })],
    [success, { ...data, warnings: ['NASA classifies this object as a false positive or false alarm.'] }],
    [success, { ...data, sources: {} }],
    [success, data, { reviewedBy: 'person' }],
    [success, data, { auto: false }],
  ]) {
    const stopped = await run(response, draft, options);
    assert.ok(stopped.node('CandidateParameters'));
    assert.equal(stopped.requests.some(path => path.startsWith('/api/published-transit?')), false);
    await stopped.button('Start EXOTIC').props.onClick();
    assert.equal(stopped.starts.length, 0);
    stopped.cleanup();
  }
});

test('candidate catalog gaps and provenance survive reload while only complete priors reach the runner', async () => {
  const fixture=JSON.parse(readFileSync(new URL('../services/worker/tests/fixtures/candidate-parameters.json',import.meta.url)));
  const planet=fixture['Planet Name'];
  const source={label:'NASA TOI',url:'https://exoplanetarchive.ipac.caltech.edu/',column:'pl_orbper',retrieved_at:'2026-10-22T00:00:00Z'};
  const partial={planet,values:{'Planet Name':planet,'Orbital Period (days)':2.5},sources:{'Orbital Period (days)':source},warnings:[],loaded:true};
  const settings={...selectionReview.settings,planet_name:planet};
  const review={...selectionReview,settings};
  const values=new Map([[reviewDraftKey('job','rev'),JSON.stringify({...selectionDraft,settings})]]);
  let ui=selectionHarness(values,{review});await ui.settle();
  ui.node('CandidateParameters').props.onChange(null,partial);await ui.settle();ui.cleanup();
  ui=selectionHarness(values,{review});await ui.settle();
  assert.equal(ui.node('CandidateParameters').props.draft.values['Orbital Period (days)'],2.5);
  await ui.button('Start EXOTIC').props.onClick();await ui.settle();assert.equal(ui.starts.length,0);
  const complete={...partial,values:fixture};ui.node('CandidateParameters').props.onChange(fixture,complete);await ui.settle();await ui.tick(500);
  ui.nodes().find(node=>node.type==='input'&&node.props.type==='checkbox').props.onChange({target:{checked:true}});await ui.settle();
  await ui.button('Start EXOTIC').props.onClick();assert.equal(ui.starts.length,1);
  assert.deepEqual(plain(ui.starts[0].planetary_parameter_sources),partial.sources);
  assert.equal(ui.starts[0].candidate_parameter_draft,undefined);
  ui.cleanup();
});

test('catalog autofill cannot prevent a verified confirmed alias from selecting the normal NASA fit',async()=>{
  const fixture=JSON.parse(readFileSync(new URL('../services/worker/tests/fixtures/candidate-parameters.json',import.meta.url)));
  const planet=fixture['Planet Name'];let finish;
  const settings={...selectionReview.settings,planet_name:planet},review={...selectionReview,settings};
  const values=new Map([[reviewDraftKey('job','rev'),JSON.stringify({...selectionDraft,settings})]]);
  const ui=selectionHarness(values,{review,planetResponse:()=>new Promise(resolve=>{finish=resolve;})});await ui.settle();
  const sources={'Orbital Period (days)':{label:'NASA',url:'https://exoplanetarchive.ipac.caltech.edu/',column:'pl_orbper',retrieved_at:'2026-10-22T00:00:00Z'}};
  ui.node('CandidateParameters').props.onChange(fixture,{planet,values:fixture,sources,warnings:[],loaded:true});await ui.settle();
  await ui.button('Start EXOTIC').props.onClick();assert.match(JSON.stringify(await ui.settle()),/candidate identity check/);assert.equal(ui.starts.length,0);
  await ui.tick(500);
  finish(Response.json({planets:[{name:'WASP-12 b',aliases:[planet]}]}));await ui.settle();
  assert.equal(ui.draft().settings.planet_name,'WASP-12 b');assert.equal(ui.draft().settings.planetary_parameters,undefined);assert.equal(ui.draft().settings.candidate_parameter_draft,undefined);ui.cleanup();
});

test('a transit timing warning stays visible without requiring an extra confirmation to start EXOTIC', async () => {
  const review = { ...selectionReview, frames: selectionReview.frames.map((frame, i) => ({
    ...frame, observed_at: `2026-09-06T04:0${i}:00Z`,
  })) };
  const settings = { ...selectionDraft.settings, mid_transit: 2461200, mid_transit_uncertainty: 0.002, mid_transit_source: 'Previous forecast' };
  const values = new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...selectionDraft, settings })]]);
  const harness = selectionHarness(values, { review, timingResponse: () => Response.json({
    candidates: [], ephemerides: { 'K2-31 b': { period: 2, tranmid: 2461290 } },
  }) });
  await harness.settle();
  await harness.tick(500);
  assert.ok(harness.nodes().some(node => node.props.role === 'status' && /^No predicted mid-transit of K2-31 b/.test(node.props.children)));
  const checkboxes = harness.nodes().filter(node => node.type === 'input' && node.props.type === 'checkbox');
  assert.equal(checkboxes.length, 1);
  assert.equal(harness.button('Start EXOTIC').props.disabled, true);
  checkboxes[0].props.onChange({ target: { checked: true } });
  await harness.settle();
  assert.equal(harness.button('Start EXOTIC').props.disabled, false);
  await harness.button('Start EXOTIC').props.onClick();
  assert.equal(harness.starts.length, 1);
  assert.equal(harness.starts[0].mid_transit, undefined);
  harness.cleanup();
});

test('EXOTIC waits for the target check and requires acknowledgement of a failed reference', async () => {
  const harness = selectionHarness(undefined, { autoTargetCheck:false });
  await harness.settle();
  harness.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await harness.settle();
  const check = harness.node('ReferenceTargetCheck').props;
  assert.equal(harness.button('Start EXOTIC').props.disabled, true);
  await harness.button('Start EXOTIC').props.onClick();
  assert.equal(harness.starts.length, 0);
  const identity = targetCheckIdentity(check.jobId, check.reference, check.revision, check.target);
  check.onCheck({ identity, state:'warning', message:'Target is saturated in this reference frame. The reduction may fail.' });
  await harness.settle();
  assert.equal(harness.button('Start EXOTIC').props.disabled, true);
  const acknowledgement = harness.nodes().find(node => node.type === 'label'
    && node.props.children?.includes('Run despite this target warning.')).props.children[0];
  assert.equal(acknowledgement.props.checked, false);
  acknowledgement.props.onChange({ target:{checked:true} }); await harness.settle();
  assert.equal(harness.button('Start EXOTIC').props.disabled, false);
  await harness.button('Start EXOTIC').props.onClick();
  assert.equal(harness.starts.length, 1);
  harness.cleanup();
});

test('a stale target result cannot enable a different target and a successful check needs no warning acknowledgement', async () => {
  const h = selectionHarness(undefined, { autoTargetCheck:false });
  await h.settle();
  h.nodes().find(n=>n.type==='input'&&n.props.type==='checkbox').props.onChange({target:{checked:true}});
  await h.settle();
  const check=h.node('ReferenceTargetCheck').props;
  const identity=targetCheckIdentity(check.jobId,check.reference,check.revision,check.target);
  check.onCheck({identity:identity+'stale',state:'clear',message:'Target can be measured.'});await h.settle();
  assert.equal(h.button('Start EXOTIC').props.disabled,true);
  check.onCheck({identity,state:'clear',message:'Target can be measured.'});await h.settle();
  assert.equal(h.button('Start EXOTIC').props.disabled,false);
  assert.doesNotMatch(JSON.stringify(h.nodes()),/Run despite this target warning/);
  await h.button('Start EXOTIC').props.onClick();assert.equal(h.starts.length,1);
  assert.deepEqual(h.starts[0].target,[2,3]);
  assert.deepEqual(h.starts[0].comparisons,selectionDraft.comparisons);
  h.cleanup();
});

test('a target-check outage cannot silently permit a run without acknowledgement', async () => {
  const h=selectionHarness(undefined,{autoTargetCheck:false});await h.settle();
  h.nodes().find(n=>n.type==='input'&&n.props.type==='checkbox').props.onChange({target:{checked:true}});await h.settle();
  const check=h.node('ReferenceTargetCheck').props;
  check.onCheck({identity:targetCheckIdentity(check.jobId,check.reference,check.revision,check.target),state:'error',message:'Target check unavailable.'});await h.settle();
  assert.equal(h.button('Start EXOTIC').props.disabled,true);
  const acknowledgement=h.nodes().find(n=>n.type==='label'&&n.props.children?.includes('Run without a completed target check.')).props.children[0];
  acknowledgement.props.onChange({target:{checked:true}});await h.settle();
  await h.button('Start EXOTIC').props.onClick();assert.equal(h.starts.length,1);h.cleanup();
});

test('changing target invalidates the check and its warning acknowledgement', async () => {
  const h=selectionHarness(undefined,{autoTargetCheck:false});await h.settle();
  const confirm=()=>h.nodes().find(n=>n.type==='label'&&JSON.stringify(n.props.children).includes('Confirm the selected target')).props.children[0];
  confirm().props.onChange({target:{checked:true}});await h.settle();
  const warn=()=>{const check=h.node('ReferenceTargetCheck').props;check.onCheck({identity:targetCheckIdentity(check.jobId,check.reference,check.revision,check.target),state:'warning',message:'Target is saturated.'});};
  warn();await h.settle();
  h.nodes().find(n=>n.type==='label'&&n.props.children?.includes('Run despite this target warning.')).props.children[0].props.onChange({target:{checked:true}});
  await h.settle();assert.equal(h.button('Start EXOTIC').props.disabled,false);
  const field=h.nodes().find(n=>n.type==='fieldset'&&selectionNodes(n).some(child=>child.type==='legend'&&child.props.children==='Target star'));
  selectionNodes(field).find(n=>n.type==='input').props.onChange({target:{value:'3'}});await h.settle();
  confirm().props.onChange({target:{checked:true}});await h.settle();
  assert.equal(h.button('Start EXOTIC').props.disabled,true);
  warn();await h.settle();
  assert.equal(h.button('Start EXOTIC').props.disabled,true);
  assert.equal(h.nodes().find(n=>n.type==='label'&&n.props.children?.includes('Run despite this target warning.')).props.children[0].props.checked,false);
  assert.equal(h.starts.length,0);h.cleanup();
});


test('a retry keeps the warning visible and cannot turn acknowledgement into a passed check', async () => {
  const h=selectionHarness(undefined,{autoTargetCheck:false});await h.settle();
  h.nodes().find(n=>n.type==='label'&&JSON.stringify(n.props.children).includes('Confirm the selected target')).props.children[0].props.onChange({target:{checked:true}});
  await h.settle();
  const check=h.node('ReferenceTargetCheck').props;
  const identity=targetCheckIdentity(check.jobId,check.reference,check.revision,check.target);
  const ack=()=>h.nodes().find(n=>n.type==='label'&&n.props.children?.includes('Run without a completed target check.'))?.props.children[0];
  check.onCheck({identity,state:'error',message:'Target check unavailable.'});await h.settle();
  ack().props.onChange({target:{checked:true}});await h.settle();
  assert.equal(ack().props.checked,true);
  check.onCheck({identity,state:'checking',message:'Checking target star…'});await h.settle();
  assert.equal(ack().props.checked,true);assert.equal(ack().props.disabled,true);
  assert.equal(h.button('Start EXOTIC').props.disabled,true);
  check.onCheck({identity,state:'error',message:'Target check unavailable.'});await h.settle();
  assert.equal(ack().props.checked,true);assert.equal(ack().props.disabled,false);
  check.onCheck({identity,state:'clear',message:'Target check passed.'});await h.settle();
  assert.equal(ack(),undefined);assert.equal(h.button('Start EXOTIC').props.disabled,false);
  check.onCheck({identity,state:'error',message:'Target check unavailable.'});await h.settle();
  assert.equal(ack().props.checked,false);assert.equal(h.button('Start EXOTIC').props.disabled,true);
  h.cleanup();
});


test('both Local and Server reviews use a unique timing match without changing other settings',async()=>{
  for(const execution of ['browser','server']){
    const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'},frames:selectionReview.frames.map((frame,i)=>({...frame,observed_at:`2026-09-06T04:0${i}:00.000`}))};
    const payloads=[];
    const ui=selectionHarness(new Map(),{review,execution,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:body=>{payloads.push(body);return Response.json({planet:'Example c',reason:'Only c overlaps these frames.',candidates:[{name:'Example c',status:'overlap',reason:'',windows:[]}]});}});
    await ui.settle();ui.button('Continue to star selection').props.onClick();await ui.settle();await ui.tick(500);
    assert.equal(ui.draft().settings.planet_name,'Example c');
    assert.equal(ui.draft().settings.filter_name,review.settings.filter_name);
    assert.equal(payloads.length,1);assert.ok(payloads[0].times.every(time=>time.endsWith('Z')));
    assert.equal(review.settings.planet_name,'Example');
    ui.cleanup();
  }
});

test('unavailable transit predictions leave the planet picker usable',async()=>{
  const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'},frames:selectionReview.frames.map((frame,i)=>({...frame,observed_at:`2026-09-06T04:0${i}:00.000`}))};
  const ui=selectionHarness(new Map(),{review,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:()=>Response.json({error:'Catalog unavailable'},{status:503})});
  await ui.settle();ui.button('Continue to star selection').props.onClick();await ui.settle();await ui.tick(500);
  assert.equal(ui.draft().settings.planet_name,'Example b');assert.equal(ui.button('Confirm Example b'),undefined);
  const select=ui.nodes().find(node=>node.props['aria-label']==='Planet in this system');assert.ok(select);
  select.props.onChange({target:{value:'Example b'}});await ui.settle();assert.equal(ui.draft().settings.planet_name,'Example b');
  ui.cleanup();
});

test('a delayed timing inference never overwrites a manually chosen planet',async()=>{
  const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'},frames:selectionReview.frames.map((frame,i)=>({...frame,observed_at:`2026-09-06T04:0${i}:00.000`}))};
  let finish;
  const ui=selectionHarness(new Map(),{review,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:()=>new Promise(resolve=>{finish=resolve;})});
  await ui.settle();ui.button('Continue to star selection').props.onClick();await ui.settle();await ui.tick(500);
  ui.nodes().find(node=>node.props.id==='observation-planet-name').props.onChange({target:{value:'Example b'}});await ui.settle();
  finish(Response.json({planet:'Example c',reason:'Predicted match',candidates:[{name:'Example c',status:'overlap',reason:'',windows:[]}]}));await ui.settle();
  assert.equal(ui.draft().settings.planet_name,'Example b');ui.cleanup();
});


test('frames when another planet may be in transit are excluded once, and a restored frame stays flagged',async()=>{
  const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'},frames:selectionReview.frames.map((frame,i)=>({...frame,observed_at:`2026-09-06T04:0${i}:00.000`}))};
  const day=i=>Date.parse(`2026-09-06T04:0${i}:00Z`)/86400000+2440587.5;
  const timing=(c=[[day(2)-1e-4,day(2)+0.01]])=>Response.json({planet:'Example b',reason:'Selected Example b.',candidates:[
    {name:'Example b',status:'overlap',reason:'',windows:[[day(0)-0.01,day(1)+1e-4]]},{name:'Example c',status:'uncertain',reason:'',windows:c}]});
  const payloads=[],values=new Map();
  const ui=selectionHarness(values,{review,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:body=>{payloads.push(body.name);return timing();}});
  await ui.settle();await ui.tick(500);await ui.tick(500);await ui.tick(10);
  assert.equal(ui.draft().settings.planet_name,'Example b');assert.deepEqual(payloads,['Example']);
  const list=()=>ui.node('FrameReviewList').props;
  assert.deepEqual([...list().excluded],['c']);assert.deepEqual({...list().transits},{c:'Example c may be in transit.'});
  const note=()=>ui.nodes().find(node=>node.type==='p'&&node.props.role==='status'&&/Example c/.test([node.props.children].flat().join('')))?.props.children;
  assert.equal(note(),'Excluded 1 frame when Example c may be in transit.');
  list().onExclusions([]);await ui.settle();await ui.tick(1000);
  assert.deepEqual([...list().excluded],[]);assert.equal(note(),'1 kept frame is flagged: Example c may be in transit.');
  ui.cleanup();
  //reopening keeps restored frame and rechecks system
  const reopened=selectionHarness(values,{review,timingResponse:body=>{payloads.push(body.name);return timing();}});
  await reopened.settle();await reopened.tick(500);await reopened.tick(10);
  assert.deepEqual(payloads,['Example','Example b']);
  assert.deepEqual([...reopened.node('FrameReviewList').props.excluded],[]);
  assert.deepEqual({...reopened.node('FrameReviewList').props.transits},{c:'Example c may be in transit.'});
  reopened.cleanup();
  //overlapping dip reported never cut
  const overlapping=selectionHarness(new Map(),{review,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:()=>timing([[day(1),day(2)+0.01]])});
  await overlapping.settle();await overlapping.tick(500);await overlapping.tick(500);await overlapping.tick(10);
  assert.deepEqual([...overlapping.node('FrameReviewList').props.excluded],[]);
  assert.equal(overlapping.nodes().find(node=>node.type==='p'&&node.props.role==='status'&&/Example c/.test([node.props.children].flat().join('')))?.props.children,
    'Example c may transit at the same time as Example b; one EXOTIC fit would combine both dips. 2 kept frames are flagged: Example c may be in transit.');
  overlapping.cleanup();
});

test('the system dropdown stays available after timing autofill and lets the user override it',async()=>{
  const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'},frames:selectionReview.frames.map((frame,i)=>({...frame,observed_at:`2026-09-06T04:0${i}:00.000`}))};
  const ui=selectionHarness(new Map(),{review,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:()=>Response.json({planet:'Example c',reason:'Only c overlaps.',candidates:[{name:'Example c',status:'overlap',reason:'',windows:[]}]})});
  await ui.settle();ui.button('Continue to star selection').props.onClick();await ui.settle();await ui.tick(500);
  const picker=()=>ui.nodes().find(node=>node.props['aria-label']==='Planet in this system');
  assert.equal(picker().props.value,'Example c');
  picker().props.onChange({target:{value:'Example b'}});await ui.settle();
  assert.equal(picker().props.value,'Example b');assert.equal(ui.draft().settings.planet_name,'Example b');
  picker().props.onChange({target:{value:'__manual__'}});await ui.settle();
  assert.equal(picker(),undefined);
  assert.equal(ui.nodes().find(node=>node.props.id==='observation-planet-name').type,'input');
  ui.cleanup();
});

test('group-based suggestions select automatically and persist across reopening',async()=>{
  for(const execution of ['browser','server','local']){
    const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'TRAPPIST-1'},target_metadata:[{key:'OBJECT',value:'TRAPPIST-1'},{key:'GROUPID',value:'06-26_T1e'}]};
    const planets=[...'bcdefgh'].map(s=>({name:`TRAPPIST-1 ${s}`,aliases:[`TRAPPIST-1 ${s}`]}));
    const values=new Map();const options={review,execution,planetResponse:()=>Response.json({planets})};
    const ui=selectionHarness(values,options);await ui.settle();await ui.tick(500);
    assert.equal(ui.draft().settings.planet_name,'TRAPPIST-1 e');assert.equal(ui.draft().planetChoice.source,'suggested');
    assert.equal(ui.button('Confirm TRAPPIST-1 e'),undefined);ui.cleanup();
    const reopened=selectionHarness(values,options);await reopened.settle();await reopened.tick(500);
    assert.equal(reopened.draft().settings.planet_name,'TRAPPIST-1 e');assert.equal(reopened.draft().planetChoice.source,'suggested');
    assert.equal(reopened.button('Confirm TRAPPIST-1 e'),undefined);reopened.cleanup();
  }
});

test('manual override survives reopening even when updated timing recommends another planet',async()=>{
 const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'}};
 const options={review,planetResponse:()=>Response.json({planets:[{name:'Example b'},{name:'Example c'}]}),timingResponse:()=>Response.json({planet:null,candidates:[],recommendation:{name:'Example c',confidence:'low',reason:'Closest transit is outside the frames.',requiresConfirmation:true,alternatives:['Example b']}})};
 const values=new Map(),ui=selectionHarness(values,options);await ui.settle();await ui.tick(500);
 assert.equal(ui.draft().settings.planet_name,'Example c');
 ui.button('Continue to star selection').props.onClick();await ui.settle();
 ui.nodes().find(n=>n.props['aria-label']==='Planet in this system').props.onChange({target:{value:'Example b'}});await ui.settle();
 assert.equal(ui.draft().planetChoice.source,'manual');ui.cleanup();
 const reopened=selectionHarness(values,options);await reopened.settle();await reopened.tick(500);
 assert.equal(reopened.draft().settings.planet_name,'Example b');assert.equal(reopened.button('Confirm Example c'),undefined);
 assert.equal(reopened.draft().planetChoice.source,'manual');reopened.cleanup();
});

test('a saved guess remains selected without extra confirmation if the catalog goes offline',async()=>{
 const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'Example'}};
 const draft={...selectionDraft,settings:{...review.settings,planet_name:'Example c'},planetChoice:{name:'Example c',source:'suggested'}};
 const values=new Map([[reviewDraftKey('job','rev'),JSON.stringify(draft)]]);
 const ui=selectionHarness(values,{review,planetResponse:()=>Response.json({error:'Offline'},{status:503})});
 await ui.settle();await ui.tick(500);assert.equal(ui.button('Confirm Example c'),undefined);
 ui.nodes().find(n=>n.type==='input'&&n.props.type==='checkbox').props.onChange({target:{checked:true}});await ui.settle();
 assert.equal(ui.button('Start EXOTIC').props.disabled,false);await ui.button('Start EXOTIC').props.onClick();await ui.settle();
 assert.equal(ui.starts[0].planet_name,'Example c');
 assert.equal(ui.draft().settings.planet_name,'Example c');ui.cleanup();
});

test('medium- and low-confidence suggestions can start a reduction without a separate planet confirmation',async()=>{
 for(const [planet,confidence] of [['TRAPPIST-1 e','medium'],['TRAPPIST-1 d','low']]){
  const review={...selectionReview,settings:{...selectionReview.settings,planet_name:'TRAPPIST-1'}};
  const values=new Map([[reviewDraftKey('job','rev'),JSON.stringify({...selectionDraft,settings:review.settings})]]);
  const planets=[...'bcdefgh'].map(s=>({name:`TRAPPIST-1 ${s}`}));
  const ui=selectionHarness(values,{review,planetResponse:()=>Response.json({planets}),timingResponse:()=>Response.json({planet:null,candidates:[],planets,
    recommendation:{name:planet,confidence,reason:'Published metadata and timing.',alternatives:[]}})});
  await ui.settle();await ui.tick(500);assert.equal(ui.draft().settings.planet_name,planet);
  assert.equal(ui.button(`Confirm ${planet}`),undefined);
  assert.equal(ui.nodes().find(n=>n.props['aria-label']==='Confirm planet in this system'),undefined);
  //normal confirmation with no extra planet step
  ui.nodes().find(n=>n.type==='input'&&n.props.type==='checkbox').props.onChange({target:{checked:true}});await ui.settle();
  assert.equal(ui.button('Start EXOTIC').props.disabled,false);
  await ui.button('Start EXOTIC').props.onClick();await ui.settle();assert.equal(ui.starts[0].planet_name,planet);ui.cleanup();
 }
});

test('a selection below the fitter minimum is explained before starting EXOTIC', async () => {
  const ui = selectionHarness(undefined, {review:{...selectionReview, minimum_fit_frames:5}});
  await ui.settle();
  assert.equal(ui.button('Start EXOTIC').props.disabled,true);
  assert.ok(ui.nodes().some(node => typeof node.props.children === 'string' && node.props.children.includes('3 selected')));
  ui.cleanup();
});

test('an observation opened again starts from the stars and settings of its last run', () => {
  const frames = ['a', 'b', 'c'].map(path => ({ path, width: 200, height: 100, error: null }));
  const settings = { planet_name: '', pixel_binning: '1x1', filter_name: 'CV', latitude: null, longitude: null, elevation: null, filter_min_nm: null, filter_max_nm: null, pixel_scale: null };
  const previous_selection = { reference_frame: 'b', target: [50, 40], comparisons: [[10, 20], [150, 90]], excluded_frames: [], planet_name: 'TRAPPIST-1 f',
    pixel_binning: '2x2', filter_name: 'SDSS z', latitude: 28.76, longitude: -17.88, elevation: 2363, filter_min_nm: 834.7, filter_max_nm: 938.4, pixel_scale: 0.3,
    planetary_parameters: null, mid_transit: 2457634.5777, mid_transit_uncertainty: 0.0004, mid_transit_source: 'x' };
  const draft = draftFromSelection({ frames, settings, previous_selection }, []);
  assert.deepEqual([draft.step, draft.reference, draft.index, draft.targetInputs, draft.comparisons], ['stars', 'b', 1, ['50', '40'], [[10, 20], [150, 90]]]);
  assert.deepEqual(draft.settings, { planet_name: 'TRAPPIST-1 f', pixel_binning: '2x2', filter_name: 'SDSS z', latitude: 28.76, longitude: -17.88, elevation: 2363,
    filter_min_nm: 834.7, filter_max_nm: 938.4, pixel_scale: 0.3 });
  assert.deepEqual(draft.planetChoice, { name: 'TRAPPIST-1 f', source: 'confirmed' });
  //chosen start time is not carried over
  assert.equal('mid_transit' in draft.settings, false);
  assert.equal(draftFromSelection({ frames, settings }, []), null);
  assert.equal(draftFromSelection({ frames, settings, previous_selection }, ['b']), null, 'the reference frame was excluded since');
  assert.equal(draftFromSelection({ frames, settings, previous_selection: { ...previous_selection, comparisons: [[500, 20]] } }, []), null);
  assert.equal(draftFromSelection({ frames: frames.slice(0, 1), settings, previous_selection }, []), null);
});

test('a full key-value store gives up other observations\' drafts, never this one\'s or the browser workspace keys', async () => {
  const { setStoredItem, freeDraftStorage, removeOlderRevisions, draftOwner } = await import('../src/lib/draft-storage.ts');
  const mine = '11111111-1111-4111-8111-111111111111', other = '22222222-2222-4222-8222-222222222222';
  const values = new Map([
    [`observation-session:${other}`, 'x'.repeat(80)], [`frame-exclusions:${other}:rev`, 'x'.repeat(10)],
    [`observation-review:${mine}:old`, 'old'], [`observation-review:${mine}:now`, 'now'],
    [`exoplanet-browser-generation:${other}`, 'recovered'], [`exoplanet-browser-device:user`, 'device'],
  ]);
  const used = () => [...values].reduce((total, [key, value]) => total + key.length + value.length, 0);
  globalThis.localStorage = { get length() { return values.size; }, key: index => [...values.keys()][index] ?? null,
    getItem: key => values.get(key) ?? null, removeItem: key => values.delete(key),
    setItem: (key, value) => { if (used() + key.length + value.length > 420) throw Object.assign(new Error('full'), { name: 'QuotaExceededError' }); values.set(key, value); } };
  assert.equal(draftOwner(`exoplanet-browser-generation:${other}`), null);
  setStoredItem(`exoplanet-browser-recovery:${mine}`, 'ticket'.repeat(10), mine);
  assert.equal(values.get(`exoplanet-browser-recovery:${mine}`), 'ticket'.repeat(10));
  assert.ok(!values.has(`observation-session:${other}`) && !values.has(`frame-exclusions:${other}:rev`));
  assert.ok(values.has(`observation-review:${mine}:now`) && values.has(`exoplanet-browser-generation:${other}`) && values.has('exoplanet-browser-device:user'));
  removeOlderRevisions(`observation-review:${mine}:now`);
  assert.ok(!values.has(`observation-review:${mine}:old`) && values.has(`observation-review:${mine}:now`));
  assert.equal(freeDraftStorage(mine), 0);
  assert.throws(() => setStoredItem('exoplanet-browser-device:x', 'y'.repeat(500), mine), /full/);
});

test('automatic LCO recovery requires full evidence and clean coverage around the transit', async () => {
  const name = 'K2-31 b', center = Date.parse('2026-12-22T10:00:00Z'), mid = center / 86400000 + 2440587.5;
  const frames = Array.from({ length: 31 }, (_, i) => ({ ...selectionReview.frames[0], path: i ? 's' + i : 'a',
    observed_at: new Date(center + (i - 15) * 300000).toISOString() }));
  const options = { auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip', autoTargetCheck: false,
    review: { ...selectionReview, frames }, recovery: 'mask', planetResponse: () => Response.json({ planets: [{ name }] }),
    timingResponse: () => Response.json({ planet: name, candidates: [{ name, status: 'overlap', windows: [[mid - .078, mid + .078]] }],
      ephemerides: { [name]: { period: 1.09, tranmid: mid - 109, duration: 3 } } }) };
  for (const mode of ['mixed', 'all', 'missing', 'gap']) {
    const ui = selectionHarness(undefined, options);
    await ui.settle();
    await ui.tick(1000);
    const driver = () => ui.node('AutoReview').props;
    const check = ui.node('ReferenceTargetCheck').props;
    assert.equal(check.verifySequence, true);
    ui.node('ReferenceAids').props.onSolution({ state: 'succeeded', solver: 'astap', planet_name: name, reference_file: 'a',
      frame_review_revision: 'rev', width: 10, height: 10, calibrated: false, catalog_state: 'available', markers: [] });
    const sequence = frames.map(({ path }) => ({ file: path, masked: true, saturated: true }));
    if (mode === 'missing') sequence.pop();
    if (mode === 'mixed' || mode === 'gap') for (let i = 1; i < (mode === 'gap' ? 12 : frames.length); i += 2)
      sequence[i] = { file: frames[i].path, masked: false, saturated: false };
    check.onCheck({ identity: targetCheckIdentity(check.jobId, check.reference, check.revision, check.target),
      state: 'warning', message: 'Target saturated', sequence });
    await ui.settle();
    const decision = driver().decision;
    if (mode === 'mixed') {
      assert.equal(decision.step, 'exclude-masked', JSON.stringify(decision));
      driver().onStep('exclude-masked');
      await ui.settle();
      await ui.tick(1000);
      if (driver().decision.step === 'siblings') { driver().onStep('siblings'); await ui.settle(); }
      assert.equal(driver().decision.step, 'stars', JSON.stringify(driver().decision));
      driver().onStep('stars');
      await ui.settle();
      assert.equal(ui.node('ReferenceAids').props.reference.reference_file, 's15');
    } else assert.equal(decision.bad, mode === 'all' ? 'Target saturated throughout' : 'Target not measurable', JSON.stringify(decision));
    assert.deepEqual(ui.starts, []);
    ui.cleanup();
  }
});

test('only matched LCO images that restore transit coverage can rejoin a fit', async () => {
  const name = 'K2-31 b', center = Date.parse('2026-12-22T10:00:00Z'), mid = center / 86400000 + 2440587.5;
  const frames = Array.from({ length: 61 }, (_, i) => ({ ...selectionReview.frames[0], path: i ? 's' + i : 'a',
    observed_at: new Date(center + (i - 30) * 300000).toISOString(),
    ...(i >= 16 ? { warning: "LCO's astrometry failed for this frame." } : {}),
    ...(i === 31 ? { screening: { star_warning: 'Cloud' } } : {}), ...(i === 33 ? { calibration_error: 'Invalid' } : {}) }));
  const excluded = frames.slice(16).map(f => f.path);
  const options = { auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip', autoTargetCheck: false,
    review: { ...selectionReview, frames, excluded_frames: excluded }, recovery: 'coverage',
    planetResponse: () => Response.json({ planets: [{ name }] }),
    timingResponse: () => Response.json({ planet: name, candidates: [{ name, status: 'overlap', windows: [[mid - .063, mid + .063]] }],
      ephemerides: { [name]: { period: 1.09, tranmid: mid - 109, duration: 3 } } }) };
  for (const complete of [true, false]) {
    const ui = selectionHarness(undefined, options);
    await ui.settle();
    await ui.tick(1000);
    const driver = () => ui.node('AutoReview').props;
    const check = ui.node('ReferenceTargetCheck').props;
    assert.equal(check.alignmentFiles.length, 43);
    assert.ok(!check.alignmentFiles.includes('s31') && !check.alignmentFiles.includes('s33'));
    ui.node('ReferenceAids').props.onSolution({ state: 'succeeded', solver: 'astap', planet_name: name, reference_file: 'a',
      frame_review_revision: 'rev', width: 10, height: 10, calibrated: false, catalog_state: 'available', markers: [] });
    check.onCheck({ identity: targetCheckIdentity(check.jobId, check.reference, check.revision, check.target),
      state: 'clear', message: 'Checked', aligned: complete ? excluded : excluded.slice(0, 18) });
    await ui.settle();
    await ui.tick(500);
    const decision = driver().decision;
    if (complete) {
      assert.equal(decision.step, 'restore-aligned', JSON.stringify(decision));
      driver().onStep('restore-aligned');
      await ui.settle(); await ui.tick(1000);
      if (driver().decision.step === 'siblings') { driver().onStep('siblings'); await ui.settle(); }
      assert.equal(driver().decision.step, 'stars', JSON.stringify(driver().decision));
      driver().onStep('stars'); await ui.settle();
      assert.deepEqual(plain(ui.node('ReferenceTargetCheck').props.excluded), ['s31', 's33']);
    } else assert.equal(decision.bad, 'Mid-transit not in these frames', JSON.stringify(decision));
    ui.cleanup();
  }
});

function automaticNight(recovery) {
  const name = 'K2-31 b', center = Date.parse('2026-12-22T10:00:00Z'), mid = center / 86400000 + 2440587.5;
  const frames = Array.from({ length: 61 }, (_, i) => ({ ...selectionReview.frames[0], path: i ? 's' + i : 'a',
    width: 256, height: 256, observed_at: new Date(center + (i - 30) * 300000).toISOString() }));
  return { auto: true, headless: true, execution: 'browser', jobSourceName: 'LCO-night.zip', autoTargetCheck: false,
    review: { ...selectionReview, frames, minimum_fit_frames: 5 }, recovery,
    planetResponse: () => Response.json({ planets: [{ name }] }),
    timingResponse: () => Response.json({ planet: name, candidates: [{ name, status: 'overlap', windows: [[mid - .063, mid + .063]] }],
      ephemerides: { [name]: { period: 1.09, tranmid: mid - 109, duration: 3 } } }) };
}

async function takeNightStep(ui, step) {
  const driver = () => ui.node('AutoReview').props;
  if (driver().decision.step === 'siblings') { driver().onStep('siblings'); await ui.settle(); }
  assert.equal(driver().decision.step, step, JSON.stringify(driver().decision));
  driver().onStep(step);
  await ui.settle(); await ui.tick(1000);
}

test('all failed LCO headers require independent target and field matches through the start of the fit', async () => {
  for (const mode of ['matched', 'leading', 'leading-unmatched', 'partial', 'different', 'missing', 'manual']) {
    const options = automaticNight('registration');
    const frames = options.review.frames;
    for (const frame of frames) frame.warning = "LCO's astrometry failed for this frame.";
    if (mode.startsWith('leading')) {
      options.review.excluded_frames = frames.slice(0, 20).map(frame => frame.path);
    }
    frames[21].screening = { star_warning: 'Cloud' };
    frames[34].calibration_error = 'Invalid';
    options.frameResponse = index => Response.json({ index, file: frames[index].path, frame_review_revision: 'rev',
      resolution: 'preview', width: 128, height: 128, source_width: 256, source_height: 256, calibration: {}, pixels: { data: 'pixels' } });
    const ui = selectionHarness(mode === 'manual' ? undefined : new Map(), options);
    try {
      await ui.settle(); await ui.tick(1000);
      const decision = () => ui.node('AutoReview').props.decision;
      if (mode === 'manual') {
        assert.equal(decision().kind, 'blocked');
        ui.pagehide();
        assert.deepEqual(JSON.parse(ui.values.get(reviewDraftKey('job', 'rev'))).targetInputs, ['2', '3']);
        continue;
      }
      await takeNightStep(ui, 'register');
      await takeNightStep(ui, 'stars');
      const aids = ui.node('ReferenceAids').props;
      const point = [32, 33];
      aids.onSolution({ ...aids.reference, state: 'succeeded', solver: 'local-astrometry.net', planet_name: 'K2-31 b',
        catalog_state: 'ready', markers: [{ kind: 'catalog-target', pixel: point }] });
      await ui.settle();
      ui.node('ReferenceAids').props.onApplyTarget(mode === 'different' ? [33, 31] : point);
      await ui.settle();
      const check = ui.node('ReferenceTargetCheck').props;
      if (mode === 'different') {
        assert.equal(check.registrationPlanet, undefined);
        assert.equal(decision().bad, 'Target star not found');
        continue;
      }
      assert.equal(check.registrationPlanet, 'K2-31 b');
      assert.equal(check.reference, 'a');
      if (mode.startsWith('leading')) {
        assert.deepEqual(plain(check.excluded), options.review.excluded_frames);
        assert.equal(ui.requests.filter(path => path.endsWith('/review')).length, 1);
      }
      assert.equal(ui.node('ReferenceAids').props.onApplySuggestions, undefined);
      assert.equal(check.alignmentFiles.length, 59);
      assert.ok(!check.alignmentFiles.includes('s21') && !check.alignmentFiles.includes('s34'));
      assert.equal(decision().kind, 'wait');
      const identity = targetCheckIdentity(check.jobId, check.reference, check.revision, check.target);
      const aligned = check.alignmentFiles.filter(path => path !== 's57');
      check.onCheck({ identity, state: 'clear', message: 'Checked', aligned: mode === 'partial' ? aligned.slice(0, 30)
        : mode === 'missing' || mode === 'leading-unmatched' ? aligned.slice(1) : aligned });
      await ui.settle();
      assert.deepEqual(ui.starts, []);
      if (mode !== 'matched' && mode !== 'leading') {
        assert.equal(decision().bad, 'Too few usable frames', JSON.stringify(decision()));
        assert.deepEqual(plain(ui.node('ReferenceTargetCheck').props.excluded), options.review.excluded_frames);
        assert.equal(ui.requests.filter(path => path.endsWith('/review')).length, 1);
        continue;
      }
      await takeNightStep(ui, 'verified');
      await takeNightStep(ui, 'stars');
      const probe = ui.node('ReferenceTargetCheck').props;
      assert.equal(probe.registrationPlanet, undefined);
      assert.deepEqual(plain(probe.excluded), ['s21', 's34', 's57']);
      assert.deepEqual(ui.starts, []);
      probe.onCheck({ identity, state: 'clear', message: 'Checked' });
      ui.node('ReferenceAids').props.onApplySuggestions([[82, 25], [80, 100]]);
      await ui.settle(); await ui.tick(500);
      await takeNightStep(ui, 'confirm');
      await takeNightStep(ui, 'start');
      assert.deepEqual(ui.modes, ['catalog']);
      assert.deepEqual(ui.starts[0].excluded_frames, ['s21', 's34', 's57']);
      assert.deepEqual(ui.starts[0].target, point);
    } finally { ui.cleanup(); }
  }
});

test('LCO registration waits for published timing and checks the same period and epoch after exclusions', async () => {
  const { publishedTransit } = await import('../src/lib/transit-window.ts');
  const mid = Date.parse('2026-12-22T10:00:00Z') / 86400000 + 2440587.5;
  const paper = { period: 1.0898, tranmid: mid - 108.98, periodError: .000002, tranmidError: .0002,
    reference: 'One paper', url: 'https://example.org/paper' };
  const timing = { period: 1.09, tranmid: paper.tranmid, periodUncertainty: .000002, tranmidUncertainty: .0002,
    duration: 3, published: paper };
  const event = publishedTransit(timing, mid - .1, mid + .1);
  assert.equal(event.missed, true);
  const paired = { midpoint: event.mid, uncertainty: event.uncertainty, period: paper.period, periodUncertainty: paper.periodError,
    reference: paper.reference, url: paper.url, inside: true, searched: event.searched };
  for (const mode of ['matched', 'changed', 'different', 'outside', 'partial', 'missing-error']) {
    const options = automaticNight('registration');
    const frames = options.review.frames;
    for (const frame of frames) frame.warning = "LCO's astrometry failed for this frame.";
    options.frameResponse = index => Response.json({ index, file: frames[index].path, frame_review_revision: 'rev',
      width: 256, height: 256, calibration: {}, pixels: { data: 'pixels' } });
    options.timingResponse = () => Response.json({ planet: 'K2-31 b', candidates: [{ name: 'K2-31 b', status: 'overlap',
      windows: [[mid - .063, mid + .063]] }], ephemerides: { 'K2-31 b': timing } });
    let reply;
    const pending = new Promise(resolve => { reply = resolve; });
    let checked = 0;
    options.publishedResponse = async () => {
      await pending;
      checked++;
      const changed = mode === 'different' || mode === 'changed' && checked > 1;
      return Response.json({ events: [], paired: { ...paired, inside: mode !== 'outside',
        periodUncertainty: mode === 'missing-error' ? null : paired.periodUncertainty,
        period: changed ? 1.091 : paired.period } });
    };
    const ui = selectionHarness(new Map(), options);
    try {
      await ui.settle(); await ui.tick(1000);
      const decision = () => ui.node('AutoReview').props.decision;
      assert.equal(decision().message, 'Checking published transit times');
      reply(); await ui.settle(); await ui.tick(500);
      if (['different', 'outside', 'missing-error'].includes(mode)) {
        assert.equal(decision().kind, 'blocked');
        assert.equal(ui.starts.length, 0);
        continue;
      }
      await takeNightStep(ui, 'register');
      await takeNightStep(ui, 'stars');
      const aids = ui.node('ReferenceAids').props;
      const point = [32, 33];
      aids.onSolution({ ...aids.reference, state: 'succeeded', solver: 'local-astrometry.net', planet_name: 'K2-31 b',
        catalog_state: 'ready', markers: [{ kind: 'catalog-target', pixel: point }] });
      await ui.settle();
      ui.node('ReferenceAids').props.onApplyTarget(point); await ui.settle();
      const check = ui.node('ReferenceTargetCheck').props;
      const identity = targetCheckIdentity(check.jobId, check.reference, check.revision, check.target);
      assert.equal(check.alignmentFiles.length, 61);
      check.onCheck({ identity, state: 'clear', message: 'Checked', aligned: check.alignmentFiles.slice(0, mode === 'partial' ? 30 : -1) });
      await ui.settle();
      if (mode === 'partial') { assert.equal(decision().bad, 'Too few usable frames'); continue; }
      await takeNightStep(ui, 'verified');
      assert.equal(checked, 2);
      if (mode === 'changed') {
        assert.equal(decision().kind, 'blocked');
        assert.equal(ui.starts.length, 0);
        continue;
      }
      await takeNightStep(ui, 'stars');
      ui.node('ReferenceTargetCheck').props.onCheck({ identity, state: 'clear', message: 'Checked' });
      ui.node('ReferenceAids').props.onApplySuggestions([[82, 25], [80, 100]]);
      await ui.settle(); await ui.tick(500);
      await takeNightStep(ui, 'published');
      await takeNightStep(ui, 'confirm');
      await takeNightStep(ui, 'start');
      assert.deepEqual(ui.modes, ['catalog']);
      assert.equal(ui.starts[0].mid_transit, paired.midpoint);
      assert.equal(ui.starts[0].mid_transit_period, paired.period);
      assert.equal(ui.starts[0].mid_transit_uncertainty, paired.uncertainty);
      assert.equal(ui.starts[0].mid_transit_period_uncertainty, paired.periodUncertainty);
      assert.match(ui.starts[0].mid_transit_source, /One paper/);
    } finally { ui.cleanup(); }
  }
});

test('a flagged first LCO detection can only propose a new solve before full registration and coverage checks', async () => {
  for (const mode of ['matched', 'late', 'failed', 'incomplete']) {
    const options = automaticNight('registration');
    const frames = options.review.frames;
    for (const frame of frames) frame.warning = "LCO's astrometry failed for this frame.";
    options.frameResponse = index => Response.json({ index, file: frames[index].path, frame_review_revision: 'rev',
      resolution: 'preview', width: 128, height: 128, source_width: 256, source_height: 256, calibration: {}, pixels: { data: 'pixels' } });
    const ui = selectionHarness(new Map(), options);
    const solve = async (file, point) => {
      const aids = ui.node('ReferenceAids').props;
      assert.equal(aids.reference.reference_file, file);
      aids.onSolution({ ...aids.reference, state: 'succeeded', solver: 'astap', planet_name: 'K2-31 b',
        catalog_state: 'ready', markers: [{ kind: 'catalog-target', pixel: point }] });
      await ui.settle();
      ui.node('ReferenceAids').props.onApplyTarget(point);
      await ui.settle();
      const probe = ui.node('ReferenceTargetCheck').props;
      assert.equal(probe.registrationPlanet, 'K2-31 b');
      assert.equal(probe.alignmentFiles[0], file);
      return (aligned, alternateReference) => probe.onCheck({
        identity: targetCheckIdentity(probe.jobId, file, probe.revision, probe.target),
        state: 'clear', message: 'Checked', aligned, alternateReference,
      });
    };
    try {
      await ui.settle(); await ui.tick(1000);
      await takeNightStep(ui, 'register');
      await takeNightStep(ui, 'stars');
      const first = await solve('a', [32, 33]);
      first([], mode === 'late' ? 's25' : 's6');
      await ui.settle();
      assert.deepEqual(ui.starts, []);
      const decision = () => ui.node('AutoReview').props.decision;
      if (mode === 'late') {
        assert.equal(decision().bad, 'Too few usable frames');
        continue;
      }
      await takeNightStep(ui, 'register');
      await takeNightStep(ui, 'stars');
      assert.equal(decision().kind, 'wait');
      const next = await solve('s6', [35, 34]);
      const paths = frames.slice(6).map(frame => frame.path);
      next(mode === 'failed' ? [] : mode === 'incomplete' ? paths.slice(0, 25) : paths, 's8');
      await ui.settle();
      if (mode !== 'matched') {
        assert.equal(decision().bad, 'Too few usable frames');
        assert.equal(ui.requests.filter(path => path.endsWith('/review')).length, 1);
        continue;
      }
      await takeNightStep(ui, 'verified');
      await takeNightStep(ui, 'stars');
      const checked = ui.node('ReferenceTargetCheck').props;
      assert.deepEqual(plain(checked.excluded), frames.slice(0, 6).map(frame => frame.path));
      assert.equal(checked.reference, 's6');
      assert.deepEqual(plain(checked.target), [35, 34]);
      assert.deepEqual(ui.starts, []);
    } finally { ui.cleanup(); }
  }
});

test('mixed LCO gains only keep one independently adequate group and preserve manual selections', async () => {
  for (const mode of ['valid', 'ambiguous', 'unknown', 'short', 'saved', 'person', 'absent']) {
    const options = automaticNight('gain');
    if (mode === 'person') options.reviewedBy = 'person';
    const frames = options.review.frames;
    const labels = Object.fromEntries(frames.map(({ path }, i) => [path, mode === 'ambiguous' ? i % 2 : Number(i >= (mode === 'short' ? 31 : 57))]));
    if (mode === 'unknown') delete labels.s20;
    options.review.gain_groups = mode === 'absent' ? [] : [labels];
    const ui = selectionHarness(mode === 'saved' ? undefined : new Map(), options);
    try {
      await ui.settle(); await ui.tick(1000);
      assert.ok(ui.requests.includes('/api/jobs/job/review?check_gains=1'));
      const driver = () => ui.node('AutoReview').props;
      if (driver().decision.step === 'siblings') { driver().onStep('siblings'); await ui.settle(); }
      if (mode === 'valid') {
        await takeNightStep(ui, 'gain');
        await takeNightStep(ui, 'stars');
        assert.deepEqual(plain(ui.node('ReferenceTargetCheck').props.excluded), ['s57', 's58', 's59', 's60']);
      } else {
        assert.equal(driver().decision.kind, 'blocked', mode + JSON.stringify(driver().decision));
        assert.equal(ui.requests.filter(path => path.endsWith('/review')).length, 0);
      }
      assert.deepEqual(ui.starts, []);
    } finally { ui.cleanup(); }
  }
});

test('Liverpool alignment recovery uses the first retained frame and clears only automatic star choices', async () => {
  const draft = { ...selectionDraft, reference: 'c', index: 2, comparisonInputs: ['', ''] };
  const frames = selectionReview.frames.map((f, i) => ({ ...f, observed_at: new Date(Date.UTC(2026, 0, 1, 0, i)).toISOString() }));
  const review = { ...selectionReview, telescope: 'Liverpool Telescope', frames };
  const options = { auto: true, headless: true, execution: 'browser', jobSourceName: 'Liverpool-night.zip', reviewedBy: 'auto',
    recovery: 'first', review, planetResponse: () => Response.json({ planets: [{ name: 'K2-31 b' }] }),
    timingResponse: () => Response.json({ planet: 'K2-31 b', candidates: [] }) };
  const open = async (change = {}, edits = {}) => {
    const ui = selectionHarness(new Map([[reviewDraftKey('job', 'rev'), JSON.stringify({ ...draft, ...edits })]]), { ...options, ...change });
    await ui.settle();
    await ui.tick(1000);
    const driver = () => ui.node('AutoReview').props;
    for (const step of ['frames', 'siblings']) {
      if (driver().decision.step === step) {
        driver().onStep(step);
        await ui.settle();
      }
    }
    return { ui, driver };
  };
  const { ui, driver } = await open();
  for (const step of ['realign', 'stars']) {
    assert.equal(driver().decision.step, step, JSON.stringify(driver().decision));
    driver().onStep(step);
    await ui.settle();
  }
  assert.equal(ui.node('ReferenceAids').props.reference.reference_file, 'a');
  ui.pagehide();
  const saved = ui.draft();
  assert.deepEqual(saved.targetInputs, ['', '']);
  assert.deepEqual(saved.comparisons, []);
  assert.deepEqual(ui.starts, []);
  ui.cleanup();
  for (const [change, edits] of [[{ reviewedBy: 'person' }], [{ jobSourceName: 'other.zip' }], [{}, { comparisonInputs: ['4', '8'] }],
    [{ review: { ...review, frames: [frames[1], frames[0], frames[2]] } }], [{ review: selectionReview }],
    [{}, { reference: 'a', index: 0 }]]) {
    const kept = await open(change, edits);
    assert.equal(kept.driver().decision.kind, 'blocked', JSON.stringify(kept.driver().decision));
    assert.match(kept.driver().decision.message, /Check the saved selection/);
    kept.ui.pagehide();
    assert.deepEqual(kept.ui.draft().comparisons, draft.comparisons);
    assert.deepEqual(kept.ui.starts, []);
    kept.ui.cleanup();
  }
});
