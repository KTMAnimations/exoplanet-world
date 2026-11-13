import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
const realRequire = createRequire(import.meta.url);

function loadRoute(overrides = {}) {
  const calls = [];
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => ({ body, ...options }) } },
    "@/lib/aavso-login": { pendingLogin: async () => ({ owner: "pending-owner", session: "s".repeat(64) }), clearPendingLogin: () => {}, attachPendingLogin: () => {}, loginOwner: () => "pending-owner" },
    "@/lib/aavso-session": { attachAavsoSession: (response, owner) => { response.owner = owner; }, connectionRouteError: () => ({ status: 502 }) },
    "@/lib/db": { query: async (sql, values) => { calls.push({ sql, values }); return { rows: [{ user_id: "canonical-account" }] }; } },
    "@/lib/session": { assertSameOrigin: () => {}, attachSession: (response) => { response.signedIn = true; }, createSession: async () => "session", deleteCurrentSession: async () => {} },
    "@/lib/submission": { aavsoConnectionRequest: async (url, options) => { calls.push({ url, options }); return { json: async () => ({ state: "connected", connected: true, profile: { observerCode: "RVBA", observer: {}, equipment: [] } }) }; } },
    ...overrides,
  };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/auth/aavso/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: (name) => mocks[name] ?? realRequire(name), Buffer, Response });
  return { ...exports, calls };
}

function loadSessionRoute(overrides = {}) {
  const calls = [];
  const mocks = {
    "next/server": { NextResponse: { json: (body, options) => ({ body, ...options }) } },
    "@/lib/aavso-session": { clearAavsoSession: (response) => { response.aavsoCleared = true; }, disconnectAavso: async () => { calls.push({ disconnect: true }); } },
    "@/lib/session": { assertSameOrigin: () => {}, currentUser: async () => ({ id: "owner" }),
      deleteCurrentSession: async () => { calls.push({ deletedSession: true }); },
      clearSession: (response) => { response.cleared = true; }, refreshSession: async () => {} },
    ...overrides,
  };
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/app/api/auth/session/route.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, require: (name) => mocks[name] ?? realRequire(name), Buffer, Response, URL });
  return { ...exports, calls };
}

test("signing out clears this browser's cookies and session but keeps the stored AAVSO credentials", async () => {
  const route = loadSessionRoute();
  const response = await route.DELETE(new Request("https://exoplanet.world/api/auth/session", { method: "DELETE" }));
  assert.equal(response.body.ok, true);
  assert.equal(response.cleared, true, "the app session cookie is cleared");
  assert.equal(response.aavsoCleared, true, "the AAVSO session cookie is cleared");
  assert.ok(route.calls.some((call) => call.deletedSession), "this device's session row is removed");
  assert.equal(route.calls.some((call) => call.disconnect), false, "sign-out must not forget the saved AAVSO credentials");
});

test("only a verified AAVSO observer code creates an application session", async () => {
  for (const status of [{ state: "connecting" }, { state: "failed" }, { state: "connected", profile: { observerCode: "private@example.test" } }]) {
    const route = loadRoute({ "@/lib/submission": { aavsoConnectionRequest: async () => ({ json: async () => status }) } });
    const response = await route.GET();
    assert.equal(response.signedIn, undefined);
    assert.equal(route.calls.length, 0);
  }
});

test("verified login resolves canonical ownership by observer code and claims its browser", async () => {
  const route = loadRoute();
  const response = await route.GET();
  assert.equal(response.signedIn, true);
  assert.equal(response.owner, "canonical-account");
  const lookup = route.calls.find((call) => call.sql?.startsWith("SELECT user_id"));
  assert.equal(lookup.values[0], "RVBA");
  const claim = route.calls.find((call) => call.url?.endsWith("/claim"));
  assert.deepEqual(JSON.parse(claim.options.body), { owner_id: "pending-owner", user_id: "canonical-account", observer_code: "RVBA" });
  assert.equal(JSON.stringify(response).includes("password"), false);
});

test("no pending login grants no account and never queries the service or database", async () => {
  const route = loadRoute({ "@/lib/aavso-login": { pendingLogin: async () => null } });
  assert.equal((await route.GET()).body.state, "disconnected");
  assert.equal(route.calls.length, 0);
});

test("a rejected browser claim cannot establish an application session", async () => {
  const route = loadRoute({ "@/lib/submission": { aavsoConnectionRequest: async (url) => {
    if (url.endsWith("/claim")) throw new Error("Rejected");
    return { json: async () => ({ state: "connected", profile: { observerCode: "RVBA" } }) };
  } } });
  const response = await route.GET();
  assert.equal(response.status, 502);
  assert.equal(response.signedIn, undefined);
});

