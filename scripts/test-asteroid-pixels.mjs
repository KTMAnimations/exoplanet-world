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
  api:async(path,method,body)=>{calls.push({path,method,body});if(path.includes('/tracks/')&&body?.action==='load'){packet.target.track=path.split('/')[3];job.result.tracks=[{id:packet.target.track,followup:{state:'ready'}}];}if(path==='jobs/job'&&body?.action==='load')delete packet.target.track;return job;},
  bootstrap:async()=>'/worker.js',claim:async()=>()=>{releases++;},claimPreview:async()=>()=>{releases++;},watch:fn=>{watch=fn;return()=>{};},
  worker:()=>{const w={postMessage(v){this.input=v;},terminate(){this.stopped=true;},reply(event,extra={}){this.onmessage({data:{id:this.input.id,event,...extra}});}};workers.push(w);return w;},...options
 });
 return{queue,calls,workers,states,updates,previews,get releases(){return releases;},busy:v=>watch?.(v)};
}
test('Load shows frames first and analyzes automatically only after they display',async()=>{
 const h=harness();await tick();assert.equal(h.calls.length,0);
 const running=h.queue.run('job');await tick();assert.equal(h.workers.length,1);
 await h.queue.run('job');assert.equal(h.workers.length,1);
 assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 assert.equal(h.workers[0].input.mode,'preview');
 h.workers[0].reply('frame',{frame:{index:0,png:'real-test-frame'}});
 h.workers[0].reply('preview-ready');await tick();
 assert.equal(h.states.at(-1).canSkip,true);assert.equal(h.releases,1);
 assert.equal(h.previews.at(-1).frames.length,1);
 assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 h.queue.framesReady('previous-packet');await tick();assert.equal(h.workers[0].input.mode,'preview');
 h.queue.framesReady('packet');await tick();assert.equal(h.workers[0].input.action,'analyze');
 h.workers[0].reply('result',{submission:{packet_sha256:'hash',result:{tracks:[]}}});await running;
 assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,1);
 assert.equal(h.states.find(s=>s.message==='Saving measured results…').canSkip,false);
 assert.equal(h.releases,2);assert.equal(h.workers[0].stopped,true);assert.equal(h.states.at(-1).busy,false);
 assert.equal(h.previews.at(-1).complete,true);
});
test('early image paint is remembered, but detection waits for every worker frame',async()=>{
 const h=harness();const running=h.queue.open('job');await tick();
 h.queue.framesReady('packet');await tick();assert.equal(h.workers[0].input.mode,'preview');
 h.workers[0].reply('preview-ready');await tick();assert.equal(h.workers[0].input.action,'analyze');
 h.queue.stop();await running;
});
test('skipping automatic analysis cancels the worker and never saves a partial negative',async()=>{
 const h=harness();const running=h.queue.open('job');await tick();
 h.workers[0].reply('preview-ready');h.queue.framesReady('packet');await tick();
 assert.equal(h.workers[0].input.action,'analyze');assert.equal(h.states.at(-1).canSkip,true);
 await h.queue.next('job');await running;await tick();
 h.workers[0].reply('result',{submission:{result:{tracks:[]}}});await tick();
 assert.equal(h.workers[0].stopped,true);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 assert.equal(h.calls.filter(c=>c.body?.action==='next').length,1);
 h.queue.stop();await tick();
});
test('automatic detection resumes when another analysis releases the device',async()=>{
 let occupied=true;
 const h=harness(false,{claim:async()=>occupied?null:()=>{}});const running=h.queue.open('job');await tick();
 h.workers[0].reply('preview-ready');h.queue.framesReady('packet');await tick();
 assert.equal(h.workers[0].input.mode,'preview');assert.equal(h.states.at(-1).canSkip,true);
 occupied=false;await new Promise(resolve=>setTimeout(resolve,1550));
 assert.equal(h.workers[0].input.action,'analyze');h.queue.stop();await running;
});
test('idle previews can close without analysis or saved results',async()=>{
 const h=harness();const running=h.queue.run('job');await tick();h.workers[0].reply('preview-ready');await tick();
 h.queue.dispose();await running;h.queue.framesReady('packet');await h.queue.open('job');
 assert.equal(h.workers.length,1);assert.equal(h.releases,1);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
});
test('next field stops the preview and records a viewed field without a negative result',async()=>{
 const h=harness();const running=h.queue.run('job');await tick();h.workers[0].reply('preview-ready');await tick();
 await h.queue.next('job');await running;await tick();
 assert.equal(h.calls.filter(c=>c.body?.action==='next').length,1);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 assert.equal(h.workers.length,2);assert.equal(h.workers[0].stopped,true);h.queue.dispose();await tick();
});
test('closing or foreground work terminates analysis without uploading partial results',async()=>{
 for(const foreground of [false,true]){
  const h=harness();const running=h.queue.run('job');await tick();h.workers[0].reply('preview-ready');await tick();h.queue.framesReady('packet');await tick();if(foreground)h.busy(true);else h.queue.stop();await running;
  assert.equal(h.workers[0].stopped,true);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);assert.equal(h.releases,2);
 }
});
test('failed device analysis retains field for retry and exposes the real error',async()=>{
 const h=harness();const running=h.queue.run('job');await tick();h.workers[0].reply('error',{message:'Source image checksum mismatch'});await running;
 assert.match(h.states.at(-1).error,/checksum/);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 const retry=h.queue.run('job');await tick();assert.equal(h.workers.length,2);h.queue.stop();await retry;
});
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
test('shared review opens saved images without starting a computation worker',async()=>{
 const states=[],updates=[];let downloads=0;
 const job={id:'job',state:'ready',shared:true,device_work:null,result:{tracks:[{id:'candidate',catalog_status:'unmatched'}]}};
 const queue=new AsteroidPixels(s=>states.push(s),j=>updates.push(j),{
  api:async()=>job,bootstrap:async()=>{downloads++;throw Error('Unexpected science download');},
  claim:async()=>{throw Error('Unexpected compute claim');},worker:()=>{throw Error('Unexpected worker');}
 });
 await queue.open('job');assert.equal(downloads,0);assert.equal(states.at(-1).error,undefined);assert.equal(updates.at(-1),job);
});
test('shared or completed follow-up does not repeat another device’s work',async()=>{
 for(const state of ['shared','ready']){
  const states=[];const job={id:'job',state:'ready',shared:true,device_work:null,result:{tracks:[{id:'candidate',followup:{state}}]}};
  const queue=new AsteroidPixels(s=>states.push(s),()=>{}, {api:async()=>job,bootstrap:async()=>{throw Error('Unexpected science download');}});
  await queue.run('job','candidate');assert.equal(states.at(-1).error,undefined);
 }
});

