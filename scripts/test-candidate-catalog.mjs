import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { candidateCatalogParameters } from '../src/lib/candidate-catalog.ts';
import { validatePlanetParameters, candidateParameterDraft, isCandidate } from '../src/lib/planet-parameters.ts';

async function withCatalog(rows, star, run) {
  const old=globalThis.fetch,calls=[];
  globalThis.fetch=async (url,init)=>{
    calls.push({url:String(url),init});
    return Response.json(String(url).includes('mast.stsci.edu') ? (star ?? {status:'COMPLETE',data:[]}) : typeof rows==='function'?rows(calls):rows);
  };
  try{return await run(calls);}finally{globalThis.fetch=old;}
}

test('TOI-406.01 has a complete published fit independent of the live candidate tables', async () => {
  await withCatalog([], null, async calls => {
    const fit = await candidateCatalogParameters('TOI 406.01');
    const values = validatePlanetParameters(fit.values, 'TOI-406.01');
    assert.equal(calls.length, 0);
    assert.equal(values['Orbital Period (days)'], 13.175682);
    assert.equal(values['Published Mid-Transit Time (BJD-UTC)'], 2458388.57);
    assert.equal(values['Star Metallicity ([FE/H])'], 0.07);
    assert.equal(values['Ratio of Distance to Stellar Radius (a/Rs) Uncertainty'], 3.1);
    assert.equal(values['Orbital Inclination (deg) Uncertainty'], 0.3);
    assert.equal(Object.keys(fit.sources).length, 26);
    assert.match(fit.sources['Star Metallicity ([FE/H])'].label, /Table 3/);
    assert.equal((await candidateCatalogParameters('TOI-406.02')).values['Orbital Period (days)'], undefined);
    assert.equal(calls.length, 1);
  });
});

test('TOI fills measured orbital values without inventing stellar properties or transit geometry',async()=>{
  await withCatalog([{toi:'900001.01',ra:10,dec:-20,pl_orbper:2.3,pl_orbpererr1:0.01,pl_orbpererr2:-0.02,pl_orbperlim:0,
    pl_tranmid:2460001.2,pl_tranmiderr1:0.001,pl_tranmiderr2:-0.002,pl_tranmidlim:0,st_teff:null}],null,async calls=>{
    const x=await candidateCatalogParameters('TOI-900001.01');
    assert.equal(x.values['Orbital Period Uncertainty'],0.02);
    assert.equal(x.values['Published Mid-Transit Time (BJD-UTC)'],2460001.2);
    assert.equal(x.values['Star Effective Temperature (K)'],undefined);
    for(const key of ['Orbital Eccentricity (0 if null)','Orbital Inclination (deg)','Ratio of Planet to Stellar Radius (Rp/Rs)'])assert.equal(x.values[key],undefined);
    assert.throws(()=>validatePlanetParameters(x.values,x.planet),/Missing or invalid/);
    assert.match(x.sources['Orbital Period Uncertainty'].column,/pl_orbpererr1/);
    assert.equal(calls.length,1);
    x.values['Orbital Period (days)']=999;
    assert.equal((await candidateCatalogParameters('TOI 900001.01')).values['Orbital Period (days)'],2.3);
    assert.equal(calls.length,1);
  });
});

test('KOI epoch uses the precise BKJD value, uncertainties keep their magnitude, and false positives are disclosed',async()=>{
  await withCatalog([{kepoi_name:'K900002.01',ra:21,dec:13,koi_time0bk:123.1234567,koi_time0:2454956.123,
    koi_time0bk_err1:0.0001,koi_time0bk_err2:-0.0002,koi_period:4,koi_period_err1:0.01,koi_period_err2:-0.02,
    koi_ror:.1,koi_ror_err1:.01,koi_ror_err2:-.02,koi_eccen:0,koi_longp:null,koi_disposition:'FALSE POSITIVE',
    koi_smet:-.2,koi_smet_err1:.1,koi_smet_err2:-.15}],null,async()=>{
    const x=await candidateCatalogParameters('KOI-900002.01');
    assert.equal(x.values['Published Mid-Transit Time (BJD-UTC)'],2454833+123.1234567);
    assert.equal(x.values['Star Metallicity (-) Uncertainty'],.15);
    assert.equal(x.values['Ratio of Planet to Stellar Radius (Rp/Rs) Uncertainty'],.02);
    assert.equal(x.values['Orbital Eccentricity (0 if null)'],0);
    assert.equal(x.values['Argument of Periastron (deg)'],undefined);
    assert.match(x.warnings.join(' '),/false positive/);
  });
});