function loginCookies() {
  let cookie;
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/lib/aavso-login.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  vm.runInNewContext(source, { exports, Buffer, Date, process: { env: { EXORELAY_SESSION_SECRET: "test-session-secret-for-cookie-signature" } }, require: (name) => {
    if (name === "server-only") return {};
    if (name === "next/headers") return { cookies: async () => ({ get: () => cookie ? { value: cookie } : undefined }) };
    return realRequire(name);
  } });
  const response = { cookies: { set: (_name, value) => { cookie = value; } } };
  return { ...exports, response, getCookie: () => cookie, setCookie: (value) => { cookie = value; } };
}

test("pending login cookies reject tampering and cannot create a session without a valid signature", async () => {
  const login = loginCookies();
  const owner = login.loginOwner("observer@example.test");
  login.attachPendingLogin(login.response, owner, "s".repeat(64));
  assert.equal((await login.pendingLogin()).owner, owner);
  const [payload, signature] = login.getCookie().split(".");
  const forged = JSON.parse(Buffer.from(payload, "base64url"));
  forged.owner = "12345678-1234-4123-a123-123456789012";
  login.setCookie(`${Buffer.from(JSON.stringify(forged)).toString("base64url")}.${signature}`);
  assert.equal(await login.pendingLogin(), null);
  login.setCookie(`${payload}.bad-signature`);
  assert.equal(await login.pendingLogin(), null);
});

test("clearing pending login invalidates the browser cookie and email casing preserves login rate limiting", async () => {
  const login = loginCookies();
  assert.equal(login.loginOwner(" Observer@Example.test "), login.loginOwner("observer@example.test"));
  login.attachPendingLogin(login.response, login.loginOwner("observer@example.test"), "s".repeat(64));
  login.clearPendingLogin(login.response);
  assert.equal(await login.pendingLogin(), null);
});

