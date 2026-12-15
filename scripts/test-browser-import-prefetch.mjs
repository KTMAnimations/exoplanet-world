import test from 'node:test';
import assert from 'node:assert/strict';
import {prefetchArchive} from '../src/lib/browser-import-prefetch.ts';
import {canPrefetchArchive} from '../src/lib/reduction-execution.ts';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const selection='a'.repeat(64),digest='b'.repeat(64);
const frames=Array.from({length:6},(_,index)=>({index,path:`science/elp0m414-sq31-20261112-${index}-e91.fits.fz`,bytes:100,sha256:digest}));
const initial=()=>({id:'prefetch:job',userId:'owner',key:'key',files:{}});
const source=frame=>({key:'key',file:`file-${frame.index}`,name:frame.path.slice(8),size:frame.bytes,sha256:frame.sha256});
const status=(files,complete=false)=>({version:1,provider:'lco',selection,state:'running',total:frames.length,files,complete});
const defaults=saved=>({saved,signal:new AbortController().signal,read:async()=>{},remove:async()=>{},checkpoint:async()=>{},pause:async()=>{}});

test('Local archive imports prefetch during download; Server choices and reductions do not',()=>{
  for(const provider of ['LCO','Liverpool','MicroObservatory']){
    const job={sourceName:`${provider}-night.zip`,sourceSize:0,state:'running',progress:3};
    assert.equal(canPrefetchArchive(job,'browser'),true);
    assert.equal(canPrefetchArchive({...job,state:'queued'},'browser'),true);
    for(const changes of [{state:'failed'},{state:'ready'},{progress:19},{execution:{runtime:'browser'}},{sourceSize:100}])
      assert.equal(canPrefetchArchive({...job,...changes},'browser'),false);
    assert.equal(canPrefetchArchive(job,'server'),false);
  }
});

test('archive checks subtract elapsed work without adding delay after a slow download',async t=>{
  let now=0, checks=0;
  const pauses=[];
  t.mock.method(performance,'now',()=>now);
  await prefetchArchive({...defaults(initial()),
    status:async()=>{
      checks++;
      if(checks===1){now+=200;return {pending:true};}
      return status(checks===2?frames.slice(0,1):checks===3?frames.slice(0,2):frames,checks===4);
    },
    download:async query=>{now+=checks===2?750:1250;return source(frames[Number(query.get('frame'))]);},
    pause:async ms=>{pauses.push(ms);now+=ms;},
  });
  assert.equal(checks,4);
  assert.deepEqual(pauses,[800,250]);
});

test('verified frames reach client storage before the archive finishes and are not downloaded twice',async()=>{
  const saved=initial(),downloads=[],offered=[];let finalFrameReady=false,checkpoints=0;
  await prefetchArchive({...defaults(saved),
    status:async()=>status(finalFrameReady?frames:[frames[0]],finalFrameReady),
    download:async(query)=>{const index=Number(query.get('frame'));downloads.push(index);return source(frames[index]);},
    checkpoint:async()=>{checkpoints++;},
    frameReady:(path,file)=>{assert.equal(saved.files[path],file);offered.push(path);},
    pause:async()=>{assert.deepEqual(offered,[frames[0].path]);assert.equal(saved.files[frames[0].path].sha256,digest);assert.equal(finalFrameReady,false);finalFrameReady=true;},
  });
  assert.deepEqual(offered,frames.map(frame=>frame.path));
  assert.deepEqual(downloads,[0,1,2,3,4,5]);assert.equal(checkpoints,6);assert.equal(Object.keys(saved.files).length,6);
});

test('opening during selection publication waits for the first verified file', async () => {
  const saved = initial();
  let polls = 0, pauses = 0;
  await prefetchArchive({...defaults(saved),
    status: async () => ++polls === 1 ? {pending:true} : {...status([frames[0]], true), total:1},
    pause: async () => { pauses++; },
    download: async () => source(frames[0]),
  });
  assert.equal(polls, 2);
  assert.equal(pauses, 1);
  assert.deepEqual(Object.keys(saved.files), [frames[0].path]);
});

test('a failed checkpoint rolls back its reference and removes only the uncommitted copy',async()=>{
  const saved=initial(),old={...source(frames[0]),sha256:'c'.repeat(64)},removed=[];saved.files[frames[0].path]=old;
  await assert.rejects(prefetchArchive({...defaults(saved),status:async()=>({...status([frames[0]],true),total:1}),
    download:async()=>source(frames[0]),checkpoint:async()=>{throw Error('quota');},remove:async file=>removed.push(file.file)}),/quota/);
  assert.equal(saved.files[frames[0].path],old);assert.deepEqual(removed,['file-0']);
});

test('the first transfer failure aborts and drains sibling downloads with a fixed four-request bound',async()=>{
  let active=0,peak=0,started=0;
  await assert.rejects(prefetchArchive({...defaults(initial()),status:async()=>status(frames,true),
    download:async(query,name,signal)=>{
      active++;started++;peak=Math.max(peak,active);
      try{
        if(query.get('frame')==='0'){await new Promise(resolve=>setTimeout(resolve,5));throw Error('corrupt input');}
        await new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(signal.reason),{once:true}));
      }finally{active--;}
    },
  }),/corrupt input/);
  assert.equal(peak,4);assert.equal(started,4);assert.equal(active,0);
});

