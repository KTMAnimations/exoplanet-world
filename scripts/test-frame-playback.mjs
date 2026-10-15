import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { FramePreviewCache } from '../src/lib/frame-preview-cache.ts';

const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
const frames = [0, 1, 2].map(index => ({ path: `frame-${index}`, name: `frame-${index}.fits`, error: null }));
const preview = index => ({ index, file: frames[index].path, width: 1, height: 1, pixels: { data: 'pixels' } });

function playbackHarness(fetchFrame = async index => preview(index), changes = {}) {
  const cache = new FramePreviewCache(), slots = [], effects = [], timers = new Map(), listeners = new Map();
  const fetched = [], advances = [], sought = [];
  let cursor = 0, dirty = true, tree, now = 0, nextTimer = 0;
  const changed = (previous, deps) => !previous || deps.some((value, i) => !Object.is(value, previous[i]));
  const react = {
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial }; },
    useState(initial) {
      const index = cursor++;
      slots[index] ??= { value: initial };
      return [slots[index].value, value => {
        const next = typeof value === 'function' ? value(slots[index].value) : value;
        if (!Object.is(next, slots[index].value)) { slots[index].value = next; dirty = true; }
      }];
    },
    useEffect(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) effects.push(() => { slots[index]?.cleanup?.(); slots[index] = { deps, cleanup: callback() }; });
    },
  };
  const document = { hidden: false, addEventListener: (name, callback) => listeners.set(name, callback), removeEventListener: name => listeners.delete(name) };
  const jsx = (type, props) => ({ type, props });
  const mocks = { react, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, '@/lib/api-response': { apiErrorMessage: (reason, fallback) => reason?.message ?? fallback } };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL('../src/components/frame-playback.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], document,
    setTimeout: (callback, delay) => { const id = ++nextTimer; timers.set(id, { callback, at: now + delay }); return id; }, clearTimeout: id => timers.delete(id) });
  let props = { frames, index: 0, ready: true, disabled: false, pauseKey: 0,
    loadFrame: index => cache.load(String(index), async signal => { fetched.push(index); return fetchFrame(index, signal); }),
    onAdvance: (index, frame) => { advances.push({ index, frame }); props = { ...props, index, ready: Boolean(frame) }; dirty = true; },
    onFrame: index => { sought.push(index); props = { ...props, index, pauseKey: props.pauseKey + 1 }; dirty = true; }, ...changes };
  const harness = {
    fetched, advances, sought,
    async settle(changes) {
      if (changes) { props = { ...props, ...changes }; dirty = true; }
      for (let count = 0; count < 30; count++) {
        if (dirty) { dirty = false; cursor = 0; tree = exports.FramePlayback(props); effects.splice(0).forEach(run => run()); }
        await new Promise(resolve => setImmediate(resolve));
        if (!dirty) return tree;
      }
      throw new Error('Playback effects did not settle');
    },
    async tick(milliseconds) {
      const end = now + milliseconds;
      for (;;) {
        const next = [...timers].sort((a, b) => a[1].at - b[1].at).find(([, timer]) => timer.at <= end);
        if (!next) break;
        now = next[1].at; timers.delete(next[0]); next[1].callback(); await harness.settle();
      }
      now = end; await harness.settle();
    },
    node(type) { return nodes(tree).find(node => node.type === type); },
    button() { return nodes(tree).find(node => node.type === 'button'); },
    text() { return JSON.stringify(tree); },
    async hide() { document.hidden = true; listeners.get('visibilitychange')(); await harness.settle(); },
    cleanup() { slots.forEach(slot => slot?.cleanup?.()); cache.clear(); },
  };
  return harness;
}

