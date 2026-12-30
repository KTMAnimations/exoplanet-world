import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const delay = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
function harness({memory=8, remoteFailure=false, startupDelay=0, size=1024, playback, calibrations=[], incremental=false} = {}) {
  const frames = Array.from({length:20}, (_, index) => ({path:`science/${index}.fits`,error:null,width:size,height:size}));
  const completed = new Set(), owners = [], remote = [], progress = [], requests = [];
  let active = 0, peak = 0, cancelled = false, terminated = 0;
  const measure = async (index, lane) => {
    active++; peak = Math.max(peak, active); lane.push(index);
    await delay(4);
    active--;
  };
  const status = () => ({revision:'revision',state:completed.size===frames.length?'succeeded':'preparing',completed:completed.size,total:frames.length,frames:{}});
  class Worker {
    ended = false;
    postMessage(message) {
      void (async () => {
        let result, error;
        if (message.command === 'preparation-setup') { await delay(startupDelay); result = true; }
        else {
          requests.push(message);
          await measure(message.index, remote);
          if (remoteFailure) error = 'Interpreter stopped';
          else result = {...message, files:[], artifacts:[]};
        }
        if (!this.ended) this.onmessage?.({data:{id:message.id,result,error}});
      })();
    }
    terminate() { this.ended = true; terminated++; }
  }
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL('../services/browser_runner/frame-preparation.ts', import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,Worker,Blob,Uint8Array,navigator:{hardwareConcurrency:8,deviceMemory:memory},location:{origin:'https://example.test'},setTimeout,clearTimeout});
  const runner = new exports.BrowserFramePreparation({jobId:'job',workerURL:'/worker.js',current:()=>!cancelled,progress:value=>progress.push(value),playback,
    rpc:async (command, body) => {
      if (command === 'preparation-local') requests.push(body);
      if (command === 'preparation-plan') return {token:'token',revision:'revision',identity:'identity',review:{frames},remaining:frames.map((_,index)=>index),calibrations,status:status()};
      if (command === 'file') return new Uint8Array(4);
      if (command === 'preparation-source') return new Uint8Array([body.index]);
      if (command === 'preparation-local') await measure(body.index,owners);
      if (command === 'preparation-commit' || command === 'preparation-local') {
        completed.add(body.index);
        const update = status();
        if (incremental) {
          assert.equal(body.incremental, true);
          const partial = update.state === 'preparing';
          if (partial) update.incremental = true;
          for (const index of partial ? [body.index] : completed) {
            update.frames[frames[index].path] = {index, screened:!partial};
          }
        }
        return update;
      }
      throw new Error(command);
    }});
  return {runner,completed,owners,remote,progress,requests,get peak(){return peak;},get terminated(){return terminated;},cancel(){cancelled=true;runner.cancel();}};
}

test('full detector calibrations keep one copy of the masters', async () => {
  const run = harness({size:4064, calibrations:[{path:'bias/offset.fits',bytes:16000000}]});
  await run.runner.run('revision');
  assert.equal(run.peak,1);
  assert.equal(run.remote.length,0);
  assert.equal(run.completed.size,20);
});

test('two processing lanes overlap, stay bounded, and collect every original frame once', async () => {
  const run = harness(); await run.runner.run('revision');
  assert.equal(run.peak,2);
  assert.ok(run.owners.length && run.remote.length);
  assert.equal(new Set([...run.owners,...run.remote]).size,20);
  assert.equal(run.owners.length+run.remote.length,20);
  assert.equal(run.completed.size,20);
  assert.equal(run.progress.at(-1).state,'succeeded');
  assert.equal(run.terminated,1);
});

test('incremental progress merges both lanes without changing earlier snapshots', async () => {
  const run = harness({incremental:true});
  await run.runner.run('revision');
  assert.ok(run.remote.length && run.owners.length);
  for (const status of run.progress) {
    assert.equal(Object.keys(status.frames).length, status.completed);
    assert.ok(!('incremental' in status));
    for (const [name, frame] of Object.entries(status.frames)) {
      assert.equal(name, `science/${frame.index}.fits`);
      assert.equal(frame.screened, status.state === 'succeeded');
    }
  }
  assert.equal(run.progress.at(-1).completed, 20);
});

test('a failed extra interpreter retries its claimed frame in the owning worker', async () => {
  const run = harness({remoteFailure:true}); await run.runner.run('revision');
  assert.equal(run.remote.length,1);
  assert.ok(run.owners.includes(run.remote[0]));
  assert.equal(run.completed.size,20);
  assert.equal(run.progress.at(-1).state,'succeeded');
});

test('small-memory devices use the owning interpreter without dropping any frames', async () => {
  const run = harness({memory:2}); await run.runner.run('revision');
  assert.equal(run.remote.length,0); assert.equal(run.peak,1);
  assert.equal(run.completed.size,20);
});

test('small images avoid the extra interpreter startup cost', async () => {
  const run = harness({size:128}); await run.runner.run('revision');
  assert.equal(run.remote.length,0); assert.equal(run.terminated,0);
  assert.equal(run.completed.size,20);
});

test('short observations finish without waiting for an unused interpreter to start', async () => {
  const run = harness({startupDelay:1000});
  await Promise.race([run.runner.run('revision'), delay(500).then(() => { throw Error('Waited for unused worker'); })]);
  assert.equal(run.completed.size,20); assert.equal(run.remote.length,0);
  assert.equal(run.terminated,1);
});

test('a review nobody is watching has both lanes check frames without making playback images', async () => {
  const hidden = harness({playback:false}); await hidden.runner.run('revision');
  assert.ok(hidden.owners.length && hidden.remote.length);
  assert.equal(hidden.requests.length,20);
  assert.ok(hidden.requests.every(request => request.playback === false));
  const shown = harness(); await shown.runner.run('revision');
  assert.equal(shown.requests.length,20);
  assert.ok(shown.requests.every(request => !('playback' in request)));
});

test('cancellation stops new work and ignores late progress', async () => {
  const run = harness();
  const operation = run.runner.run('revision');
  await delay(12); run.cancel();
  const count = run.progress.length;
  await operation;
  assert.ok(run.completed.size<20);
  assert.equal(run.progress.length,count);
  assert.ok(run.terminated>=1);
});
