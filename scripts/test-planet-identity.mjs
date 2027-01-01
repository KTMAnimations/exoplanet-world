import { recommendPlanet, targetMetadataKeys } from "../src/lib/planet-recommendation.ts";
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

test('archive labels reach NASA spelled the way it resolves them', async () => {
  for (const [retrieved, planets] of [['2000-01-01', snapshot.planets], [new Date().toISOString().slice(0, 10), []]]) {
    const requests = [];
    const { planetIdentities } = load('../src/lib/planet-identity.ts', {
      '@/lib/finder-chart': { planetCatalogKey }, '@/lib/reference-aids': { catalogHost },
      '@/data/nasa-planet-names.json': { default: { ...snapshot, retrieved, planets } },
    }, { URL, AbortSignal, fetch: async url => {
      requests.push(url.searchParams.get('objname'));
      return { ok: true, json: async () => ({ manifest: { lookup_status: 'OK' }, system: { objects: { planet_set: { planets: {
        b: alias('LHS 1678 b', ['LHS 1678 b', 'TOI-696.01']), c: alias('LHS 1678 c', ['LHS 1678 c']) } } } } }) };
    } });
    assert.equal((await planetIdentities('lhs-1678b'))[0].name, 'LHS 1678 b');
    assert.match(requests[0], /^(LHS 1678 b|lhs-1678 b)$/);
  }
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
      //odd spelling so cache cannot hide failures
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

const {matchTransitWindow,observationWindows,siblingTransits,siblingSummary,exoticEphemeris,exoticMidpoint,exoticSearch,publishedTransit,referenceName,referenceUrl,predictionOffsetMinutes,archiveTransitCoverage,archiveTransitNotes}=await import('../src/lib/transit-window.ts');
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
  for(const missing of [{pl_trandur:null},{pl_tranmiderr1:0,pl_tranmiderr2:0},{pl_orbperlim:1},{pl_tsystemref:'JD'},{ttv_flag:1},{pl_orbper:null}]){
    assert.equal(matchTransitWindow(['System b','System c'],[b,{...c,...missing}],frameTimes).planet,null,JSON.stringify(missing));
  }
});

test('BJD and HJD on any time scale are compared like BJD_TDB, but plain JD is not',()=>{
  const c=timingRow('System c',observingEpoch+1);
  for(const system of ['BJD','BJD-UTC','BJD/TDB','HJD','HJD-UTC','UTC-BJD']) assert.equal(matchTransitWindow(['System b','System c'],[{...timingRow('System b'),pl_tsystemref:system},c],frameTimes).planet,'System b',system);
  const jd=matchTransitWindow(['System b','System c'],[{...timingRow('System b'),pl_tsystemref:'JD'},c],frameTimes);
  assert.deepEqual([jd.candidates[0].status,jd.candidates[0].windows],['uncertain',null]);
});

test('propagated uncertainty, conflicting papers and padded-only overlaps are never certain transits',()=>{
  const c=timingRow('System c',observingEpoch+1),unbounded={...timingRow('System c'),pl_tranmiderr1:0,pl_tranmiderr2:0};
  const old={...timingRow('System b',observingEpoch-40000),pl_orbpererr1:0.0001,pl_orbpererr2:-0.0001};
  assert.deepEqual(matchTransitWindow(['System b','System c'],[old,c],frameTimes).candidates[0].windows,null);
  const conflicting=matchTransitWindow(['System b','System c'],[timingRow('System b'),timingRow('System b',observingEpoch+1),c],frameTimes);
  assert.equal(conflicting.candidates[0].status,'uncertain');assert.match(conflicting.candidates[0].reason,/disagree/);
  //frames end before possible transit start
  const b=timingRow('System b',observingEpoch+2/24+50/1440);
  const edge=matchTransitWindow(['System b','System c'],[b,c],frameTimes);
  assert.equal(edge.candidates[0].status,'uncertain');assert.equal(edge.candidates[0].windows.length,1);
  //selected only because other transit ruled out
  assert.equal(edge.planet,'System b');assert.equal(edge.reason,'Selected System b: the only planet that may transit during these frames.');
  for(const rows of [[old,unbounded],[b,unbounded],[b,timingRow('System c',observingEpoch+2/24+50/1440)]]) assert.equal(matchTransitWindow(['System b','System c'],rows,frameTimes).planet,null);
});

test('frames certainly inside a transit select its planet even when they miss the midpoint',()=>{
  //transit certainly under way before frames end
  const partial=matchTransitWindow(['System b','System c'],[timingRow('System b',observingEpoch+2/24+10/1440),timingRow('System c',observingEpoch+1)],frameTimes);
  assert.equal(partial.planet,'System b');assert.match(partial.reason,/only planet certain to transit/);
  //two frames are not enough
  const grazing=matchTransitWindow(['System b','System c'],[timingRow('System b',observingEpoch+2/24+36/1440),timingRow('System c',observingEpoch+1)],frameTimes);
  assert.equal(grazing.candidates[0].status,'uncertain');assert.match(grazing.reason,/only planet that may transit/);
});

test('TOI-4600 b is selected for its real LCO egress, using NASA rows labelled BJD',()=>{
  const fixture=JSON.parse(readFileSync(new URL('./fixtures/toi-4600-transit-window.json',import.meta.url),'utf8'));
  const times=fixture.times.map(time=>`${time}Z`);
  const answer=matchTransitWindow(['TOI-4600 b','TOI-4600 c'],fixture.rows,times);
  assert.equal(answer.planet,'TOI-4600 b');
  assert.deepEqual(answer.candidates.map(c=>[c.status,c.windows.length]),[['overlap',1],['outside',0]]);
  //precise ephemeris puts midpoint before first frame
  const first=Date.parse(times[0])/86400000+2440587.5;
  assert.ok(answer.candidates[0].windows.every(([start,end])=>(start+end)/2<first));
  const siblings=siblingTransits(answer,'TOI-4600 b',times.map((time,i)=>({path:`frame-${i}`,time})));
  assert.deepEqual(siblings,{frames:{},coincident:[],unknown:[],separable:true});
  assert.equal(siblingSummary(siblings,'TOI-4600 b',[]),'');
});

test('a prediction contradicting another keeps its planet from being ruled out, even when it is incomplete',()=>{
  //incomplete row places transit complete rules out
  const c={...timingRow('System c'),ttv_flag:1};
  for(const incomplete of [{pl_trandur:null},{pl_tsystemref:'JD'},{pl_tranmiderr1:null,pl_tranmiderr2:null}]){
    const answer=matchTransitWindow(['System b','System c'],[timingRow('System b',observingEpoch+1),{...timingRow('System b'),...incomplete},c],frameTimes);
    assert.equal(answer.planet,null,JSON.stringify(incomplete));
    assert.equal(answer.candidates[0].status,'uncertain');assert.match(answer.candidates[0].reason,/disagree/);
  }
  //agreeing incomplete rows do not
  assert.equal(matchTransitWindow(['System b','System c'],[timingRow('System b'),{...timingRow('System b',observingEpoch+400),pl_trandur:null},timingRow('System c',observingEpoch+1)],frameTimes).planet,'System b');
});