test('image previews run while heavy analysis is occupied, and automatic detection waits',async()=>{
 let attempted=0;
 const h=harness(false,{claim:async()=>{attempted++;return null;}});
 const running=h.queue.open('job');await tick();
 assert.equal(h.workers.length,1);assert.equal(attempted,0);
 h.busy(true);assert.equal(h.workers[0].stopped,undefined);
 h.workers[0].reply('frame',{frame:{index:0,png:'real-test-frame'}});
 h.workers[0].reply('preview-ready');await tick();
 assert.equal(h.states.at(-1).canSkip,true);assert.equal(h.releases,1);
 h.queue.framesReady('packet');await tick();
 assert.equal(attempted,1);assert.equal(h.states.at(-1).message,'Waiting for other local analysis…');
 assert.equal(h.workers[0].input.mode,'preview');assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 h.queue.stop();await running;assert.equal(h.workers[0].stopped,true);
});
test('another active preview queues safely and Stop cancels without a worker or result',async()=>{
 const h=harness(false,{claimPreview:async()=>null});
 const running=h.queue.open('job');await tick();
 assert.equal(h.states.at(-1).message,'Waiting for another image viewer…');assert.equal(h.workers.length,0);
 h.queue.dispose();await running;assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
});
test('history displays cached thumbnails without loading Python or claiming science',async()=>{
 const calls=[],states=[],previews=[];
 const packet={id:'past',rows:[{},{}],files:[],search:{date:'2024-03-04'},target:{kind:'survey',index:0}};
 const queue=new AsteroidPixels(s=>states.push(s),()=>{}, {
  api:async(path,method)=>{calls.push({path,method});return path.endsWith('/packet')?packet:path.includes('/previews/')?{index:Number(path.split('/').at(-1)),png:'real-cache-response'}:{id:'job',state:'failed',message:'This field reservation expired'};},
  claim:async()=>{throw Error('History claimed science');},claimPreview:async()=>{throw Error('History blocked on a lock');},bootstrap:async()=>{throw Error('History loaded Python');},preview:p=>previews.push(p),
  worker:()=>{throw Error('History started a worker');}
 });
 await queue.view('job','past');
 assert.equal(previews.at(-1).historical,true);assert.equal(previews.at(-1).frames.length,2);
 assert.ok(calls.every(c=>c.method==='GET'));assert.equal(states.at(-1).busy,false);assert.equal(states.at(-1).error,undefined);
});

