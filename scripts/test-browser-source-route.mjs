import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import * as receipt from '../src/lib/browser-source.ts';
const id='11111111-1111-4111-8111-111111111111',secret='browser-transfer-test-key-'.repeat(3);
function route({owned=true,signedIn=true,state='ready',execution=null,size=3}={}) {
  const exports={},calls=[];
  const mocks={
    '@/lib/db':{query:async(sql,values)=>{calls.push({sql,values});return {rows:owned?[{id,state,execution,source_name:'LCO-night.zip'}]:[]};}},
    '@/lib/session':{requireUser:async()=>{if(!signedIn)throw new Response('Sign in',{status:401});return {id:'owner'};}},
    '@/lib/browser-source':receipt,
    '@/lib/worker':{getWorkerBrowserSource:async(jobId)=>{calls.push({worker:jobId});return new Response('zip',{headers:{'Content-Length':String(size),'Content-Type':'application/zip','X-Browser-Source-Sha256':'a'.repeat(64)}});}},
  };
  const source=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/browser-source/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>mocks[name],Response,URL,process:{env:{EXORELAY_LOCAL_EXECUTION_ENABLED:'true',EXORELAY_SESSION_SECRET:secret}}});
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
  const large = await route({size:300*1024**2}).get();
  assert.equal(large.status,200);
  assert.equal(receipt.verifyBrowserSourceReceipt(large.headers.get('x-browser-source-receipt'),'owner',id,secret).size,300*1024**2);
});