test('K2 default rows can supply a complete parameter set without changing the numeric fit inputs',async()=>{
  const row={epic_candname:'EPIC 900003001.01',ra:10,dec:20,pl_tsystemref:'BJD_TDB',pl_orbper:3,pl_tranmid:2460000.5,
    pl_ratror:.1,pl_ratdor:8,pl_orbincl:89,pl_orbeccen:0,pl_orblper:90,st_teff:5800,st_met:.1,st_metratio:'[Fe/H]',st_logg:4.4};
  for(const key of ['pl_orbper','pl_tranmid','pl_ratror','pl_ratdor','pl_orbincl','st_teff','st_met','st_logg']){row[key+'err1']=.01;row[key+'err2']=-.02;}
  await withCatalog([row],null,async calls=>{
    const x=await candidateCatalogParameters('EPIC 900003001.01');
    const params=validatePlanetParameters(x.values,x.planet);
    assert.equal(params['Ratio of Distance to Stellar Radius (a/Rs)'],8);
    assert.equal(params['Star Effective Temperature (-) Uncertainty'],.02);
    assert.equal(params['Orbital Eccentricity (0 if null)'],0);
    assert.match(new URL(calls[0].url).searchParams.get('query'),/default_flag = 1/);
  });
});

test('catalog limits, unknown K2 time scales and non-iron metallicity remain missing',async()=>{
  await withCatalog([{epic_candname:'EPIC 900003002.01',ra:2,dec:3,pl_orbper:3,pl_orbperlim:1,pl_orbpererr1:.1,pl_orbpererr2:-.1,
    pl_tranmid:2460000,pl_tsystemref:'BJD_UTC',st_met:.2,st_metratio:'[M/H]',st_meterr1:.1,st_meterr2:-.1}],null,async()=>{
    const x=await candidateCatalogParameters('EPIC 900003002.01');
    for(const key of ['Orbital Period (days)','Orbital Period Uncertainty','Published Mid-Transit Time (BJD-UTC)','Star Metallicity ([FE/H])'])assert.equal(x.values[key],undefined);
    assert.match(x.warnings.join(' '),/BJD_TDB/);
  });
});

test('TIC joins use exact mission identifiers and replace incomplete stellar measurements with matching uncertainties',async()=>{
  const star={ID:123456,Teff:5200,e_Teff:90,logg:4.5,e_logg:.1,MH:-.3,e_MH:.05};
  await withCatalog([{toi:'900004.01',tid:123456,ra:2,dec:3,st_teff:5900,st_tefferr1:100,st_tefferr2:null}],{status:'COMPLETE',data:[star]},async calls=>{
    const x=await candidateCatalogParameters('TOI-900004.01');
    assert.equal(x.values['Star Effective Temperature (K)'],5200);
    assert.equal(x.values['Star Effective Temperature (+) Uncertainty'],90);
    assert.equal(x.values['Star Metallicity ([FE/H])'],-.3);
    assert.match(x.sources['Star Effective Temperature (K)'].label,/TIC 123456/);
    const body=JSON.parse(new URLSearchParams(calls[1].init.body).get('request'));
    assert.deepEqual(body.params.filters,[{paramName:'ID',values:['123456']}]);
  });
});

test('ambiguous or different stars never fill stellar values; unavailable MAST data remains retryable',async()=>{
  await withCatalog([{toi:'900005.01',tid:123456,ra:2,dec:3}],{status:'COMPLETE',data:[{ID:999999,Teff:5200,e_Teff:90}]},async()=>{
    const x=await candidateCatalogParameters('TOI-900005.01');assert.equal(x.values['Star Effective Temperature (K)'],undefined);assert.match(x.warnings.join(' '),/unique TIC/);
  });
  await withCatalog([{toi:'900006.01',tid:123456,ra:2,dec:3}],{status:'ERROR',data:[]},async calls=>{
    const x=await candidateCatalogParameters('TOI-900006.01');assert.match(x.warnings.join(' '),/could not be checked/);
    await candidateCatalogParameters('TOI-900006.01');assert.equal(calls.length,4);
  });
  await withCatalog([{toi:'900007.02',ra:2,dec:3}],null,async()=>{
    await assert.rejects(candidateCatalogParameters('TOI-900007.01'),/different candidate/);
  });
  await withCatalog([{toi:'900008.01'},{toi:'900008.01'}],null,async()=>{
    await assert.rejects(candidateCatalogParameters('TOI-900008.01'),/ambiguous/);
  });
});