const until = async condition => { for(let i=0;i<300;i++){ if(condition())return; await new Promise(r=>setTimeout(r,10)); } throw Error('Queue did not advance'); };
test('continuous search advances past empty and candidate fields without display callbacks or votes',async()=>{
 const calls=[],saved=[];let cursor=0;
 const record=()=>({id:'job',state:'ready',survey:{cursor},shared:true,result:{tracks:[...saved]},device_work:{id:'packet-'+cursor,rows:[{}],search:{date:'2024-03-04'},target:{kind:'survey',index:cursor}}});
 const h=harness(false,{api:async(path,method,body)=>{calls.push({path,body});if(path.endsWith('/result')){saved.push(...body.result.tracks);cursor++;}return record();}});
 const started=h.queue.open('job',true);
 for(let index=0;index<2;index++){
  await until(()=>h.workers.length===index+1);const w=h.workers[index];w.reply('preview-ready');
  await until(()=>w.input.action==='analyze');
  w.reply('result',{submission:{result:{tracks:index?[{id:'found',catalog_status:'unmatched'}]:[]}}});
 }
 await started;await until(()=>h.workers.length===3);
 assert.equal(saved.length,1);assert.equal(h.updates.at(-1).result.tracks[0].id,'found');
 assert.ok(calls.filter(c=>c.body?.action==='load').every(c=>c.body.discovery===true));
 assert.equal(calls.filter(c=>c.path.endsWith('/review')).length,0);
 assert.equal(h.states.at(-1).running,true);
 h.queue.stop();await tick();assert.equal(h.workers[2].stopped,true);
 assert.equal(calls.filter(c=>c.path.endsWith('/result')).length,2);assert.equal(h.states.at(-1).running,false);
});
test('continuous search waits for the shared pool and Stop prevents further allocation',async()=>{
 let loads=0;
 const h=harness(false,{idleWait:20,api:async(path,method,body)=>{if(body?.action==='load')loads++;return {id:'job',state:'failed',message:'All available fields are reserved or completed. Try again shortly.'};}});
 const running=h.queue.open('job',true);await until(()=>loads>=2);
 assert.equal(h.workers.length,0);assert.equal(h.states.at(-1).message,'Waiting for available fields…');
 h.queue.stop();await running;const final=loads;await new Promise(r=>setTimeout(r,50));assert.equal(loads,final);
});
test('continuous search preserves saved results and stops on an actual failure',async()=>{
 const h=harness(false,{api:async()=>({id:'job',state:'failed',message:'Image retrieval paused at the storage limit; existing evidence is retained'})});
 await h.queue.open('job',true);
 assert.match(h.states.at(-1).error,/storage limit/);assert.equal(h.states.at(-1).running,false);assert.equal(h.workers.length,0);
});

