import test from 'node:test';
import assert from 'node:assert/strict';
import { ExclusionSaver, readExclusionDraft, writeExclusionDraft } from '../src/lib/frame-exclusion-draft.ts';

test('reload backup is isolated by observation revision and validates frames', () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  writeExclusionDraft('job:revision', ['b']);
  assert.deepEqual(readExclusionDraft('job:revision', ['a', 'b']), ['b']);
  assert.equal(readExclusionDraft('job:new', ['a', 'b']), null);
  assert.equal(readExclusionDraft('job:revision', ['a']), null);
  writeExclusionDraft('job:revision', ['a', 'b']);
  assert.equal(readExclusionDraft('job:revision', ['a', 'b']), null);
  writeExclusionDraft('job:revision', []);
  assert.deepEqual(readExclusionDraft('job:revision', ['a', 'b']), []);
});

test('rapid edits save sequentially and coalesce to the latest choice', async () => {
  const writes = [], releases = [], states = [];
  const saver = new ExclusionSaver(paths => {
    writes.push(paths);
    return new Promise(resolve => releases.push(resolve));
  }, (error, saving) => states.push({ error, saving }));
  saver.save(['a']); saver.save(['b']); saver.save([]);
  assert.deepEqual(writes, [['a']]);
  releases.shift()(); await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(writes, [['a'], []]);
  releases.shift()(); await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(states.at(-1), { error: null, saving: false });
});

test('failed saves report an error and can be retried', async () => {
  let fail = true, state;
  const saver = new ExclusionSaver(async () => { if (fail) throw new Error('Offline'); }, (error, saving) => { state = { error, saving }; });
  saver.save(['a']); await new Promise(resolve => setImmediate(resolve));
  assert.equal(state.error, 'Offline');
  fail = false; saver.save(['a']); await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(state, { error: null, saving: false });
});