test('normal playback preloads while paused, holds each frame and stops at the last frame', async () => {
  const harness = playbackHarness(); await harness.settle();
  assert.equal(harness.node('select').props.value, 'normal');
  assert.equal(harness.node('select').props['aria-label'], 'Frame playback speed');
  assert.deepEqual(nodes(harness.node('select')).filter(node => node.type === 'option').map(node => [node.props.value, node.props.children]), [['fast', 'Fast'], ['normal', 'Normal']]);
  assert.deepEqual(harness.fetched, [1]); assert.equal(harness.advances.length, 0);
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(499); assert.equal(harness.advances.length, 0);
  await harness.tick(1); assert.equal(harness.advances[0].index, 1);
  assert.equal(harness.advances[0].frame.file, 'frame-1');
  assert.deepEqual(harness.fetched, [1, 2]);
  await harness.tick(500); assert.equal(harness.advances[1].index, 2);
  assert.equal(harness.button().props['aria-pressed'], false);
  await harness.tick(10000); assert.equal(harness.advances.length, 2);
  harness.button().props.onClick(); await harness.settle(); await harness.tick(0);
  assert.equal(harness.advances[2].index, 0);
  harness.cleanup();
});

test('a slow preload keeps the current frame visible and pausing prevents a late advance', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const harness = playbackHarness(index => index === 1 ? pending : Promise.resolve(preview(index)));
  await harness.settle(); harness.node('select').props.onChange({ target: { value: 'fast' } });
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(0);
  assert.equal(harness.advances.length, 0); assert.match(harness.text(), /Preloading next frame/);
  assert.deepEqual(harness.fetched, [1], 'Only one request serves preloading and playback');
  harness.button().props.onClick(); await harness.settle();
  finish(preview(1)); await harness.settle(); assert.equal(harness.advances.length, 0);
  harness.button().props.onClick(); await harness.settle(); await harness.tick(0);
  assert.equal(harness.advances[0].index, 1);
  harness.cleanup();
});

test('timeline scrubbing, other manual edits, disabling and hiding the page pause playback', async () => {
  const harness = playbackHarness(); await harness.settle();
  harness.button().props.onClick(); await harness.settle();
  harness.node('input').props.onChange({ target: { value: '1' } }); await harness.settle();
  assert.deepEqual(harness.sought, [1]); assert.equal(harness.button().props['aria-pressed'], false);
  await harness.tick(5000); assert.equal(harness.advances.length, 0);
  harness.button().props.onClick(); await harness.settle();
  await harness.settle({ pauseKey: 2 }); await harness.tick(5000); assert.equal(harness.advances.length, 0);
  harness.button().props.onClick(); await harness.settle();
  await harness.settle({ disabled: true }); await harness.settle({ disabled: false });
  await harness.tick(5000); assert.equal(harness.advances.length, 0);
  harness.button().props.onClick(); await harness.settle(); await harness.hide();
  await harness.tick(5000); assert.equal(harness.advances.length, 0);
  harness.cleanup();
});

test('dragging updates the timeline without seeking or fetching intermediate frames, then commits the final position once', async () => {
  const manyFrames = Array.from({ length: 20 }, (_, index) => ({ path: `frame-${index}`, name: `frame-${index}.fits`, error: null }));
  const harness = playbackHarness(async index => ({ ...preview(0), index, file: manyFrames[index].path }), { frames: manyFrames });
  await harness.settle();
  harness.button().props.onClick(); await harness.settle();
  const captured = [];
  harness.node('input').props.onPointerDown({ button: 0, isPrimary: true, pointerId: 7, currentTarget: { setPointerCapture: id => captured.push(id) } });
  await harness.settle();
  assert.deepEqual(captured, [7]);
  assert.equal(harness.button().props['aria-pressed'], false);
  for (const index of [3, 8, 14]) {
    harness.node('input').props.onChange({ target: { value: String(index) } }); await harness.settle();
    assert.equal(harness.node('input').props.value, index);
    assert.equal(harness.node('input').props['aria-valuetext'], `Frame ${index + 1} of 20`);
    assert.equal(harness.node('output').props.children[0], index + 1);
  }
  await harness.tick(5000);
  assert.deepEqual(harness.sought, []);
  assert.deepEqual(harness.fetched, [1], 'Dragging does not fetch any of the crossed frames');
  assert.equal(harness.advances.length, 0);
  // Release can arrive before React renders the final input event.
  harness.node('input').props.onChange({ target: { value: '17' } });
  harness.node('input').props.onPointerUp({ pointerId: 7 });
  await harness.settle();
  harness.node('input').props.onLostPointerCapture(); await harness.settle();
  assert.deepEqual(harness.sought, [17]);
  assert.equal(harness.node('input').props.value, 17);
  harness.cleanup();
});