test('continuous Skip stays running and queued follow-up gets a turn between fields',async()=>{
 const h=harness();const first=h.queue.open('job',true);await until(()=>h.workers.length===1);
 h.workers[0].reply('preview-ready');await until(()=>h.workers[0].input.action==='analyze');
 await h.queue.next('job');await first;await until(()=>h.workers.length===2);
 assert.equal(h.states.at(-1).running,true);
 h.workers[1].reply('preview-ready');await until(()=>h.workers[1].input.action==='analyze');
 await h.queue.run('job','accepted');h.workers[1].reply('result',{submission:{result:{tracks:[]}}});
 await until(()=>h.workers.length===3);assert.equal(h.workers[2].input.mode,'analyze');
 h.workers[2].reply('result',{submission:{result:{tracks:[]}}});await until(()=>h.workers.length===4);
 assert.equal(h.workers[3].input.mode,'preview');h.queue.stop();await tick();
});
test('foreground interruption preserves continuous intent and retries without another click',async()=>{
 let occupied=false;
 const h=harness(false,{claim:async()=>occupied?null:()=>{}});const first=h.queue.open('job',true);
 await until(()=>h.workers.length===1);h.workers[0].reply('preview-ready');await until(()=>h.workers[0].input.action==='analyze');
 occupied=true;h.busy(true);await first;await until(()=>h.workers.length===2);
 assert.equal(h.workers[0].stopped,true);h.workers[1].reply('preview-ready');
 await until(()=>h.states.at(-1).message==='Waiting for other local analysis…');
 assert.equal(h.states.at(-1).running,true);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 occupied=false;await until(()=>h.workers[1].input.action==='analyze');h.queue.stop();await tick();
});

test('Stop during Skip cancellation cannot restart continuous allocation',async()=>{
 let release;const gate=new Promise(resolve=>release=resolve);let calls=0;
 const h=harness(false,{api:async()=>{calls++;await gate;return {id:'job',state:'ready',survey:{cursor:0}};}});
 const opening=h.queue.open('job',true);await tick();const skipping=h.queue.next('job');h.queue.stop();
 assert.equal(h.states.at(-1).busy,false);release();await opening;await skipping;await tick();
 assert.equal(calls,2);assert.equal(h.workers.length,0);assert.equal(h.states.at(-1).running,false);
});

test('revising an active follow-up resumes continuous field processing',async()=>{
 const h=harness();const started=h.queue.open('job',true);await until(()=>h.workers.length===1);
 h.workers[0].reply('preview-ready');await until(()=>h.workers[0].input.action==='analyze');
 await h.queue.run('job','accepted');h.workers[0].reply('result',{submission:{result:{tracks:[]}}});await started;
 await until(()=>h.workers.length===2);assert.equal(h.workers[1].input.mode,'analyze');
 h.queue.revise('job','accepted');await until(()=>h.workers.length===3);
 assert.equal(h.workers[1].stopped,true);assert.equal(h.workers[2].input.mode,'preview');
 assert.equal(h.states.at(-1).running,true);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,1);
 h.queue.stop();await tick();
});


test('visual browsing loads only thumbnails and waits for human judgement',async()=>{
 const calls=[];const h=harness(false,{bootstrap:async()=>{throw Error('Viewer loaded science');},api:async(path,method,body)=>{calls.push({path,method,body});return path.includes('/previews/')?{index:Number(path.split('/').at(-1)),png:'cached'}:{id:'job',state:'ready',device_work:{id:'packet',rows:[{},{}],search:{date:'2020-10-21'}}};}});
 await h.queue.browse('job');assert.equal(h.workers.length,0);assert.equal(h.previews.at(-1).frames.length,2);
 assert.equal(h.states.at(-1).busy,false);assert.ok(!calls.some(c=>/result|known|sources/.test(c.path)));
 assert.equal(calls.filter(c=>c.body?.action==='load').length,1);
});
