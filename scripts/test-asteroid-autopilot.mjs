import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from 'esbuild';
const load=async entry=>{const compiled=await build({entryPoints:[entry],bundle:true,write:false,format:'esm',platform:'browser'});return import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);};
const {AsteroidAutopilot,contributorKey}=await load('src/lib/asteroid-autopilot.ts');
const {automaticEndpoint,automaticBody}=await load('src/lib/asteroid-automatic.ts');
const tick=()=>new Promise(r=>setImmediate(r));
const packet=n=>({id:String(n).repeat(20).slice(0,20),sha256:'s',search:{date:'2024-03-04',ra:150+n,dec:3},target:{kind:'survey',index:n},rows:[],files:[],implementation_sha256:{}});

function harness({claims,replies,busy=false,lock=true}){
 const calls=[],workers=[],states=[];let watcher,releases=0,unlocked=0;
 const storage=new Map();
 const pilot=new AsteroidAutopilot(s=>states.push(s),()=>{},{
  api:async(path,method,body,signal)=>{calls.push({path,body});
   if(path.endsWith('/claim')){const next=claims.shift();if(!next){await new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(new DOMException('Stopped','AbortError')),{once:true}));}if(next instanceof Error)throw next;return next;}
   return {};},
  bootstrap:async()=>'/browser/asteroids-pixels-worker-0123456789abcdef.js',
  worker:()=>{const w={postMessage(v){this.input=v;const reply=replies.shift();if(reply)queueMicrotask(()=>this.onmessage({data:{id:v.id,...reply}}));},terminate(){this.stopped=true;}};workers.push(w);return w;},
  claim:async()=>()=>{releases++;},watch:fn=>{watcher=fn;fn(busy);return()=>{};},
  lock:async()=>lock?()=>{unlocked++;}:null,storage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)},
  wake:async()=>null,sleep:async()=>{await tick();},heartbeatMs:60_000,
 });
 return {pilot,calls,workers,states,busy:v=>watcher(v),get releases(){return releases;},get unlocked(){return unlocked;}};
}
const settle=async(n=30)=>{for(let i=0;i<n;i++)await tick();};

test('a browser keeps one stable contributor key',()=>{
 const storage=new Map(),s={getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)};
 const key=contributorKey(s);assert.match(key,/^browser-[a-f0-9]{16}$/);assert.equal(contributorKey(s),key);
});

test('fields advance continuously: result, field failure, and waiting without clicks',async()=>{
 const h=harness({claims:[{state:'preparing'},{state:'ready',packet:packet(1)},{state:'ready',packet:packet(2)},{state:'waiting',retry_after:300}],
  replies:[{event:'result',submission:{packet_sha256:'s',result:{tracks:[]}},timing:{analysis_seconds:3}},{event:'error',kind:'field',message:'Static-star registration failed',evidence:{x:1}}]});
 await h.pilot.start();await settle(60);
 const posts=h.calls.map(c=>c.path.replace(h.pilot.key,'K'));
 assert.deepEqual(posts.slice(0,5),['auto/K/claim','auto/K/claim','auto/K/fields/11111111111111111111/result','auto/K/claim','auto/K/fields/22222222222222222222/failure']);
 assert.equal(h.workers[0].input.mode,'auto');assert.equal(h.workers[0].input.prefix,`/api/asteroids/auto/${h.pilot.key}/fields/11111111111111111111`);
 assert.equal(h.calls[2].body.timing.analysis_seconds,3);assert.ok(h.calls[2].body.timing.seconds>=0);
 assert.deepEqual({kind:h.calls[4].body.kind,manifest:h.calls[4].body.field_manifest},{kind:'field',manifest:{x:1}});
 assert.equal(h.releases,2);assert.ok(h.workers.every(w=>w.stopped));
 await h.pilot.stop();assert.equal(h.calls.at(-1).path,`auto/${h.pilot.key}/release`);assert.equal(h.unlocked,1);assert.equal(h.states.at(-1).running,false);
});

test('a reduction interrupts the field and returns it without a failure',async()=>{
 const h=harness({claims:[{state:'ready',packet:packet(3)}],replies:[]});
 await h.pilot.start();await settle();assert.equal(h.workers.length,1);
 h.busy(true);await settle();
 assert.ok(h.workers[0].stopped);assert.ok(h.calls.some(c=>c.path.endsWith('/release')));assert.ok(!h.calls.some(c=>c.path.includes('/failure')));
 assert.equal(h.states.at(-1).message,'Paused for a reduction');
 await h.pilot.stop();
});

test('an outdated analysis stops and asks for a reload; a second tab does not start',async()=>{
 const {ApiResponseError}=await load('src/lib/api-response.ts');
 const h=harness({claims:[new ApiResponseError(409,'Update')],replies:[]});
 await h.pilot.start();await settle();
 assert.equal(h.states.at(-1).reload,true);assert.equal(h.states.at(-1).running,false);
 const other=harness({claims:[],replies:[],lock:false});await other.pilot.start();
 assert.equal(other.states.at(-1).message,'Running in another tab');assert.equal(other.calls.length,0);
});

test('routes forward only contributor endpoints and never trust client identity',()=>{
 const id='a'.repeat(20);
 assert.equal(automaticEndpoint(['claim'],'POST').suffix,'claim');
 assert.equal(automaticEndpoint(['claim'],'GET'),null);
 assert.equal(automaticEndpoint(['fields',id,'files','3'],'GET').stream,true);
 assert.equal(automaticEndpoint(['fields',id,'result'],'POST').limit,24*1024*1024);
 assert.equal(automaticEndpoint(['fields','../x','result'],'POST'),null);
 assert.equal(automaticEndpoint(['fields',id,'files','3','x'],'GET'),null);
 assert.deepEqual(automaticBody('claim',{runtime:'native',implementation_sha256:{'pixels.py':'b'.repeat(64)}},'browser'),{runtime:'browser'});
 assert.deepEqual(automaticBody('claim',{implementation_sha256:{'pixels.py':'b'.repeat(64)}},'native'),{runtime:'native',implementation_sha256:{'pixels.py':'b'.repeat(64)}});
 assert.deepEqual(automaticBody('claim',{implementation_sha256:{'../x':'b'.repeat(64)}},'native'),{runtime:'native'});
 assert.deepEqual(automaticBody('heartbeat',{owner:'x'},'native'),{});
});

test('a browser that cannot start its runtime returns fields and stops instead of failing them',async()=>{
 const fields=[1,2,3,4].map(n=>({state:'ready',packet:packet(n)}));
 const h=harness({claims:fields,replies:[1,2,3].map(()=>({event:'error',kind:'runtime',message:'pyodide.js failed to load'}))});
 await h.pilot.start();await settle(80);
 assert.ok(!h.calls.some(c=>c.path.includes('/failure')));
 assert.equal(h.calls.filter(c=>c.path.endsWith('/claim')).length,3);
 assert.ok(h.calls.filter(c=>c.path.endsWith('/release')).length>=3);
 assert.equal(h.states.at(-1).running,false);assert.match(h.states.at(-1).error,/could not start/);
});
