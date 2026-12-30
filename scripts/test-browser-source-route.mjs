import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import * as receipt from '../src/lib/browser-source.ts';
import * as archiveProviders from "../src/lib/archive-providers.ts";
//compiled routes import real archive registry
const archiveRegistry = name => /^(?:@\/lib\/|\.\/)archive-providers(?:\.ts)?$/.test(name) ? archiveProviders : undefined;
const id='11111111-1111-4111-8111-111111111111',secret='browser-transfer-test-key-'.repeat(3);
function route({owned=true,signedIn=true,state='ready',progress=3,execution=null,submission=null,size=3,inputSize,type='application/zip',sourceName='LCO-night.zip'}={}) {
  const exports={},calls=[];
  const mocks={
    '@/lib/db':{query:async(sql,values)=>{calls.push({sql,values});return {rows:owned?[{id,state,progress,execution,submission,source_name:sourceName,checksum_sha256:'a'.repeat(64),source_size:size}]:[]};}},
    '@/lib/session':{requireUser:async()=>{if(!signedIn)throw new Response('Sign in',{status:401});return {id:'owner'};}},
    '@/lib/browser-source':receipt,
    '@/lib/worker':{getWorkerBrowserSource:async(jobId,options)=>{calls.push({worker:jobId,options});return new Response('zip',{headers:{'Content-Length':String(size),'Content-Type':type,'X-Browser-Source-Sha256':'a'.repeat(64),...(inputSize?{'X-Browser-Source-Size':String(inputSize)}:{})}});}},
  };
  const source=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/browser-source/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>mocks[name]??archiveRegistry(name),Response,URL,process:{env:{EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED:'true',EXOPLANET_WORLD_SESSION_SECRET:secret}}});
  return {calls,get:(search='')=>exports.GET(new Request('https://example.test/api/jobs/'+id+'/browser-source'+search),{params:Promise.resolve({id})})};
}
test('browser input downloads enforce account ownership and ready server state before reading any files',async()=>{
  for(const [options,status]of [[{signedIn:false},401],[{owned:false},404],[{state:'running'},409],[{execution:{kind:'local'}},409]]){
    const r=route(options);assert.equal((await r.get()).status,status);assert.equal(r.calls.some(item=>item.worker),false);
  }
});
test('browser input downloads stream private bytes with an owner-bound receipt including observations above 256 MiB',async()=>{
  const r=route(),response=await r.get();assert.equal(response.status,200);assert.equal(await response.text(),'zip');
  assert.equal(response.headers.get('cache-control'),'private, no-store');
  const proof=receipt.verifyBrowserSourceReceipt(response.headers.get('x-browser-source-receipt'),'owner',id,secret);
  assert.equal(proof.checksum,'a'.repeat(64));assert.equal(proof.size,3);assert.equal(proof.name,'LCO-night.zip');
  assert.equal(response.headers.get('x-browser-source-sha256'), proof.checksum);
  const large = await route({size:300*1024**2}).get();
  assert.equal(large.status,200);
  assert.equal(receipt.verifyBrowserSourceReceipt(large.headers.get('x-browser-source-receipt'),'owner',id,secret).size,300*1024**2);
});

test('an already adopted browser run renews its receipt for result sync using only the account record', async () => {
  const execution = {kind:'local', runtime:'browser', phase:'computing'};
  const size = 11_385_771_840;
  const metadata = '?disk=true&metadata=true';
  const source = route({execution, size});
  const response = await source.get(metadata);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {cached:true});
  const proof = receipt.verifyBrowserSourceReceipt(response.headers.get('x-browser-source-receipt'), 'owner', id, secret);
  assert.equal(proof.size, size);
  assert.equal(proof.name, 'LCO-night.zip');
  assert.equal(response.headers.get('x-browser-source-sha256'), proof.checksum);
  assert.equal(proof.checksum, 'a'.repeat(64));
  assert.equal(response.headers.get('cache-control'), 'private, no-store');
  for (const query of ['', '?disk=true', metadata+'&prepare=true', metadata+'&frame=0&source='+proof.checksum]) {
    assert.equal((await source.get(query)).status, 409);
  }
  assert.equal(source.calls.some(call => call.worker), false);
  for (const [options,status] of [[{owned:false},404],[{signedIn:false},401],[{state:'deleting'},409],
    [{submission:{state:'submitted'}},409],[{execution:{kind:'local',runtime:'native'}},409],[{size:0},409]]) {
    const guarded = route({execution, size, ...options});
    assert.equal((await guarded.get(metadata)).status, status);
    assert.equal(guarded.calls.some(call => call.worker), false);
  }
});

