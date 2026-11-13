import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { MoonsContributor, automaticMoonsCapacity } from '../src/lib/moons-contributor.ts';
import { moonWorkText, moonTimingText, moonActivityText, moonProgressPercent } from '../src/lib/moons-progress.ts';

test('elapsed time and quiet periods never imply completed work or an invented percentage', () => {
  const task={message:'Fitting planet orbit',progress:null,evaluations:320,startedAt:1000,updatedAt:61000};
  assert.equal(moonWorkText(task),'320 model evaluations');
  assert.equal(moonTimingText(task,81000),'1m 20s elapsed · last update 20s ago');
  assert.doesNotMatch(moonActivityText(task,81000), /%|stalled|remaining/i);
  assert.equal(moonTimingText(task,62000),'1m 1s elapsed');
  assert.equal(moonWorkText({progress:25,count:{completed:2048,total:8192,unit:'configurations'}}),'2,048 / 8,192 configurations · 25%');
  assert.equal(moonWorkText({download:{received:1048576,total:0},progress:null}),'1.0 MiB');
  assert.equal(moonTimingText({},81000),'');
});

test('the Exomoons pop-out receives each parallel task and its own measured progress', () => {
  const state={wanted:true,phase:'working',message:'2 tasks running',tasks:[
    {id:'a',target:'First planet',message:'Fitting orbit',progress:null},
    {id:'b',target:'Second planet',message:'Testing orbits',progress:42},
  ]};
  const exports={};let shown;
  const source=ts.transpileModule(readFileSync(new URL('../src/components/moons-workspace.tsx',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022},
  }).outputText;
  vm.runInNewContext(source,{exports,require:name=>name==='react'?{useSyncExternalStore:()=>state}
    :name==='./use-progress-clock'?{useProgressClock:()=>81000}
    :name==='@/lib/moons-progress'?{moonWorkText,moonTimingText,moonActivityText,moonProgressPercent}
    :name==='./keep-running'?{useKeepRunningTasks:tasks=>{shown=JSON.parse(JSON.stringify(tasks));}}
    :name.endsWith('.css')?{default:{}}
    :name==='react/jsx-runtime'?{jsxs:()=>null,jsx:()=>null}: {}});
  exports.MoonsActivity();
  assert.deepEqual(shown.map(task=>[task.id,task.title,task.percent]),[
    ['exomoon:a','Exomoons · First planet',null],['exomoon:b','Exomoons · Second planet',42],
  ]);
  state.tasks.shift();state.tasks[0].progress=60;exports.MoonsActivity();
  assert.equal(shown.length,1);assert.equal(shown[0].id,'exomoon:b');assert.equal(shown[0].percent,60);
  state.wanted=false;state.phase='idle';exports.MoonsActivity();assert.deepEqual(shown,[]);
});

test('automatic browser admission includes orbital fits and multi-campaign inputs within the runtime heap', () => {
  const gib = 1024 ** 3;
  const desktop = automaticMoonsCapacity(8);
  assert.equal(desktop.joint_fits, true);
  assert.equal(desktop.memory_bytes, 2 * gib);
  assert.ok(desktop.input_bytes >= 6 * 16 * 1024 ** 2, 'six-campaign joint jobs must not be excluded by the old 64 MiB input cap');
  assert.equal(automaticMoonsCapacity(64).memory_bytes, desktop.memory_bytes, 'physical RAM cannot enlarge this Pyodide heap');
  assert.equal(automaticMoonsCapacity(2).memory_bytes, gib);
  assert.equal(automaticMoonsCapacity(.5).memory_bytes, 256 * 1024 ** 2);
  for (const value of [undefined, NaN, -1, Infinity]) assert.equal(automaticMoonsCapacity(value).memory_bytes, gib);
});

