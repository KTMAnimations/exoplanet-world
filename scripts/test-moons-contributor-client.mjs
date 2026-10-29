import test from 'node:test';
import assert from 'node:assert/strict';
import { MoonsContributor, automaticMoonsCapacity } from '../src/lib/moons-contributor.ts';

test('automatic browser admission includes orbital fits and multi-campaign inputs within the runtime heap', () => {
  const gib = 1024 ** 3;
  const desktop = automaticMoonsCapacity(8);
  assert.equal(desktop.joint_fits, true);
  assert.equal(desktop.memory_bytes, 2 * gib);
  assert.ok(desktop.input_bytes >= 6 * 16 * 1024 ** 2, 'six-campaign joint jobs must not be excluded by the old 64 MiB input cap');
  assert.equal(automaticMoonsCapacity(64).memory_bytes, desktop.memory_bytes, 'physical RAM cannot enlarge this Pyodide heap');
  assert.equal(automaticMoonsCapacity(2).memory_bytes, gib);
  assert.equal(automaticMoonsCapacity(.5).memory_bytes, 256 * 1024 ** 2);
  for (const value of [undefined, NaN, -1, Infinity]) assert.equal(automaticMoonsCapacity(value).memory_bytes, gib);
});

test('progress tracks the current measured stage, clears unknown totals and retains accepted result links', async t => {
  const old = new Map();
  const replace = (name, value) => { old.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { value, configurable: true, writable: true }); };
  const timers = new Map(), instances = []; let serial = 0, worker;
  const completed = { id: 'a'.repeat(64), target: 'b'.repeat(64), name: 'Test b', stage: 'measure', completed_at: 1, sector: 1, outcome: 'measurements' };
  const assignment = { id: completed.id, attempt: crypto.randomUUID(), input_bytes: 1024, checkpoint: null,
    specification: { target: completed.target, stage: 'measure', configuration: { target: { name: completed.name } } } };
  let accepted = false, reset = false, advertised;
  replace('window', { addEventListener() {} });
  replace('navigator', { deviceMemory: 8 });
  replace('localStorage', { getItem() { return JSON.stringify({ memory_bytes: 512 * 1024 ** 2, joint_fits: false }); } });
  replace('BroadcastChannel', undefined); replace('setInterval', () => 1);
  replace('setTimeout', (callback, delay) => { const id = ++serial; timers.set(id, { callback, delay }); return id; });
  replace('clearTimeout', id => timers.delete(id));
  replace('Worker', class {
    constructor() { instances.push(this); }
    postMessage() {}
    terminate() {}
    emit(data) { this.onmessage({ data }); }
  });
  replace('fetch', async (url, options = {}) => {
    let value;
    if (url.endsWith('/poll') && JSON.parse(options.body).action === 'start') advertised = JSON.parse(options.body).capacity;
    if (url.includes('bootstrap')) value = { worker: `/browser/moons-worker-${'a'.repeat(16)}.js` };
    else if (url.endsWith('/results')) { accepted = true; value = { accepted: true }; }
    else value = { peer: { submitted: Number(accepted), current_submitted: Number(accepted && !reset) }, recent: accepted && !reset ? [completed] : [], previous: reset ? [completed] : [], assignment: !accepted && JSON.parse(options.body ?? '{}').action !== 'pause' ? assignment : null };
    return Response.json(value);
  });
  const client = new MoonsContributor();
  t.after(async () => { await client.pause(); for (const [name, descriptor] of old) { if (descriptor) Object.defineProperty(globalThis, name, descriptor); else delete globalThis[name]; } });
  const tick = async () => { const [id, timer] = timers.entries().next().value; timers.delete(id); timer.callback(); await new Promise(resolve => setImmediate(resolve)); };
  await client.start(); worker = instances[0]; worker.emit({ event: 'ready', science: 'c'.repeat(64) }); await tick();
  assert.deepEqual(advertised, automaticMoonsCapacity(8), 'legacy settings cannot keep the heavier search disabled');
  worker.emit({ event: 'download', file: 1, files: 2, received: 25, total: 100 });
  assert.equal(client.snapshot().progress, 25);
  assert.equal(client.snapshot().message, 'Downloading light curve 1/2');
  worker.emit({ event: 'progress', stage: 'measure-1', message: 'Measuring transits · pass 1/2', progress: 100, completed: 8, total: 8, unit: 'transits' });
  assert.equal(client.snapshot().count.completed, 8);
  worker.emit({ event: 'progress', stage: 'shape', message: 'Refining transit shape', progress: null });
  assert.equal(client.snapshot().progress, null); assert.equal(client.snapshot().count, null);
  worker.emit({ event: 'progress', stage: 'measure-2', message: 'Refining transits · pass 2/2', progress: 25, completed: 2, total: 8, unit: 'transits' });
  assert.equal(client.snapshot().progress, 25);
  worker.emit({ event: 'error', message: 'Archive temporarily unavailable', retryable: true });
  await new Promise(resolve => setImmediate(resolve));
  await tick();
  assert.equal(instances.length, 1, 'a retryable download failure must reuse the loaded scientific runtime');
  assert.equal(client.snapshot().target, completed.name);
  worker.emit({ event: 'result', result: { state: 'complete' } });
  assert.equal(client.snapshot().phase, 'publishing'); assert.equal(client.snapshot().progress, null); assert.equal(client.snapshot().count, null);
  await tick();
  assert.equal(client.snapshot().submitted, 1); assert.deepEqual(client.snapshot().recent, [completed]);
  assert.equal(client.snapshot().currentSubmitted, 1);
  assert.equal(client.snapshot().progress, null); assert.equal(client.snapshot().targetId, null);
  reset = true; await client.status();
  assert.equal(client.snapshot().currentSubmitted, 0, 'a reset must lower the visible current counter');
  assert.equal(client.snapshot().submitted, 1, 'lifetime credit survives the reset');
  assert.deepEqual(client.snapshot().recent, []);
  assert.deepEqual(client.snapshot().previous, [completed]);
});

test('pausing during a pending browser lock releases the late grant', async t => {
  const old = new Map();
  const replace = (name, value) => { old.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { value, configurable: true, writable: true }); };
  let grant, released = false;
  replace('window', { addEventListener() {} }); replace('localStorage', { getItem() { return null; } });
  replace('navigator', { locks: { request(_name, _options, callback) {
    return new Promise(resolve => { grant = async () => { await callback({}); released = true; resolve(); }; });
  } } });
  replace('fetch', async () => { throw new Error('A paused attempt must not start loading science'); });
  const client = new MoonsContributor();
  t.after(async () => { await client.pause(); for (const [name, descriptor] of old) { if (descriptor) Object.defineProperty(globalThis, name, descriptor); else delete globalThis[name]; } });
  const starting = client.start();
  assert.equal(typeof grant, 'function');
  await client.pause();
  const granting = grant();
  await starting; await granting;
  assert.equal(released, true, 'no abandoned Web Lock may block the next contribution');
  assert.equal(client.snapshot().wanted, false);
  assert.equal(client.snapshot().phase, 'idle');
});
