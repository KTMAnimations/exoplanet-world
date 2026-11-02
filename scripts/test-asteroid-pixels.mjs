import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from 'esbuild';
const compiled=await build({entryPoints:['src/lib/asteroid-pixels.ts'],bundle:true,write:false,format:'esm',platform:'browser'});
const {AsteroidPixels}=await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);
const tick=()=>new Promise(r=>setImmediate(r));
function harness(followup=false,options={}){
 const calls=[],workers=[],states=[],updates=[],previews=[];let releases=0,watch;
 const packet={id:'packet',rows:[{obs_id:'a'}],search:{date:'2024-03-04',ra:150,dec:3},target:{kind:followup?'followup':'survey',...(followup?{track:'track'}:{})}};
 const job={id:'job',state:'ready',survey:{cursor:0},device_work:packet,result:{tracks:followup?[{id:'track',followup:{state:'ready'}}]:[]}};
 const queue=new AsteroidPixels(s=>states.push(s),j=>updates.push(j),{
  preview:p=>previews.push(p),
  api:async(path,method,body)=>{calls.push({path,method,body});if(path.endsWith('/packet'))return packet;if(path.includes('/tracks/')&&body?.action==='load'){packet.target.track=path.split('/')[3];job.result.tracks=[{id:packet.target.track,followup:{state:'ready'}}];}if(path==='jobs/job'&&body?.action==='load')delete packet.target.track;return job;},
  bytes:async()=>new Uint16Array([1,2,3,4]).buffer,bootstrap:async()=>'/worker.js',claim:async()=>()=>{releases++;},watch:fn=>{watch=fn;return()=>{};},
  worker:()=>{const w={postMessage(v){this.input=v;},terminate(){this.stopped=true;},reply(event,extra={}){this.onmessage({data:{id:this.input.id,event,...extra}});}};workers.push(w);return w;},...options
 });
 return{queue,calls,workers,states,updates,previews,get releases(){return releases;},busy:v=>watch?.(v)};
}
test('revising the accepted track cancels only its additional-night calculation',async()=>{
 const h=harness(true);const running=h.queue.run('job','track');await tick();
 h.queue.revise('job','different');assert.equal(h.workers[0].stopped,undefined);
 h.queue.revise('job','track');await running;assert.equal(h.workers[0].stopped,true);
 assert.equal(h.calls[0].path,'jobs/job/tracks/track/followup');
});
test('another accepted track queues once and a revision removes it before any work starts',async()=>{
 const h=harness(true);const running=h.queue.run('job','track');await tick();
 await h.queue.run('job','next');await h.queue.run('job','next');assert.equal(h.workers.length,1);
 h.queue.revise('job','next');h.workers[0].reply('result',{submission:{result:{tracks:[]}}});await running;await tick();
 assert.equal(h.workers.length,1);assert.equal(h.calls.filter(c=>c.path.includes('/tracks/next/')).length,0);
});
test('accepted tracks run serially after the current device calculation',async()=>{
 const h=harness(true);const first=h.queue.run('job','track');await tick();await h.queue.run('job','next');
 h.workers[0].reply('result',{submission:{result:{tracks:[]}}});await first;await tick();
 assert.equal(h.workers.length,2);assert.equal(h.calls.filter(c=>c.path==='jobs/job/tracks/next/followup').length,1);
 h.workers[1].reply('result',{submission:{result:{tracks:[]}}});await tick();
 assert.equal(h.releases,2);assert.equal(h.states.at(-1).busy,false);
});
test('shared or completed follow-up does not repeat another device’s work',async()=>{
 for(const state of ['shared','ready']){
  const states=[];const job={id:'job',state:'ready',shared:true,device_work:null,result:{tracks:[{id:'candidate',followup:{state}}]}};
  const queue=new AsteroidPixels(s=>states.push(s),()=>{}, {api:async()=>job,bootstrap:async()=>{throw Error('Unexpected science download');}});
  await queue.run('job','candidate');assert.equal(states.at(-1).error,undefined);
 }
});

