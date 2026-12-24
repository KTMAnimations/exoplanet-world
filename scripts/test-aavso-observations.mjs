import test from 'node:test';
import assert from 'node:assert/strict';
import {aavsoObservations,parseAavsoObservations,matchingAavsoObservations,parseEquipmentProfile,sameInstrumentObservations} from '../src/lib/aavso-observations.ts';

const row=(id=18915,code='RVBA',target='WASP-52 b',date='2026-09-20')=>`<tr><td></td><td><a href="g/${id}">Plot</a></td><td><a href="d/${id}">Download</a></td><td>WASP-52</td><td>${target}</td><td>${date}</td><td>${code}</td><td>77 in 4.03 hrs</td><td>${id}</td></tr><tr class="details"><td>Priors and results</td></tr>`;
const table=(rows=row(),next='')=>`<table id="results_table"><thead><th></th><th></th><th></th><th>Star</th><th>Exoplanet</th><th>Observation Date</th><th>Primary Observer</th><th>Measurements</th><th>Reference</th></thead><tbody>${rows}</tbody></table>${next}`;
const empty=code=>`<p>No results were found</p><input name="obscode" value="${code}">`;

test('Exosite rows come from the requested observer and preserve record identity',()=>{
  const result=parseAavsoObservations(table(row()+row(18916,'OTHER')+row(18917,'RVBA','WASP&#45;52 b')), 'RVBA');
  assert.equal(result.observations.length,2);
  assert.deepEqual(result.observations[0],{id:'18915',star:'WASP-52',target:'WASP-52 b',observedAt:'2026-09-20',observerCode:'RVBA',url:'https://apps.aavso.org/exosite/g/18915/'});
  assert.equal(result.observations[1].target,'WASP-52 b');
  assert.equal(parseAavsoObservations(empty('RVBA'),'RVBA').observations.length,0);
  for(const html of ['<h1>Verify you are human</h1>',empty('OTHER'),table(row(1,'OTHER')),table(row().replace('2026-09-20','unknown')),table(row().replace('g/18915','changed/18915'))])assert.throws(()=>parseAavsoObservations(html,'RVBA'));
});

test('matching uses the planet and UTC observation dates, not the local-night label',()=>{
  const record=parseAavsoObservations(table(),'RVBA').observations[0];
  const run={target:'wasp52',night:'2026-09-19',start:'2026-09-20T03:00:00+00:00',end:'2026-09-20T06:00:00+00:00'};
  assert.equal(matchingAavsoObservations(run,[record]).length,1);
  assert.equal(matchingAavsoObservations({...run,target:'WASP-43'},[record]).length,0);
  assert.equal(matchingAavsoObservations({...run,start:'2026-09-21',end:'2026-09-21'},[record]).length,0);
  assert.equal(matchingAavsoObservations({...run,target:'WASP-52 c'},[record]).length,0);
});

test('completed checks are fresh so deleted AAVSO records disappear on the next request',async t=>{
  const calls=[];let deleted=false;
  t.mock.method(globalThis,'fetch',async(url,options)=>{calls.push({url,options});return new Response(deleted?empty('RVBA'):table(),{headers:{'Content-Type':'text/html'}});});
  assert.equal((await aavsoObservations('RVBA')).length,1);deleted=true;
  assert.equal((await aavsoObservations('RVBA')).length,0);
  assert.equal(calls.length,2);assert.equal(calls[0].options.cache,'no-store');
});

test('pagination preserves observer filters and refuses partial or off-site results',async t=>{
  const calls=[];
  t.mock.method(globalThis,'fetch',async url=>{calls.push(url);return new Response(calls.length===1?table(row(),'<a rel="next" href="?page=2&amp;obscode=OTHER">Next »</a>'):table(row(18916)),{headers:{'Content-Type':'text/html'}});});
  assert.equal((await aavsoObservations('RVBA')).length,2);
  assert.equal(new URL(calls[1]).searchParams.get('obscode'),'RVBA');
  assert.equal(new URL(calls[1]).searchParams.get('page'),'2');
  globalThis.fetch=async()=>new Response(table(row(),'<a rel="next" href="https://example.test/">Next</a>'),{headers:{'Content-Type':'text/html'}});
  await assert.rejects(aavsoObservations('RVBA'),/invalid pagination/);
});