test('the most precise prediction decides when looser ones agree, and one allowing every phase is ignored',()=>{
  const loose=(name,epoch)=>({...timingRow(name,epoch-2000),pl_orbpererr1:0.0002,pl_orbpererr2:-0.0002});
  //precise prediction after frames and looser paper
  const answer=matchTransitWindow(['System b','System c'],[timingRow('System b'),loose('System b',observingEpoch),timingRow('System c',observingEpoch+0.3),loose('System c',observingEpoch+0.3)],frameTimes);
  assert.equal(answer.planet,'System b');assert.match(answer.reason,/only planet certain to transit/);
  assert.deepEqual(answer.candidates.map(c=>[c.status,c.windows.length]),[['overlap',1],['outside',0]]);
  const anyPhase={...timingRow('System c',observingEpoch-2000),pl_orbpererr1:0.01,pl_orbpererr2:-0.01};
  assert.equal(matchTransitWindow(['System b','System c'],[timingRow('System b'),timingRow('System c',observingEpoch+1),anyPhase],frameTimes).planet,'System b');
});

test('55 Cnc e, its only planet with a published transit, is selected for real LCO frames that miss the transit',()=>{
  const fixture=JSON.parse(readFileSync(new URL('./fixtures/55-cnc-transit-window.json',import.meta.url),'utf8'));
  const names=['55 Cnc b','55 Cnc c','55 Cnc d','55 Cnc e','55 Cnc f'],times=fixture.times.map(time=>`${time}Z`);
  const answer=matchTransitWindow(names,fixture.rows,times);
  assert.equal(answer.planet,'55 Cnc e');
  assert.equal(answer.reason,'Selected 55 Cnc e, the only planet in this system with a published transit. Its predicted transits fall outside these frames.');
  assert.ok(answer.candidates.every(c=>c.status==='outside'));
  assert.equal(matchTransitWindow(names,fixture.rows,[]).planet,'55 Cnc e');
});

test('another planet’s separate dip is cut, while a coinciding or unbounded one is only reported',()=>{
  //two planets with different transit possibilities
  const b=timingRow('System b',observingEpoch-1/24);
  const c={...timingRow('System c',observingEpoch+1.75/24),pl_trandur:1,pl_trandurerr1:0.01,pl_trandurerr2:-0.01,pl_tranmiderr1:0.005,pl_tranmiderr2:-0.005};
  const timed=frameTimes.map((time,i)=>({path:`f${i}`,time}));
  const separate=matchTransitWindow(['System b','System c'],[b,c],frameTimes);
  assert.equal(separate.planet,'System b');assert.equal(separate.candidates[1].status,'uncertain');
  const cut=siblingTransits(separate,'System b',timed);
  const [start,end]=separate.candidates[1].windows[0];
  const inside=timed.filter(({time})=>{const day=Date.parse(time)/86400000+2440587.5;return day>=start&&day<=end;}).map(({path})=>path);
  assert.ok(inside.length>20&&inside.length<121);
  assert.deepEqual(Object.keys(cut.frames),inside);assert.ok(Object.values(cut.frames).every(name=>name==='System c'));
  assert.equal(cut.separable,true);
  assert.equal(siblingSummary(cut,'System b',inside),`Excluded ${inside.length} frames when System c may be in transit.`);
  assert.equal(siblingSummary(cut,'System b',inside.slice(1)),'Excluded '+(inside.length-1)+' frames when System c may be in transit. 1 kept frame is flagged: System c may be in transit.');
  //uncertain planet flags frames instead of cutting
  assert.equal(siblingTransits(separate,'System c',timed).separable,false);
  //other planet may already be in transit
  const coinciding=matchTransitWindow(['System b','System c'],[b,{...c,pl_tranmid:observingEpoch+1/24}],frameTimes);
  assert.equal(coinciding.planet,null);assert.match(coinciding.reason,/System c may transit at the same time as System b/);
  const reported=siblingTransits(coinciding,'System b',timed);
  assert.equal(reported.separable,false);assert.deepEqual(reported.coincident,['System c']);
  assert.match(siblingSummary(reported,'System b',[]),/^System c may transit at the same time as System b; one EXOTIC fit would combine both dips\. \d+ kept frames are flagged/);
  const unknown=matchTransitWindow(['System b','System c'],[b,{...c,pl_tranmiderr1:0,pl_tranmiderr2:0}],frameTimes);
  assert.equal(unknown.planet,null);assert.match(unknown.reason,/cannot rule out a dip from System c/);
  assert.equal(siblingSummary(siblingTransits(unknown,'System b',timed),'System b',[]),'Published transit times cannot rule out a dip from System c.');
});