test('disk directory transfers bind receipts to the complete input sequence instead of metadata response length',async()=>{
  const source=route({size:3,inputSize:15*1024**3,type:'application/json'});
  const response=await source.get('?disk=true');
  assert.equal(response.status,200);
  assert.equal(response.headers.get('content-length'),'3');
  assert.equal(response.headers.get('x-observation-size'),String(15*1024**3));
  assert.equal(receipt.verifyBrowserSourceReceipt(response.headers.get('x-browser-source-receipt'),'owner',id,secret).size,15*1024**3);
  assert.equal(source.calls.find(item=>item.worker).options.disk,true);
});

test('prefetched ZIPs claim their final receipt and checksum without transferring the body again',async()=>{
  const source=route();const response=await source.get('?metadata=true');
  assert.equal(response.status,200);assert.deepEqual(await response.json(),{cached:true});
  assert.equal(response.headers.get('x-browser-source-sha256'),'a'.repeat(64));
  assert.equal(response.headers.get('x-observation-size'),'3');
  assert.equal(receipt.verifyBrowserSourceReceipt(response.headers.get('x-browser-source-receipt'),'owner',id,secret).checksum,'a'.repeat(64));
  assert.equal(source.calls.find(item=>item.worker).options.metadata,true);
});

test('individual original frame streaming is owner scoped and rejects invalid sequence offsets and bindings',async()=>{
  for(const search of ['?disk=true&frame=-1&source='+ 'a'.repeat(64), '?disk=true&frame=10000&source='+ 'a'.repeat(64), '?disk=true&frame=1&source=bad','?frame=1']) {
    const source=route();assert.equal((await source.get(search)).status,400);
    assert.equal(source.calls.some(item=>item.worker),false);
  }
  const search='?disk=true&frame=123&source='+ 'a'.repeat(64);
  assert.equal((await route({owned:false}).get(search)).status,404);
  const source=route();const response=await source.get(search);
  assert.equal(response.status,200);assert.equal(await response.text(),'zip');
  assert.equal(response.headers.get('x-browser-source-receipt'),null);
  assert.equal(source.calls.find(item=>item.worker).options.frame,123);
  assert.equal(source.calls.find(item=>item.worker).options.source,'a'.repeat(64));
});

test('cached originals reclaim the same recorded identity without requiring worker availability or exporting server bytes',async()=>{
  const source=route({size:15*1024**3});
  const response=await source.get('?cached='+ 'a'.repeat(64)+'&size='+15*1024**3);
  assert.equal(response.status,200);
  assert.equal(response.headers.get('x-browser-source-cached'),'true');
  assert.equal(receipt.verifyBrowserSourceReceipt(response.headers.get('x-browser-source-receipt'),'owner',id,secret).size,15*1024**3);
  assert.equal(source.calls.some(item=>item.worker),false);
  const miss=await source.get('?cached='+ 'b'.repeat(64)+'&size='+15*1024**3);
  assert.equal(miss.status,409);assert.equal((await miss.json()).cacheMiss,true);
  assert.equal(source.calls.some(item=>item.worker),false);
  assert.equal((await route({owned:false}).get('?cached='+ 'a'.repeat(64)+'&size=3')).status,404);
  assert.equal((await route({state:'running'}).get('?cached='+ 'a'.repeat(64)+'&size=3')).status,409);
});

