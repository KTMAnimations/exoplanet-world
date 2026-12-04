import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { recommendPlanet, mayPrefillPlanet, restoredPlanetChoice } from '../src/lib/planet-recommendation.ts';
import { matchTransitWindow, observationWindows } from '../src/lib/transit-window.ts';
const identities = (host, suffixes = 'bcd') => [...suffixes].map(s => ({ name: `${host} ${s}`, aliases: [`${host} ${s}`], hosts: [host] }));
const metadata = value => [{key:'GROUPID',value}];
const times = Array.from({length:20},(_,i)=>new Date(Date.UTC(2025,6,24,19,5+i)).toISOString());
const jd = Date.parse(times[10])/86400000+2440587.5;
const row = (name,epoch,ttv=0) => ({pl_name:name,tran_flag:1,ttv_flag:ttv,pl_orbper:10,pl_tranmid:epoch,pl_trandur:1,
 pl_orbperlim:0,pl_tranmidlim:0,pl_trandurlim:0,pl_tsystemref:'BJD_TDB',pl_orbpererr1:1e-8,pl_orbpererr2:-1e-8,
 pl_tranmiderr1:1e-6,pl_tranmiderr2:-1e-6,pl_trandurerr1:.01,pl_trandurerr2:-.01});
const suggest = (planets,meta=[],rows=[],dates=times,events=[])=>recommendPlanet(planets,meta,rows,dates,matchTransitWindow(planets.map(p=>p.name),rows,dates),events);

test('group aliases select e without a system-specific rule, including alias hosts',()=>{
 for(const [host,group] of [['TRAPPIST-1','06-26_T1e'],['Kepler-90','night_K90e'],['HD 219134','HD219134e'],['HAT-P-32','program_HP32e']]){
  const r=suggest(identities(host,'bcde'),[{key:'OBJECT',value:host},...metadata(group)]);
  assert.equal(r.name,host+' e');assert.equal(r.confidence,group.includes(host.replace(/[- ]/g,''))?'high':'medium');assert.match(r.reason,/GROUPID=/);
 }
 const p=identities('WASP-11','bc');p[1].aliases.push('HAT-P-10 c','TOI-999.02');
 for(const group of ['visit_HATP10c','night_TOI-999.02','HP10c'])assert.equal(suggest(p,metadata(group)).name,'WASP-11 c');
});

test('every catalog planet in every multi-planet host is selected from an explicit FITS target',()=>{
 const catalog=JSON.parse(readFileSync(new URL('../src/data/nasa-planet-names.json',import.meta.url)));
 const systems=new Map();for(const [name,host] of catalog.planets){if(!systems.has(host))systems.set(host,[]);systems.get(host).push({name,aliases:[name],hosts:[host]});}
 let checked=0;for(const planets of systems.values())if(planets.length>1)for(const planet of planets){
  const r=suggest(planets,[{key:'OBJECT',value:planet.name}],[],[]);assert.equal(r.name,planet.name);assert.equal(r.confidence,'high',planet.name);checked++;
 }
 assert.ok(checked>1000);console.log(`Checked ${checked} planet identities in multi-planet systems.`);
});

test('conflicting group/target evidence remains low confidence and host-only labels do not invent suffixes',()=>{
 const planets=identities('TRAPPIST-1','bcdefgh');
 const conflict=suggest(planets,[{key:'OBJECT',value:'TRAPPIST-1 b'},...metadata('06-26_T1e')]);
 assert.equal(conflict.name,'TRAPPIST-1 b');assert.equal(conflict.confidence,'low');
 for(const value of ['TRAPPIST-1_monitoring','T1extra','T1E','T1ee','T1e.01']){const r=suggest(planets,metadata(value));assert.equal(r.confidence,'low');assert.match(r.reason,/tied/);}
 const signed=[{name:'BD-14 3065 b',aliases:['BD-14 3065 b'],hosts:['BD-14 3065']},...identities('Other','b')];
 assert.equal(suggest(signed,[{key:'OBJECT',value:'BD14 3065 b'}]).confidence,'low');
});

test('TTV planets remain eligible but a linear ephemeris alone never claims high confidence',()=>{
 const planets=identities('System');const rows=[row('System b',jd+1),row('System c',jd,1),row('System d',jd+2)];
 const r=suggest(planets,[],rows);assert.equal(r.name,'System c');assert.equal(r.confidence,'low');assert.match(r.reason,/variations/);
 const meta=suggest(planets,metadata('System c'),rows);assert.equal(meta.name,'System c');assert.equal(meta.confidence,'high');
 assert.equal(matchTransitWindow(planets.map(p=>p.name),rows,times).candidates[1].windows,null,'No new automatic exclusion of TTV frames');
});