test('a planet with no published transit cannot block the selection',()=>{
  const answer=matchTransitWindow(['System b','System c'],[timingRow('System b'),{...timingRow('System c'),tran_flag:0}],frameTimes);
  assert.equal(answer.planet,'System b');assert.deepEqual(answer.candidates[1],{name:'System c',status:'outside',reason:'No transit has been published.',windows:[]});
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

test('a full fit can serve timing but timing never replaces stellar measurements', async () => {
  const queries = [];
  let now = Date.now();
  const api = load('../src/lib/transit-ephemerides.ts', {}, { URL, AbortSignal, Date: { now: () => now },
    fetch: async url => {
      const query = url.searchParams.get('query');
      queries.push(query);
      return { ok: true, json: async () => [{ ...timingRow('System b'), ...(query.includes('st_teff') && { st_teff: 6000 }) }] };
    } });
  const names = ['System b'];
  const initial = await api.transitEphemerides(names);
  assert.equal(initial[0].st_teff, undefined);
  assert.equal((await api.transitEphemerides(names, true))[0].st_teff, 6000);
  assert.equal(queries.length, 2);
  for (const field of ['st_teff','st_logg','st_rad','st_mass','pl_trandep','pl_ratror','pl_radj','pl_ratdor']) {
    assert.ok(queries[1].includes(field + ',' + field + 'lim'));
  }
  now += 3_600_001;
  const [full, timing] = await Promise.all([api.transitEphemerides(names, true), api.transitEphemerides(names)]);
  assert.equal(full, timing);
  assert.equal(await api.transitEphemerides(names), full);
  assert.equal(queries.length, 3);
});

test('an unavailable full fit does not block a narrower timing lookup', async () => {
  const queries = [];
  const api = load('../src/lib/transit-ephemerides.ts', {}, { URL, AbortSignal,
    fetch: async url => {
      const query = url.searchParams.get('query');
      queries.push(query);
      if (query.includes('st_teff')) throw Error('fit service unavailable');
      return { ok: true, json: async () => [timingRow('System b')] };
    } });
  const names = ['System b'];
  const fit = assert.rejects(api.transitEphemerides(names, true), /fit service unavailable/);
  const [a, b] = await Promise.all([api.transitEphemerides(names), api.transitEphemerides(names)]);
  await fit;
  assert.equal(queries.length, 2);
  assert.equal(a, b);
  assert.equal(a[0].pl_name, 'System b');
});

test('partial fit reuse respects expiration, exact names and the combined row limit', async () => {
  const queries = [];
  let now = Date.now();
  const api = load('../src/lib/transit-ephemerides.ts', {}, { URL, AbortSignal, Date: { now: () => now },
    fetch: async url => {
      const query = url.searchParams.get('query');
      queries.push(query);
      const names = [...query.matchAll(/'(System [a-z])'/g)].map(match => match[1]);
      return { ok: true, json: async () => names.flatMap(name => Array(500).fill(timingRow(name))) };
    } });
  await api.transitEphemerides(['System b'], true);
  now += 100;
  await assert.rejects(api.transitEphemerides(['System b', 'System c'], true), /Incomplete/);
  assert.match(queries[1], /in \('System c'\)/);
  now += 3_599_900;
  await assert.rejects(api.transitEphemerides(['System b', 'System c'], true), /Incomplete/);
  assert.match(queries[2], /in \('System b'\)/);
  await assert.rejects(api.transitEphemerides(Array(13).fill('System c'), true), /Invalid planet list/);
});

function preflight({ verified = ['System b'], predicted = ['System b'], stale = false, offline = false, firstFit } = {}) {
  const queries = [];
  const retrieved = new Date(Date.now() - (stale ? 31 : 1) * 86_400_000).toISOString();
  const planets = Object.fromEntries(verified.map(name => [name, alias(name, [name])]));
  let release;
  const wait = new Promise(resolve => { release = resolve; });
  const identities = load('../src/lib/planet-identity.ts', {
    '@/lib/finder-chart': { planetCatalogKey }, '@/lib/reference-aids': { catalogHost },
    '@/data/nasa-planet-names.json': { default: { retrieved, planets: predicted.map(name => [name, 'System']) } },
  }, { URL, AbortSignal, fetch: async () => {
    queries.push('alias');
    await wait;
    return { ok: true, json: async () => ({ manifest: { lookup_status: 'OK' }, system: { objects: { planet_set: { planets } } } }) };
  } });
  const transit = load('../src/lib/transit-ephemerides.ts', {}, { URL, AbortSignal, fetch: async url => {
    const query = url.searchParams.get('query');
    const names = [...query.matchAll(/'(System [a-z])'/g)].map(match => match[1]);
    queries.push(names.join(','));
    if (firstFit && names.includes('System b')) await firstFit;
    if (offline) throw Error('TAP offline');
    return { ok: true, json: async () => names.map(name => ({ ...timingRow(name), st_teff: 4500, st_logg: 4,
      pl_ratdor: 10, pl_ratror: name === 'System b' ? .1 : null })) };
  } });
  const checker = load('../src/lib/auto-import-check.ts', {
    '@/lib/candidate-catalog': {}, '@/lib/planet-parameters': { isCandidate: () => false },
    '@/lib/transit-window': { exoticEphemeris, archiveTransitCoverage }, '@/lib/planet-identity': identities,
    '@/lib/transit-ephemerides': transit,
  }, { Response });
  return { queries, release, warm: checker.warmAutoTarget, check: () => checker.autoImportCheck({ target: 'System' }) };
}

test('automatic downloads can fill public caches without making a decision for the next run', async () => {
  const api = preflight();
  const warm = api.warm('SYSTEM');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(api.queries.toSorted(), ['System b', 'alias']);
  api.release();
  assert.equal(await warm, undefined);
  assert.equal(await api.check(), undefined);
  assert.deepEqual(api.queries.toSorted(), ['System b', 'alias']);
  for (const [target, stale] of [['Unknown', false], ['System', true], [null, false], ['x'.repeat(81), false]]) {
    const skipped = preflight({ stale });
    skipped.release();
    await skipped.warm(target);
    assert.deepEqual(skipped.queries, []);
  }
});

test('a speculative catalog failure is retried by the authoritative import check', async () => {
  const api = preflight({ offline: true });
  api.release();
  await api.warm('System');
  const review = await api.check();
  assert.equal(review.status, 409);
  assert.equal((await review.json()).temporary, true);
  assert.equal(api.queries.filter(query => query === 'System b').length, 2);
});

test('a changed confirmed system cannot inherit a fit from a speculative target', async () => {
  const api = preflight({ verified: ['System c'] });
  api.release();
  await api.warm('System');
  const review = await api.check();
  assert.equal(review.status, 409);
  assert.equal((await review.json()).temporary, false);
  assert.deepEqual(api.queries.toSorted(), ['System b', 'System c', 'alias']);
});

test('concurrent preflight overlaps the fresh snapshot with authoritative identity verification', async () => {
  const api = preflight({ verified: ['System b', 'System c'] });
  const both = Promise.all([api.check(), api.check()]);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(api.queries.toSorted(), ['System b', 'alias']);
  api.release();
  assert.deepEqual(await both, [undefined, undefined]);
  assert.equal(await api.check(), undefined);
  assert.deepEqual(api.queries.toSorted(), ['System b', 'System c', 'alias']);
});

test('numeric candidate preflight identifies the exact published fit and still rejects incomplete or flagged rows', async () => {
  const name = 'TOI-1410.01';
  const row = { pl_name: name, hostname: 'TOI-1410', tran_flag: 1, pl_orbper: 1.21687, pl_tranmid: 2458739.72931,
    pl_ratror: .03761441, st_mass: .7941, st_rad: .7558, st_teff: 4635, st_logg: 4.579 };
  const params = await import('../src/lib/planet-parameters.ts');
  const run = async (changes = {}, warnings = []) => {
    const catalog = { candidateCatalogParameters: async () => ({ planet: name, values: {}, warnings }) };
    const checker = load('../src/lib/auto-import-check.ts', {
      '@/lib/candidate-catalog': catalog, '@/lib/planet-parameters': params,
      '@/lib/transit-window': { exoticEphemeris, archiveTransitCoverage },
      '@/lib/planet-identity': { UnresolvedPlanet: class extends Error {}, planetIdentities: async () => [{ name }] },
      '@/lib/transit-ephemerides': { transitEphemerides: async () => [{ ...row, ...changes }] },
    }, { Response });
    const route = load('../src/app/api/candidate-parameters/route.ts', {
      '@/lib/auto-import-check': checker, '@/lib/candidate-catalog': catalog, '@/lib/planet-parameters': params,
      'next/server': { NextResponse: Response },
    }, { Response, URL });
    return route.GET(new Request('https://test/api/candidate-parameters?name=' + name + '&auto=true'));
  };
  assert.deepEqual(await (await run()).json(), { ready: true, published: name });
  for (const changed of [{ pl_name: 'TOI-1410.02' }, { tran_flag: 0 }, { pl_tranmid: null }, { st_mass: null }, { pl_ratror: null }]) {
    const result = await run(changed);
    assert.equal(result.status, 409);
    assert.equal((await result.json()).published, undefined);
  }
  assert.equal((await run({}, ['NASA classifies this object as a false positive or false alarm.'])).status, 409);
});

test('Auto accepts only measured stellar supplements for the same confirmed planet and host', async () => {
  const name = 'EPIC 206317286 b', host = 'EPIC 206317286';
  const orbit = { pl_name: name, hostname: host, tran_flag: 1, pl_orbper: 1.58316, pl_tranmid: 2456978.0822,
    pl_ratdor: 6.1, pl_ratror: 0.0168, st_teff: null, st_logg: null };
  const star = { pl_name: name, hostname: host, tran_flag: 1, st_teff: 4752, st_tefferr1: 138, st_tefferr2: -138,
    st_tefflim: 0, st_logg: 4.596, st_loggerr1: 0.15, st_loggerr2: -0.15, st_logglim: 0 };
  const check = async (stars, planet = orbit) => {
    const queries = [];
    const transit = load('../src/lib/transit-ephemerides.ts', {}, { URL, AbortSignal, fetch: async url => {
      const query = url.searchParams.get('query');
      queries.push(query);
      if (query.includes('from pscomppars')) {
        if (!stars) throw Error('offline');
        return { ok: true, json: async () => stars };
      }
      return { ok: true, json: async () => [planet] };
    } });
    const checker = load('../src/lib/auto-import-check.ts', {
      '@/lib/candidate-catalog': {}, '@/lib/planet-parameters': { isCandidate: () => false },
      '@/lib/transit-window': { exoticEphemeris, archiveTransitCoverage },
      '@/lib/planet-identity': { UnresolvedPlanet: class extends Error {}, planetIdentities: async () => [{ name }] },
      '@/lib/transit-ephemerides': transit,
    }, { Response });
    const result = await checker.autoImportCheck({ target: 'k2-303b' });
    return { queries, body: result && await result.json() };
  };
  const good = await check([star]);
  assert.equal(good.body, undefined);
  assert.equal(good.queries.length, 2);
  assert.match(good.queries[1], /from pscomppars where pl_name in \('EPIC 206317286 b'\)/);
  assert.doesNotMatch(good.queries[1], /pl_orbper|pl_tranmid|pl_ratdor/);
  assert.equal((await check([star], { ...orbit, ...star })).queries.length, 1);
  for (const changes of [{ pl_tranmid: null }, { pl_ratror: null }, { pl_ratdor: null }, { st_tefflim: 1 }, { hostname: null }]) {
    const missing = await check([star], { ...orbit, ...changes });
    assert.equal(missing.queries.length, 1);
    assert.equal(missing.body.review, true);
  }
  for (const changes of [{ hostname: 'Other' }, { tran_flag: 0 }, { st_logglim: 1 }, { st_tefferr1: null }, { st_loggerr2: 0 }])
    assert.equal((await check([{ ...star, ...changes }])).body.review, true);
  for (const rows of [null, [star, star], [{ ...star, pl_name: 'EPIC 206317286 c' }]])
    assert.equal((await check(rows)).body.temporary, true);
});

test('a slower early fit is shared while new verified planets load separately', async () => {
  let finish;
  const firstFit = new Promise(resolve => { finish = resolve; });
  const api = preflight({ verified: ['System b', 'System c'], firstFit });
  const both = Promise.all([api.check(), api.check()]);
  api.release();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(api.queries.toSorted(), ['System b', 'System c', 'alias']);
  finish();
  assert.deepEqual(await both, [undefined, undefined]);
  assert.equal(await api.check(), undefined);
  assert.equal(api.queries.length, 3);
});

test('live names override provisional fits and outdated snapshots stay idle', async () => {
  for (const stale of [false, true]) {
    const api = preflight({ verified: ['System c'], stale });
    const check = api.check();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(api.queries.includes('System b'), !stale);
    api.release();
    const result = await check;
    assert.equal(result.status, 409);
    assert.match((await result.json()).error, /missing/);
    assert.equal(api.queries.at(-1), 'System c');
  }
});

test('a rejected early lookup stays temporary and can be retried', async () => {
  const api = preflight({ offline: true });
  const first = api.check();
  await new Promise(resolve => setImmediate(resolve));
  api.release();
  assert.equal((await (await first).json()).temporary, true);
  assert.equal((await (await api.check()).json()).temporary, true);
  assert.equal(api.queries.filter(name => name === 'System b').length, 2);
});

test('timing endpoint checks authentication and validates inputs before catalogue work',async()=>{
  let allowed=false,reads=0,planets,failCatalog=false;const identities=[];
  const route=load('../src/app/api/planet-transit-window/route.ts',{
    'next/server':{NextResponse:{json:(body,options)=>Response.json(body,options)}},
    '@/lib/session':{requireUser:async()=>{if(!allowed)throw new Response('Sign in',{status:401});return {id:'owner'};},assertSameOrigin(){}},
    '@/lib/planet-identity':{planetIdentities:async name=>{identities.push(name);return name==='System b'?[{name:'System b'}]:[{name:'System b'},{name:'System c'}];}},
    '@/lib/reference-aids':{catalogHost},
    '@/lib/transit-ephemerides':{transitEphemerides:async names=>{reads++;planets=names;if(failCatalog)throw Error('Offline');return [timingRow('System b'),timingRow('System c',observingEpoch+1)];}},
    '@/lib/transit-window':{matchTransitWindow,exoticEphemeris},
    '@/lib/planet-recommendation':{recommendPlanet,targetMetadataKeys},
    '@/lib/published-transit-events':{publishedTransitEvents:()=>[]},
    '@/lib/local-runner-server':{requireLocalDevice:async()=>{if(!allowed)throw new Response('Unauthorized',{status:401});}},
  },{Response});
  const req=body=>new Request('https://example.test/api/planet-transit-window',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  assert.equal((await route.POST(req({name:'System',times:frameTimes}))).status,401);assert.equal(reads,0);
  allowed=true;
  assert.equal((await route.POST(req({name:'System',times:[4]}))).status,422);assert.equal(reads,0);
  const response=await route.POST(req({name:'System',times:frameTimes}));
  const payload=await response.json();assert.equal(payload.planet,'System b');assert.equal(response.headers.get('Cache-Control'),'private, no-store');
  assert.deepEqual(payload.ephemerides['System b'],{period:4,tranmid:observingEpoch,duration:2,periodUncertainty:0.000001,tranmidUncertainty:0.0001},'The review receives the ephemeris EXOTIC will use');
  //named planet checked against its system
  const named=await (await route.POST(req({name:'System b',times:frameTimes}))).json();
  assert.deepEqual(identities.slice(-2),['System b','System']);assert.deepEqual([...planets],['System b','System c']);
  assert.deepEqual(named.candidates.map(candidate=>candidate.name),['System b','System c']);
  assert.equal((await route.POST(req({name:'System',times:frameTimes,metadata:[{key:'PASSWORD',value:'no'}]}))).status,422);
  const device=req({name:'System',times:frameTimes,metadata:[{key:'GROUPID',value:'System c'}]});device.headers.set('Authorization','Bearer device');
  const devicePayload=await (await route.POST(device)).json();assert.equal(devicePayload.recommendation.name,'System c');
  assert.equal(devicePayload.recommendation.confidence,'low','Conflicting timing must be shown');
  failCatalog=true;
  const outage=await route.POST(req({name:'System',times:frameTimes,metadata:[{key:'GROUPID',value:'System c'}]}));
  assert.equal(outage.status,200);assert.equal((await outage.json()).recommendation.name,'System c');

});


test('the review warns when no EXOTIC-predicted mid-transit falls in the frames', () => {
  //liverpool kepler 47 night with linear ephemeris
  const times = Array.from({ length: 90 }, (_, i) => new Date(Date.parse('2025-08-12T03:00:55.737Z') + i * 50000).toISOString());
  const rows = [
    { pl_name: 'Kepler-47 b', tran_flag: 1, default_flag: 1, pl_pubdate: '2019-05', pl_orbper: 49.4643, pl_tranmid: 2454968.6427 },
    { pl_name: 'Kepler-47 b', tran_flag: 1, default_flag: 0, pl_pubdate: '2012-08', pl_orbper: 49.514, pl_tranmid: 2455000 },
  ];
  const ephemeris = exoticEphemeris(rows, 'Kepler-47 b');
  assert.deepEqual(ephemeris, { period: 49.4643, tranmid: 2454968.6427, duration: null, periodUncertainty: 0, tranmidUncertainty: 0 }, 'EXOTIC reads the newest publication');
  const outside = exoticMidpoint(times, ephemeris);
  assert.equal(outside.inside, false);
  assert.equal(outside.after, true);
  assert.ok(Math.abs(outside.distance - 4.66) < 0.05, `nearest predicted transit about 4.7 days later, got ${outside.distance}`);
  //missing value comes from next publication
  assert.deepEqual(exoticEphemeris([{ ...rows[0], pl_tranmid: null }, rows[1]], 'Kepler-47 b'), { period: 49.4643, tranmid: 2455000, duration: null,
    periodUncertainty: 0, tranmidUncertainty: 0, periodReference: null, tranmidReference: null,
    published: { period: 49.514, tranmid: 2455000, periodError: null, tranmidError: null, reference: null, url: null } });
  assert.equal(exoticEphemeris(rows, 'Kepler-47 c'), null);
  //midpoint within clock allowance raises no warning
  const start = Date.parse(times[0]) / 86400000 + 2440587.5, end = Date.parse(times.at(-1)) / 86400000 + 2440587.5;
  assert.equal(exoticMidpoint(times, { period: 3, tranmid: (start + end) / 2 }).inside, true);
  assert.equal(exoticMidpoint(times, { period: 3, tranmid: end + 15 / 1440 }).inside, true);
  const justAfter = exoticMidpoint(times, { period: 3, tranmid: end + 0.1 });
  assert.equal(justAfter.inside, false); assert.equal(justAfter.after, true);
  assert.ok(Math.abs(justAfter.distance - 0.1) < 1e-6);
  const justBefore = exoticMidpoint(times, { period: 3, tranmid: start - 0.2 });
  assert.equal(justBefore.after, false); assert.ok(Math.abs(justBefore.distance - 0.2) < 1e-6);
  assert.equal(exoticMidpoint(times, null), null);
  assert.equal(exoticMidpoint(times.slice(0, 2), ephemeris), null, 'Too few timed frames is no evidence');
});


test("EXOTIC's ephemeris follows its own row order, newest publication first, not NASA's default row", () => {
  //nasa table values for l 98-59 b
  const link = (code, label) => `<a refstr=X href=https://ui.adsabs.harvard.edu/abs/${code}/abstract target=ref>${label}</a>`;
  const row = (pl_pubdate, default_flag, pl_refname, pl_orbper, periodError, pl_tranmid, tranmidError) => ({ pl_name: 'L 98-59 b', tran_flag: 1, default_flag, pl_pubdate, pl_refname,
    pl_orbper, pl_orbpererr1: periodError, pl_orbpererr2: periodError && -periodError, pl_orbperlim: pl_orbper ? 0 : null,
    pl_tranmid, pl_tranmiderr1: tranmidError, pl_tranmiderr2: tranmidError && -tranmidError, pl_tranmidlim: pl_tranmid ? 0 : null, pl_trandur: pl_tranmid ? 0.9569 : null });
  const rows = [
    row('2025-09', 1, link('2025AJ....170..176C', 'Cadieux et al. 2025'), 2.253114, 4e-7, 2458366.17056, 0.00024),
    row('2026-02', 0, link('2026AN....34770059S', 'Schwarz et al. 2026'), 2.25311419, 1.8e-7, 2458354.90515, 0.00012),
    row('2026-05', 0, link('2026arXiv260500001W', 'Weisserman et al. 2026'), 2.25, null, null, null),
    row('2021-09', 0, link('2021A&A...653A..41D', 'Demangeon et al. 2021'), 2.2531136, 0.0000012, 2458366.17067, 0.00036),
  ];
  const ephemeris = exoticEphemeris(rows, 'L 98-59 b');
  assert.equal(ephemeris.period, 2.25, 'the newest row gives only a rounded period');
  assert.equal(ephemeris.tranmid, 2458354.90515, 'so the time comes from the next publication');
  assert.ok(Math.abs(ephemeris.periodUncertainty - 1.8e-7) < 1e-12 && Math.abs(ephemeris.tranmidUncertainty - 0.00012) < 1e-12, 'and so do both uncertainties');
  assert.deepEqual([ephemeris.periodReference, ephemeris.tranmidReference], ['Weisserman et al. 2026', 'Schwarz et al. 2026']);
  assert.deepEqual(ephemeris.published, { period: 2.25311419, tranmid: 2458354.90515, periodError: 1.8e-7, tranmidError: 0.00012,
    reference: 'Schwarz et al. 2026', url: 'https://ui.adsabs.harvard.edu/abs/2026AN....34770059S/abstract' });
  //the lco night window
  const first = Date.parse('2025-01-24T20:03:00Z') / 86400000 + 2440587.5, last = Date.parse('2025-01-24T22:43:00Z') / 86400000 + 2440587.5;
  const search = exoticSearch(ephemeris, first, last);
  assert.equal(search.mid.toFixed(5), '2460699.40515', "EXOTIC's recorded mid-transit prior");
  assert.ok(search.halfWidth * 1440 > 10 && search.halfWidth * 1440 < 20, `a search of about a quarter hour either side, got ${search.halfWidth * 1440} min`);
  const transit = publishedTransit(ephemeris, first, last);
  assert.equal(transit.mid.toFixed(3), '2460700.397', "Schwarz et al.'s own period puts the transit in the frames");
  assert.equal(transit.inside, true); assert.equal(transit.missed, true);
  assert.ok(Math.abs(transit.uncertainty - (0.00012 + 1041 * 1.8e-7)) < 1e-9);
  //day earlier predicted time but no publication
  const earlier = publishedTransit(ephemeris, first - 1, last - 1);
  assert.equal(earlier.inside, false); assert.equal(earlier.missed, true); assert.equal(earlier.mid.toFixed(3), '2460700.397');
  //single publication is not second guessed
  const single = exoticEphemeris(rows.filter(entry => entry.pl_pubdate !== '2026-05'), 'L 98-59 b');
  assert.equal(single.period, 2.25311419); assert.equal(single.published, undefined);
  assert.equal(publishedTransit(single, first, last), null);
  //same month keeps nasa order
  const undated = exoticEphemeris([rows[1], { ...rows[0], pl_pubdate: null }], 'L 98-59 b');
  assert.equal(undated.period, 2.253114);
  assert.equal(exoticEphemeris([{ ...rows[0], pl_pubdate: '2026-02' }, rows[1]], 'L 98-59 b').period, 2.253114);
  assert.equal(exoticEphemeris([rows[1], { ...rows[0], pl_pubdate: '2026-02' }], 'L 98-59 b').period, 2.25311419);
  //limit is not a measurement
  const limited = exoticEphemeris([rows[2], { ...rows[1], pl_orbperlim: 1 }, rows[0]], 'L 98-59 b');
  assert.equal(limited.published.reference, 'Cadieux et al. 2025');
  //search capped at quarter period
  assert.equal(exoticSearch({ period: 4, tranmid: first, periodUncertainty: 1, tranmidUncertainty: 1 }, first, last).halfWidth, 1);
  assert.equal(exoticSearch({ period: 4, tranmid: first }, first, last).halfWidth, 0);
  assert.equal(referenceName('<a refstr=G href=https://ui.adsabs.harvard.edu/abs/2019A&A/abstract target=ref>Gajdo&scaron; &amp; Su&aacute;rez Mascare&ntilde;o et al. 2019</a>'), 'Gajdoš & Suárez Mascareño et al. 2019');
  assert.equal(referenceName('Ak&#x131;n &#321;x'), 'Akın Łx'); assert.equal(referenceName(null), null); assert.equal(referenceName('<a></a>'), null);
  assert.equal(referenceUrl('<a href=javascript:alert(1)>x</a>'), null); assert.equal(referenceUrl('<a href=http://example.test/a>x</a>'), null);
});

test('the published-transit endpoint reports a transit EXOTIC would search away from', async () => {
  let allowed = false, reads = 0, offline = false;
  const row = (pl_pubdate, label, pl_orbper, periodError, pl_tranmid, tranmidError) => ({ pl_name: 'L 98-59 b', tran_flag: 1, pl_pubdate,
    pl_refname: `<a refstr=X href=https://ui.adsabs.harvard.edu/abs/${label.replace(/\W/g, '')}/abstract target=ref>${label}</a>`,
    pl_orbper, pl_orbpererr1: periodError, pl_orbpererr2: periodError && -periodError, pl_orbperlim: 0,
    pl_tranmid, pl_tranmiderr1: tranmidError, pl_tranmiderr2: tranmidError && -tranmidError, pl_tranmidlim: pl_tranmid ? 0 : null });
  const rows = [row('2026-05', 'Weisserman et al. 2026', 2.25, null, null, null), row('2026-02', 'Schwarz et al. 2026', 2.25311419, 1.8e-7, 2458354.90515, 0.00012)];
  const route = load('../src/app/api/published-transit/route.ts', {
    'next/server': { NextResponse: { json: (body, options) => Response.json(body, options) } },
    '@/data/published-transit-events.json': { default: { offset: 2450000, source: 'https://doi.org/10.1/forecast', planets: { 'TRAPPIST-1 f': [[7634.577744, 0.00043249]] } } },
    '@/lib/session': { requireUser: async () => { if (!allowed) throw new Response('Sign in', { status: 401 }); return { id: 'owner' }; } },
    '@/lib/transit-ephemerides': { transitEphemerides: async names => { reads++; if (offline) throw Error('NASA offline'); return names[0] === 'L 98-59 b' ? rows : []; } },
    '@/lib/transit-window': { exoticEphemeris, publishedTransit },
  }, { Response, URL, Number });
  const get = (planet, start, end) => route.GET(new Request(`https://example.test/api/published-transit?${new URLSearchParams({ planet, start: String(start), end: String(end) })}`));
  const first = Date.parse('2025-01-24T20:03:00Z') / 86400000 + 2440587.5, last = Date.parse('2025-01-24T22:43:00Z') / 86400000 + 2440587.5;
  assert.equal((await get('L 98-59 b', first, last)).status, 401); assert.equal(reads, 0);
  allowed = true;
  assert.equal((await get('L 98-59 b', last, first)).status, 422); assert.equal(reads, 0);
  const { events, paired, verifiedEphemeris } = await (await get('L 98-59 b', first, last)).json();
  assert.deepEqual(events, []);
  assert.equal(verifiedEphemeris, null);
  assert.equal(paired.midpoint.toFixed(3), '2460700.397'); assert.equal(paired.searched.toFixed(5), '2460699.40515'); assert.equal(paired.inside, true);
  assert.deepEqual([paired.period, paired.periodUncertainty, paired.reference, paired.periodReference, paired.tranmidReference, paired.url],
    [2.25311419, 1.8e-7, 'Schwarz et al. 2026', 'Weisserman et al. 2026', 'Schwarz et al. 2026', 'https://ui.adsabs.harvard.edu/abs/Schwarzetal2026/abstract']);
  const missing = await (await get('WASP-12 b', first, last)).json();
  assert.equal(missing.paired, null); assert.equal(missing.verifiedEphemeris, null);
  rows.shift();
  const single = await (await get('L 98-59 b', first, last)).json();
  assert.deepEqual(single.events, []); assert.equal(single.paired, null);
  assert.deepEqual(single.verifiedEphemeris, exoticEphemeris(rows, 'L 98-59 b'));
  offline = true;
  const outage = await get('L 98-59 b', first, last);
  const fallback = await outage.json();
  assert.equal(outage.status, 200); assert.deepEqual(fallback.events, []);
  assert.equal(fallback.paired, null); assert.equal(fallback.verifiedEphemeris, null);
  //forecast used as published without nasa rows
  const before = reads, forecast = await (await get('TRAPPIST-1 f', 2457634.4, 2457634.7)).json();
  assert.deepEqual(forecast.events, [{ midpoint: 2457634.577744, uncertainty: 0.00043249 }]); assert.equal(forecast.paired, null); assert.equal(reads, before);
  assert.equal(forecast.verifiedEphemeris, null);
});

test('a transit between disconnected visits must miss every exposure despite timing uncertainty', async () => {
  const { transitBetweenVisits } = await import('../src/lib/transit-window.ts');
  const stamp = value => '2010-11-25T' + value + 'Z';
  const times = ['01:03:54.900', '01:04:06.700', '01:04:18.500', '01:08:03.100',
    '06:42:46.700', '06:48:28.600', '06:49:28.400', '06:50:19.500'].map(stamp);
  const ephemeris = { period: 3.53272912, tranmid: 2456850.43601, duration: 3.44312,
    periodUncertainty: 4.5e-7, tranmidUncertainty: 0.00015 };
  const candidate = { status: 'outside', windows: [] };
  assert.equal(transitBetweenVisits(times, ephemeris, candidate), true);
  for (const extra of ['01:40:00', '03:54:00', '06:10:00'])
    assert.equal(transitBetweenVisits([...times, stamp(extra)], ephemeris, candidate), false);
  for (const changed of [{ status: 'uncertain' }, { status: 'overlap' }, { windows: null }, { windows: [[2455525.54, 2455525.79]] }])
    assert.equal(transitBetweenVisits(times, ephemeris, { ...candidate, ...changed }), false);
  for (const changed of [{ duration: null }, { periodUncertainty: 0 }, { periodUncertainty: 0.000005 }, { published: null }])
    assert.equal(transitBetweenVisits(times, { ...ephemeris, ...changed }, candidate), false);
  assert.equal(transitBetweenVisits(times.slice(0, 3), ephemeris, candidate), false);
  assert.equal(transitBetweenVisits([...times, 'invalid'], ephemeris, candidate), false);
});

test('a cloud gap can remove a transit despite coverage on both sides', async () => {
  const { transitLostToGap } = await import('../src/lib/transit-window.ts');
  const stamp = time => '2026-12-22T' + time + 'Z';
  const times = ['07:36:46','07:39:46','07:42:46','07:45:46','07:48:46','08:06:46','08:09:46',
    '08:15:45','08:18:45','08:27:45','08:30:45','08:33:45','12:18:45','12:21:45','12:24:45','12:27:45','12:30:45','12:33:46'].map(stamp);
  const ephemeris = { period: 1.09141866569, tranmid: 2459550.24314946, duration: 3.001,
    periodUncertainty: 1.659e-8, tranmidUncertainty: 4.447e-5 };
  const mid = ephemeris.tranmid + 1692 * ephemeris.period;
  const candidate = { status: 'overlap', windows: [[mid - 111/1440, mid + 111/1440]] };
  assert.equal(transitLostToGap(times, ephemeris, candidate), true);
  for (const extra of ['08:57:00', '10:08:51', '11:21:32'])
    assert.equal(transitLostToGap([...times, stamp(extra)], ephemeris, candidate), false);
  for (const changed of [{ status: 'uncertain' }, { windows: null }, { windows: [candidate.windows[0], candidate.windows[0]] },
    { windows: [[mid - 140/1440, mid + 140/1440]] }])
    assert.equal(transitLostToGap(times, ephemeris, { ...candidate, ...changed }), false);
  for (const changed of [{ duration: null }, { periodUncertainty: 0 }, { tranmidUncertainty: 0.02 }, { published: null }])
    assert.equal(transitLostToGap(times, { ...ephemeris, ...changed }, candidate), false);
  assert.equal(transitLostToGap([...times, 'invalid'], ephemeris, candidate), false);
});

test('frames holding only part of a transit are told apart from frames with none', () => {
  const times = Array.from({ length: 60 }, (_, i) => new Date(Date.parse('2026-10-01T03:00:00Z') + i * 60000).toISOString());
  const first = Date.parse(times[0]) / 86400000 + 2440587.5, last = Date.parse(times.at(-1)) / 86400000 + 2440587.5;
  //toi 4600 b midpoint before the frames
  const egress = exoticMidpoint(times, { period: 82.6869, tranmid: first - 1.2 / 24, duration: 7.54 });
  assert.equal(egress.inside, false); assert.equal(egress.partial, 'egress');
  assert.ok(Math.abs(egress.before * 24 - 1.2) < 1e-6);
  //next transit start so fits previous one
  const ingress = exoticMidpoint(times, { period: 82.6869, tranmid: last + 2 / 24, duration: 7.54 });
  assert.equal(ingress.partial, 'ingress'); assert.ok(Math.abs(ingress.next * 24 - 2) < 1e-6);
  //beyond half duration nothing in frames
  assert.equal(exoticMidpoint(times, { period: 82.6869, tranmid: first - 5 / 24, duration: 7.54 }).partial, null);
  assert.equal(exoticMidpoint(times, { period: 82.6869, tranmid: first - 1.2 / 24, duration: null }).partial, null, 'Unknown durations stay a warning');
});

test('archive listings flag the real TOI-4600 b LCO night from its first and last frame times',()=>{
  const fixture=JSON.parse(readFileSync(new URL('./fixtures/toi-4600-transit-window.json',import.meta.url),'utf8'));
  const first=`${fixture.times[0]}Z`,last=`${fixture.times.at(-1)}Z`;
  const coverage=row=>archiveTransitCoverage(first,last,exoticEphemeris([row],row.pl_name));
  const [newer,older]=fixture.rows.filter(row=>row.pl_name==='TOI-4600 b');
  //two ephemerides disagree on midpoint position
  assert.equal(coverage(older).kind,'egress');assert.equal((coverage(older).before*24).toFixed(1),'1.5');
  assert.equal(coverage(newer).kind,'late-start');assert.equal((coverage(newer).missed*24).toFixed(1),'3.9');
  assert.deepEqual(archiveTransitNotes([{name:'TOI-4600 b',coverage:coverage(older)}]),[{level:'warning',text:'Transit end only'}]);
  assert.deepEqual(archiveTransitNotes([{name:'TOI-4600 b',coverage:coverage(newer)}]),[{level:'note',text:'No baseline before transit'}]);
  //listed by host so only b named
  const c=fixture.rows.find(row=>row.pl_name==='TOI-4600 c');
  assert.deepEqual(archiveTransitNotes([{name:'TOI-4600 b',coverage:coverage(older)},{name:'TOI-4600 c',coverage:coverage(c)}]),
    [{level:'warning',text:'TOI-4600 b: transit end only'}]);
});

test('archive transit coverage separates full, partial and missed transits',()=>{
  const at=hours=>new Date(Date.parse('2026-09-06T04:00:00Z')+hours*3600_000).toISOString();
  const ephemeris={period:4,tranmid:observingEpoch,duration:2};
  const check=(start,end,value=ephemeris)=>archiveTransitCoverage(at(start),at(end),value);
  const note=(start,end,value)=>archiveTransitNotes([{name:'System b',coverage:check(start,end,value)}])[0];
  assert.deepEqual(check(-2,2),{kind:'full'});
  assert.deepEqual(check(-0.9,2),{kind:'full'},'Within the 20-minute clock allowance');
  assert.match(note(-2,2).text,/spans the nominal transit/);
  assert.deepEqual(check(-0.5,2),{kind:'late-start',missed:check(-0.5,2).missed});assert.deepEqual(note(-0.5,2),{level:'note',text:'No baseline before transit'});
  assert.equal(check(-2,0.5).kind,'early-end');assert.deepEqual(note(-2,0.5),{level:'note',text:'No baseline after transit'});
  assert.deepEqual(check(-0.5,0.5),{kind:'middle'});assert.equal(note(-0.5,0.5).text,'No baseline before or after transit');
  assert.equal(check(0.5,3).kind,'egress');assert.deepEqual(note(0.5,3),{level:'warning',text:'Transit end only'});
  assert.equal(check(-3,-0.5).kind,'ingress');assert.deepEqual(note(-3,-0.5),{level:'warning',text:'Transit start only'});
  assert.deepEqual(check(5,8),{kind:'none',distance:check(5,8).distance,after:false});
  assert.deepEqual(note(5,8),{level:'warning',text:'No predicted transit'});
  assert.equal(check(80,82).after,true);
  //without duration only midpoint can be checked
  assert.deepEqual(check(-0.1,0.1,{period:4,tranmid:observingEpoch}),{kind:'midpoint-only'});
  assert.equal(check(0.5,3,{period:4,tranmid:observingEpoch}).kind,'duration-unknown');
  //times need offsets and long spans fail
  assert.equal(archiveTransitCoverage('2026-09-06T02:00:00','2026-09-06T06:00:00',ephemeris),null);
  assert.equal(archiveTransitCoverage(at(-2),at(60),ephemeris),null);
  assert.equal(archiveTransitCoverage(at(2),at(-2),ephemeris),null);
  assert.deepEqual(archiveTransitNotes([{name:'System b',coverage:check(5,8)},{name:'System c',coverage:check(5,8)}]),[{level:'warning',text:'No predicted transit'}]);
  assert.match(archiveTransitNotes([{name:'System b',coverage:check(-2,2)},{name:'System c',coverage:check(5,8)}])[0].text,/System b: window spans/);
});

test('archive timing endpoint checks sign-in, validates runs and keeps lookups failures quiet',async()=>{
  let allowed=false,reads=0;const looked=[];
  const route=load('../src/app/api/archive-transit-timing/route.ts',{
    'next/server':{NextResponse:{json:(body,options)=>Response.json(body,options)}},
    '@/lib/session':{requireUser:async()=>{if(!allowed)throw new Response('Sign in',{status:401});return {id:'owner'};},assertSameOrigin(){}},
    '@/lib/planet-identity':{planetIdentities:async name=>{looked.push(name);if(name==='Unknown')throw Error('NASA did not verify');return name==='Host'?[]:[{name:'System b'},{name:'System c'}];}},
    '@/lib/transit-ephemerides':{transitEphemerides:async names=>{reads++;return names.map(name=>timingRow(name,name==='System b'?observingEpoch:observingEpoch+1));}},
    '@/lib/transit-window':{archiveTransitCoverage,archiveTransitNotes,exoticEphemeris},
    '@/lib/archive-candidates':{cataloguedTransitPlanet:()=>false},
  },{Response});
  const req=body=>new Request('https://example.test/api/archive-transit-timing',{method:'POST',headers:{'Content-Type':'application/json'},body:typeof body==='string'?body:JSON.stringify(body)});
  const run=(id,target,start,end,extra={})=>({id,target,start:new Date(Date.parse('2026-09-06T04:00:00Z')+start*3600_000).toISOString(),end:new Date(Date.parse('2026-09-06T04:00:00Z')+end*3600_000).toISOString(),...extra});
  assert.equal((await route.POST(req({runs:[run('a','System',-2,2)]}))).status,401);assert.equal(reads,0);
  allowed=true;
  assert.equal((await route.POST(req('{'))).status,422);
  assert.equal((await route.POST(req({runs:[{id:'a',target:'System',start:4,end:5}]}))).status,422);
  assert.equal((await route.POST(req({runs:Array.from({length:61},(_,i)=>run(String(i),'System',-2,2))}))).status,422);assert.equal(reads,0);
  const response=await route.POST(req({runs:[run('full','System',-2,2),run('egress','System',0.5,3),run('unknown','Unknown',0.5,3),run('host','Host',0.5,3,{host:'System'})]}));
  assert.equal(response.status,200);assert.equal(response.headers.get('Cache-Control'),'private, no-store');
  const {notes}=await response.json();
  assert.match(notes.full[0].text,/System b: window spans/);
  assert.deepEqual(notes.egress,[{level:'warning',text:'System b: transit end only'}],'A host listing names the planet');
  assert.equal(notes.unknown,undefined,'A target NASA cannot identify gets no note');
  assert.deepEqual(notes.host,notes.egress,'An unknown target falls back to its listed host');
  assert.deepEqual([...new Set(looked)].sort(),['Host','System','Unknown']);
});


test("the note beside the published-time choice states how far NASA's prediction is from it", () => {
  //nasa entry lands before published time
  const nasa = { period: 9.20754, tranmid: 2457671.3737299, duration: null };
  const offset = predictionOffsetMinutes(nasa, 2457634.577744);
  assert.ok(offset < -48 && offset > -50, String(offset));
  assert.ok(Math.abs(predictionOffsetMinutes({ ...nasa, tranmid: 2457634.5777 }, 2457634.577744)) < 0.1);
  assert.ok(predictionOffsetMinutes({ ...nasa, tranmid: 2457634.5877 }, 2457634.577744) > 14);
  for (const [ephemeris, time] of [[null, 2457634.5], [nasa, null], [{ ...nasa, period: 0 }, 2457634.5], [{ ...nasa, tranmid: NaN }, 2457634.5]]) assert.equal(predictionOffsetMinutes(ephemeris, time), null);
});