function verificationProxy({ pending = true, connected = true, unsafeOrigin = false } = {}) {
  const calls = [];
  const exports = {};
  const mocks = {
    'server-only': {},
    'next/server': { NextResponse: { json: (body, options) => Response.json(body, options) } },
    '@/lib/aavso-login': { pendingLogin: async () => pending ? { owner: 'pending-owner', session: 'pending-session' } : null },
    '@/lib/aavso-session': { aavsoSession: async () => connected ? 'owned-session' : null, connectionRouteError: error => error instanceof Response ? error : new Response('Unavailable', {status:502}) },
    '@/lib/session': { requireUser: async () => ({ id:'canonical-owner' }), assertSameOrigin: () => { if (unsafeOrigin) throw new Response('Unsafe origin', {status:403}); } },
    '@/lib/submission': { aavsoConnectionRequest: async (path, options) => { calls.push({path, options}); return options?.method === 'POST' ? Response.json({ok:true}) : new Response(new Uint8Array([255,216,255]), {headers:{'Content-Type':'image/jpeg'}}); } },
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/lib/aavso-verification.ts', import.meta.url),'utf8'), {compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  vm.runInNewContext(source, {exports, require:name=>mocks[name], Buffer, Response});
  return {...exports, calls};
}

test('verification screenshots require a pending or owned signed browser cookie and are never cached', async () => {
  const pending = verificationProxy();
  const response = await pending.verificationFrame(true);
  assert.equal(response.headers.get('Cache-Control'), 'no-store, private');
  assert.match(pending.calls[0].path, /pending-session\/verification\?owner_id=pending-owner$/);
  const connected = verificationProxy();
  await connected.verificationFrame(false);
  assert.match(connected.calls[0].path, /owned-session\/verification\?owner_id=canonical-owner$/);
  for (const [options, signIn] of [[{pending:false},true],[{connected:false},false]]) {
    const missing = verificationProxy(options);
    assert.equal((await missing.verificationFrame(signIn)).status,428);
    assert.equal(missing.calls.length,0);
  }
});

test('verification inputs enforce origin, size bounds and cookie-derived ownership', async () => {
  const unsafe = verificationProxy({unsafeOrigin:true});
  assert.equal((await unsafe.verificationAction(new Request('https://example.test',{method:'POST',body:'{}'}),false)).status,403);
  assert.equal(unsafe.calls.length,0);
  const large = verificationProxy();
  assert.equal((await large.verificationAction(new Request('https://example.test',{method:'POST',body:'x'.repeat(8193)}),true)).status,413);
  assert.equal(large.calls.length,0);
  const owner = verificationProxy();
  await owner.verificationAction(new Request('https://example.test?owner_id=foreign',{method:'POST',body:JSON.stringify({action:'click',x:100,y:100})}),false);
  assert.match(owner.calls[0].path,/owner_id=canonical-owner$/);
});

test("continuing an already connected AAVSO account does not prepare its setup again", async () => {
  const text = readFileSync(new URL("../src/components/aavso-connection.tsx", import.meta.url), "utf8");
  const names = [...text.matchAll(/const \[(\w+),[^\]]+\] = useState/g)].map(match => match[1]);
  const states = { checking: false, connection: { state: "connected", connected: true, observerCode: "RVBA" } };
  let index = 0, continued = 0, requests = 0;
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  const source = ts.transpileModule(text, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  vm.runInNewContext(source, { exports, require: name => name === "react" ? {
    useState(value) { const key = names[index++]; if (!(key in states)) states[key] = value; return [states[key], value => { states[key] = value; }]; },
    useRef: current => ({ current }), useEffect() {},
  } : name === "react/jsx-runtime" ? { jsx, jsxs: jsx } : {},
  fetch: async () => { requests++; throw new Error("Unexpected setup request"); }, AbortSignal });
  const tree = exports.AavsoConnection({ jobId: "observation", autoAdvance: false, onConnected: async () => { continued++; } });
  tree.props.onSubmit({ preventDefault() {} });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(continued, 1);
  assert.equal(requests, 0);
});

test('verified AAVSO connections advance automatically on both cached GET and immediate POST success', async () => {
  for (const immediatePost of [false,true]) {
    const text=readFileSync(new URL('../src/components/aavso-connection.tsx',import.meta.url),'utf8');
    const names=[...text.matchAll(/const \[(\w+),[^\]]+\] = useState/g)].map(match=>match[1]);
    const states={checking:!immediatePost,connection:immediatePost?{state:'disconnected',connected:false}:null};
    let index=0,refIndex=0,continued=0;
    const refs=[],effects=[],requests=[];
    const jsx=(type,props)=>({type,props});const exports={};
    const apiSource=ts.transpileModule(readFileSync(new URL('../src/lib/api-response.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
    const api={};vm.runInNewContext(apiSource,{exports:api,require:()=>({}),Error});
    const source=ts.transpileModule(text,{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText;
    vm.runInNewContext(source,{exports,require:name=>name==='react'?{
      useState(value){const key=names[index++];if(!(key in states))states[key]=value;return [states[key],value=>{states[key]=value;}];},
      useRef:current=>refs[refIndex++]??(refs[refIndex-1]={current}),useEffect:callback=>effects.push(callback),
    }:name==='react/jsx-runtime'?{jsx,jsxs:jsx}:name==='@/lib/api-response'?api:{},AbortSignal,
    fetch:async(_url,options)=>{requests.push(options?.method??'GET');return Response.json({state:'connected',connected:true,observerCode:'RVBA'});}});
    const tree=exports.AavsoConnection({jobId:'job',onConnected:async()=>{continued++;}});
    if(immediatePost)tree.props.onSubmit({preventDefault(){}});else effects.forEach(effect=>effect());
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(continued,1,'A verified connection needs no Continue click');
    assert.deepEqual(requests,[immediatePost?'POST':'GET']);
    if(!immediatePost){effects.forEach(effect=>effect());await new Promise(resolve=>setImmediate(resolve));assert.equal(continued,1,'Repeated status reads cannot continue twice');}
  }
});

test('AAVSO connection displays its reported percentage and leaves unknown work unnumbered',()=>{
  const text=readFileSync(new URL('../src/components/aavso-connection.tsx',import.meta.url),'utf8');
  const names=[...text.matchAll(/const \[(\w+),[^\]]+\] = useState/g)].map(match=>match[1]);
  const source=ts.transpileModule(text,{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText;
  const nodes=value=>Array.isArray(value)?value.flatMap(nodes):value&&typeof value==='object'?[value,...nodes(value.props?.children)]:[];
  for(const [percent,expected] of [[42.2,42],[0,0],[undefined,undefined],[NaN,undefined],[101,undefined]]){
    let index=0;const exports={},jsx=(type,props)=>({type,props});
    const states={checking:false,connection:{state:'connecting',connected:false,percent,message:'Connecting to AAVSO'}};
    vm.runInNewContext(source,{exports,require:name=>name==='react'?{
      useState(initial){const key=names[index++];return[key in states?states[key]:initial,()=>{}];},useRef:current=>({current}),useEffect(){},
    }:name==='react/jsx-runtime'?{jsx,jsxs:jsx}:{}});
    const tree=exports.AavsoConnection({onConnected:async()=>{}}),bar=nodes(tree).find(node=>node.props.role==='progressbar');
    assert.equal(bar.props['aria-valuenow'],expected);
    assert.equal(bar.props.children.props.style?.width,expected===undefined?undefined:`${expected}%`);
    if(expected!==undefined)assert.ok(JSON.stringify(tree).includes(` · ${expected}%`));
    else assert.match(bar.props.className,/indeterminate/);
  }
});
