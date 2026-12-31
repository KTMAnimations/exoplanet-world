import test from 'node:test';
import assert from 'node:assert/strict';
import {prefetchArchive} from '../src/lib/browser-import-prefetch.ts';
import {canPrefetchArchive} from '../src/lib/reduction-execution.ts';
import {readFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import vm from 'node:vm';
import ts from 'typescript';
import * as archiveProviders from "../src/lib/archive-providers.ts";
//compiled routes import real archive registry
const archiveRegistry = name => /^(?:@\/lib\/|\.\/)archive-providers(?:\.ts)?$/.test(name) ? archiveProviders : undefined;

const selection='a'.repeat(64),digest='b'.repeat(64);
const frames=Array.from({length:6},(_,index)=>({index,path:`science/elp0m414-sq31-20261112-${index}-e91.fits.fz`,bytes:100,sha256:digest}));
const initial=()=>({id:'prefetch:job',userId:'owner',key:'key',files:{}});
const source=frame=>({key:'key',file:`file-${frame.index}`,name:frame.path.slice(8),size:frame.bytes,sha256:frame.sha256});
const status=(files,complete=false)=>({version:1,provider:'lco',selection,state:'running',total:frames.length,files,complete});
const defaults=saved=>({saved,signal:new AbortController().signal,read:async()=>{},remove:async()=>{},checkpoint:async()=>{},pause:async()=>{}});

test('Local archive imports prefetch during download; Server choices and reductions do not',()=>{
  for(const provider of ['LCO','Liverpool','MicroObservatory','ESO','NOIRLab']){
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

test('a competing transfer copies only new arrivals and leaves the backlog for normal handoff',async()=>{
  const saved=initial(), fetched=[], checks=[];
  const polls=[status([]),status([frames[2],frames[0]]),status(frames.slice(0,3)),status(frames.slice(0,5)),status(frames,true)];
  const download=async query=>{const index=Number(query.get('frame'));fetched.push(index);return source(frames[index]);};
  await prefetchArchive({...defaults(saved),recentOnly:()=>true,status:async()=>polls.shift(),download,
    frameReady:path=>checks.push(path)});
  assert.deepEqual(fetched,[2,4]);
  assert.deepEqual(checks,[]);
  assert.equal(Object.keys(saved.files).length,2);
  await prefetchArchive({...defaults(saved),status:async()=>status(frames,true),download,frameReady:path=>checks.push(path)});
  assert.deepEqual(fetched.sort(),[0,1,2,3,4,5]);
  assert.deepEqual(checks.sort(),frames.map(f=>f.path).sort());
});

test('promoting a growing transfer reuses verified files and delivers every frame once',async()=>{
  const saved=initial(), downloaded=[], ready=[];
  let recent=true;
  await prefetchArchive({...defaults(saved),recentOnly:()=>recent,status:async()=>recent?status(frames.slice(0,4)):status(frames,true),
    download:async query=>{const index=Number(query.get('frame'));downloaded.push(index);return source(frames[index]);},
    pause:async()=>{recent=false;},frameReady:path=>ready.push(path)});
  assert.equal(downloaded[0],3);
  assert.deepEqual(downloaded.sort(),[0,1,2,3,4,5]);
  assert.equal(new Set(ready).size,6);
  assert.equal(ready.length,6);
});

test('the limited copy stops before exceeding its budget or copying another provider',async()=>{
  const large=frames.map(frame=>({...frame,bytes:700_000_000}));
  let calls=0, copies=0;
  await prefetchArchive({...defaults(initial()),recentOnly:()=>true,status:async()=>status(large.slice(0,++calls)),
    download:async query=>{copies++;return source(large[Number(query.get('frame'))]);}});
  assert.equal(copies,2);
  assert.equal(calls,3);
  await prefetchArchive({...defaults(initial()),recentOnly:()=>true,status:async()=>({...status(frames),provider:'microobservatory'}),
    download:async()=>assert.fail('unexpected zip transfer')});
});

test('a slow LCO backlog picks up recent arrivals without losing earlier frames',async t=>{
  const all=Array.from({length:48},(_,index)=>({...frames[0],index,path:`science/frame-${index}-e91.fits.fz`}));
  const saved=initial(),downloads=[],offered=[],polls=[];
  let now=0;
  t.mock.method(performance,'now',()=>now);
  await prefetchArchive({...defaults(saved),
    status:async()=>{
      polls.push(downloads.length);
      const complete=polls.length>1;
      return {...status(complete?all:all.slice(0,32),complete),total:all.length};
    },
    download:async query=>{
      const index=Number(query.get('frame'));
      downloads.push(index);now+=1000;
      return source(all[index]);
    },
    frameReady:path=>offered.push(path),
  });
  assert.deepEqual(polls,[0,16]);
  assert.deepEqual(downloads.slice(0,6),[0,1,2,3,31,30]);
  assert.deepEqual(downloads.slice(16,19),[47,46,45]);
  assert.deepEqual(downloads.sort((a,b)=>a-b),all.map(frame=>frame.index));
  assert.deepEqual(offered.sort(),all.map(frame=>frame.path).sort());
  for(const frame of all)assert.deepEqual(saved.files[frame.path],source(frame));
});

test('verified frames reach client storage before the archive finishes and are not downloaded twice',async()=>{
  const saved=initial(),downloads=[],offered=[],checkpoints=[];let finalFrameReady=false;
  await prefetchArchive({...defaults(saved),
    status:async()=>status(finalFrameReady?frames:[frames[0]],finalFrameReady),
    download:async(query)=>{const index=Number(query.get('frame'));downloads.push(index);return source(frames[index]);},
    checkpoint:async()=>{checkpoints.push({...saved.files});},
    frameReady:(path,file)=>{assert.equal(checkpoints.at(-1)[path],file);offered.push(path);},
    pause:async()=>{
      await new Promise(resolve=>setImmediate(resolve));
      assert.deepEqual(offered,[frames[0].path]);assert.equal(saved.files[frames[0].path].sha256,digest);assert.equal(finalFrameReady,false);finalFrameReady=true;
    },
  });
  assert.deepEqual(offered,frames.map(frame=>frame.path));
  assert.deepEqual(downloads,[0,1,2,3,4,5]);
  assert.deepEqual(checkpoints.map(files=>Object.keys(files).length),[1,2,5,6]);
  assert.deepEqual(checkpoints.at(-1),saved.files);
});

test('growing manifests refill idle slots without waiting for the slowest original', async t => {
  const saved=initial(), downloads=[], offered=[], polls=[];
  const slow=Promise.withResolvers();
  let now=0, active=0, peak=0, pending=true;
  t.mock.method(performance,'now',()=>now);
  await prefetchArchive({...defaults(saved),
    pause:async ms=>{now+=ms;},
    status:async()=>{
      polls.push(now);peak=Math.max(peak,active+1);
      if(polls.length===1)return status(frames.slice(0,4));
      assert.ok(pending);
      return status([frames[5],...frames.slice(0,5)],true);
    },
    download:async(query,name,signal,bytes,sha256)=>{
      const index=Number(query.get('frame'));
      assert.equal(query.get('selection'),selection);
      assert.equal(name,source(frames[index]).name);
      assert.equal(bytes,frames[index].bytes);
      assert.equal(sha256,digest);
      downloads.push(index);active++;peak=Math.max(peak,active);
      try {
        await Promise.resolve();
        if(index===0){await slow.promise;pending=false;}
        if(index===5){assert.ok(pending);slow.resolve();}
        signal.throwIfAborted();
        return source(frames[index]);
      }finally{active--;}
    },
    frameReady:(path,file)=>{assert.equal(saved.files[path],file);offered.push(path);},
  });
  assert.deepEqual(polls,[0,1000]);
  assert.equal(peak,4);assert.equal(active,0);assert.equal(pending,false);
  assert.deepEqual(downloads,[0,1,2,3,5,4]);
  assert.deepEqual(offered.sort(),frames.map(f=>f.path));
});

test('a changed manifest aborts and drains pending originals before accepting any new files',async()=>{
  for(const changes of [{selection:'c'.repeat(64)},{provider:'microobservatory'},{total:20},
    {files:[{...frames[0],sha256:'c'.repeat(64)}]},{files:[{...frames[0],bytes:101}]},
    {files:[{...frames[0],index:1}]},{files:[{...frames[1],index:0}]}]){
    const saved=initial(), started=[];
    let polls=0, drained=false;
    await assert.rejects(prefetchArchive({...defaults(saved),
      status:async()=>++polls===1?status([frames[0]]):{...status([frames[0],frames[1]]),...changes},
      download:async(query,name,signal)=>{
        started.push(query.get('frame'));
        try {await new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(signal.reason),{once:true}));}
        finally {await new Promise(resolve=>setImmediate(resolve));drained=true;}
      },
    }),/sequence changed/);
    assert.equal(drained,true);assert.deepEqual(started,['0']);assert.deepEqual(saved.files,{});
  }
});

test('a failed original cancels a concurrent status request or poll delay',async()=>{
  for(const step of ['pause','status']){
    const stalled=Promise.withResolvers(), saved=initial();
    let polls=0, cancelled=false;
    const wait=async signal=>{
      stalled.resolve();
      try {await new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(signal.reason),{once:true}));}
      finally {cancelled=true;}
    };
    await assert.rejects(prefetchArchive({...defaults(saved),
      status:async signal=>++polls===1?status([frames[0]]):wait(signal),
      pause:async(ms,signal)=>{if(step==='pause')await wait(signal);},
      download:async()=>{await stalled.promise;throw Error('corrupt input');},
    }),/corrupt input/);
    assert.equal(polls,step==='pause'?1:2);assert.equal(cancelled,true);assert.deepEqual(saved.files,{});
  }
});