test('account submissions include external history and link saved reductions by receipt only', async () => {
  const {submittedObservations}=await import('../src/lib/submitted-observations.ts');
  const history=[18915,18916,18917].map(id=>parseAavsoObservations(table(row(id)),'RVBA').observations[0]);
  const job=(id,receipt,createdAt='2026-10-24')=>({id,createdAt,sourceName:'archive.zip',target:'WASP-52 b',observedAt:'2026-09-20',submission:{state:'submitted',receiptUrl:receipt}});
  const saved=job('saved','https://apps.aavso.org/exosite/d/18916/');
  const jobs=[saved,job('older-copy','https://apps.aavso.org/exosite/g/18916','2026-10-23'),job('unconfirmed','https://apps.aavso.org/exosite/g/18915/')];
  jobs[2].submission.state='uncertain';
  const before=JSON.stringify({jobs,history});
  const rows=submittedObservations(jobs,history);
  assert.equal(rows.length,3,'same target and date remain three distinct AAVSO records');
  assert.equal(rows.find(row=>row.id==='18916').job.id,'saved');
  assert.equal(rows.find(row=>row.id==='18915').job,undefined,'unconfirmed reductions are not linked');
  assert.equal(rows.find(row=>row.id==='18917').receiptUrl,history[2].url);
  assert.equal(JSON.stringify({jobs,history}),before,'merging cannot reorder or edit stored reductions');
  assert.deepEqual(submittedObservations([saved],[]).map(row=>row.job.id),['saved'],'saved submissions survive an unavailable AAVSO history');
  assert.deepEqual(rows.map(row=>row.id),['18917','18916','18915'],'newest submission first, by AAVSO record number');
  assert.equal(submittedObservations([job('pending',undefined), saved],history)[0].id,'job:pending','a submission with no record number yet leads');
});

const recordPage=(profile,date='2026-10-11')=>`<script>mpld3.draw_figure("fig", {"texts": [{"text": "Star: K2-113, Planet: K2-113 b, observer: RVBA, date: ${date}, equip profile: ${profile}", "position": [0.5, 1.05]}]});</script>`;

test('the equipment profile is read from the public record page',()=>{
  assert.equal(parseEquipmentProfile(recordPage('LCO TFN 0m4b sq33 Sloan r 1x1 central30x30')),'LCO TFN 0m4b sq33 Sloan r 1x1 central30x30');
  assert.equal(parseEquipmentProfile('<p>No plot</p>'),null);
});