function executionRoute({owned=true,signedIn=true,state='ready',execution={kind:'local',runtime:'browser',attempt:id},submission=null,source=true,sourceRestore=null,busy=false,changed=false,failTransfer=false,
  sourceName='fixture.zip', checksum='a'.repeat(64), artifacts=[], restore='archive', over=null}={}) {
  const exports={},calls=[];
  const job={id,state,execution,submission,source_name:sourceName,checksum_sha256:checksum,artifacts,progress:18};
  const mocks={
    '@/lib/db':{query:async(sql,values)=>{calls.push({sql,values});return {rows:owned && !(changed && sql.startsWith('UPDATE'))?[sql.includes('execution = NULL') ? {...job,execution:null} : job]:[]};}},
    '@/lib/session':{assertSameOrigin(){},requireUser:async()=>{if(!signedIn)throw new Response('Sign in',{status:401});return {id:'owner',observerCode:'TEST'};}},
    '@/lib/jobs':{serializeJob:job=>job},
    '@/lib/archive-providers':archiveProviders,
    '@/lib/source-allowance':{sourceAllowanceRefusal:async owner=>{calls.push({allowance:owner});return over;}},
    '@/lib/worker':{observationInputs:async()=>({expired:!source,restore}),workerWorkspace:async(jobId,body)=>{calls.push({worker:jobId,body});if(body && failTransfer)throw Error('Server offline');return body ? {status:sourceRestore==='archive'?{state:'queued',progress:0,message:'Restoring observation inputs'}:{state:'ready',progress:18,message:'Ready'}} : {busy,source_available:source,source_restore:sourceRestore,workspace:{version:1}};}},
  };
  const code=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/execution/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  vm.runInNewContext(code,{exports,require:name=>mocks[name],Response});
  const context={params:Promise.resolve({id})};
  return {calls,get:()=>exports.GET(new Request('https://example.test/api/jobs/'+id+'/execution'),context),post:(body={execution:'server',attempt:id})=>exports.POST(new Request('https://example.test/api/jobs/'+id+'/execution',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}),context)};
}
test('execution handoff requires ownership, idle work, the current attempt and unsubmitted results',async()=>{
  for(const [options,status]of [[{signedIn:false},401],[{owned:false},404],[{state:'running'},409],[{execution:{kind:'local',attempt:id}},409],[{execution:{runtime:'browser',attempt:'other'}},409],[{submission:{state:'submitted'}},409],[{busy:true},409],[{changed:true},409]]){
    const r=executionRoute(options);assert.equal((await r.post()).status,status,JSON.stringify(options));
    assert.equal(r.calls.some(call=>call.worker && call.body),false);
  }
  const missing=executionRoute({source:false}),response=await missing.post();
  assert.equal(response.status,409);assert.equal((await response.json()).sourceRequired,true);
  assert.equal(missing.calls.some(call=>call.sql?.startsWith('UPDATE')),false);
});
test('server handoff sends saved WCS and exclusions under the same ID and only releases browser ownership after accepting them',async()=>{
  const workspace={version:1,excluded_frames:['frame2.fits'],solutions:[{wcs_header:'saved validated WCS'}]};
  for(const execution of [null,{kind:'local',runtime:'browser',attempt:id}]){
    const r=executionRoute({execution}),response=await r.post({execution:'server',attempt:id,workspace});
    assert.equal(response.status,200);assert.equal((await response.json()).job.execution,null);
    const updates=r.calls.filter(call=>call.sql?.startsWith('UPDATE'));
    assert.equal(updates.length,2);assert.match(updates[0].sql,/state = 'uploading'/);
    assert.match(updates[1].sql,/execution = NULL/);assert.deepEqual(Array.from(updates[1].values).slice(0,4),[id,'owner','ready',18]);
    assert.deepEqual(JSON.parse(JSON.stringify(r.calls.find(call=>call.worker && call.body).body)),{workspace,observer_code:'TEST',account:'owner'});
  }
  const failed=executionRoute({failTransfer:true});assert.equal((await failed.post()).status,502);
  const updates=failed.calls.filter(call=>call.sql?.startsWith('UPDATE'));
  assert.equal(updates.length,2);assert.doesNotMatch(updates[1].sql,/execution = NULL/);assert.equal(updates[1].values[2],'ready');
});

