import test from 'node:test';
import assert from 'node:assert/strict';
import { downloadDirectoryFrames, ORIGINAL_DOWNLOAD_CONCURRENCY } from '../src/lib/browser-directory-transfer.ts';

const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const tick = () => new Promise(resolve => setImmediate(resolve));
function fixture(count = 9) {
  const descriptor = { source_size: count * 10, files: Array.from({ length: count }, (_, index) => ({ index, path: `science/test-${index}-e91.fits.fz`, bytes: 10, sha256: String(index % 10).repeat(64) })) };
  const source = frame => ({ key: 'key', file: `stored-${frame.index}`, name: frame.path.slice(8), size: frame.bytes, sha256: frame.sha256 });
  const files = [], saved = [], removed = [], progress = [];
  const controller = new AbortController();
  return { descriptor, source, files, saved, removed, progress, controller, options: {
    descriptor, key: 'key', files, signal: controller.signal, readCached: async () => {},
    download: async frame => source(frame), remove: async file => { removed.push(file.file); },
    checkpoint: async () => { saved.push(structuredClone(files)); },
    onProgress: (completed, total) => { progress.push([completed, total]); },
  } };
}

test('downloads overlap with a fixed bound and preserve original order despite reversed completion', async () => {
  const h = fixture(), gates = h.descriptor.files.map(deferred), started = [];
  let active = 0, peak = 0;
  h.options.download = async frame => {
    started.push(frame.index); peak = Math.max(peak, ++active);
    await gates[frame.index].promise; active--; return h.source(frame);
  };
  const pending = downloadDirectoryFrames(h.options);
  await tick();
  assert.deepEqual(started, [0, 1, 2, 3]);
  assert.equal(peak, ORIGINAL_DOWNLOAD_CONCURRENCY);
  for (let index = 3; index >= 0; index--) { gates[index].resolve(); await tick(); }
  for (let index = 8; index >= 4; index--) gates[index].resolve();
  await pending;
  assert.ok(peak <= ORIGINAL_DOWNLOAD_CONCURRENCY);
  assert.deepEqual(h.files, h.descriptor.files.map(h.source));
  assert.deepEqual(h.saved.at(-1), h.files);
  assert.deepEqual(h.progress.map(([n]) => n), Array.from({ length: 10 }, (_, i) => i));
});

test('resume skips verified saved originals and replaces only missing or mismatched files', async () => {
  const h = fixture(4), requested = [];
  h.files.push(...h.descriptor.files.map(h.source));
  h.files[1].sha256 = 'bad';
  h.options.readCached = async file => { if (file.file === 'stored-2') throw Error('Evicted'); };
  h.options.download = async frame => { requested.push(frame.index); return { ...h.source(frame), file: `replacement-${frame.index}` }; };
  await downloadDirectoryFrames(h.options);
  assert.deepEqual(requested.sort(), [1, 2]);
  assert.equal(h.files[0].file, 'stored-0');
  assert.equal(h.files[3].file, 'stored-3');
  assert.deepEqual(h.removed.sort(), ['stored-1', 'stored-2']);
});

test('first failed download cancels and drains siblings before rejecting, preserving completed originals', async () => {
  const h = fixture(), gates = Array.from({ length: 4 }, deferred), stopped = [], started = [];
  const failure = Error('An original frame failed its integrity check');
  h.options.download = async (frame, signal) => {
    started.push(frame.index);
    if (frame.index === 0) return h.source(frame);
    if (frame.index === 1) { await gates[1].promise; throw failure; }
    await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
    await gates[frame.index % 4].promise;
    stopped.push(frame.index); signal.throwIfAborted();
  };
  const pending = downloadDirectoryFrames(h.options);
  const result = pending.then(() => 'success', error => error);
  await tick();
  gates[1].resolve(); await tick();
  let settled = false; pending.catch(() => { settled = true; });
  await tick(); assert.equal(settled, false);
  gates.forEach(g => g.resolve());
  assert.equal(await result, failure);
  assert.ok(stopped.length > 0);
  assert.equal(h.files[0].file, 'stored-0');
  assert.ok(started.length <= 5);
});

test('cancelling aborts every stream and waits for cleanup before returning', async () => {
  const h = fixture(), stopped = [], cleanup = deferred();
  h.options.download = async (frame, signal) => {
    await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
    await cleanup.promise; stopped.push(frame.index); signal.throwIfAborted();
  };
  const pending = downloadDirectoryFrames(h.options), result = pending.catch(error => error);
  await tick(); h.controller.abort(); await tick();
  assert.equal(stopped.length, 0);
  cleanup.resolve();
  assert.equal((await result).name, 'AbortError');
  assert.equal(stopped.length, ORIGINAL_DOWNLOAD_CONCURRENCY);
  assert.equal(h.saved.length, 0);
});

test('checkpoint failures roll back and remove the unsaved file without poisoning sibling checkpoints', async () => {
  const h = fixture(4), failure = Error('Disk full');
  let active = 0, peak = 0, calls = 0;
  h.options.checkpoint = async () => {
    peak = Math.max(peak, ++active); const first = calls++ === 0;
    await tick(); active--;
    if (first) throw failure;
    h.saved.push(structuredClone(h.files));
  };
  await assert.rejects(downloadDirectoryFrames(h.options), error => error === failure);
  assert.equal(peak, 1);
  assert.equal(h.files[0], undefined);
  assert.deepEqual(h.removed, ['stored-0']);
  for (const snapshot of h.saved) assert.equal(snapshot[0], undefined);
  assert.ok(h.files.slice(1).every(Boolean));
});

test('invalid manifest members or totals reject before starting any transfers', async () => {
  for (const corrupt of [h => { h.descriptor.files[1].index = 0; }, h => { h.descriptor.files[1].path = h.descriptor.files[0].path; },
    h => { h.descriptor.files[0].sha256 = 'bad'; }, h => { h.descriptor.source_size++; }]) {
    const h = fixture(); let downloads = 0; h.options.download = async () => { downloads++; };
    corrupt(h);
    await assert.rejects(downloadDirectoryFrames(h.options), /Invalid original frame manifest/);
    assert.equal(downloads, 0);
  }
});
