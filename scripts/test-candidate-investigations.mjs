import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import * as investigationLib from "../src/lib/investigations.ts";
import { plainFinding } from "../src/lib/plain-findings.ts";
import { binaryCatalogText } from "../src/lib/review-curve.ts";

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
test('remaining discovery routes keep account ownership and allowed query parameters', async()=>{
  const id='22222222-2222-4222-8222-222222222222';
  const r=route();
  for(const [method,path] of [['GET','toi-followup?view=gaps&reach=6in&page=2&owner=other'],['GET','toi-followup/1812.01/periods'],['GET','hunt'],['GET',`hunt/dips?campaign=binaries&review=kept&hidden=true&after=${id}&owner=other`],['GET',`hunt/dips/${id}`],['POST',`hunt/dips/${id}`],['GET',`survey/signals/${id}/1/curve`]]){
    assert.equal((await r.call(method,path,method==='POST'?{action:'keep'}:undefined)).status,200,`${method} ${path}`);
  }
  const plan=new URL(r.calls[0].url), hunted=new URL(r.calls[3].url);
  assert.equal(plan.pathname,'/discovery/owner/toi-followup');
  assert.equal(hunted.pathname,'/discovery/owner/hunt/dips');
  assert.deepEqual(['view','reach','page'].map(key=>plan.searchParams.get(key)),['gaps','6in','2']);
  assert.deepEqual(['campaign','review','hidden','after'].map(key=>hunted.searchParams.get(key)),['binaries','kept','true',id]);
  assert.equal(plan.searchParams.has('owner'),false);
  assert.equal(hunted.searchParams.has('owner'),false);
  const locked=route({access:false});
  assert.equal((await locked.call('GET','hunt')).status,403);
  assert.equal(locked.calls.length,0);
});

test('removed Second look endpoints and invalid discovery routes never reach the worker', async()=>{
  const id='22222222-2222-4222-8222-222222222222';
  const r=route();
  for(const [method,path] of [['GET','second-look'],['POST','second-look'],['GET','second-look/signals'],['GET',`second-look/signals/${id}`],['POST',`second-look/signals/${id}`],['GET',`second-look/signals/${id}/curve`],['DELETE',`second-look/signals/${id}`],['GET','toi-followup/1812/periods'],['GET','toi-followup/1812.01/periods/x'],['POST','toi-followup'],['POST','hunt'],['GET','hunt/dips/not-a-uuid'],['DELETE',`hunt/dips/${id}`],['GET','second-look/../survey']]){
    assert.equal((await r.call(method,path,method==='POST'?{}:undefined)).status,404,`${method} ${path}`);
  }
  assert.equal(r.calls.length,0);
});

function deletionHarness({ fail = false } = {}) {
  const source = readFileSync(new URL('../src/components/investigations-workspace.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const deleteInvestigation =');
  const body = source.slice(start, source.indexOf('\n  return <>', start));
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
  let calls = 0, resolve, applied = 0, requestedPath;
  const pending = new Promise(done => { resolve = done; });
  const context = { mutating: { current: true }, requestId: { current: 0 }, shown: { current: '' }, selected: null, page: 1, group: 'all', scope: 'mine', id: undefined,
    useCallback: fn => fn, useRef: current => ({ current }), URLSearchParams, JSON, discoveryApi: async path => { calls++; requestedPath = path; return pending; },
    setData: () => { applied++; }, setSelected() {}, setError() {}, discoveryErrorText: error => error.message };
  vm.createContext(context);
  vm.runInContext(ts.transpileModule(body + '\nglobalThis.load = load;', {}).outputText, context);
  await context.load(); assert.equal(calls, 0);
  context.mutating.current = false;
  const old = context.load(); assert.equal(calls, 1);
  assert.equal(requestedPath, 'investigations?page=1&novel=true', 'The main results include automatic and requested reports while excluding previously reported signals');
  context.mutating.current = true; context.requestId.current++;
  resolve({ items: [{ id: observation }] }); await old;
  assert.equal(applied, 0, 'A pre-delete response cannot restore the row');
  context.mutating.current = false;
  context.discoveryApi = async () => ({ items: [{ id: observation }] });
  await context.load(); await context.load();
  assert.equal(applied, 1, 'An unchanged response is not rendered again');
});

function reportsComponent() {
  const require = createRequire(import.meta.url);
  const React = require('react');
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = {
    react: React, 'react/jsx-runtime': require('react/jsx-runtime'), 'lucide-react': require('lucide-react'),
    'next/link': { __esModule: true, default: ({ href, children, ...props }) => React.createElement('a', { href, ...props }, children) },
    'next/navigation': { useRouter: () => ({}) },
    '@/lib/investigations': investigationLib, '@/lib/plain-findings': { plainFinding }, '@/lib/review-curve': { binaryCatalogText },
    '@/lib/discovery-client': {}, '@/lib/support': {},
    './discovery.module.css': { __esModule: true, default: classes },
    ...Object.fromEntries(['./discovery-figure', './candidate-investigation-start', './delete-investigation-confirmation', './investigation-archive', './terms'].map(name => [name, {}])),
  };
  const code = ts.transpileModule(readFileSync(new URL('../src/components/investigations-workspace.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(code, { exports, require: name => mocks[name] ?? require(name), Date, Math, Intl });
  return { Reports: exports.DiscoveryReports, React, render: require('react-dom/server').renderToStaticMarkup };
}

test('automatic and requested checks appear together as directly linked reports', () => {
  const { Reports, React, render } = reportsComponent();
  const base = { tic: '123', rank: 1, period_days: 3.2, catalog_class: 'unmatched', message: '', progress: 0, updated_at: 1, history: [] };
  const html = render(React.createElement(Reports, { items: [
    { ...base, id: 'automatic-report', automatic: true, shared: true, state: 'ready' },
    { ...base, id: 'requested-report', automatic: false, shared: false, state: 'running' },
  ], enabled: true, busy: false, onRemove() {} }));
  assert.match(html, /href="\/discover\/investigations\/automatic-report"/);
  assert.match(html, /href="\/discover\/investigations\/requested-report"/);
  assert.equal((html.match(/>View report /g) ?? []).length, 2);
  assert.match(html, /Ready for review/);
  assert.doesNotMatch(html, /Yours|Automatic|<select|Investigate<|investigation</);
});

test('empty results explain the automatic stage without asking for a separate action', () => {
  const { Reports, React, render } = reportsComponent();
  const html = render(React.createElement(Reports, { items: [], enabled: true, busy: false, onRemove() {} }));
  assert.match(html, /No reports yet\./);
  assert.doesNotMatch(html, /Choose Investigate|<button|<select/);
});