test('the timeline stays usable while previews are loading and cancelled gestures do not seek', async () => {
  const harness = playbackHarness(undefined, { ready: false }); await harness.settle();
  const begin = () => harness.node('input').props.onPointerDown({ button: 0, isPrimary: true, pointerId: 1, currentTarget: { setPointerCapture() {} } });
  assert.equal(harness.node('input').props.disabled, false);
  assert.equal(harness.button().props.disabled, true);
  for (const cancel of ['onPointerCancel', 'onLostPointerCapture']) {
    begin();
    harness.node('input').props.onChange({ target: { value: '2' } }); await harness.settle();
    harness.node('input').props[cancel](); await harness.settle();
    assert.equal(harness.node('input').props.value, 0);
    assert.deepEqual(harness.sought, []);
  }
  for (const index of [2, 1]) {
    begin();
    harness.node('input').props.onChange({ target: { value: String(index) } });
    harness.node('input').props.onPointerUp({ pointerId: 1 }); await harness.settle();
    assert.equal(harness.node('input').props.disabled, false);
  }
  assert.deepEqual(harness.sought, [2, 1]);
  assert.deepEqual(harness.fetched, []);
  harness.cleanup();
});

test('locking review or navigating elsewhere during a drag discards its stale seek', async () => {
  for (const changes of [{ disabled: true }, { pauseKey: 1 }, { index: 1 }]) {
    const harness = playbackHarness(); await harness.settle();
    harness.node('input').props.onPointerDown({ button: 0, isPrimary: true, pointerId: 1, currentTarget: { setPointerCapture() {} } });
    harness.node('input').props.onChange({ target: { value: '2' } }); await harness.settle();
    await harness.settle(changes);
    harness.node('input').props.onPointerUp({ pointerId: 1 }); await harness.settle();
    assert.deepEqual(harness.sought, []);
    assert.equal(harness.node('input').props.value, changes.index ?? 0);
    harness.cleanup();
  }
});

test('fast playback advances without an added wait and pauses on unreadable frames without skipping them', async () => {
  const broken = frames.map((frame, index) => ({ ...frame, error: index === 1 ? 'Invalid FITS image' : null }));
  const harness = playbackHarness(undefined, { frames: broken }); await harness.settle();
  assert.equal(harness.fetched.length, 0);
  harness.node('select').props.onChange({ target: { value: 'fast' } });
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(0); assert.equal(harness.advances[0].index, 1); assert.equal(harness.advances[0].frame, null);
  assert.equal(harness.button().props['aria-pressed'], false); assert.match(harness.text(), /Invalid FITS image/);
  harness.cleanup();
});

test('a preload failure pauses on the current frame and can be retried', async () => {
  let fail = true;
  const harness = playbackHarness(async index => { if (fail) throw new Error('Preview server unavailable'); return preview(index); });
  await harness.settle(); harness.button().props.onClick(); await harness.settle(); await harness.tick(500);
  assert.equal(harness.advances.length, 0); assert.equal(harness.button().props['aria-pressed'], false);
  assert.match(harness.text(), /Playback paused.*Preview server unavailable/);
  fail = false; harness.button().props.onClick(); await harness.settle(); await harness.tick(500);
  assert.equal(harness.advances[0].index, 1);
  harness.cleanup();
});