test('history displays cached thumbnails without loading Python or claiming science',async()=>{
 const calls=[],states=[],previews=[];
 const packet={id:'past',rows:[{},{}],files:[],search:{date:'2024-03-04'},target:{kind:'survey',index:0}};
 const queue=new AsteroidPixels(s=>states.push(s),()=>{}, {
  api:async(path,method)=>{calls.push({path,method});return path.endsWith('/packet')?packet:path.includes('/previews/')?{index:Number(path.split('/').at(-1)),width:2}:{id:'job',state:'failed',message:'This field reservation expired'};},
  bytes:async path=>{calls.push({path,method:'GET'});return new Uint16Array([1,2,3,4]).buffer;},
  claim:async()=>{throw Error('History claimed science');},claimPreview:async()=>{throw Error('History blocked on a lock');},bootstrap:async()=>{throw Error('History loaded Python');},preview:p=>previews.push(p),
  worker:()=>{throw Error('History started a worker');}
 });
 await queue.view('job','past');
 assert.equal(previews.at(-1).historical,true);assert.equal(previews.at(-1).frames.length,2);
 assert.deepEqual([...previews.at(-1).frames[0].values],[1,2,3,4]);assert.ok(calls.some(c=>c.path==='jobs/job/device/past/previews/0/pixels'));
 assert.ok(calls.every(c=>c.method==='GET'||c.path.endsWith('/run')));assert.equal(states.at(-1).busy,false);assert.equal(states.at(-1).error,undefined);
});

test('visual browsing loads only thumbnails and waits for human judgement',async()=>{
 const calls=[];const h=harness(false,{bootstrap:async()=>{throw Error('Viewer loaded science');},api:async(path,method,body)=>{calls.push({path,method,body});return path.includes('/previews/')?{index:Number(path.split('/').at(-1)),width:2}:{id:'job',state:'ready',device_work:{id:'packet',rows:[{},{}],search:{date:'2020-10-21'}}};}});
 await h.queue.browse('job');assert.equal(h.workers.length,0);assert.equal(h.previews.at(-1).frames.length,2);
 assert.equal(h.states.at(-1).busy,false);assert.ok(!calls.some(c=>/result|known|sources/.test(c.path)));
 assert.equal(calls.filter(c=>c.body?.action==='load').length,1);
});

test('unmarked fields cannot start the retired automatic pipeline',async()=>{
 const h=harness();await h.queue.run('job');assert.equal(h.workers.length,0);assert.equal(h.calls.length,0);assert.match(h.states.at(-1).error,/Mark an object/);
});
test('a saved human flag measures only after claiming science and saves its own result',async()=>{
 const h=harness();const flag={id:'flag',job_id:'job',packet_id:'packet',marks:[{index:0,x:.4,y:.5},{index:3,x:.6,y:.5}]};
 const pending=h.queue.analyzeFinding(flag);await tick();assert.equal(h.workers[0].input.mode,'flag');
 h.workers[0].reply('result',{submission:{packet_sha256:'hash',result:{track:null}}});await pending;
 assert.equal(h.calls.filter(c=>c.path==='jobs/job/device/packet/flags/flag/result').length,1);
 assert.equal(h.calls.filter(c=>c.body?.action==='load'||c.body?.action==='next').length,0);
 assert.equal(h.releases,1);assert.equal(h.states.at(-1).error,undefined);
});
test('foreground work stops a flagged calculation without saving a partial result',async()=>{
 const h=harness();const pending=h.queue.analyzeFinding({id:'flag',job_id:'job',packet_id:'packet'});await tick();h.busy(true);await pending;
 assert.equal(h.workers[0].stopped,true);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);assert.match(h.states.at(-1).message,/flag is saved/);
});

test('preliminary checks keep empty and positive fields open without voting or advancing',async()=>{
 for(const tracks of [[],[{id:'1',marks:[{index:0,x:.4,y:.5}]}]]) {
  const h=harness(false,{api:async(path,method,body)=>{h.calls.push({path,method,body});if(path.endsWith('/packet'))return {id:'packet',target:{kind:'survey'},rows:[{}]};if(path.endsWith('/result'))return {state:'ready',tracks};return {state:'not_checked',tracks:[]};}});
  const pending=h.queue.preliminary('job','packet');await tick();assert.equal(h.workers[0].input.mode,'preliminary');
  h.workers[0].reply('result',{submission:{tracks}});const result=await pending;assert.deepEqual(result.tracks,tracks);
  assert.ok(h.calls.every(c=>!c.body?.action && !c.path.includes('/review') && !c.path.endsWith('/flags')));assert.equal(h.releases,1);
 }
});

