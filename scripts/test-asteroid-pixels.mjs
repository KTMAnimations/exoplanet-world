import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from 'esbuild';
const compiled=await build({entryPoints:['src/lib/asteroid-pixels.ts'],bundle:true,write:false,format:'esm',platform:'browser'});
const {AsteroidPixels}=await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);
const tick=()=>new Promise(r=>setImmediate(r));
function harness(followup=false){
 const calls=[],workers=[],states=[],updates=[],previews=[];let releases=0,watch;
 const packet={id:'packet',rows:[{obs_id:'a'}],search:{date:'2024-03-04',ra:150,dec:3},target:{kind:followup?'followup':'survey',...(followup?{track:'track'}:{})}};
 const job={id:'job',state:'ready',device_work:packet,result:{tracks:followup?[{id:'track',followup:{state:'ready'}}]:[]}};
 const queue=new AsteroidPixels(s=>states.push(s),j=>updates.push(j),{
  preview:p=>previews.push(p),
  api:async(path,method,body)=>{calls.push({path,method,body});if(path.includes('/tracks/')&&body?.action==='load'){packet.target.track=path.split('/')[3];job.result.tracks=[{id:packet.target.track,followup:{state:'ready'}}];}return job;},
  bootstrap:async()=>'/worker.js',claim:async()=>()=>{releases++;},watch:fn=>{watch=fn;return()=>{};},
  worker:()=>{const w={postMessage(v){this.input=v;},terminate(){this.stopped=true;},reply(event,extra={}){this.onmessage({data:{id:'packet',event,...extra}});}};workers.push(w);return w;}
 });
 return{queue,calls,workers,states,updates,previews,get releases(){return releases;},busy:v=>watch(v)};
}
test('no analysis until requested; only completed device output is uploaded once',async()=>{
 const h=harness();await tick();assert.equal(h.calls.length,0);
 const running=h.queue.run('job');await tick();assert.equal(h.workers.length,1);
 await h.queue.run('job');assert.equal(h.workers.length,1);
 assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 assert.equal(h.workers[0].input.mode,'preview');
 h.workers[0].reply('frame',{frame:{index:0,png:'real-test-frame'}});
 h.workers[0].reply('preview-ready');await tick();
 assert.equal(h.states.at(-1).previewReady,true);assert.equal(h.releases,1);
 assert.equal(h.previews.at(-1).frames.length,1);
 assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);
 h.queue.analyze();await tick();assert.equal(h.workers[0].input.action,'analyze');
 h.workers[0].reply('result',{submission:{packet_sha256:'hash',result:{tracks:[]}}});await running;
 assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,1);
 assert.equal(h.releases,2);assert.equal(h.workers[0].stopped,true);assert.equal(h.states.at(-1).busy,false);
 assert.equal(h.previews.at(-1).complete,true);
});
test('idle previews can close without analysis or saved results',async()=>{
 const h=harness();const running=h.queue.run('job');await tick();h.workers[0].reply('preview-ready');await tick();
 h.queue.dispose();await running;h.queue.analyze();await h.queue.open('job');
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
  const h=harness();const running=h.queue.run('job');await tick();if(foreground)h.busy(true);else h.queue.stop();await running;
  assert.equal(h.workers[0].stopped,true);assert.equal(h.calls.filter(c=>c.path.endsWith('/result')).length,0);assert.equal(h.releases,1);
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
