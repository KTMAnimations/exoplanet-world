import test from "node:test";
import assert from "node:assert/strict";
import { build } from "esbuild";

const bundled = await build({ entryPoints: ["src/app/api/asteroids/[...path]/route.ts"], bundle: true, write: false, format: "esm", platform: "node",
  plugins: [{ name: "account-boundary", setup(builder) {
    builder.onResolve({ filter: /^@\/lib\/(session|discovery-access)$/ }, args => ({ path: args.path, namespace: "fixture" }));
    builder.onLoad({ filter: /.*/, namespace: "fixture" }, args => ({ loader: "js", contents: args.path.endsWith("/session")
      ? `export function assertSameOrigin(r) { if(r.headers.get('origin')!=='https://example.invalid')throw new Response('Cross-origin',{status:403}); }`
      : `export async function requireDiscovery(){if(!globalThis.asteroidFixture.unlocked)throw new Response('Locked',{status:403});return {id:globalThis.asteroidFixture.owner,observerCode:globalThis.asteroidFixture.observerCode};}
         export async function discoveryBody(r,max){const s=await r.text();if(Buffer.byteLength(s)>max)throw new Response('Too large',{status:413});return JSON.parse(s);}
         export async function discoveryError(e){return Response.json({error:e instanceof Response?await e.text():'Unavailable'},{status:e instanceof Response?e.status:502});}` }));
  }}] });
