import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";

const observation = '11111111-1111-4111-8111-111111111111';
function route({ access = true, owned = true, origin = true } = {}) {
  const calls = [], exports = {};
  const mocks = {
    '@/lib/session': { assertSameOrigin() { if (!origin) throw new Response('Wrong origin', {status:403}); } },
    '@/lib/discovery-access': {
      requireDiscovery: async () => { if (!access) throw new Response('Unlock workspace',{status:403}); return {id:'owner'}; },
      discoveryBody: request => request.json(),
      discoveryError: async error => Response.json({error:await error.text()},{status:error.status}),
    },
    '@/lib/db': { query: async (sql,values) => { calls.push({sql,values}); return {rows:owned?[{id:observation}]:[]}; } },
  };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../src/app/api/discovery/[...path]/route.ts',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS},
  }).outputText, {exports,require:name=>mocks[name],Response,URL,URLSearchParams,Headers,AbortSignal,
    process:{env:{}},fetch:async (url,options)=>{calls.push({url:String(url),options});return Response.json({id:'created'});}});
  const call = (method,path,body) => exports[method](new Request('https://test/api/discovery/'+path,{method,...(body?{body:JSON.stringify(body)}:{})}),{params:Promise.resolve({path:path.split('?')[0].split('/')})});
  return {calls,call};
}

test('candidate resolution forwards only the allowed query after private access', async()=>{
  const r=route();const response=await r.call('GET','candidate-targets?name=TOI-7094.01&owner=other');
  assert.equal(response.status,200);
  const url=new URL(r.calls[0].url);
  assert.equal(url.pathname,'/discovery/owner/candidate-targets');
  assert.equal(url.searchParams.get('name'),'TOI-7094.01');
  assert.equal(url.searchParams.has('owner'),false);
  const locked=route({access:false});assert.equal((await locked.call('GET','candidate-targets?name=TOI-7094.01')).status,403);assert.equal(locked.calls.length,0);
});
test('candidate observation provenance requires ownership before contacting the worker',async()=>{
  for(const owned of [true,false]){
    const r=route({owned});const response=await r.call('POST','investigations/candidates',{name:'TOI-7094.01',observation_id:observation});
    assert.equal(response.status,owned?200:404);
    assert.deepEqual([...r.calls[0].values],[observation,'owner']);
    assert.equal(r.calls.filter(c=>c.url).length,owned?1:0);
  }
});
test('forged observation identifiers and cross-origin candidate writes never reach a worker',async()=>{
  const invalid=route();assert.equal((await invalid.call('POST','investigations/candidates',{name:'TOI-7094.01',observation_id:'../other'})).status,422);assert.equal(invalid.calls.length,0);
  const origin=route({origin:false});assert.equal((await origin.call('POST','investigations/candidates',{name:'TOI-7094.01'})).status,403);assert.equal(origin.calls.length,0);
});
test('catalog-only candidates need no observation or completed Discovery job',async()=>{
  const r=route();assert.equal((await r.call('POST','investigations/candidates',{name:'TOI-7094.01'})).status,200);
  assert.equal(r.calls.length,1);assert.equal(JSON.parse(r.calls[0].options.body).name,'TOI-7094.01');
  assert.equal((await r.call('POST','candidate-targets',{name:'TOI-7094.01'})).status,404);
});
test('permanent investigation deletion keeps private access and same-origin requirements',async()=>{
  const path=`investigations/${observation}/data`;
  const r=route();assert.equal((await r.call('DELETE',path)).status,200);
  assert.equal(r.calls[0].options.method,'DELETE');
  for(const options of [{access:false},{origin:false}]){
    const denied=route(options);assert.equal((await denied.call('DELETE',path)).status,403);assert.equal(denied.calls.length,0);
  }
  assert.equal((await r.call('DELETE',`jobs/${observation}/data`)).status,404);
  assert.equal((await r.call('PUT',path)).status,404);
});
test('second look routes reach the worker only through the allowlist with the reviewer as owner', async()=>{
  const id='22222222-2222-4222-8222-222222222222';
  const r=route();
  for(const [method,path] of [['GET','second-look'],['GET','second-look/signals?page=2&tag=toi-host&hidden=true&review=open&owner=other'],['GET',`second-look/signals/${id}`],['GET',`second-look/signals/${id}/curve`],['GET',`second-look/signals?after=${id}`],['GET','toi-followup?view=gaps&reach=6in&page=2'],['GET','toi-followup/1812.01/periods'],['GET','hunt'],['GET',`hunt/dips?campaign=binaries&review=kept&hidden=true&after=${id}`],['GET',`hunt/dips/${id}`],['POST',`hunt/dips/${id}`],['POST','second-look'],['POST',`second-look/signals/${id}`]]){
    const response=await r.call(method,path,method==='POST'?{action:'refresh'}:undefined);
    assert.equal(response.status,200,`${method} ${path}`);
  }
  const listing=new URL(r.calls[1].url);
  assert.equal(listing.pathname,'/discovery/owner/second-look/signals');
  assert.deepEqual(['page','tag','hidden','review'].map(key=>listing.searchParams.get(key)),['2','toi-host','true','open']);
  assert.equal(listing.searchParams.has('owner'),false);
  assert.equal(new URL(r.calls[4].url).searchParams.get('after'),id);
  const plan=new URL(r.calls[5].url);
  const hunted=new URL(r.calls[8].url);
  assert.deepEqual(['campaign','review','hidden','after'].map(key=>hunted.searchParams.get(key)),['binaries','kept','true',id]);
  assert.deepEqual(['view','reach','page'].map(key=>plan.searchParams.get(key)),['gaps','6in','2']);
  const blocked=route();
  for(const [method,path] of [['DELETE',`second-look/signals/${id}`],['GET','second-look/signals/not-a-uuid'],['POST','second-look/refresh'],['POST',`second-look/signals/${id}/curve`],['GET',`second-look/signals/${id}/curve/x`],['GET','toi-followup/1812/periods'],['GET','toi-followup/1812.01/periods/x'],['POST','toi-followup'],['POST','hunt'],['GET','hunt/dips/not-a-uuid'],['DELETE',`hunt/dips/${id}`],['GET','second-look/../survey']]){
    assert.equal((await blocked.call(method,path,method==='POST'?{}:undefined)).status,404,`${method} ${path}`);
  }
  assert.equal(blocked.calls.length,0);
  const locked=route({access:false});
  assert.equal((await locked.call('GET','second-look')).status,403);
  assert.equal(locked.calls.length,0);
});