test('a growing ZIP is copied once and completed copies resume without another stream',async()=>{
  const saved=initial();let complete=false,downloads=0;
  const zip={version:1,provider:'microobservatory',selection,state:'running',total:2,files:[],complete:false,
    zip:{token:'11111111-1111-4111-8111-111111111111',bytes:30,complete:false}};
  const options={...defaults(saved),status:async()=>({...zip,complete,zip:{...zip.zip,complete,bytes:complete?100:30}}),
    download:async query=>{downloads++;assert.equal(query.get('token'),zip.zip.token);return {key:'key',file:'zip-file',name:'archive.zip',size:100,sha256:digest};},
    pause:async()=>{assert.equal(saved.zip.size,100);complete=true;},
  };
  await prefetchArchive(options);assert.equal(downloads,1);assert.equal(saved.zip.sha256,digest);
  await prefetchArchive(options);assert.equal(downloads,1);
});

test('a ZIP stream restarted between status and download resumes with its new token',async()=>{
  const saved=initial();let requests=0,restarted=false;
  const tokens=['11111111-1111-4111-8111-111111111111','22222222-2222-4222-8222-222222222222'];
  await prefetchArchive({...defaults(saved),status:async()=>({version:1,provider:'microobservatory',selection,state:'running',total:1,files:[],complete:true,
    zip:{token:tokens[Number(restarted)],bytes:100,complete:true}}),
    download:async query=>{requests++;if(!restarted)throw Error('stream restarted');assert.equal(query.get('token'),tokens[1]);return {key:'key',file:'zip',name:'archive.zip',size:100,sha256:digest};},
    pause:async()=>{restarted=true;},
  });
  assert.equal(requests,2);assert.equal(saved.zipToken,tokens[1]);
});

test('changed sequences, path traversal and wrong provider filenames cannot populate a cache',async()=>{
  for(const changes of [{selection:'bad'}, {files:[{...frames[0],path:'../private.fits'}]},
    {provider:'liverpool',files:[frames[0]]},{files:[frames[0],frames[0]]},{files:[{...frames[0],index:-1}]},
    {files:[{...frames[0],sha256:'bad'}]}]){
    const saved=initial();let downloads=0;
    await assert.rejects(prefetchArchive({...defaults(saved),status:async()=>({...status([frames[0]],true),...changes}),download:async()=>{downloads++;}}));
    assert.equal(downloads,0);assert.deepEqual(saved.files,{});
  }
});

test('prefetch endpoints enforce owner, archive phase and feature flag before accessing the worker',async()=>{
  const code=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/browser-prefetch/route.ts',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText;
  const id='11111111-1111-4111-8111-111111111111';
  for(const [changes,expected] of [[{},200],[{owned:false},404],[{signedIn:false},401],[{enabled:false},503],
    [{progress:19},409],[{state:'succeeded'},409],[{execution:{kind:'local'}},409],[{source_name:'upload.zip'},409],
    [{submission:{state:'submitted'}},409],[{search:'?frame=-1&selection='+selection},400],[{search:'?token=bad'},400]]){
    const exports={},calls=[],job={id,state:'running',progress:3,source_name:'LCO-night.zip',...changes};
    const mocks={
      '@/lib/db':{query:async(sql,values)=>{assert.deepEqual(Array.from(values),[id,'owner']);return {rows:changes.owned===false?[]:[job]};}},
      '@/lib/session':{requireUser:async()=>{if(changes.signedIn===false)throw new Response('Sign in',{status:401});return {id:'owner'};}},
      '@/lib/worker':{getWorkerBrowserPrefetch:async(...args)=>{calls.push(args);return Response.json(status([frames[0]]));}},
    };
    vm.runInNewContext(code,{exports,require:name=>mocks[name],Response,Headers,URL,process:{env:{EXORELAY_LOCAL_EXECUTION_ENABLED:changes.enabled===false?'false':'true'}}});
    const response=await exports.GET(new Request(`https://example.test/api/jobs/${id}/browser-prefetch${changes.search??''}`),{params:Promise.resolve({id})});
    assert.equal(response.status,expected,JSON.stringify(changes));assert.equal(calls.length,expected===200?1:0);
    assert.equal(response.headers.get('x-browser-source-receipt'),null);
  }
});

test('growing manifests open a resumed original only once and never reopen newly verified files', async () => {
  const saved = initial(), reads = [], downloads = [];
  saved.files[frames[0].path] = source(frames[0]);
  let count = 0;
  await prefetchArchive({...defaults(saved), status:async () => {
    count++;
    return status(frames.slice(0,count), count === frames.length);
  }, read:async file => reads.push(file.file), download:async query => {
    const i = Number(query.get('frame')); downloads.push(i); return source(frames[i]);
  }});
  assert.deepEqual(reads, ['file-0']);
  assert.deepEqual(downloads, [1,2,3,4,5]);
});