test('motion check names what it waits for, numbers each stage and shows elapsed time',async()=>{
 let free=false;
 const h=harness(false,{claim:async()=>free?()=>{}:null,blocker:()=>'a reduction',api:async(path)=>path.endsWith('/packet')?{id:'packet',target:{kind:'survey'},rows:[{}]}:path.endsWith('/result')?{state:'ready',tracks:[]}:{state:'not_checked',tracks:[]}});
 const pending=h.queue.preliminary('job','packet');await tick();await tick();
 assert.match(h.states.at(-1).message,/^Waiting for a reduction on this device to finish\..* · 0:00$/);
 free=true;await new Promise(r=>setTimeout(r,600));await tick();
 for(const [message,expected] of [['Loading analysis tools…','Step 1 of 4 · Loading analysis tools…'],['Preparing analysis 2 / 16','Step 2 of 4 · Preparing analysis 2 / 16'],['Measuring exposure 3 / 8 · on this device','Step 3 of 4 · Measuring exposure 3 / 8'],['Checking stationary stars and linking motion · on this device','Step 4 of 4 · Checking stationary stars and linking motion']]) {
  h.workers[0].reply('progress',{message});assert.equal(h.states.at(-1).message,`${expected} · 0:00`);
 }
 h.workers[0].reply('result',{submission:{tracks:[]}});await pending;assert.equal(h.states.at(-1).busy,false);
});
test('a motion check shows progress before its saved result arrives',async()=>{
 let answer;const h=harness(false,{api:path=>path.endsWith('/preliminary')?new Promise(resolve=>{answer=resolve;}):Promise.resolve({})});
 const pending=h.queue.preliminary('job','packet');
 assert.equal(h.states.at(-1).busy,true);assert.match(h.states.at(-1).message,/^Starting · 0:00$/);
 await tick();answer({state:'ready',tracks:[]});assert.deepEqual(await pending,{state:'ready',tracks:[]});assert.equal(h.states.at(-1).busy,false);
});
test('checking another field replaces a running check without hiding its progress',async()=>{
 const h=harness(false,{api:async(path)=>path.endsWith('/packet')?{id:path.split('/')[3],target:{kind:'survey'},rows:[{}]}:path.endsWith('/result')?{state:'ready',tracks:[]}:{state:'not_checked',tracks:[]}});
 const first=h.queue.preliminary('job','first');await tick();await tick();assert.equal(h.workers[0].input.id,'first');
 const count=h.states.length;const second=h.queue.preliminary('job','second');
 assert.equal(await first,null);await tick();await tick();
 assert.equal(h.workers[0].stopped,true);assert.equal(h.workers[1].input.id,'second');
 assert.ok(h.states.slice(count).every(state=>state.busy),'progress disappeared between checks');
 h.workers[1].reply('result',{submission:{tracks:[]}});assert.equal((await second).state,'ready');assert.equal(h.states.at(-1).busy,false);
});
test('a motion check stopped for a reduction says why instead of disappearing',async()=>{
 const h=harness(false,{api:async(path)=>path.endsWith('/packet')?{id:'packet',target:{kind:'survey'},rows:[{}]}:{state:'not_checked',tracks:[]}});
 const pending=h.queue.preliminary('job','packet');await tick();await tick();h.busy(true);await pending;
 assert.equal(h.states.at(-1).error,'Paused for a reduction on this device. ');
});
test('Next from a saved run only returns the viewed current packet to the pool',async()=>{
 for(const viewedPacket of ['packet','historical']) {
  const h=harness();await h.queue.next('job',viewedPacket);await tick();
  assert.equal(h.calls.filter(c=>c.body?.action==='next').length,viewedPacket==='packet'?1:0);
  assert.equal(h.calls.filter(c=>c.body?.action==='load').length,1);
 }
});
