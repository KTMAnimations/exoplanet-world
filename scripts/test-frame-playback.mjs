import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { FramePreviewCache, allFramePreloadIndices } from '../src/lib/frame-preview-cache.ts';

const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
const frames = [0, 1, 2].map(index => ({ path: `frame-${index}`, name: `frame-${index}.fits`, error: null }));
const preview = index => ({ index, file: frames[index].path, width: 1, height: 1, pixels: { data: 'pixels' } });

function playbackHarness(fetchFrame = async index => preview(index), changes = {}) {
  const cache = new FramePreviewCache(), slots = [], effects = [], timers = new Map(), listeners = new Map();
  const fetched = [], advances = [], sought = [];
  let cursor = 0, dirty = true, tree, now = 0, nextTimer = 0;
  const changed = (previous, deps) => !previous || deps.some((value, i) => !Object.is(value, previous[i]));
  const react = {
    useMemo(callback, deps) {
      const index = cursor++;
      if (!slots[index] || changed(slots[index].deps, deps)) slots[index] = { value: callback(), deps };
      return slots[index].value;
    },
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
  const mocks = { './playback-speed.module.css': {default:{buttons:'speed'}}, '@/lib/frame-preview-cache': { allFramePreloadIndices }, react, 'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {}, '@/lib/api-response': { apiErrorMessage: (reason, fallback) => reason?.message ?? fallback } };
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
    speed(label) { return nodes(tree).find(node => node.type === 'button' && node.props.children === label); },
    button() { return nodes(tree).find(node => node.type === 'button'); },
    text() { return JSON.stringify(tree); },
    async hide() { document.hidden = true; listeners.get('visibilitychange')(); await harness.settle(); },
    cleanup() { slots.forEach(slot => slot?.cleanup?.()); cache.clear(); },
  };
  return harness;
}

test('review reports idle only after retained previews settle, including a failed preview', async () => {
  const settled = [];
  let finish;
  const harness = playbackHarness(i => i === 1 ? new Promise(resolve => { finish = resolve; })
    : i === 2 ? Promise.reject(Error('Preview unavailable')) : Promise.resolve(preview(i)),
  { onPreloadSettled: value => settled.push(value) });
  await harness.settle();
  assert.equal(settled.at(-1), false);
  finish(preview(1));
  await harness.settle();
  assert.equal(settled.at(-1), true);
  harness.cleanup();
  assert.equal(settled.at(-1), false);
});

test('normal playback preloads while paused, holds each frame and stops at the last frame', async () => {
  const harness = playbackHarness(); await harness.settle();
  assert.equal(harness.node('select'), undefined);
  assert.equal(harness.speed('Normal').props['aria-pressed'], true);
  assert.equal(harness.speed('Fast').props['aria-pressed'], false);
  assert.deepEqual(harness.fetched, [1, 2, 0]); assert.equal(harness.advances.length, 0);
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(499); assert.equal(harness.advances.length, 0);
  await harness.tick(1); assert.equal(harness.advances[0].index, 1);
  assert.equal(harness.advances[0].frame.file, 'frame-1');
  assert.deepEqual(harness.fetched, [1, 2, 0]);
  await harness.tick(500); assert.equal(harness.advances[1].index, 2);
  assert.equal(harness.button().props['aria-pressed'], false);
  await harness.tick(10000); assert.equal(harness.advances.length, 2);
  harness.button().props.onClick(); await harness.settle(); await harness.tick(0);
  assert.equal(harness.advances[2].index, 0);
  harness.cleanup();
});

test('scrubbing, playback and preloading use retained original frame indices and restoring updates the timeline', async () => {
  const manyFrames = Array.from({ length: 7 }, (_, index) => ({ path: `frame-${index}`, error: null }));
  const harness = playbackHarness(async index => ({ ...preview(0), index, file: manyFrames[index].path }),
    { frames: manyFrames, frameIndices: [0, 2, 4, 5] });
  await harness.settle();
  assert.deepEqual([...harness.fetched].sort((a, b) => a - b), [0, 2, 4, 5]);
  assert.equal(harness.node('input').props.max, 3);
  harness.node('input').props.onChange({ target: { value: '1' } }); await harness.settle();
  assert.deepEqual(harness.sought, [2]);
  assert.equal(harness.node('input').props.value, 1);
  assert.match(harness.node('input').props['aria-valuetext'], /Frame 3, 2 of 4 selected/);
  harness.speed('Fast').props.onClick();
  harness.button().props.onClick(); await harness.settle(); await harness.tick(0);
  assert.deepEqual(harness.advances.map(item => item.index), [4, 5]);
  assert.equal(harness.button().props['aria-pressed'], false);
  assert.equal(harness.fetched.some(index => [1, 3, 6].includes(index)), false);
  await harness.settle({ frameIndices: [0, 1, 2, 4, 5], pauseKey: 1 });
  assert.equal(harness.node('input').props.max, 4);
  assert.equal(harness.node('input').props.value, 4);
  assert.ok(harness.fetched.includes(1), 'Restored frames are eligible for the buffer again');
  harness.cleanup();
});

test('explicitly inspecting an excluded frame keeps it outside playback, including when only one frame remains', async () => {
  const harness = playbackHarness(undefined, { frameIndices: [0, 2], index: 1 });
  await harness.settle();
  assert.match(harness.node('input').props['aria-valuetext'], /Frame 2 excluded/);
  harness.speed('Fast').props.onClick();
  harness.button().props.onClick(); await harness.settle(); await harness.tick(0);
  assert.deepEqual(harness.advances.map(item => item.index), [2]);
  assert.equal(harness.fetched.includes(1), false);
  await harness.settle({ frameIndices: [2], index: 2, pauseKey: 1 });
  assert.equal(harness.node('input').props.max, 0);
  assert.equal(harness.node('input').props.disabled, true);
  assert.equal(harness.button().props.disabled, true);
  harness.cleanup();
});

test('excluding a frame while its playback request is pending prevents a late advance to it', async () => {
  let finish;
  const harness = playbackHarness(index => index === 1 ? new Promise(resolve => { finish = resolve; }) : Promise.resolve(preview(index)));
  await harness.settle();
  harness.button().props.onClick(); await harness.settle(); await harness.tick(500);
  await harness.settle({ frameIndices: [0, 2], pauseKey: 1 });
  finish(preview(1)); await harness.settle();
  assert.deepEqual(harness.advances, []);
  harness.button().props.onClick(); await harness.settle(); await harness.tick(500);
  assert.deepEqual(harness.advances.map(item => item.index), [2]);
  harness.cleanup();
});

test('a slow preload keeps the current frame visible and pausing prevents a late advance', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const harness = playbackHarness(index => index === 1 ? pending : Promise.resolve(preview(index)));
  await harness.settle(); harness.speed('Fast').props.onClick();
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(0);
  assert.equal(harness.advances.length, 0); assert.match(harness.text(), /Buffering frame/);
  assert.equal(harness.fetched.filter(i => i === 1).length, 1, 'Only one request serves preloading and playback');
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

test('dragging seeks live before pointer release and keeps the timeline enabled during loading', async () => {
  const harness = playbackHarness(); await harness.settle();
  harness.button().props.onClick(); await harness.settle();
  harness.node('input').props.onPointerDown();
  for (const index of [2, 1, 0]) {
    harness.node('input').props.onChange({ target: { value: String(index) } }); await harness.settle({ ready: false });
    assert.equal(harness.node('input').props.value, index);
    assert.equal(harness.node('input').props.disabled, false);
    assert.equal(harness.button().props['aria-pressed'], false);
  }
  assert.deepEqual(harness.sought, [2, 1, 0]);
  await harness.tick(5000); assert.equal(harness.advances.length, 0);
  harness.cleanup();
});

test('preloading uses at most two background requests and skips unprepared frames', async () => {
  const manyFrames = Array.from({ length: 20 }, (_, index) => ({ path: `frame-${index}`, error: null }));
  const pending = new Map(); let active = 0, maximum = 0;
  const harness = playbackHarness(index => new Promise(resolve => {
    active++; maximum = Math.max(maximum, active);
    pending.set(index, () => { active--; resolve({ ...preview(0), index, file: manyFrames[index].path }); });
  }), { frames: manyFrames, preloadable: Object.fromEntries([1, 2, 3, 4, 19].map(i => [manyFrames[i].path, {}])) });
  await harness.settle();
  assert.deepEqual(harness.fetched, [1, 2]);
  pending.get(1)(); await harness.settle();
  assert.deepEqual(harness.fetched, [1, 2, 3]);
  for (const i of [2, 3, 4, 19]) { pending.get(i)(); await harness.settle(); }
  assert.equal(maximum, 2);
  assert.deepEqual(harness.fetched, [1, 2, 3, 4, 19]);
  harness.cleanup();
});

test('fast playback advances without an added wait and pauses on unreadable frames without skipping them', async () => {
  const broken = frames.map((frame, index) => ({ ...frame, error: index === 1 ? 'Invalid FITS image' : null }));
  const harness = playbackHarness(undefined, { frames: broken }); await harness.settle();
  assert.equal(harness.fetched.includes(1), false);
  harness.speed('Fast').props.onClick();
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(0); assert.equal(harness.advances[0].index, 1); assert.equal(harness.advances[0].frame, null);
  assert.equal(harness.button().props['aria-pressed'], false); assert.match(harness.text(), /Invalid FITS image/);
  harness.cleanup();
});

test('a distant preload failure lets earlier frames play and retries when that frame is reached', async () => {
  let failLast;
  const harness = playbackHarness(index => index === 2
    ? new Promise((_, reject) => { failLast = reject; }) : Promise.resolve(preview(index)));
  await harness.settle();
  harness.button().props.onClick(); await harness.settle();
  failLast(new Error('Preview unavailable')); await harness.settle();
  assert.equal(harness.button().props['aria-pressed'], true);
  await harness.tick(500);
  assert.deepEqual(harness.advances.map(item => item.index), [1]);
  await harness.tick(500);
  assert.equal(harness.fetched.filter(i => i === 2).length, 2);
  failLast(new Error('Preview unavailable')); await harness.settle();
  assert.equal(harness.button().props['aria-pressed'], false);
  assert.match(harness.text(), /Playback paused.*Preview unavailable/);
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


test('playback reports playing, stopping and unmounting so detail downloads can yield', async () => {
  const changes = [];
  const harness = playbackHarness(undefined, { onPlayingChange: playing => changes.push(playing) });
  await harness.settle(); assert.equal(changes.at(-1), false);
  harness.button().props.onClick(); await harness.settle(); assert.equal(changes.at(-1), true);
  await harness.hide(); assert.equal(changes.at(-1), false);
  harness.button().props.onClick(); await harness.settle(); assert.equal(changes.at(-1), true);
  harness.cleanup(); assert.equal(changes.at(-1), false);
});

test('Play advances through available frames, buffers at a pending frame and resumes automatically', async () => {
  const manyFrames = Array.from({length:20}, (_, index) => ({path:`frame-${index}`, error:null}));
  let finish;
  const last = new Promise(resolve => { finish = resolve; });
  const image = index => ({...preview(0), index, file:manyFrames[index].path});
  const harness = playbackHarness(index => index === 19 ? last : Promise.resolve(image(index)), {frames:manyFrames});
  await harness.settle();
  assert.equal(new Set(harness.fetched).size, 20, 'Preloading reaches beyond the old nearby buffer');
  harness.button().props.onClick(); await harness.settle(); await harness.tick(10_000);
  assert.equal(harness.advances.length, 18, 'A distant uncached frame does not block available frames');
  assert.equal(harness.button().props['aria-pressed'], true);
  assert.match(harness.text(), /Buffering frame/);
  finish(image(19)); await harness.settle(); await harness.tick(19 * 500);
  assert.deepEqual(harness.advances.map(value => value.index), Array.from({length:19}, (_, index) => index + 1));
  assert.equal(harness.fetched.length, 20, 'Playback uses the fully preloaded sequence');
  assert.equal(harness.button().props['aria-pressed'], false);
  harness.cleanup();
});

 test('playback waits for an unprepared next frame and resumes when preparation completes', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const harness = playbackHarness(index => index === 2 ? pending : Promise.resolve(preview(index)),
    { preloadable: { 'frame-0': {}, 'frame-1': {} } });
  await harness.settle();
  assert.equal(harness.fetched.includes(2), false);
  harness.button().props.onClick(); await harness.settle();
  await harness.tick(1000);
  assert.deepEqual(harness.advances.map(item => item.index), [1]);
  assert.equal(harness.button().props['aria-pressed'], true);
  assert.match(harness.text(), /Buffering frame/);
  finish(preview(2)); await harness.settle();
  assert.deepEqual(harness.advances.map(item => item.index), [1, 2]);
  assert.equal(harness.button().props['aria-pressed'], false);
  harness.cleanup();
});
