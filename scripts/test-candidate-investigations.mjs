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

function deletionHarness({ fail = false } = {}) {
  const source = readFileSync(new URL('../src/components/investigations-workspace.tsx', import.meta.url), 'utf8');
  const body = source.slice(source.indexOf('  const deleteInvestigation ='), source.indexOf('  const count ='));
  const state = { busy: false, error: '', deleting: { id: observation }, data: { items: [{ id: observation }] }, refreshes: 0, requests: 0 };
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  const context = { deleting: state.deleting, mutating: { current: false }, id: undefined, data: state.data, page: 1,
    setBusy: value => { state.busy = value; }, setError: value => { state.error = value; }, invalidate() {},
    discoveryApi: async () => { state.requests++; await pending; if (fail) throw Error('Delete failed'); },
    setData: update => { state.data = update(state.data); }, withoutInvestigation: data => ({ ...data, items: [] }),
    setDeleting: value => { state.deleting = value; }, setRemoved() {}, setPage() {},
    discoveryErrorText: error => error.message,
    load: () => { state.refreshes++; return new Promise(() => {}); },
  };
  vm.createContext(context);
  vm.runInContext(ts.transpileModule(body + '\nglobalThis.run = deleteInvestigation;', {}).outputText, context);
  return { state, run: context.run, resolve };
}

test('confirmed deletion unlocks immediately without waiting for the slow refresh', async () => {
  const h = deletionHarness(); const work = h.run();
  assert.equal(h.state.busy, true); assert.equal(h.state.data.items.length, 1);
  await h.run(); assert.equal(h.state.requests, 1, 'Duplicate clicks cannot start another deletion');
  h.resolve(); await work;
  assert.equal(h.state.busy, false); assert.equal(h.state.deleting, null);
  assert.equal(h.state.data.items.length, 0); assert.equal(h.state.refreshes, 1);
});
test('failed deletion preserves the row and error without starting a refresh', async () => {
  const h = deletionHarness({ fail: true }); const work = h.run(); h.resolve(); await work;
  assert.equal(h.state.busy, false); assert.equal(h.state.error, 'Delete failed');
  assert.equal(h.state.data.items.length, 1); assert.notEqual(h.state.deleting, null);
  assert.equal(h.state.refreshes, 0);
});
test('confirmed removal updates only its state count and is idempotent', async () => {
  const { withoutInvestigation } = await import('../src/lib/investigations.ts');
  const original = { items: [{ id: observation, state: 'ready' }], total: 4, counts: { ready: 2, followup: 1, known: 1, active: 0 } };
  const next = withoutInvestigation(original, observation);
  assert.equal(next.total, 3); assert.equal(next.counts.ready, 1); assert.equal(next.counts.known, 1);
  assert.equal(original.items.length, 1); assert.equal(withoutInvestigation(next, observation), next);
});

 test('polling pauses during mutations and ignores responses started before deletion', async () => {
  const source = readFileSync(new URL('../src/components/investigations-workspace.tsx', import.meta.url), 'utf8');
  const body = source.slice(source.indexOf('  const load = useCallback'), source.indexOf('  useEffect(() => {', source.indexOf('  const load = useCallback')));
  let calls = 0, resolve, applied = 0;
  const pending = new Promise(done => { resolve = done; });
  const context = { mutating: { current: true }, requestId: { current: 0 }, shown: { current: '' }, selected: null, page: 1, group: 'all', scope: 'mine', id: undefined,
    useCallback: fn => fn, useRef: current => ({ current }), URLSearchParams, JSON, discoveryApi: async () => { calls++; return pending; },
    setData: () => { applied++; }, setSelected() {}, setError() {}, discoveryErrorText: error => error.message };
  vm.createContext(context);
  vm.runInContext(ts.transpileModule(body + '\nglobalThis.load = load;', {}).outputText, context);
  await context.load(); assert.equal(calls, 0);
  context.mutating.current = false;
  const old = context.load(); assert.equal(calls, 1);
  context.mutating.current = true; context.requestId.current++;
  resolve({ items: [{ id: observation }] }); await old;
  assert.equal(applied, 0, 'A pre-delete response cannot restore the row');
  context.mutating.current = false;
  context.discoveryApi = async () => ({ items: [{ id: observation }] });
  await context.load(); await context.load();
  assert.equal(applied, 1, 'An unchanged response is not rendered again');
});