test('a failed group of waiting frames preserves the last saved copy and can resume',async()=>{
  const saved=initial(),removed=[],offered=[],downloads=[],batch=frames.slice(0,4);
  const old={...source(batch[2]),file:'old',sha256:'c'.repeat(64)};
  saved.files[batch[2].path]=old;
  let savedCopy,writes=0;
  const options={...defaults(saved),status:async()=>({...status(batch,true),total:4}),
    download:async query=>{const index=Number(query.get('frame'));downloads.push(index);return source(batch[index]);},
    remove:async file=>removed.push(file.file),
    frameReady:(path,file)=>{assert.equal(savedCopy[path],file);offered.push(path);},
    checkpoint:async()=>{
      const snapshot={...saved.files};
      await new Promise(resolve=>setImmediate(resolve));
      assert.deepEqual(saved.files,snapshot);
      if(++writes===2){assert.equal(Object.keys(snapshot).length,4);throw Error('quota');}
      savedCopy=snapshot;
    },
  };
  await assert.rejects(prefetchArchive(options),/quota/);
  assert.deepEqual(offered,[batch[0].path]);
  assert.deepEqual(removed.sort(),['file-1','file-2','file-3']);
  assert.deepEqual(saved.files,savedCopy);
  assert.equal(saved.files[batch[2].path],old);
  offered.length=0;
  await prefetchArchive(options);
  assert.deepEqual(downloads,[0,1,2,3,1,2,3]);
  assert.deepEqual(offered.sort(),batch.map(frame=>frame.path));
  assert.equal(removed.at(-1),'old');
  assert.deepEqual(saved.files,savedCopy);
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
    vm.runInNewContext(code,{exports,require:name=>mocks[name]??archiveRegistry(name),Response,Headers,URL,process:{env:{EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED:changes.enabled===false?'false':'true'}}});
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

test('raw archive prefetch copies calibration frames at their role paths and measures none early',async()=>{
  const names=['SPECU3.2025-03-04T05-06-30.000.fits.fz','SPECU3.2025-03-04T01-00-00.000.fits.fz','SPECU3.2025-03-04T01-10-00.000.fits.fz','SPECU3.2025-03-04T01-20-00.000.fits.fz'];
  const raw=['science','bias','darks','flats'].map((folder,index)=>({index,path:`${folder}/${names[index]}`,bytes:100,sha256:digest,role:['science','bias','dark','flat'][index]}));
  const saved=initial(),requested=[],offered=[];
  await prefetchArchive({...defaults(saved),
    status:async()=>({version:1,provider:'eso',selection,state:'running',total:raw.length,files:raw,complete:true}),
    download:async(query,name)=>{requested.push([Number(query.get('frame')),name]);const frame=raw[Number(query.get('frame'))];return {key:'key',file:`file-${frame.index}`,name,size:frame.bytes,sha256:frame.sha256};},
    frameReady:path=>offered.push(path),
  });
  assert.deepEqual(requested,raw.map((frame,index)=>[index,names[index]]));
  assert.deepEqual(Object.keys(saved.files).sort(),raw.map(frame=>frame.path).sort());
  assert.deepEqual(offered,[],'Raw frames need their calibrations before measurement');
  //resumed copy reuses verified originals and calibrations
  await prefetchArchive({...defaults(saved),
    status:async()=>({version:1,provider:'eso',selection,state:'running',total:raw.length,files:raw,complete:true}),
    download:async()=>{throw Error('Verified originals should be reused');}});
  for(const [provider,path] of [['eso','arcs/'+names[1]],['lco','bias/elp0m414-sq31-20261112-0-e91.fits.fz'],['noirlab','darks/'+names[2]],['unknown','science/'+names[0]]]){
    await assert.rejects(prefetchArchive({...defaults(initial()),
      status:async()=>({version:1,provider,selection,state:'running',total:1,files:[{index:0,path,bytes:100,sha256:digest}],complete:true}),
      download:async()=>{throw Error('An invalid path must not be requested');}}),/Invalid archive/);
  }
});

test('the browser and worker archive registries agree',()=>{
  const script=`import json, sys
sys.path.insert(0, 'services/worker')
from app.archive_providers import PROVIDERS, ROLE_FOLDERS
print(json.dumps({'roles': ROLE_FOLDERS, 'providers': {key: {'kind': spec['kind'], 'name': spec['name'], 'ignore_case': spec['ignore_case'],
  'roles': list(spec['roles']), 'calibrated': spec['calibrated'], 'manifest': spec['manifest'], 'provenance': spec['provenance']}
  for key, spec in PROVIDERS.items()}}))`;
  const python=JSON.parse(execFileSync('python3',['-I','-c',script],{cwd:new URL('..',import.meta.url),encoding:'utf8'}));
  assert.deepEqual(python.roles,archiveProviders.ROLE_FOLDERS);
  assert.deepEqual(Object.keys(python.providers),Object.keys(archiveProviders.ARCHIVE_DIRECTORIES));
  for(const [provider,spec] of Object.entries(archiveProviders.ARCHIVE_DIRECTORIES)){
    const worker=python.providers[provider];
    assert.equal(spec.kind,worker.kind,provider);
    assert.equal(spec.name.source,`^${worker.name}$`,provider);
    assert.equal(spec.name.flags,worker.ignore_case?'i':'',provider);
    assert.deepEqual([...spec.roles],worker.roles,provider);
    assert.equal(spec.calibrated,worker.calibrated,provider);
    assert.equal(worker.manifest,`${provider}-source.json`);
    assert.equal(worker.provenance,`${provider}-provenance.json`);
  }
  assert.deepEqual([...archiveProviders.ARCHIVE_PROVIDERS],['microobservatory',...Object.keys(python.providers)]);
  for(const provider of archiveProviders.ARCHIVE_PROVIDERS){
    assert.ok(archiveProviders.ARCHIVE_SOURCE.test(archiveProviders.ARCHIVE_SOURCE_PREFIX[provider]+'WASP-18-2025-03-04.zip'));
    assert.equal(archiveProviders.archiveProviderOf(archiveProviders.ARCHIVE_SOURCE_PREFIX[provider]+'x.zip'),provider);
  }
});