test('a browser run left running by a browser silent for half an hour can move back to the account',async()=>{
  const seen=minutes=>new Date(Date.now()-minutes*60_000).toISOString();
  for(const state of ['running','queued']){
    const left=executionRoute({state,execution:{kind:'local',runtime:'browser',attempt:id,lastSeenAt:seen(31)}});
    assert.equal((await left.post()).status,200,state);
    assert.match(left.calls.filter(call=>call.sql?.startsWith('UPDATE'))[1].sql,/execution = NULL/);
  }
  for(const options of [{state:'running',execution:{kind:'local',runtime:'browser',attempt:id,lastSeenAt:seen(29)}},
    {state:'running',execution:{kind:'local',attempt:id,lastSeenAt:seen(90)}},{state:'running',execution:null},
    {state:'running',execution:{kind:'local',runtime:'browser',attempt:id,lastSeenAt:seen(90)},submission:{state:'submitted'}}]){
    const r=executionRoute(options);assert.equal((await r.post()).status,409,JSON.stringify(options));
    assert.equal(r.calls.some(call=>call.worker && call.body),false);
  }
});
test('server handoff restores expired public archive inputs while retaining the browser review and original observation ID',async()=>{
  const workspace={version:1,excluded_frames:['frame2.fits'],solutions:[]};
  const source=executionRoute({source:false,sourceRestore:'archive'});
  const response=await source.post({execution:'server',attempt:id,workspace});
  assert.equal(response.status,200);
  assert.deepEqual(JSON.parse(JSON.stringify(source.calls.find(call=>call.body).body)),{workspace,observer_code:'TEST',account:'owner'});
  const updates=source.calls.filter(call=>call.sql?.startsWith('UPDATE'));
  assert.equal(updates.length,2);
  assert.deepEqual(Array.from(updates[1].values).slice(0,4),[id,'owner','queued',0]);
  assert.match(updates[1].sql,/execution = NULL/);
  assert.equal((await executionRoute({source:false,sourceRestore:'upload'}).post()).status,409);
});

test('archive recovery accepts only the same failed browser attempt with a verified archive source', async () => {
  const sourceName = 'MicroObservatory-night.zip', deviceId = 'device';
  const execution = {kind:'local',runtime:'browser',phase:'computing',deviceId,attempt:id};
  const setup = {sourceName,execution,state:'failed',source:false,sourceRestore:'archive'};
  const request = {execution:'restore-archive',owner:'owner',deviceId,attempt:id,sourceName,checksum:'a'.repeat(64)};
  const archive = executionRoute(setup);
  assert.equal((await archive.post(request)).status,200);
  assert.equal(archive.calls.find(row=>row.allowance)?.allowance,'owner');
  assert.equal(archive.calls.find(row=>row.body).body.workspace,null);
  const claim = archive.calls.find(row=>row.sql?.startsWith('UPDATE'));
  assert.deepEqual(Array.from(claim.values),[id,'owner','failed',id,deviceId,request.checksum]);
  assert.match(claim.sql,/execution->>'deviceId' = \$5/);
  const unassigned = executionRoute({...setup,execution:null,state:'ready'});
  const original = await unassigned.post(request);
  assert.equal(original.status,200);assert.equal((await original.json()).job.inputs.restore,'archive');
  assert.equal(unassigned.calls.some(row=>row.worker || row.sql?.startsWith('UPDATE')),false);
  for(const [options,body = {},status = 409] of [
    [{owned:false},{},404],[{signedIn:false},{},401],[{},{owner:'other'}],[{},{deviceId:'other'}],[{},{attempt:'expired'}],
    [{},{checksum:'b'.repeat(64)}],[{},{workspace:{version:1}}],[{},{sourceName:'MicroObservatory-other.zip'}],
    [{restore:'upload'}],[{sourceName:'upload.zip'},{sourceName:'upload.zip'}],[{over:'Storage limit'}],
    [{state:'ready'}],[{state:'running',execution:{...execution,lastSeenAt:'2020-01-01'}}],[{state:'cancelled'}],
    [{execution:{...execution,phase:'syncing'}}],[{execution:{...execution,phase:'complete'}}],
    [{artifacts:[{path:'result.txt'}]}],[{submission:{state:'failed'}}],[{busy:true}],[{changed:true}],
  ]){
    const blocked = executionRoute({...setup,...options});
    assert.equal((await blocked.post({...request,...body})).status,status,JSON.stringify({options,body}));
    assert.equal(blocked.calls.some(row=>row.body),false);
  }
});
test('workspace export is private and owner scoped, including failed or cancelled reviews',async()=>{
  for(const state of ['ready','failed','cancelled']) {
    const response=await executionRoute({state}).get();assert.equal(response.status,200);
    assert.equal(response.headers.get('cache-control'),'private, no-store');
  }
  assert.equal((await executionRoute({owned:false}).get()).status,404);
});

