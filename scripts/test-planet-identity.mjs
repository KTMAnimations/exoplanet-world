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
    '@/data/nasa-planet-names.json': { default: { ...snapshot, retrieved: new Date().toISOString().slice(0, 10) } },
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

test('compact archive planet names match verified aliases without selecting another planet or stellar component', async () => {
  const f = identities({ b: alias('K2-113 b', ['K2-113 b']), c: alias('K2-113 c', ['K2-113 c']) });
  assert.equal((await f.planetIdentities('K2-113b'))[0].name, 'K2-113 b');
  assert.equal((await f.planetIdentities('K2-113c'))[0].name, 'K2-113 c');
  assert.equal((await f.planetIdentities('K2-113')).length, 2);
  await assert.rejects(f.planetIdentities('K2-113B'), /missing or ambiguous/);
  await assert.rejects(f.planetIdentities('K2-113d'), /missing or ambiguous/);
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
    assert.equal((await planetIdentities('K2-113b'))[0].name, 'K2-113 b');
    await assert.rejects(planetIdentities('K2-113B'), /missing or ambiguous/);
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
  const components = [{ target: 'WASP-11 b', star: 'WASP-11', observedAt: '2026-10-16' },
    { target: 'WASP-11 B b', star: 'WASP-11 B', observedAt: '2026-10-16' }];
  assert.deepEqual(matchingAavsoObservations({ target: 'WASP-11 B', night: '2026-10-16' }, components), [components[1]]);
});

test('the K2-113b duplicate check completes when other observations exist on the same night', async () => {
  const identity = identities({ b: alias('K2-113 b', ['K2-113 b']) });
  const loaded = load('../src/lib/archive-submission-matches.ts', {
    '@/lib/aavso-observations': { matchingAavsoObservations }, '@/lib/planet-identity': identity,
  });
  const records = [{ target: 'Other b', star: 'Other', observedAt: '2026-10-11' }];
  const run = { target: 'K2-113b', night: '2026-10-11' };
  const result = await loaded.archiveSubmissionMatches(run, records);
  assert.equal(result.error, null);
  assert.equal(result.matches.length, 0);
  records.push({ target: 'K2-113 b', star: 'K2-113', observedAt: '2026-10-11' });
  assert.equal((await loaded.archiveSubmissionMatches(run, records)).matches.length, 1);
});

test('every confirmed NASA planet resolves from LCO-style names with live verification and during an outage', async () => {
  const canonical = new Map(snapshot.planets.map(([planet, host]) => [planet, host]));
  const systems = new Map();
  for (const [planet, host] of snapshot.planets) {
    const planets = systems.get(host) ?? [];
    planets.push(planet); systems.set(host, planets);
  }
  for (const offline of [false, true]) {
    let requests = 0;
    const { planetIdentities } = load('../src/lib/planet-identity.ts', {
      '@/lib/finder-chart': { planetCatalogKey }, '@/lib/reference-aids': { catalogHost },
      '@/data/nasa-planet-names.json': { default: { ...snapshot, retrieved: new Date().toISOString().slice(0, 10) } },
    }, { URL, AbortSignal, fetch: async url => {
      requests++;
      if (offline) throw Error('NASA unavailable');
      const query = url.searchParams.get('objname');
      const host = canonical.get(query) ?? (systems.has(query) ? query : null);
      assert.ok(host, `The live lookup must receive a verified canonical name: ${query}`);
      const planets = Object.fromEntries(systems.get(host).map(planet => [planet, alias(planet, [planet])]));
      return { ok: true, json: async () => ({ manifest: { lookup_status: 'OK' }, system: { objects: { planet_set: { planets } } } }) };
    } });
    for (const [planet] of snapshot.planets) {
      // Start each planet with a cold, noncanonical spelling; cache hits must not hide query failures.
      for (const spelling of new Set([planet.replaceAll(' ', '_'), planet.replace(/ ([b-z])$/, '$1'), planet.replaceAll(' ', '-'), planet])) {
        const results = await planetIdentities(spelling);
        assert.equal(results.length, 1, `${spelling}: ambiguous (${offline ? 'offline' : 'live'})`);
        assert.equal(results[0].name, planet, `${spelling}: wrong planet (${offline ? 'offline' : 'live'})`);
      }
    }
    assert.ok(requests >= snapshot.planets.length);
    assert.equal((await planetIdentities('55 Cnc')).length, systems.get('55 Cnc').length, 'Host-only names retain every planet');
    await assert.rejects(planetIdentities('K2-113B'), /missing or ambiguous/);
  }
});

const {matchTransitWindow,observationWindows}=await import('../src/lib/transit-window.ts');
const observingEpoch=Date.parse('2026-09-06T04:00:00Z')/86400000+2440587.5;
const frameTimes=Array.from({length:121},(_,i)=>new Date(Date.parse('2026-09-06T02:00:00Z')+i*120000).toISOString());
const timingRow=(name,epoch=observingEpoch)=>({pl_name:name,tran_flag:1,ttv_flag:0,pl_tsystemref:'BJD-TDB',pl_orbper:4,pl_orbpererr1:0.000001,pl_orbpererr2:-0.000001,pl_orbperlim:0,pl_tranmid:epoch,pl_tranmiderr1:0.0001,pl_tranmiderr2:-0.0001,pl_tranmidlim:0,pl_trandur:2,pl_trandurerr1:0.01,pl_trandurerr2:-0.01,pl_trandurlim:0});

