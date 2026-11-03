import test from 'node:test';
import assert from 'node:assert/strict';
import { build } from 'esbuild';
const compiled = await build({ entryPoints: ['src/lib/asteroid-orbits.ts'], bundle: true, write: false, format: 'esm', platform: 'browser' });
const { AsteroidOrbits, orbitSpecification } = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);
const tick = () => new Promise(resolve => setImmediate(resolve));
const kept = { decision: 'keep', updated_at: '2026-10-28T12:00:00.000Z', observer_code: 'TEST', reviewer_id: 'account-a' };
const track = { id: 'abc', catalog_status: 'unmatched', observations: [{ ra: 12, dec: 2, mjd_utc: 56700, uncertainty_arcsec: .3 }], review: kept };
const job = { id: 'job1', mode: 'images', search: { date: '2014-01-01' }, result: { coordinate_frame: 'ICRS', time_scale: 'UTC', observatory: { mpc_code: 'W84' }, tracks: [track] } };
const result = { status: 'needs_more_nights', message: 'More nights needed', elements: null };
function harness(options = {}) {
  const workers = [], data = options.data ?? new Map(); let state = [], watch, releases = 0, claims = 0;
  const storage = { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) };
  const dependencies = { storage: () => storage, bootstrap: async () => options.version ?? '/browser/asteroids-worker-0000000000000000.js',
    claim: async () => { claims++; return () => { releases++; }; }, watch: fn => { watch = fn; return () => {}; },
    worker: () => { const w = { posts: [], stopped: false, postMessage(p) { this.posts.push(p); }, terminate() { this.stopped = true; }, reply(event, value) { this.onmessage({ data: { id: this.posts.at(-1).id, event, ...value } }); } }; workers.push(w); return w; }, ...options.dependencies };
  const queue = new AsteroidOrbits(options.user ?? 'account-a', value => { state = value; }, dependencies);
  return { queue, data, workers, get state() { return state; }, get releases() { return releases; }, get claims() { return claims; }, busy: value => watch(value) };
}
test('only accepted unmatched image evidence runs; observatory comes from measured provenance', async () => {
  const h = harness();
  for (const status of ['catalog_match', 'unchecked', 'ambiguous']) h.queue.update(job, { ...track, catalog_status: status });
  h.queue.update({ ...job, mode: undefined }, track);
  h.queue.update(job, track, { ...kept, decision: 'unsure' }); await tick(); assert.equal(h.workers.length, 0);
  h.queue.update(job, track); await tick(); assert.equal(h.workers.length, 1);
  assert.equal(orbitSpecification(job, track).observatory, 'W84');
  assert.deepEqual(h.workers[0].posts[0].specification, orbitSpecification(job, track));
  h.queue.dispose();
});
test('Rubin tile tracks never queue a fit, and a tile flag drops a stale entry', async () => {
  const h = harness();
  h.queue.update(job, track); await tick(); assert.equal(h.workers.length, 1); assert.equal(h.state.length, 1);
  const tile = { ...job, id: 'tile1', rubin: { date: '2024-11-20' }, result: { ...job.result, observatory: { mpc_code: 'X05' } } };
  h.queue.update(tile, track); await tick(); assert.equal(h.workers.length, 1); assert.equal(h.state.length, 1);
  h.queue.update({ ...job, rubin: tile.rubin }, track, { ...kept, updated_at: '2026-10-28T12:00:01.000Z' }); await tick();
  assert.equal(h.state.length, 0); assert.ok(h.workers[0].stopped);
  h.queue.dispose();
});
test('serial queue survives next object; persisted result includes attributable inputs and is reused', async () => {
  const h = harness(); h.queue.update(job, track); h.queue.update(job, { ...track, id: 'def' }); await tick();
  assert.equal(h.workers[0].posts.length, 1); assert.deepEqual(h.state.map(e => e.phase), ['loading', 'queued']);
  h.workers[0].reply('result', { result }); await tick(); assert.equal(h.workers[0].posts.length, 2);
  h.workers[0].reply('result', { result }); await tick(); assert.equal(h.releases, 2);
  assert.equal(h.state[0].review.observer_code, 'TEST'); h.queue.dispose();
  const restored = harness({ data: h.data }); restored.queue.update(job, track); await tick();
  assert.equal(restored.workers.length, 0); assert.equal(restored.state[0].phase, 'done'); restored.queue.dispose();
  const different = harness({ data: h.data, user: 'account-b' }); different.queue.update(job, track); await tick();
  assert.equal(different.workers.length, 1); different.queue.dispose();
});
test('undo terminates active work, ignores stale replies and polls, and starts next item', async () => {
  const h = harness(); h.queue.update(job, track); h.queue.update(job, { ...track, id: 'def' }); await tick();
  const original = h.workers[0];
  h.queue.update(job, track, { ...kept, decision: 'unreviewed', updated_at: '2026-10-28T12:01:00.000Z' }); await tick();
  assert.equal(original.stopped, true); assert.equal(h.workers.length, 2);
  original.reply('result', { result }); h.queue.update(job, track); await tick();
  assert.equal(h.state.length, 1); assert.equal(h.state[0].trackId, 'def'); assert.equal(h.state[0].phase, 'loading'); h.queue.dispose();
});
test('changed measurements and worker version invalidate cached results', async () => {
  const h = harness(); h.queue.update(job, track); await tick(); h.workers[0].reply('result', { result }); await tick(); h.queue.dispose();
  const changed = harness({ data: h.data }); changed.queue.update(job, { ...track, observations: [{ ...track.observations[0], ra: 13 }] }); await tick();
  assert.equal(changed.workers.length, 1); changed.queue.dispose();
  const version = harness({ data: h.data, version: '/browser/asteroids-worker-1111111111111111.js' }); version.queue.update(job, track); await tick();
  assert.equal(version.workers.length, 1); version.queue.dispose();
});
test('foreground computation pauses and restarts; locking disposes pending work', async () => {
  const h = harness(); h.busy(true); h.queue.update(job, track); await tick(); assert.equal(h.workers.length, 0);
  h.busy(false); await tick(); h.busy(true); assert.equal(h.state[0].phase, 'queued'); assert.equal(h.workers[0].stopped, true);
  h.busy(false); await tick(); assert.equal(h.workers.length, 2);
  h.queue.dispose(); assert.equal(h.workers[1].stopped, true); assert.equal(h.releases, 2);
});
test('failed startup and worker errors expose retry without duplicate submissions', async () => {
  let attempts = 0;
  const h = harness({ dependencies: { bootstrap: async () => { if (!attempts++) throw Error('offline'); return '/browser/asteroids-worker-0000000000000000.js'; } } });
  h.queue.update(job, track); await tick(); assert.equal(h.state[0].phase, 'error');
  h.queue.retry('job1/abc'); await tick(); assert.equal(h.workers.length, 1);
  h.workers[0].reply('error', { message: 'failed' }); await tick(); assert.equal(h.state[0].phase, 'error'); assert.equal(h.workers[0].stopped, true);
  h.queue.retry('job1/abc'); await tick(); h.queue.update(job, track); await tick(); assert.equal(h.workers[1].posts.length, 1); h.queue.dispose();
});
test('cancelling while bootstrap waits does not strand the following item', async () => {
  let resolve; const ready = new Promise(r => { resolve = r; });
  const h = harness({ dependencies: { bootstrap: () => ready } });
  h.queue.update(job, track); h.queue.update(job, { ...track, id: 'def' });
  h.queue.update(job, track, { ...kept, decision: 'artifact', updated_at: '2026-10-28T12:01:00.000Z' });
  resolve('/browser/asteroids-worker-0000000000000000.js'); await tick();
  assert.equal(h.state.length, 1); assert.equal(h.state[0].phase, 'loading'); h.queue.dispose();
});
test('denied browser storage does not prevent computation or download', async () => {
  const h = harness({ dependencies: { storage: () => { throw Error('disabled'); } } });
  h.queue.update(job, track); await tick(); h.workers[0].reply('result', { result }); await tick();
  assert.equal(h.state[0].phase, 'done'); assert.deepEqual(h.state[0].result, result); h.queue.dispose();
});

test('additional-night progress does not restart the solver; completed hypotheses do', async () => {
  const h = harness(); h.queue.update(job, track); await tick(); h.workers[0].reply('result', { result }); await tick();
  const followup = { state: 'running', fields: [{date:'2014-01-02',ra:12,dec:2}], cursor:0, groups:[],failures:[] };
  h.queue.update(job, { ...track, followup }); await tick();
  assert.equal(h.workers[0].posts.length,1); assert.equal(h.state[0].followup.state,'running');
  const ready = { ...followup, state:'ready',cursor:1, groups:[{date:'2014-01-02',tracks:[{...track,id:'next-night'}]}] };
  h.queue.update(job, { ...track, followup:ready }); await tick();
  assert.equal(h.workers[0].posts.length,2);
  assert.equal(h.workers[0].posts[1].specification.followup_groups[0].tracks[0].id,'next-night');
  h.queue.dispose();
});