import { mkdtemp, readFile, readdir, rm, writeFile, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
const nativeRequire=createRequire(import.meta.url);
async function sourceUpload({owned=true,state='ready',attempt=id,submission=null,input='original archive',existing,bytes='original archive'}={}) {
  const root=await mkdtemp(join(tmpdir(),'execution-source-')),exports={},calls=[];
  const original=Buffer.from(bytes),job={id,state,execution:{runtime:'browser',attempt},submission,source_name:'original.zip',source_size:original.length,checksum_sha256:createHash('sha256').update(original).digest('hex')};
  if(existing!==undefined) {await mkdir(join(root,id));await writeFile(join(root,id,'input.zip'),existing);}
  const mocks={
    '@/lib/db':{query:async(sql,values)=>{calls.push({sql,values});return {rows:owned?[job]:[]};}},
    '@/lib/session':{assertSameOrigin(){},requireUser:async()=>({id:'owner'})},
    '@/lib/storage':{requireStorageSpace:async()=>{}},
  };
  const source=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/execution/source/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>name.startsWith('node:')?nativeRequire(name):mocks[name],Response,process:{env:{EXOPLANET_WORLD_DATA_ROOT:root},cwd:()=>root}});
  const response=await exports.PUT(new Request('https://example.test/api/jobs/'+id+'/execution/source',{method:'PUT',headers:{'x-browser-attempt':id},body:input}),{params:Promise.resolve({id})});
  return {response,root,calls};
}
test('explicit server source transfer streams verified bytes under the same observation ID and never replaces an original',async()=>{
  for(const existing of [undefined,'original archive','different original']) {
    const h=await sourceUpload({existing});
    try {
      assert.equal(h.response.status,existing==='different original'?409:200,await h.response.text());
      assert.equal(await readFile(join(h.root,id,'input.zip'),'utf8'),existing??'original archive');
      assert.deepEqual(await readdir(join(h.root,id)),['input.zip']);
      const updates=h.calls.filter(call=>call.sql.startsWith('UPDATE'));
      assert.equal(updates.length,2);assert.equal(updates[1].values[2],'ready');
    } finally {await rm(h.root,{recursive:true,force:true});}
  }
});
test('source transfer rejects wrong ownership, active work, stale attempts, submitted work and changed bytes',async()=>{
  for(const [options,status]of [[{owned:false},404],[{state:'running'},409],[{attempt:'stale'},409],[{submission:{state:'submitted'}},409],[{input:'short'},422],[{input:'different archiv'},422],[{input:'an oversized different archive'},413]]) {
    const h=await sourceUpload(options);
    try {
      assert.equal(h.response.status,status,JSON.stringify(options));
      assert.deepEqual(await readdir(join(h.root,id)).catch(()=>[]),[]);
      if(status!==422&&status!==413)assert.equal(h.calls.some(call=>call.sql.startsWith('UPDATE')),false);
    }finally {await rm(h.root,{recursive:true,force:true});}
  }
});

test('private preparation can read a published archive during server inspection without weakening ordinary transfer guards',async()=>{
  for(const sourceName of ['LCO-night.zip','Liverpool-night.zip','MicroObservatory-night.zip','ESO-night.zip','NOIRLab-night.zip']){
    const preparing=route({state:'running',sourceName}),response=await preparing.get('?disk=true&prepare=true');
    assert.equal(response.status,200,sourceName);
    assert.equal(preparing.calls.find(call=>call.worker).options.prepare,true);
  }
  for(const options of [{state:'running',progress:20},{state:'running',execution:{runtime:'native'}},{owned:false},{state:'running',sourceName:'night.zip'}]) {
    const guarded=route(options);
    assert.notEqual((await guarded.get('?prepare=true')).status,200);
    assert.equal(guarded.calls.some(call=>call.worker),false);
  }
});
