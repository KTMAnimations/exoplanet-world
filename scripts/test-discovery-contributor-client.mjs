import test from 'node:test';
import assert from 'node:assert/strict';
import {BrowserContributor} from '../src/lib/discovery-contributor.ts';

const protocol='a'.repeat(64);
const assignment={id:'12121212-1212-1212-1212-121212121212',attempt:'34343434-3434-3434-3434-343434343434',input_sha256:'b'.repeat(64),input_bytes:100,protocol};
const status=(task=null)=>({state:task?'working':'waiting',submitted:0,assignment:task,poll_seconds:10});
const response=value=>new Response(JSON.stringify(value),{headers:{'Content-Type':'application/json'}});
const flush=()=>new Promise(resolve=>setImmediate(resolve));

function environment(t, onPoll, onResults=()=>response({accepted:true})) {
  const timers=new Map();let next=0;
  class FakeWorker {
    static instances=[];
    constructor(){this.messages=[];this.terminated=false;FakeWorker.instances.push(this);}
    postMessage(message){this.messages.push(message);if(message.action==='initialize')queueMicrotask(()=>{if(!this.terminated)this.onmessage?.({data:{event:'ready',protocol}});});}
    terminate(){this.terminated=true;}
    emit(data){this.onmessage?.({data});}
  }
  const old={fetch:globalThis.fetch,Worker:globalThis.Worker,setTimeout:globalThis.setTimeout,clearTimeout:globalThis.clearTimeout};
  globalThis.Worker=FakeWorker;
  globalThis.setTimeout=(callback,delay)=>{const id=++next;timers.set(id,{callback,delay});return id;};
  globalThis.clearTimeout=id=>timers.delete(id);
  globalThis.fetch=async(url,options={})=>{
    if(url==='/browser/discovery-bootstrap.json')return response({worker:'/browser/discovery-worker-'+ 'c'.repeat(16)+'.js'});
    if(url.endsWith('/status'))return response(status());
    if(url.endsWith('/poll'))return onPoll(JSON.parse(options.body));
    if(url.includes('/results/'))return onResults(JSON.parse(options.body));
    throw Error('Unexpected request '+url);
  };
  const restore=()=>Object.assign(globalThis,old);
  return {restore,workers:FakeWorker.instances,timers,runNext:()=>{const item=timers.entries().next().value;assert.ok(item,'Expected a scheduled retry');timers.delete(item[0]);item[1].callback();return item[1].delay;}};
}

test('pause and restart during a pending heartbeat cannot strand the new contribution',async t=>{
  let release, heartbeats=0;
  const env=environment(t,body=>{
    if(body.action!=='heartbeat')return response(status());
    if(++heartbeats===1)return new Promise(resolve=>{release=resolve;});
    return response(status());
  });
  const states=[],client=new BrowserContributor(state=>states.push(state));
  t.after(()=>{client.dispose();env.restore();});
  await client.start();await flush();assert.equal(heartbeats,1);
  client.pause();await client.start();await flush();
  env.runNext();await flush(); // The old request is still pending.
  release(response(status()));await flush();
  assert.equal(env.runNext(),0);
  await flush();assert.equal(heartbeats,2);
  assert.equal(states.at(-1).phase,'waiting');
});

test('a failed input download retries automatically and keeps the initialized interpreter',async t=>{
  const env=environment(t,()=>response(status(assignment)));
  const states=[],client=new BrowserContributor(state=>states.push(state));
  t.after(()=>{client.dispose();env.restore();});
  await client.start();await flush();
  const worker=env.workers[0];assert.equal(worker.messages.filter(m=>m.action==='search').length,1);
  worker.emit({event:'error',retryable:true});
  assert.equal(states.at(-1).phase,'reconnecting');
  assert.equal(worker.terminated,false);
  assert.equal(env.runNext(),5000);await flush();
  assert.equal(env.workers.length,1);
  assert.equal(worker.messages.filter(m=>m.action==='search').length,2);
  assert.equal(states.at(-1).phase,'working');
});

test('an obsolete status response cannot overwrite the replacement component',async t=>{
  let release;
  const old=globalThis.fetch;
  globalThis.fetch=()=>new Promise(resolve=>{release=resolve;});
  t.after(()=>{globalThis.fetch=old;});
  const states=[],client=new BrowserContributor(state=>states.push(state));
  const pending=client.status();client.dispose();
  release(response({...status(),submitted:99}));await pending;
  assert.equal(states.length,0);
});


test('a blocked result upload still heartbeats and observes a shared pause',async t=>{
  let paused=false,heartbeats=0;
  const env=environment(t,body=>{
    if(body.action==='heartbeat')heartbeats++;
    return response(paused?{...status(),state:'survey-paused'}:status(assignment));
  },()=>new Response(JSON.stringify({error:'Unavailable'}),{status:503}));
  const states=[],client=new BrowserContributor(state=>states.push(state));
  t.after(()=>{client.dispose();env.restore();});
  await client.start();await flush();assert.equal(heartbeats,1);
  paused=true;
  env.workers[0].emit({event:'result',result:{trace:[{period:1,duration:.1,transit_time:1600,power:8}]}});
  await flush();
  assert.equal(heartbeats,2);
  assert.equal(states.at(-1).phase,'survey-paused');
  assert.equal(env.workers[0].terminated,true);
});