test('progress tracks the current measured stage, clears unknown totals and retains accepted result links', async t => {
  const old = new Map();
  const replace = (name, value) => { old.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { value, configurable: true, writable: true }); };
  const timers = new Map(), instances = []; let serial = 0, worker;
  let clock=100000;
  replace('Date',class extends Date { static now(){return clock;} });
  const completed = { id: 'a'.repeat(64), target: 'b'.repeat(64), name: 'Test b', stage: 'measure', completed_at: 1, sector: 1, outcome: 'measurements' };
  const assignment = { id: completed.id, attempt: crypto.randomUUID(), input_bytes: 1024, checkpoint: null,
    specification: { target: completed.target, stage: 'measure', configuration: { target: { name: completed.name } } } };
  let accepted = false, reset = false, advertised;
  replace('window', { addEventListener() {} });
  replace('navigator', { deviceMemory: 8 });
  replace('localStorage', { getItem() { return JSON.stringify({ memory_bytes: 512 * 1024 ** 2, joint_fits: false }); } });
  replace('BroadcastChannel', undefined); replace('setInterval', () => 1);
  replace('setTimeout', (callback, delay) => { const id = ++serial; timers.set(id, { callback, delay }); return id; });
  replace('clearTimeout', id => timers.delete(id));
  replace('Worker', class {
    constructor() { instances.push(this); }
    postMessage() {}
    terminate() {}
    emit(data) { this.onmessage({ data }); }
  });
  replace('fetch', async (url, options = {}) => {
    let value;
    if (url.endsWith('/poll') && JSON.parse(options.body).action === 'start') advertised = JSON.parse(options.body).capacity;
    if (url.includes('bootstrap')) value = { worker: `/browser/moons-worker-${'a'.repeat(16)}.js` };
    else if (url.endsWith('/results')) { accepted = true; value = { accepted: true }; }
    else value = { peer: { submitted: Number(accepted), current_submitted: Number(accepted && !reset) }, recent: accepted && !reset ? [completed] : [], previous: reset ? [completed] : [], assignment: !accepted && JSON.parse(options.body ?? '{}').action !== 'pause' ? assignment : null };
    return Response.json(value);
  });
  const client = new MoonsContributor();
  t.after(async () => { await client.pause(); for (const [name, descriptor] of old) { if (descriptor) Object.defineProperty(globalThis, name, descriptor); else delete globalThis[name]; } });
  const tick = async () => { const [id, timer] = timers.entries().next().value; timers.delete(id); timer.callback(); await new Promise(resolve => setImmediate(resolve)); };
  await client.start(); worker = instances[0]; worker.emit({ event: 'ready', science: 'c'.repeat(64) }); await tick();
  assert.deepEqual(advertised, automaticMoonsCapacity(8), 'legacy settings cannot keep the heavier search disabled');
  worker.emit({ event: 'download', file: 1, files: 2, received: 25, total: 100 });
  assert.equal(client.snapshot().progress, 25);
  assert.equal(client.snapshot().message, 'Downloading light curve 1/2');
  clock+=1000;
  worker.emit({event:'progress',stage:'planet-fit',message:'Fitting planet orbit',evaluations:32,progress:null});
  const firstUpdate=client.snapshot().updatedAt;
  assert.equal(client.snapshot().evaluations,32);assert.equal(client.snapshot().progress,null);
  clock+=20000;
  worker.emit({event:'progress',stage:'planet-fit',message:'Fitting planet orbit',evaluations:32,progress:null});
  assert.equal(client.snapshot().updatedAt,firstUpdate,'duplicate status must not masquerade as progress');
  await client.status();assert.equal(client.snapshot().updatedAt,firstUpdate,'server heartbeat must not reset scientific update age');
  worker.emit({event:'progress',stage:'planet-fit',message:'Fitting planet orbit',evaluations:64,progress:null});
  assert.equal(client.snapshot().updatedAt,clock);
  worker.emit({ event: 'progress', stage: 'measure-1', message: 'Measuring transits · pass 1/2', progress: 100, completed: 8, total: 8, unit: 'transits' });
  assert.equal(client.snapshot().count.completed, 8);
  assert.equal(client.snapshot().evaluations,null,'a new stage must clear the previous stage’s model count');
  worker.emit({ event: 'progress', stage: 'shape', message: 'Refining transit shape', progress: null });
  assert.equal(client.snapshot().progress, null); assert.equal(client.snapshot().count, null);
  worker.emit({ event: 'progress', stage: 'measure-2', message: 'Refining transits · pass 2/2', progress: 25, completed: 2, total: 8, unit: 'transits' });
  assert.equal(client.snapshot().progress, 25);
  worker.emit({ event: 'error', message: 'Archive temporarily unavailable', retryable: true });
  await new Promise(resolve => setImmediate(resolve));
  await tick();
  assert.equal(instances.length, 1, 'a retryable download failure must reuse the loaded scientific runtime');
  assert.equal(client.snapshot().target, completed.name);
  worker.emit({ event: 'result', result: { state: 'complete' } });
  assert.equal(client.snapshot().phase, 'publishing'); assert.equal(client.snapshot().progress, null); assert.equal(client.snapshot().count, null);
  await tick();
  assert.equal(client.snapshot().submitted, 1); assert.deepEqual(client.snapshot().recent, [completed]);
  assert.equal(client.snapshot().currentSubmitted, 1);
  assert.equal(client.snapshot().progress, null); assert.equal(client.snapshot().targetId, null);
  reset = true; await client.status();
  assert.equal(client.snapshot().currentSubmitted, 0, 'a reset must lower the visible current counter');
  assert.equal(client.snapshot().submitted, 1, 'lifetime credit survives the reset');
  assert.deepEqual(client.snapshot().recent, []);
  assert.deepEqual(client.snapshot().previous, [completed]);
});