test('LCO duplicates match the planet, date and camera named in the AAVSO equipment profile',async t=>{
  const profiles={'19101':'LCO TFN 0m4b sq33 Sloan r 1x1 central30x30','19102':'LCO TFN 0m4a sq32 Astrodon ExoPlan 40bff8b49d','19103':'LCO TFN 0m4b sq330 Sloan r 1x1 central30x30'};
  const fetched=[];
  t.mock.method(globalThis,'fetch',async url=>{const id=String(url).match(/g\/(\d+)\//)[1];fetched.push(id);return new Response(recordPage(profiles[id]),{headers:{'Content-Type':'text/html; charset=utf-8'}});});
  const record=(id,date='2026-10-11',target='K2-113 b')=>({id,star:'K2-113',target,observedAt:date,observerCode:'RVBA',url:`https://apps.aavso.org/exosite/g/${id}/`});
  const run={provider:'lco',target:'K2-113b',night:'2026-10-11',telescope:'LCO TFN 0m4b',camera:'sq33',start:'2026-10-11T20:00:00Z',end:'2026-10-11T23:00:00Z'};
  const records=[record('19101'),record('19102'),record('19103'),record('19104','2026-10-12')];
  assert.deepEqual((await sameInstrumentObservations(run,records)).map(item=>item.id),['19101']);
  assert.deepEqual((await sameInstrumentObservations({...run,telescope:'LCO TFN 0m4a',camera:'sq32'},records)).map(item=>item.id),['19102'],'Shortened profile names keep the camera');
  assert.equal((await sameInstrumentObservations({...run,camera:'sq34'},records)).length,0,'Another camera that night is a different observation');
  assert.ok(!fetched.includes('19104'),'Only same-planet, same-date records are opened');
});

test('an unreadable AAVSO record leaves the duplicate check incomplete',async t=>{
  t.mock.method(globalThis,'fetch',async()=>new Response('busy',{status:503,headers:{'Content-Type':'text/html'}}));
  const run={provider:'lco',target:'K2-113 b',night:'2026-10-11',telescope:'LCO TFN 0m4b',camera:'sq33'};
  await assert.rejects(sameInstrumentObservations(run,[{id:'19105',star:'K2-113',target:'K2-113 b',observedAt:'2026-10-11',observerCode:'RVBA',url:''}]));
});

test('a slow or briefly unavailable AAVSO list is retried once',async t=>{
  t.mock.method(console,'warn',()=>{});
  // Past the minute an earlier test's failure is remembered for.
  let clock=Date.now()+120_000;
  t.mock.method(Date,'now',()=>clock);
  let calls=0;
  t.mock.method(globalThis,'fetch',async()=>{calls++;if(calls===1)throw Object.assign(new Error('The operation was aborted due to timeout'),{name:'TimeoutError'});return new Response(table(),{headers:{'Content-Type':'text/html'}});});
  assert.equal((await aavsoObservations('RVBA')).length,1);
  assert.equal(calls,2);
  calls=0;
  t.mock.method(globalThis,'fetch',async()=>{calls++;return new Response('busy',{status:503,headers:{'Content-Type':'text/html'}});});
  await assert.rejects(aavsoObservations('RVBA'),/AAVSO is unavailable/);
  assert.equal(calls,2,'Only one retry');
  // For a minute after, the same check fails at once instead of waiting out AAVSO's timeouts again.
  calls=0;
  await assert.rejects(aavsoObservations('RVBA'),/AAVSO is unavailable/);
  assert.equal(calls,0,'A failure is remembered for a minute');
  clock+=61_000;
  t.mock.method(globalThis,'fetch',async()=>{calls++;return new Response(table(),{headers:{'Content-Type':'text/html'}});});
  assert.equal((await aavsoObservations('RVBA')).length,1,'After the pause AAVSO is asked again');
  assert.equal(calls,1);
  calls=0;
  t.mock.method(globalThis,'fetch',async()=>{calls++;return new Response('<h1>Verify you are human</h1>',{headers:{'Content-Type':'text/html'}});});
  await assert.rejects(aavsoObservations('DOEJ'));
  assert.equal(calls,1,'A changed page is not retried');
});

test('the submissions link searches only the observer\'s own AAVSO records', async () => {
  const { aavsoSearchUrl } = await import('../src/lib/aavso-observations.ts');
  const url = new URL(aavsoSearchUrl('KVAA'));
  assert.equal(`${url.origin}${url.pathname}`, 'https://apps.aavso.org/exosite/');
  assert.equal(url.searchParams.get('obscode'), 'KVAA');
  assert.equal(url.searchParams.get('search'), 'true');
});

test("Exosite's scripted next button is followed through its page count",()=>{
  const control=(page,pages)=>`<ul class="pagination"><li><a id="previous-page" class="page-link">previous</a></li><li><a>  page ${page} of ${pages} </a></li><li><a id="next-page" class="page-link" style="cursor:pointer">next</a></li></ul>`;
  assert.equal(parseAavsoObservations(table(row(),control(1,6)),'RVBA').next,'?page=2');
  assert.equal(parseAavsoObservations(table(row(),control(5,6)),'RVBA').next,'?page=6');
  assert.equal(parseAavsoObservations(table(row(),control(6,6)),'RVBA').next,null);
  assert.equal(parseAavsoObservations(table(row(),control(1,1)),'RVBA').next,null);
});