test('an individual TTV event can differ from a linear forecast, without extrapolating its source table',()=>{
 const planets=identities('System');const rows=planets.map(p=>row(p.name,jd+2,1));
 const events=planets.map((p,i)=>({name:p.name,midpoint:jd+(i===2?0:1),uncertainty:.001,source:'published'}));
 const r=suggest(planets,[],rows,times,events);assert.equal(r.name,'System d');assert.equal(r.confidence,'high');assert.match(r.reason,/Published TTV/);
 const exports={};const data=JSON.parse(readFileSync(new URL('../src/data/published-transit-events.json',import.meta.url)));
 vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/lib/published-transit-events.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,
 {exports,require:name=>name.includes('json')?{default:data}:{observationWindows}});
 assert.equal(exports.publishedTransitEvents(['TRAPPIST-1 e'],times.map(t=>t.replace('2025','2030'))).length,0);
 const actual=exports.publishedTransitEvents(identities('TRAPPIST-1','bcdefgh').map(p=>p.name),times);
 const records=identities('TRAPPIST-1','bcdefgh').map(p=>row(p.name,jd+1,1));
 const result=suggest(identities('TRAPPIST-1','bcdefgh'),metadata('TRAPPIST-1_monitoring'),records,times,actual);
 assert.equal(result.noTransit,true);assert.equal(result.confidence,'low');assert.match(result.reason,/^No published transit of a TRAPPIST-1 planet falls in these frames\. The nearest is TRAPPIST-1 d, about \d\d:\d\d UT, about \d+\.\d h outside them\.$/);
 // 2017-10-03 at the Liverpool Telescope: the forecast puts d and f in the same frames.
 const night=Array.from({length:384},(_,i)=>new Date(Date.UTC(2017,9,3,20,35+i)).toISOString());
 const two=identities('TRAPPIST-1','bcdefgh').flatMap(p=>data.planets[p.name].map(([m,u])=>({name:p.name,midpoint:m+data.offset,uncertainty:u,source:data.source})));
 const shared=suggest(identities('TRAPPIST-1','bcdefgh'),[],identities('TRAPPIST-1','bcdefgh').map(p=>row(p.name,jd+1,1)),night,two);
 assert.equal(shared.name,'TRAPPIST-1 f');assert.equal(shared.confidence,'low');assert.deepEqual(shared.alternatives[0],'TRAPPIST-1 d');
 assert.match(shared.reason,/Mid-transit about 22:5\d UT\. Also in these frames: TRAPPIST-1 d, about 01:5\d UT\. TRAPPIST-1 f has the most frames on both sides of its transit\./);
});

test('missing data gives a deterministic, visibly ambiguous fallback and preserves manual choices',()=>{
 const planets=identities('System');const r=suggest(planets,[],[],[]);
 assert.equal(r.name,suggest([...planets].reverse(),[],[],[]).name);
 for(const source of ['manual','confirmed'])assert.equal(mayPrefillPlanet({name:'System d',source},'System d','System d'),false);
 assert.equal(mayPrefillPlanet(undefined,'System d','System'),false);
 assert.equal(mayPrefillPlanet({name:'System c',source:'suggested'},'System c','System c'),true);
 assert.equal(restoredPlanetChoice(undefined,'System d','System').source,'manual');
 assert.equal(restoredPlanetChoice({name:'System c',source:'suggested'},'System c','System').source,'suggested');
});

test('both reported observations use their actual headers, frame times and catalog rows',()=>{
 const fixture=JSON.parse(readFileSync(new URL('./fixtures/trappist-observation-selection.json',import.meta.url)));
 const data=JSON.parse(readFileSync(new URL('../src/data/published-transit-events.json',import.meta.url)));
 const planets=identities('TRAPPIST-1','bcdefgh');
 const events=Object.entries(data.planets).flatMap(([name,entries])=>entries.map(([midpoint,uncertainty])=>({name,midpoint:midpoint+data.offset,uncertainty,source:data.source})));
 for(const [i,o] of fixture.observations.entries()){
  const result=suggest(planets,o.metadata,fixture.rows,o.times,events);
  assert.equal(result.name,i===0?'TRAPPIST-1 e':'TRAPPIST-1 d');
  assert.equal(result.confidence,i===0?'medium':'low');
  assert.match(result.reason,i===0?/GROUPID=06-26_T1e/:/No published transit of a TRAPPIST-1 planet falls in these frames/);
  assert.equal(Boolean(result.noTransit),i!==0,'A file that names its planet still gets that planet');
  console.log(o.id,result);
 }
});

test('nothing is suggested only when every planet has a published time and none reaches the frames',()=>{
 const planets=identities('System');
 const away=planets.map(p=>({name:p.name,midpoint:jd+1,uncertainty:.001,source:'published'}));
 const none=suggest(planets,[],planets.map(p=>row(p.name,jd+2,1)),times,away);
 assert.equal(none.noTransit,true);
 // One planet has no published time: it cannot be ruled out, so the nearest is still named, at low confidence.
 const partial=suggest(planets,[],planets.map(p=>row(p.name,jd+2,1)),times,away.slice(1));
 assert.equal(Boolean(partial.noTransit),false);assert.equal(partial.confidence,'low');
 // A single-planet system always names its planet; the timing warning covers the rest.
 const single=suggest(planets.slice(0,1),[],planets.slice(0,1).map(p=>row(p.name,jd+2,1)),times,away.slice(0,1));
 assert.equal(Boolean(single.noTransit),false);
});