test('partial drafts retain editable gaps, discard wrong candidates and reject unsafe source links',()=>{
  const draft=candidateParameterDraft({planet:'TOI-900009.01',values:{'Orbital Period (days)':2.3,'Orbital Inclination (deg)':'8e','user_info':'bad'},loaded:true,sources:{'Orbital Period (days)':{label:'bad',url:'javascript:alert(1)',column:'x',retrieved_at:new Date().toISOString()}}},'TOI-900009.01');
  assert.equal(draft.values['Orbital Inclination (deg)'],'8e');assert.equal(draft.values.user_info,undefined);assert.deepEqual(draft.sources,{});
  assert.equal(candidateParameterDraft(draft,'TOI-900009.02'),undefined);
});

test('public candidate catalog API validates names before catalog access and reports outages separately',async()=>{
  const source=ts.transpileModule(readFileSync(new URL('../src/app/api/candidate-parameters/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  const exports={},calls=[];
  const mocks={'next/server':{NextResponse:Response},'@/lib/candidate-catalog':{candidateCatalogParameters:async name=>{calls.push(name);if(name==='TOI-900010.01')throw new Error('offline');return {planet:name,warnings:name==='TOI-900011.01'?['MAST could not be checked']:[]};}},'@/lib/planet-parameters':{isCandidate}};
  vm.runInNewContext(source,{exports,require:name=>mocks[name],Response,URL});
  const result=await exports.GET(new Request('https://test/api/candidate-parameters?name=TOI-900009.01'));
  assert.equal(result.status,200);assert.equal(calls.length,1);assert.match(result.headers.get('Cache-Control'),/public/);
  assert.equal((await exports.GET(new Request('https://test/api/candidate-parameters?name=bad'))).status,422);assert.equal(calls.length,1);
  const outage=await exports.GET(new Request('https://test/api/candidate-parameters?name=TOI-900010.01'));
  assert.equal(outage.status,503);assert.match((await outage.json()).error,/could not be checked/);
  const partial=await exports.GET(new Request('https://test/api/candidate-parameters?name=TOI-900011.01'));
  assert.equal(partial.status,200);assert.equal(partial.headers.get('Cache-Control'),'no-store');
});

test('server preflight accepts a published candidate or confirmed transit and defers gaps and outages', async () => {
  const exports = {};
  class UnresolvedPlanet extends Error {}
  const mocks = {
    '@/lib/planet-parameters': await import('../src/lib/planet-parameters.ts'),
    '@/lib/transit-window': await import('../src/lib/transit-window.ts'),
    '@/lib/candidate-catalog': { candidateCatalogParameters },
    '@/lib/planet-identity': { UnresolvedPlanet, planetIdentities: async target => {
      if (isCandidate(target)) throw new UnresolvedPlanet();
      return [{ name: target }];
    } },
    '@/lib/transit-ephemerides': { transitEphemerides: async ([name], fit) => {
      assert.equal(fit, true);
      if (name === 'Offline b') throw Error('offline');
      return [{ pl_name: name, tran_flag: 1, pl_orbper: 2, pl_tranmid: 2459000, st_teff: 4100,
        st_rad: 1, st_mass: 0.9, st_logg: 4, pl_trandep: name === 'Missing b' ? null : 0.5 }];
    } },
  };
  const code = ts.transpileModule(readFileSync(new URL('../src/lib/auto-import-check.ts', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  vm.runInNewContext(code, { exports, require: name => mocks[name], Response });
  const check = target => exports.autoImportCheck({ target, start: '2026-01-01T00:00:00Z', end: '2026-01-01T04:00:00Z' });
  await withCatalog([], null, async calls => {
    assert.equal(await check('TOI-406.01'), undefined);
    assert.equal(await check('Confirmed b'), undefined);
    assert.equal(calls.length, 0);
    for (const name of ['Missing b', 'TOI-900208.01', 'Offline b']) {
      const response = await check(name);
      assert.equal(response.status, 409);
      const body = await response.json();
      assert.equal(body.review, true);
      assert.equal(body.temporary, name === 'Offline b');
    }
  });
});
