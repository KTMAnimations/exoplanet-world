import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { planetCatalogKey } from '../src/lib/finder-chart.ts';
import { catalogHost } from '../src/lib/reference-aids.ts';
import { matchingAavsoObservations } from '../src/lib/aavso-observations.ts';

function load(path, mocks, extra = {}) {
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, require: name => mocks[name], ...extra });
  return exports;
}
const alias = (name, aliases) => ({ alias_set: { default_name: name, aliases } });
const snapshot = JSON.parse(readFileSync(new URL('../src/data/nasa-planet-names.json', import.meta.url), 'utf8'));
function identities(planets) {
  const requests = [];
  const loaded = load('../src/lib/planet-identity.ts', {
    '@/lib/finder-chart': { planetCatalogKey }, '@/lib/reference-aids': { catalogHost },
  }, { URL, AbortSignal, fetch: async url => {
    requests.push(url);
    return { ok: true, json: async () => ({ manifest: { lookup_status: 'OK' }, system: { objects: { planet_set: { planets } } } }) };
  } });
  return { ...loaded, requests };
}

test('verified aliases support every system planet without conflating suffixes or stellar components', async () => {
  const f = identities({ b: alias('WASP-11 b', ['HAT-P-10 b', 'WASP-11 b', 'TOI-4516.01']), c: alias('WASP-11 c', ['HAT-P-10 c']) });
  assert.equal((await f.planetIdentities('HATP-10 b'))[0].name, 'WASP-11 b');
  assert.equal(f.requests[0].searchParams.get('objname'), 'HAT-P-10 b');
  assert.equal((await f.planetIdentities('TOI-4516.01'))[0].name, 'WASP-11 b');
  assert.equal((await f.planetIdentities('HAT-P-10')).length, 2);
  assert.equal((await f.planetIdentities('HAT-P-10 c'))[0].name, 'WASP-11 c');
  await assert.rejects(f.planetIdentities('WASP-11 B'), /missing or ambiguous/);
  const previous = f.requests.length;
  await f.planetIdentities('HATP-10 b'); assert.equal(f.requests.length, previous);
});

test('ambiguous aliases and unverified names are rejected', async () => {
  const f = identities({ b: alias('One b', ['Shared b']), c: alias('Other b', ['Shared b']) });
  await assert.rejects(f.planetIdentities('Shared b'), /missing or ambiguous/);
  await assert.rejects(f.planetIdentities('Unknown b'), /missing or ambiguous/);
});

test('NASA outages fall back to the dated complete catalog without inventing aliases or planet suffixes', async () => {
  for (const failure of ['http', 'timeout', 'html']) {
    const { planetIdentities } = load('../src/lib/planet-identity.ts', {
      '@/lib/finder-chart': { planetCatalogKey }, '@/lib/reference-aids': { catalogHost },
      '@/data/nasa-planet-names.json': { default: { ...snapshot, retrieved: new Date().toISOString().slice(0, 10) } },
    }, { URL, AbortSignal, fetch: async () => {
      if (failure === 'timeout') throw Error('Timeout');
      return { ok: failure !== 'http', json: async () => { throw Error('Invalid JSON'); } };
    } });
    assert.equal((await planetIdentities('Qatar-1'))[0].name, 'Qatar-1 b');
    assert.equal((await planetIdentities('Qatar-1 b'))[0].name, 'Qatar-1 b');
    assert.equal((await planetIdentities('55 Cnc')).length, 5, 'Never silently choose b in a multi-planet system');
    await assert.rejects(planetIdentities('Qatar-1 c'));
    await assert.rejects(planetIdentities('Unknown'));
    await assert.rejects(planetIdentities('HATP-10 b'), /missing or ambiguous/, 'A snapshot canonical name is not evidence for a different alias');
  }
});

test('old saved catalogs cannot resolve hosts after a live lookup failure', async () => {
  const { planetIdentities } = load('../src/lib/planet-identity.ts', {
    '@/lib/finder-chart': { planetCatalogKey }, '@/lib/reference-aids': { catalogHost },
    '@/data/nasa-planet-names.json': { default: { ...snapshot, retrieved: '2000-01-01' } },
  }, { URL, AbortSignal, fetch: async () => { throw Error('Unavailable'); } });
  await assert.rejects(planetIdentities('Qatar-1'), /too old/);
});

test('submission matching uses verified planet aliases while retaining dates and planet identity', async () => {
  const identity = identities({ b: alias('WASP-11 b', ['HAT-P-10 b', 'WASP-11 b']) });
  const loaded = load('../src/lib/archive-submission-matches.ts', {
    '@/lib/aavso-observations': { matchingAavsoObservations }, '@/lib/planet-identity': identity,
  });
  const records = [{ target: 'WASP-11 b', star: 'WASP-11', observedAt: '2026-10-16' },
    { target: 'WASP-11 c', star: 'WASP-11', observedAt: '2026-10-16' },
    { target: 'WASP-11 b', star: 'WASP-11', observedAt: '2026-10-17' }];
  const result = await loaded.archiveSubmissionMatches({ target: 'HATP-10 b', night: '2026-10-16' }, records);
  assert.equal(result.matches.length, 1); assert.strictEqual(result.matches[0], records[0]);
  const unavailable = load('../src/lib/archive-submission-matches.ts', {
    '@/lib/aavso-observations': { matchingAavsoObservations }, '@/lib/planet-identity': { planetIdentities: async () => { throw Error('Unavailable'); } },
  });
  assert.match((await unavailable.archiveSubmissionMatches({ target: 'HATP-10', night: '2026-10-16' }, records)).error, /Could not verify/);
});

test('formatting matching preserves coordinate signs and explicit planet suffixes', () => {
  const records = [{ target: '2MASS J123456-123456 b', star: '2MASS J123456-123456', observedAt: '2026-10-16' }];
  assert.equal(matchingAavsoObservations({ target: '2MASS J123456123456', night: '2026-10-16' }, records).length, 0);
  assert.equal(matchingAavsoObservations({ target: '2MASS J123456-123456 c', night: '2026-10-16' }, records).length, 0);
});