const route = await import(`data:text/javascript;base64,${Buffer.from(bundled.outputFiles[0].text).toString("base64")}`);
const owner="11111111-1111-4111-8111-111111111111", job="22222222-2222-4222-8222-222222222222", track="a".repeat(20);
const originalFetch=globalThis.fetch;
test.after(()=>{globalThis.fetch=originalFetch;delete globalThis.asteroidFixture;});
function setup(){globalThis.asteroidFixture={owner,unlocked:true,observerCode:"RVBA"};const calls=[];globalThis.fetch=async(url,options)=>{calls.push({url,options});return Response.json({ok:true});};return calls;}
const context=path=>({params:Promise.resolve({path:path.split('/')})});
const request=(path,method="GET",body,origin="https://example.invalid")=>new Request(`https://example.invalid/api/asteroids/${path}`,{method,headers:{origin,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});

test("asteroid catalog, imagery, reviews and exports stay private",async()=>{
  const calls=setup();globalThis.asteroidFixture.unlocked=false;
  for(const path of ['catalog','history',`jobs/${job}/device/${track}/packet`,'jobs',`jobs/${job}`,`jobs/${job}/export`,`jobs/${job}/tracks/${track}/frames/0`,`jobs/${job}/device/${track}/sources/0`])assert.equal((await route.GET(request(path),context(path))).status,403);
  assert.equal(calls.length,0);
});
test("asteroid paths, request sizes and origins are bounded",async()=>{
  const calls=setup();
  for(const path of ['auto/nope/claim',`auto/browser-${'a'.repeat(16)}/claim`,`auto/browser-${'a'.repeat(16)}/fields/${track}/../result`,`auto/device-${job}-0/fields/${track}/files/0`,'../../health',`jobs/${job}/tracks/../frames/0`,`jobs/${job}/tracks/${track}/frames/../../../env`,`jobs/${job}/tracks/${track}/images`])assert.equal((await route.GET(request(path),context(path))).status,404);
  assert.equal((await route.POST(request('jobs','POST',{},'https://other.invalid'),context('jobs'))).status,403);
  assert.equal((await route.POST(request('jobs','POST',{data:'x'.repeat(4097)}),context('jobs'))).status,413);
  assert.equal(calls.length,0);
});
test("session owns the request; private image and download headers survive",async()=>{
  const calls=setup();const path=`jobs/${job}/tracks/${track}/review`;
  assert.equal((await route.POST(request(path,'POST',{decision:'keep',owner:'someone-else',observer_code:'FORGED',reviewer_id:job}),context(path))).status,200);
  assert.deepEqual(JSON.parse(calls[0].options.body),{decision:"keep",observer_code:"RVBA",reviewer_id:owner});
  assert.match(calls[0].url,new RegExp(`/asteroids/${owner}/`));
  globalThis.fetch=async()=>new Response('PNG',{headers:{'Content-Type':'image/png'}});
  const imagePath=`jobs/${job}/tracks/${track}/frames/0`;const response=await route.GET(request(imagePath),context(imagePath));
  assert.equal(response.headers.get('Cache-Control'),'private, no-store');assert.equal(response.headers.get('Content-Type'),'image/png');
  assert.equal(await response.text(),'PNG');
  globalThis.fetch=async()=>Response.json({detail:[{input:'private-value'}]},{status:422});
  assert.doesNotMatch(await (await route.POST(request('jobs','POST',{}),context('jobs'))).text(),/private-value/);
});

test("object listings and detail keys are allowed; other keys are not",async()=>{
 const calls=setup();
 for(const path of ['objects','objects/known-250837','objects/known-2020_QN45','objects/track-'+'a'.repeat(20),'objects/flag-'+'b'.repeat(20)]){
  assert.equal((await route.GET(request(path),context(path))).status,200);
  assert.match(calls.at(-1).url,new RegExp(`/asteroids/${owner}/${path}$`));
 }
 for(const path of ['objects/../findings','objects/known-'+'x'.repeat(61),'objects/other-1','objects/known-a b']){
  const before=calls.length;assert.equal((await route.GET(request(path),context(path))).status,404);assert.equal(calls.length,before);
 }
 assert.equal((await route.POST(request('objects','POST',{}),context('objects'))).status,404);
});
test("report readiness, batches and measurer consent use the session's observer code",async()=>{
 const calls=setup();
 for(const path of ['reports','measurer','reports/batches/0123456789ab/ades'])assert.equal((await route.GET(request(path),context(path))).status,200);
 assert.equal((await route.POST(request('measurer','POST',{name:'J. Doe',consent:true,observer_code:'FORGED'}),context('measurer'))).status,200);
 assert.deepEqual(JSON.parse(calls.at(-1).options.body),{name:'J. Doe',consent:true,observer_code:'RVBA'});
 for(const path of ['reports/approve','reports/check','reports/batches','reports/batches/0123456789ab'])assert.equal((await route.POST(request(path,'POST',{key:'known-1'}),context(path))).status,200);
 for(const path of ['reports/batches/xyz/ades','reports/batches/0123456789ab','measurer/../flags']){const before=calls.length;assert.equal((await route.GET(request(path),context(path))).status,404);assert.equal(calls.length,before);}
 globalThis.asteroidFixture.observerCode=null;const before=calls.length;
 assert.equal((await route.POST(request('measurer','POST',{name:'J. Doe',consent:true}),context('measurer'))).status,422);assert.equal(calls.length,before);
});
test("predicted targets are readable and a flag's target reaches the worker",async()=>{
 const calls=setup();const path=`jobs/${job}/device/${track}/targets`;
 assert.equal((await route.GET(request(path),context(path))).status,200);
 assert.match(calls.at(-1).url,new RegExp(`/${path}$`));
 const flags=`jobs/${job}/device/${track}/flags`;
 assert.equal((await route.POST(request(flags,'POST',{decision:'keep',marks:[{index:0,x:.1,y:.2},{index:3,x:.2,y:.2}],target:'2024 AP1',reviewer_id:'forged'}),context(flags))).status,200);
 assert.deepEqual(JSON.parse(calls.at(-1).options.body),{decision:'keep',marks:[{index:0,x:.1,y:.2},{index:3,x:.2,y:.2}],target:'2024 AP1',observer_code:'RVBA',reviewer_id:owner});
});
test("ZTF measurements, previews and finishing stay bound to the session owner",async()=>{
 const calls=setup();const image='20201001600000_000452_zg_c16_q4';
 for(const path of [`jobs/${job}/ztf/measurements`,`jobs/${job}/ztf/${image}/preview`])assert.equal((await route.GET(request(path),context(path))).status,200);
 for(const path of [`jobs/${job}/ztf/${image}/measure`,`jobs/${job}/ztf/${image}/skip`])assert.equal((await route.POST(request(path,'POST',{x:.5,y:.5}),context(path))).status,200);
 const finish=`jobs/${job}/ztf/finish`;
 assert.equal((await route.POST(request(finish,'POST',{observer_code:'FORGED',reviewer_id:job}),context(finish))).status,200);
 assert.deepEqual(JSON.parse(calls.at(-1).options.body),{observer_code:'RVBA',reviewer_id:owner});
 for(const path of [`jobs/${job}/ztf/../export`,`jobs/${job}/ztf/x y/preview`]){const before=calls.length;assert.equal((await route.GET(request(path),context(path))).status,404);assert.equal(calls.length,before);}
});
test("unlinked accounts cannot create an unattributed classification",async()=>{
 const calls=setup();globalThis.asteroidFixture.observerCode=null;
 const path=`jobs/${job}/tracks/${track}/review`;
 assert.equal((await route.POST(request(path,'POST',{decision:'keep',observer_code:'FORGED'}),context(path))).status,422);
 assert.equal(calls.length,0);
});

test("lazy image receipts use the session owner and bounded source slots",async()=>{
 const calls=setup();const path=`jobs/${job}/device/${track}/sources/0`;
 const response=await route.GET(request(path),context(path));
 assert.equal(response.status,200);assert.equal(response.headers.get('Cache-Control'),'private, no-store');
 assert.match(calls[0].url,new RegExp(`/asteroids/${owner}/${path}$`));
 for(const slot of ['-1','100','../known/0']){
  const invalid=`jobs/${job}/device/${track}/sources/${slot}`;
  assert.equal((await route.GET(request(invalid),context(invalid))).status,404);
 }
 assert.equal(calls.length,1);
});

test("history and saved packets use the authenticated account and stay read-only",async()=>{
 const calls=setup();
 for(const path of ['history',`jobs/${job}/device/${track}/packet`]){
  assert.equal((await route.GET(request(path),context(path))).status,200);
  assert.equal((await route.POST(request(path,'POST',{}),context(path))).status,404);
 }
 assert.equal(calls.length,2);assert.ok(calls.every(c=>c.url.includes(`/asteroids/${owner}/`)));
});

test('human flags keep click positions but take observer identity only from the session',async()=>{
 const calls=setup();const path=`jobs/${job}/device/${track}/flags`;
 const marks=[{index:0,x:.3,y:.4},{index:3,x:.35,y:.4}];
 const response=await route.POST(request(path,'POST',{decision:'keep',marks,observer_code:'FORGED',reviewer_id:job}),context(path));
 assert.equal(response.status,200);assert.deepEqual(JSON.parse(calls[0].options.body),{decision:'keep',marks,observer_code:'RVBA',reviewer_id:owner});
 globalThis.asteroidFixture.observerCode=null;
 assert.equal((await route.POST(request(path,'POST',{decision:'keep',marks}),context(path))).status,422);
 assert.equal(calls.length,1);
});

test('findings, thumbnails and guided results use bounded private account routes',async()=>{
 const calls=setup();
 for(const path of ['findings',`jobs/${job}/device/${track}/previews/0`]){
  const response=await route.GET(request(path),context(path));assert.equal(response.status,200);assert.equal(response.headers.get('Cache-Control'),'private, no-store');
 }
 const result=`jobs/${job}/device/${track}/flags/${track}/result`;
 assert.equal((await route.POST(request(result,'POST',{result:{}}),context(result))).status,200);
 assert.ok(calls.every(c=>c.url.includes(`/asteroids/${owner}/`)));
});

test('shared run URLs and preliminary endpoints retain account and origin boundaries',async()=>{
 const calls=setup(),run='b'.repeat(32);
 for(const path of ['runs',`jobs/${job}/device/${track}/preliminary`])assert.equal((await route.GET(request(path),context(path))).status,200);
 for(const path of [`runs/${run}/open`,`jobs/${job}/device/${track}/run`,`jobs/${job}/device/${track}/preliminary`,`jobs/${job}/device/${track}/preliminary/result`])assert.equal((await route.POST(request(path,'POST',{}),context(path))).status,200);
 assert.ok(calls.every(c=>c.url.includes(`/asteroids/${owner}/`)));
 assert.equal((await route.POST(request(`runs/${run}/open`,'POST',{},'https://wrong.invalid'),context(`runs/${run}/open`))).status,403);
 for(const path of ['runs/not-a-run/open',`runs/${run}/votes`,`jobs/${job}/device/${track}/preliminary/source`])assert.equal((await route.POST(request(path,'POST',{}),context(path))).status,404);
});