test('host autofill selects the sole timing match and never the first catalogued planet by default',()=>{
  const rows=[timingRow('System b',observingEpoch+1),timingRow('System c')];
  const answer=matchTransitWindow(['System b','System c'],rows,frameTimes);
  assert.equal(answer.planet,'System c');
  assert.deepEqual(answer.candidates.map(c=>c.status),['outside','overlap']);
  assert.equal(matchTransitWindow(['System c','System b'],rows,[...frameTimes].reverse()).planet,'System c');
});

test('both, neither and incomplete competing ephemerides remain manual selections',()=>{
  const b=timingRow('System b'),c=timingRow('System c');
  assert.equal(matchTransitWindow(['System b','System c'],[b,c],frameTimes).planet,null);
  const neither=matchTransitWindow(['System b','System c'],[{...b,pl_tranmid:observingEpoch+1},{...c,pl_tranmid:observingEpoch+2}],frameTimes);
  assert.equal(neither.planet,null);assert.match(neither.reason,/No catalogued transit/);
  for(const missing of [{pl_trandur:null},{pl_tranmiderr1:0,pl_tranmiderr2:0},{pl_orbperlim:1},{pl_tsystemref:'BJD'},{ttv_flag:1},{pl_orbper:null}]){
    assert.equal(matchTransitWindow(['System b','System c'],[b,{...c,...missing}],frameTimes).planet,null,JSON.stringify(missing));
  }
});

test('propagated uncertainty, conflicting papers and padded-only overlaps cannot choose a planet',()=>{
  const c=timingRow('System c',observingEpoch+1);
  const old={...timingRow('System b',observingEpoch-40000),pl_orbpererr1:0.0001,pl_orbpererr2:-0.0001};
  assert.equal(matchTransitWindow(['System b','System c'],[old,c],frameTimes).planet,null);
  const conflicting=[timingRow('System b'),timingRow('System b',observingEpoch+1),c];
  assert.equal(matchTransitWindow(['System b','System c'],conflicting,frameTimes).planet,null);
  const edge=matchTransitWindow(['System b','System c'],[timingRow('System b',observingEpoch+2/24+10/1440),c],frameTimes);
  assert.equal(edge.planet,null);assert.equal(edge.candidates[0].status,'uncertain');
});

test('timing inference requires dated UTC coverage and does not fill gaps between observing sequences',()=>{
  assert.equal(observationWindows(['2026-09-06']).length,0);
  assert.equal(observationWindows(frameTimes.map(t=>t.replace('Z',''))).length,0);
  assert.equal(observationWindows([...frameTimes,'invalid']).length,0);
  const gapped=frameTimes.filter((_,i)=>i<20||i>100);
  assert.equal(observationWindows(gapped).length,2);
  assert.equal(matchTransitWindow(['System b','System c'],[timingRow('System b'),timingRow('System c',observingEpoch+1)],gapped).planet,null);
});

test('catalogue reads are coalesced and cached by planet names, without observation timestamps',async()=>{
  let reads=0,query;
  const api=load('../src/lib/transit-ephemerides.ts',{}, {URL,AbortSignal,fetch:async url=>{reads++;query=url.searchParams.get('query');return {ok:true,json:async()=>[timingRow('System b'),timingRow('System c')]};}});
  const [a,b]=await Promise.all([api.transitEphemerides(['System b','System c']),api.transitEphemerides(['System c','System b'])]);
  assert.equal(reads,1);assert.equal(a.length,2);assert.equal(a,b);
  await api.transitEphemerides(['System b','System c']);assert.equal(reads,1);
  assert.ok(query.includes("from ps where pl_name in"));assert.ok(!query.includes('2026-09-06'));
});

test('timing endpoint checks authentication and validates inputs before catalogue work',async()=>{
  let allowed=false,reads=0;
  const route=load('../src/app/api/planet-transit-window/route.ts',{
    'next/server':{NextResponse:{json:(body,options)=>Response.json(body,options)}},
    '@/lib/session':{requireUser:async()=>{if(!allowed)throw new Response('Sign in',{status:401});return {id:'owner'};},assertSameOrigin(){}},
    '@/lib/planet-identity':{planetIdentities:async()=>[{name:'System b'},{name:'System c'}]},
    '@/lib/transit-ephemerides':{transitEphemerides:async()=>{reads++;return [timingRow('System b'),timingRow('System c',observingEpoch+1)];}},
    '@/lib/transit-window':{matchTransitWindow},
  },{Response});
  const req=body=>new Request('https://example.test/api/planet-transit-window',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  assert.equal((await route.POST(req({name:'System',times:frameTimes}))).status,401);assert.equal(reads,0);
  allowed=true;
  assert.equal((await route.POST(req({name:'System',times:[4]}))).status,422);assert.equal(reads,0);
  const response=await route.POST(req({name:'System',times:frameTimes}));
  assert.equal((await response.json()).planet,'System b');assert.equal(response.headers.get('Cache-Control'),'private, no-store');
});