test('pausing during a pending browser lock releases the late grant', async t => {
  const old = new Map();
  const replace = (name, value) => { old.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { value, configurable: true, writable: true }); };
  let grant, released = false;
  replace('window', { addEventListener() {} }); replace('localStorage', { getItem() { return null; } });
  replace('navigator', { locks: { request(_name, _options, callback) {
    return new Promise(resolve => { grant = async () => { await callback({}); released = true; resolve(); }; });
  } } });
  replace('fetch', async () => { throw new Error('A paused attempt must not start loading science'); });
  const client = new MoonsContributor();
  t.after(async () => { await client.pause(); for (const [name, descriptor] of old) { if (descriptor) Object.defineProperty(globalThis, name, descriptor); else delete globalThis[name]; } });
  const starting = client.start();
  assert.equal(typeof grant, 'function');
  await client.pause();
  const granting = grant();
  await starting; await granting;
  assert.equal(released, true, 'no abandoned Web Lock may block the next contribution');
  assert.equal(client.snapshot().wanted, false);
  assert.equal(client.snapshot().phase, 'idle');
});

test('parallel browser slots share ordered leases and preserve the other fit when one input is rejected', async t => {
  const old = new Map(), timers = new Map(), workers = [], polls = [], writes = [];
  let serial = 0, cursor = 0, finishUpload;
  const replace = (name, value) => { old.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { value, configurable: true, writable: true }); };
  replace('window', { addEventListener() {} }); replace('navigator', { deviceMemory: 8, hardwareConcurrency: 8 });
  replace('BroadcastChannel', undefined); replace('setInterval', () => 1);
  replace('setTimeout', (callback, delay) => { const id = ++serial; timers.set(id, {callback,delay}); return id; });
  replace('clearTimeout', id => timers.delete(id));
  replace('Worker', class {
    messages = []; stopped = false;
    constructor() { workers.push(this); }
    postMessage(value) { this.messages.push(value); }
    terminate() { this.stopped = true; }
    emit(data) { this.onmessage({data}); }
  });
  const jobs = ['a','b','c'].map((letter, index) => ({id:letter.repeat(64),attempt:crypto.randomUUID(),checkpoint:null,
    specification:{target:letter.repeat(64),stage:'measure',configuration:{target:{name:`Planet ${index}`}}}}));
  replace('fetch', async (url, options = {}) => {
    const body = JSON.parse(options.body ?? '{}'); writes.push({url,body});
    if (url.includes('bootstrap')) return Response.json({worker:`/browser/moons-worker-${'a'.repeat(16)}.js`});
    if (url.endsWith('/results')) return new Promise(resolve => { finishUpload = () => resolve(Response.json({accepted:true})); });
    if (url.endsWith('/poll')) {
      polls.push(body);
      return Response.json({peer:{submitted:0,current_submitted:0},assignment:body.ready ? jobs[cursor++] ?? null : null});
    }
    return Response.json({peer:{submitted:0,current_submitted:0}});
  });
  const client = new MoonsContributor();
  t.after(async () => { await client.pause(); for (const [name,descriptor] of old) { if (descriptor) Object.defineProperty(globalThis,name,descriptor); else delete globalThis[name]; } });
  const tick = async () => { const [id,timer] = timers.entries().next().value; timers.delete(id); timer.callback(); await new Promise(resolve => setImmediate(resolve)); };
  await client.start(); assert.equal(workers.length,2);
  workers.forEach(worker => worker.emit({event:'ready',science:'d'.repeat(64)})); await tick();
  assert.equal(client.snapshot().tasks.length,2);
  assert.equal(polls[0].capacity.slots,2);
  assert.equal(polls[0].capacity.memory_bytes,4*1024**3);
  assert.equal(polls[0].capacity.task_memory_bytes,2*1024**3);
  workers[1].emit({event:'progress',stage:'moon-fit',message:'Fitting moon orbits',progress:45,completed:45,total:100,unit:'orbits'});
  await tick();
  assert.equal(polls.at(-1).work.length,2,'one heartbeat renews every live slot');
  workers[0].emit({event:'error',status:409,message:'Unusable campaign'});
  await new Promise(resolve => setImmediate(resolve)); await tick();
  assert.equal(workers.length,2,'reuse the rejected-input runtime');
  assert.equal(workers[1].stopped,false,'the other orbital fit must continue');
  assert.equal(client.snapshot().tasks.find(task=>task.id===jobs[1].id).progress,45);
  assert.deepEqual(workers.flatMap(worker=>worker.messages.filter(m=>m.action==='run').map(m=>m.assignment.id)).sort(),jobs.map(j=>j.id).sort());
  workers.forEach((worker,index)=>worker.emit({event:'checkpoint',checkpoint:{test:index}}));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(new Set(writes.filter(r=>r.url.endsWith('/checkpoint')).map(r=>r.url)).size,2);
  assert.equal(polls[0].action,'start'); assert.ok(polls.slice(1).every(p=>p.action==='heartbeat'));
  assert.ok(polls.every((p,index)=>index===0||p.sequence>polls[index-1].sequence));
  workers[0].emit({event:'result',result:{state:'complete'}}); await tick();
  assert.equal(typeof finishUpload,'function');
  const pausing = client.pause(); await new Promise(resolve=>setImmediate(resolve));
  assert.notEqual(polls.at(-1).action,'pause','do not revoke a lease while its completed result is uploading');
  finishUpload(); await pausing;
  assert.equal(polls.at(-1).action,'pause');
  assert.ok(workers.every(worker=>worker.stopped)); assert.deepEqual(client.snapshot().tasks,[]);
  workers[1].emit({event:'result',result:{state:'complete'}});
  assert.equal(client.snapshot().phase,'idle','late results cannot revive a paused contribution');
});

test('Exomoons bars derive measured percentages from counts without reusing a stale phase estimate',()=>{
  const count={completed:2048,total:8192,unit:'configurations'};
  assert.equal(moonProgressPercent({count,progress:null}),25);
  assert.equal(moonProgressPercent({count,progress:70}),25);
  assert.equal(moonWorkText({count}),'2,048 / 8,192 configurations · 25%');
  assert.equal(moonProgressPercent({download:{received:1048576,total:4194304}}),25);
  for(const count of [{completed:0,total:0},{completed:9,total:8},{completed:-1,total:8},{completed:NaN,total:8}])
    assert.equal(moonProgressPercent({count:{...count,unit:'orbits'},progress:70}),null);
  for(const progress of [undefined,null,-1,101,NaN,Infinity])assert.equal(moonProgressPercent({progress}),null);
  assert.equal(moonProgressPercent({progress:0}),0);
});
