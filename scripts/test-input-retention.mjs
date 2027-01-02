import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { mkdtemp, mkdir, writeFile, readFile, readdir, rm, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import ts from 'typescript';
import { inputExpiryLabel, needsInputStatus } from '../src/lib/observation-inputs.ts';
import { reductionProgress } from '../src/lib/reduction-progress.ts';
import { fitIssue } from '../src/lib/api-response.ts';
import { AUTO_RUNNING_SILENT_MS, autoSavePending, autoStep, observationStop, removeBadImports, resolveAutoQueue } from '../src/lib/auto-queue.ts';
import { autoOutcome } from '../src/lib/auto-outcome.ts';

const nativeRequire = createRequire(import.meta.url);
const id = '11111111-1111-4111-8111-111111111111';

test('list expiry counts down from authoritative inactivity times only for server ready and failed runs', () => {
  const now=Date.UTC(2026,9,23,12), job={state:'ready',inputs:{expired:false,expires_at:now/1000+18*3600+12*60}};
  assert.equal(inputExpiryLabel(job,now),'Source data expires in 18h 12m');
  assert.equal(inputExpiryLabel(job,now+60_000),'Source data expires in 18h 11m');
  assert.equal(inputExpiryLabel({...job,state:'failed'},now),'Source data expires in 18h 12m');
  assert.equal(inputExpiryLabel({...job,inputs:{expired:false,expires_at:now/1000+1}},now),'Source data expires in 1m');
  assert.equal(inputExpiryLabel({...job,inputs:{expired:false,expires_at:now/1000}},now),'Source data expires now');
  assert.equal(inputExpiryLabel({...job,inputs:{expired:true,expires_at:1}},now),'Source data expired');
  assert.equal(inputExpiryLabel({state:'failed'},now),'Checking source expiry…');
  assert.equal(inputExpiryLabel({state:'failed',inputs:null},now),'Could not check source expiry');
  assert.equal(inputExpiryLabel({state:'failed',inputs:{expired:false,expires_at:null}},now),'Could not check source expiry');
  for (const state of ['succeeded','running','queued','uploading','cancelled','deleting']) assert.equal(inputExpiryLabel({...job,state},now),null);
  for (const execution of [{kind:'local'},{kind:'local',runtime:'browser'}]) assert.equal(inputExpiryLabel({...job,execution},now),null);
  assert.equal(inputExpiryLabel({...job,submission:{state:'submitted'}},now),null);
});

test('browser-owned jobs without server execution metadata never acquire a server expiry label', () => {
  const now = Date.UTC(2026, 9, 24);
  for (const state of ['ready', 'failed']) {
    //browser records have no execution object
    const job = { id, state };
    assert.equal(inputExpiryLabel(job, now, true), null);
    assert.equal(inputExpiryLabel({ ...job, inputs: null }, now, true), null);
    assert.equal(inputExpiryLabel({ ...job, inputs: { expired: true } }, now, true), null);
    assert.equal(inputExpiryLabel(job, now, false), 'Checking source expiry…', 'Server handoff restores the server retention display');
  }
});

function observationsIndex(queueBad = new Map(), hooks = {}) {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('function ObservationsIndex('), end = source.indexOf('\nfunction Workbench(', start);
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  vm.runInNewContext(ts.transpileModule(source.slice(start, end) + '\nexports.index = ObservationsIndex;', {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, {
    exports, require: () => ({ jsx, jsxs: jsx }),
    useState: hooks.useState ?? (initial => [typeof initial === 'function' ? initial() : initial, () => {}]), useEffect() {},
    Date, inputExpiryLabel, reductionProgress, jobStatusLabel: job => job.state, autoSavePending, observationStop, autoOutcome, removeBadImports,
    useAutoImports: () => ({ items: hooks.imports ?? [], change: update => { hooks.imports = update(hooks.imports); } }),
    useAutoMode: () => ({ enabled: Boolean(hooks.auto) }),
    Link: 'Link', NavigationProgress: 'NavigationProgress', ArrowRight: 'ArrowRight', AutoQueueStatus: 'AutoQueueStatus', AutoModeSwitch: 'AutoModeSwitch', AutoQueueClear: 'AutoQueueClear', AutoQueueRow: 'AutoQueueRow', AutoPickRows: 'AutoPickRows', useAutoRetrying: () => new Set(), useAutoOpening: () => hooks.opening ?? new Set(), useAutoQueue: () => ({ items: hooks.queue ?? Array.from(queueBad, ([id, bad]) => ({ id, state: "failed", bad })), change() {} }), Trash2: 'Trash2', badDataReason: () => null, fitIssue, observationPath: id => `/observations/${id}`,
  });
  return exports.index;
}

test('auto mode groups only saved reports as completed and keeps bad data separate', () => {
  const job = { state: 'succeeded', sourceName: 'frames.zip', createdAt: '2026-12-15', inputs: null, artifacts: [{ kind: 'report' }] };
  const jobs = [{ ...job, id: 'sent', submission: { state: 'submitted' } }, { ...job, id: 'saved' },
    { ...job, id: 'pending', synced: false }, { ...job, id: 'missing', artifacts: [] },
    { ...job, id: 'short', state: 'ready' }, { ...job, id: 'retry', state: 'failed' }];
  const view = observationsIndex(new Map([['short', 'Too few frames']]), { auto: true })({ user: { id: 'owner' }, jobs });
  const section = name => nodes(view).find(node => node.props?.['aria-labelledby'] === name);
  const links = tree => nodes(tree).filter(node => node.type === 'Link').map(node => node.props.href);
  assert.deepEqual(links(section('completed-runs')), ['/observations/saved']);
  assert.deepEqual(links(section('bad-data-runs')), ['/observations/short']);
  const paths = links(view).filter(path => path.startsWith('/observations/'));
  assert.equal(new Set(paths).size, 5);
  assert.equal(paths.length, 5);
  assert.equal(paths.includes('/observations/sent'), false);
  assert.equal(nodes(observationsIndex()({ user: { id: 'owner' }, jobs })).some(node => node.props?.['aria-labelledby'] === 'completed-runs'), false);
});

test('bulk and per-row delete include stopped queue entries and leave unqueued tracking failures alone', () => {
  const labels = ['Too short for a transit', 'Mid-transit not in these frames', 'No transit in these frames',
    'Too little transit coverage', 'Too few usable frames', 'Too few usable measurements', 'Star field not recognised',
    'No comparison stars', 'Target star not found', 'Target saturated', 'Target not measurable', 'No usable reference frame', 'Target lost'];
  const bad = new Map(labels.map((reason, i) => [String(i), reason]));
  bad.set('saturated', 'Target saturated throughout');
  const jobs = [...bad.keys(), 'direct'].map(id => ({ id, state: id === 'direct' ? 'failed' : 'ready', target: id,
    error: id === 'direct' ? 'EXOTIC lost the target star in 8 of 60 frames.' : null, sourceName: 'frames.zip', createdAt: '2026-12-17' }));
  const view = nodes(observationsIndex(bad)({ user: { id: 'owner' }, jobs, onDelete() {}, onDeleteAll() {} }));
  const control = view.find(node => node.type?.name === 'DeleteBadData');
  const targets = [...bad.keys()].sort();
  assert.deepEqual(control.props.jobs.map(job => job.id).sort(), targets);
  assert.deepEqual(view.filter(node => node.type === 'button' && node.props.title === 'Delete').map(node => node.props['aria-label']).sort(), targets.map(id => 'Delete ' + id));
});

test('one button above the list deletes every bad-data row after a second press', () => {
  const jobs = [{ id: 'short', state: 'ready', target: 'HAT-P-1', sourceName: 'Liverpool-HAT-P-1-2012-05-30.zip', createdAt: '2026-12-18', inputs: null },
    { id: 'fine', state: 'ready', target: 'WASP-52', sourceName: 'frames.zip', createdAt: '2026-12-17', inputs: null },
    { id: 'none', state: 'failed', target: 'HAT-P-12', sourceName: 'Liverpool-HAT-P-12-2012-06-01.zip', createdAt: '2026-12-16', inputs: null },
    //finished reduction never counts as bad data
    { id: 'done', state: 'succeeded', target: 'HAT-P-1 b', sourceName: 'frames.zip', createdAt: '2026-12-15', inputs: null }];
  const bad = new Map([['short', 'Target saturated throughout'], ['none', 'Frame times unusable'], ['done', 'No transit in these frames']]);
  //button remembers if confirming
  let confirming;
  const hooks = { useState: initial => initial === false ? [confirming ?? false, value => { confirming = value; }] : [typeof initial === 'function' ? initial() : initial, () => {}] };
  const deleted = [];
  const control = () => {
    const tree = observationsIndex(bad, hooks)({ loading: false, user: { id: 'owner' }, jobs, onDelete() {}, onDeleteAll: targets => deleted.push(targets.map(job => job.id)) });
    const node = nodes(tree).find(item => item.type?.name === 'DeleteBadData');
    return { jobs: node.props.jobs.map(job => job.id), view: nodes(node.type(node.props)) };
  };
  assert.deepEqual(control().jobs, ['none', 'short']);
  const words = node => [].concat(node.props.children).flat(Infinity).filter(part => typeof part === 'string' || typeof part === 'number').join('');
  let buttons = control().view.filter(node => node.type === 'button');
  assert.deepEqual(buttons.map(words), ['Delete bad data (2)']);
  //first press only asks
  buttons[0].props.onClick();
  assert.deepEqual(deleted, []);
  buttons = control().view.filter(node => node.type === 'button');
  assert.deepEqual(buttons.map(words), ['Delete 2', 'Keep']);
  buttons[1].props.onClick();
  assert.deepEqual([deleted, control().view.filter(node => node.type === 'button').map(words)], [[], ['Delete bad data (2)']]);
  control().view.find(node => node.type === 'button').props.onClick();
  control().view.find(node => node.type === 'button').props.onClick();
  assert.deepEqual(deleted, [['none', 'short']]);
  //no bad rows means no button
  const none = nodes(observationsIndex(new Map(), hooks)({ loading: false, user: { id: 'owner' }, jobs, onDelete() {}, onDeleteAll() {} })).find(item => item.type?.name === 'DeleteBadData');
  assert.equal(none.type(none.props), null);
  assert.equal(nodes(observationsIndex(bad, hooks)({ loading: false, user: { id: 'owner' }, jobs })).some(item => item.type?.name === 'DeleteBadData'), false);
});

test('clearing bad data includes exhausted observations and imports but preserves live and protected work', () => {
  const jobs = ['stopped', 'retry', 'opening', 'queued', 'running', 'saved', 'manual', 'submitted'].map(id => ({
    id, target: id, sourceName: 'LCO-night.zip', createdAt: '2026-12-15', state: id === 'saved' ? 'succeeded' : 'ready',
    ...(id === 'manual' ? { reviewedBy: 'person' } : id === 'submitted' ? { submission: { state: 'pending' } } : {}),
  }));
  let confirming = false;
  const pick = (key, extra = {}) => ({ key, addedAt: 1, state: 'failed', exhausted: true, ...extra });
  const hooks = {
    auto: true, opening: new Set(['opening']),
    queue: jobs.map(({ id }) => ({ id, state: id === 'queued' ? 'waiting' : id === 'running' ? 'working' : 'failed', exhausted: id !== 'retry' })),
    imports: [pick('bad'), pick('waiting', { state: 'waiting' }), pick('interrupted', { exhausted: false }), pick('restarted')],
    useState: initial => initial === false ? [confirming, value => { confirming = value; }] : [initial, () => {}],
  };
  const deleted = [];
  const control = (listed = jobs) => {
    const tree = observationsIndex(new Map(), hooks)({ loading: false, user: { id: 'owner' }, jobs: listed,
      onDelete() {}, onDeleteAll: targets => deleted.push(...targets.map(job => job.id)) });
    const button = nodes(tree).find(item => item.type?.name === 'DeleteBadData');
    const remove = nodes(button.type(button.props)).find(node => node.type === 'button');
    return { ...button.props, press: remove?.props.onClick };
  };
  assert.deepEqual(control().jobs.map(job => job.id), ['stopped']);
  assert.equal(control().count, 3);
  control().press();
  assert.equal(hooks.imports.length, 4);
  assert.deepEqual(deleted, []);
  const confirmed = control();
  hooks.imports = hooks.imports.map(entry => entry.key === 'restarted' ? { ...entry, state: 'waiting' } : entry);
  hooks.imports.push(pick('later'));
  confirmed.press();
  assert.deepEqual(deleted, ['stopped']);
  assert.deepEqual(hooks.imports.map(entry => entry.key), ['waiting', 'interrupted', 'restarted', 'later']);
  assert.equal(control([]).count, 1);
  control([]).press();
  control([]).press();
  assert.deepEqual(deleted, ['stopped']);
  assert.deepEqual(hooks.imports.map(entry => entry.key), ['waiting', 'interrupted', 'restarted']);
});

test('data the auto queue found unusable is labelled bad data and deleted from its row in one click', () => {
  const jobs = [{ id: 'none', state: 'ready', target: 'TRAPPIST-1', sourceName: 'Liverpool-TRAPPIST-1-2016-09-19.zip', createdAt: '2026-12-17', inputs: null },
    { id: 'fine', state: 'ready', target: 'WASP-52', sourceName: 'frames.zip', createdAt: '2026-12-17', inputs: null },
    { id: 'done', state: 'succeeded', target: 'HAT-P-1 b', sourceName: 'frames.zip', createdAt: '2026-12-17', inputs: null }];
  const deleted = [], events = [];
  const tree = observationsIndex(new Map([['none', 'Frame times unusable'], ['done', 'No transit in these frames']]))({
    loading: false, user: { id: 'owner' }, jobs, onDelete: job => deleted.push(job.id) });
  const rows = Object.fromEntries(nodes(tree).filter(node => node.type === 'Link').map(row => [row.props.href.split('/').at(-1), nodes(row)]));
  const pill = row => row.find(node => String(node.props.className).startsWith('job-state'));
  assert.deepEqual([pill(rows.none).props.children, pill(rows.none).props.className, pill(rows.none).props.title], ['bad data', 'job-state job-state--failed', 'Frame times unusable']);
  assert.equal(pill(rows.fine).props.children, 'ready');
  assert.equal(pill(rows.done).props.children, 'succeeded', 'A finished reduction keeps its own label');
  const remove = rows.none.find(node => node.type === 'button');
  assert.equal(remove.props['aria-label'], 'Delete TRAPPIST-1');
  //row is link so button skips opening
  remove.props.onClick({ preventDefault: () => events.push('prevented'), stopPropagation: () => events.push('stopped') });
  assert.deepEqual([deleted, events], [['none'], ['prevented', 'stopped']]);
  for (const id of ['fine', 'done']) {
    assert.equal(rows[id].some(node => node.type === 'button'), false);
    assert.ok(rows[id].some(node => node.type === 'ArrowRight'));
  }
  assert.equal(rows.none.some(node => node.type === 'ArrowRight'), false);
});

test('a row downloading or running on the server shows its current step, with a bar when the step counts frames', () => {
  const jobs = [{ id: 'download', state: 'running', progress: 6, message: 'Downloading LCO FITS 40 of 122', createdAt: '2026-12-19', inputs: null },
    { id: 'waiting', state: 'queued', progress: 0, message: 'Waiting to download · position 2 in queue', createdAt: '2026-12-18', inputs: null },
    { id: 'browser', state: 'running', progress: 40, message: 'Registered 30 of 90 frames', execution: { kind: 'local' }, createdAt: '2026-12-17', inputs: null },
    { id: 'ready', state: 'ready', progress: 18, message: 'Ready', createdAt: '2026-12-16', inputs: null }];
  const rows = Object.fromEntries(nodes(observationsIndex()({ loading: false, user: { id: 'owner' }, jobs })).filter(node => node.type === 'Link')
    .map(row => [row.props.href.split('/').pop(), nodes(row)]));
  const step = id => rows[id].find(node => node.props?.className === 'observation-progress')?.props.children;
  const bar = id => rows[id].find(node => node.props?.role === 'progressbar');
  assert.equal(step('download'), 'Downloading LCO FITS 40 of 122');
  assert.equal(bar('download').props['aria-valuenow'], 32);
  assert.equal(step('waiting'), 'Waiting to download · position 2 in queue');
  assert.equal(bar('waiting'), undefined);
  //browser run shows progress on queue line
  assert.equal(step('browser'), undefined);
  assert.equal(step('ready'), undefined);
});

test('the observation list suppresses expiry only for the browser-owned entries', () => {
  const jobs = ['browser', 'server'].map(id => ({ id, state: 'ready', createdAt: '2026-10-24', inputs: null }));
  const tree = observationsIndex()({ loading: false, user: { id: 'owner' }, jobs, browserJobIds: ['browser'] });
  const rows = nodes(tree).filter(node => node.type === 'Link');
  assert.equal(nodes(rows.find(row => row.props.href.endsWith('/browser'))).some(node => node.props.className === 'observation-expiry'), false);
  assert.equal(nodes(rows.find(row => row.props.href.endsWith('/server'))).find(node => node.props.className === 'observation-expiry').props.children, 'Could not check source expiry');
});

test('observation lists batch expiry checks for this owner without changing source activity', async () => {
  const calls=[];
  const jobs=[{id:'ready',state:'ready'},{id:'failed',state:'failed'},{id:'success',state:'succeeded'},
    {id:'local',state:'ready',execution:{kind:'local'}},{id:'browser',state:'failed',execution:{kind:'local',runtime:'browser'}}];
  let unavailable=false, owner=true;
  const route=compile('../src/app/api/jobs/route.ts',{
    '@/lib/import-queue': { withImportQueuePosition: async row => row },
    'next/server':{NextResponse:{json:(value,options)=>Response.json(value,options)}},
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async () => null },
    '@/lib/session':{requireUser:async()=>({id:'owner'})},
    '@/lib/db':{query:async(sql,values)=>{assert.deepEqual(Array.from(values),['owner']);assert.match(sql,/WHERE user_id = \$1/);return{rows:owner?jobs:[]};}},
    '@/lib/jobs':{serializeJob:job=>job},'@/lib/job-status':{refreshWorkerJob:async job=>({job})},
    '@/lib/observation-inputs':{needsInputStatus},
    '@/lib/aavso-submission-state':{reconcileAavsoSubmission:async job=>job},
    '@/lib/worker':{observationInputStatuses:async ids=>{calls.push([...ids]);if(unavailable) throw Error('offline');return{ready:{expired:false,expires_at:123},failed:{expired:true,expires_at:1},lost:{expired:true,restore:'archive'}};}},
  });
  let response=await route.GET(), data=await response.json();
  assert.equal(response.headers.get('Cache-Control'),'private, no-store');
  assert.deepEqual(calls,[['ready','failed']]);
  assert.equal(data.jobs[0].inputs.expires_at,123);assert.equal(data.jobs[1].inputs.expired,true);
  assert.ok(data.jobs.slice(2).every(job=>!('inputs' in job)));
  const browser = { ...jobs[4], sourceName:'LCO-WASP-1.zip', reviewedBy:'auto' };
  jobs.push({ ...browser, id:'lost' }, { ...browser, id:'manual', reviewedBy:'person' },
    { ...browser, id:'submitted', submission:{state:'submitted'} });
  data=await (await route.GET()).json();
  assert.deepEqual(calls.at(-1),['ready','failed','lost']);
  assert.equal(data.jobs[5].inputs.restore,'archive');
  assert.equal(inputExpiryLabel(data.jobs[5]),null);
  assert.ok(data.jobs.slice(6).every(job=>!('inputs' in job)));
  const execution = { ...browser.execution, deviceId: 'here', attempt: 'same', lastSeenAt: new Date(Date.now() - AUTO_RUNNING_SILENT_MS - 1).toISOString() };
  jobs[5] = { ...jobs[5], state: 'running', progress: 13, execution, reviewedBy: undefined };
  data = await (await route.GET()).json();
  assert.deepEqual(calls.at(-1), ['ready', 'failed', 'lost']);
  const account = data.jobs[5];
  const stopped = { id: account.id, name: 'WASP-1', state: 'failed', exhausted: true, execution: 'browser',
    addedAt: Date.now() - AUTO_RUNNING_SILENT_MS, reviewReason: 'Too few usable frames' };
  const [retry] = resolveAutoQueue([stopped], () => ({ account, stored: false }), Date.now(), 'here');
  assert.deepEqual([retry.state, retry.recovery], ['waiting', 'registration']);
  assert.equal(autoStep(retry, undefined, account, false, 'here').kind, 'reclaim');
  assert.equal(inputExpiryLabel(account), null);
  unavailable=true; data=await (await route.GET()).json();
  assert.equal(data.jobs.length,8);assert.equal(data.jobs[0].inputs,null,'An unavailable worker preserves the list without inventing a timer');
  owner=false;await route.GET();assert.equal(calls.length,4,'No jobs means no worker request');
});

test('only interrupted unreviewed LCO browser inspections request originals before a fit', () => {
  const execution = { kind: 'local', runtime: 'browser', deviceId: 'here', attempt: 'same',
    lastSeenAt: new Date(Date.now() - AUTO_RUNNING_SILENT_MS - 1).toISOString() };
  const job = { execution, sourceName: 'LCO-night.zip', state: 'running', progress: 16 };
  assert.equal(needsInputStatus(job), true);
  assert.equal(needsInputStatus({ ...job, state: 'queued' }), true);
  for (const change of [{ progress: 19 }, { state: 'uploading' }, { state: 'succeeded' }, { state: 'cancelled' }, { reviewedBy: 'person' },
    { reviewedBy: 'auto' }, { submission: {} }, { sourceName: 'night.zip' }, { execution: null },
    ...[{ lastSeenAt: new Date().toISOString() }, { lastSeenAt: null }, { attempt: null }, { deviceId: null }].map(held => ({ execution: { ...execution, ...held } }))]) {
    assert.equal(needsInputStatus({ ...job, ...change }), false);
  }
});

test('opening and final status polling preserve the authoritative expiry in the observation list', async () => {
  const calls = [], inputs = { expired: false, restore: 'archive', expires_at: 123456 };
  let owned = true, unavailable = false;
  const job = { id, state: 'ready', execution: null };
  const route = compile('../src/app/api/jobs/[id]/route.ts', {
    '@/lib/import-queue': { withImportQueuePosition: async row => row },
    'next/server': { NextResponse: { json: (body, options) => Response.json(body, options) } },
    '@/lib/session': { requireUser: async () => ({ id: 'owner' }) },
    '@/lib/db': { query: async (sql, values) => {
      assert.match(sql, /WHERE id = \$1 AND user_id = \$2/);
      assert.deepEqual(Array.from(values), [id, 'owner']);
      return { rows: owned ? [job] : [] };
    } },
    '@/lib/jobs': { serializeJob: row => row },
    '@/lib/job-status': { refreshWorkerJob: async () => ({ logTail: 'Saved output' }) },
    '@/lib/aavso-submission-state': { reconcileAavsoSubmission: async row => row },
    '@/lib/observation-inputs': { needsInputStatus },
    '@/lib/worker': { observationInputStatuses: async ids => {
      calls.push([...ids]);
      if (unavailable) throw Error('Restarting');
      return { [id]: inputs };
    } },
  });
  const get = () => route.GET(new Request('https://example.test/observation'), { params: Promise.resolve({ id }) });
  for (const state of ['ready', 'failed']) {
    job.state = state;
    const response = await get(), payload = await response.json();
    assert.equal(response.headers.get('Cache-Control'), 'private, no-store');
    assert.deepEqual(payload.job.inputs, inputs);
    assert.equal(payload.job.logTail, 'Saved output');
    assert.equal(inputExpiryLabel(payload.job, 123455000), 'Source data expires in 1m');
    assert.deepEqual(calls.at(-1), [id]);
  }
  unavailable = true;
  const response = await get(), payload = await response.json();
  assert.equal(response.status, 200);
  assert.equal(payload.job.inputs, null);
  assert.equal(inputExpiryLabel(payload.job, 123455000), 'Could not check source expiry');
  const count = calls.length;
  for (const state of ['succeeded', 'running', 'cancelled']) { job.state = state; await get(); }
  job.state = 'ready'; job.execution = { kind: 'local', runtime: 'browser' }; await get();
  assert.equal(calls.length, count, 'Local/completed runs need no server expiry check');
  unavailable = false;
  Object.assign(job, { sourceName: 'LCO-night.zip', state: 'running', progress: 16 });
  Object.assign(job.execution, { deviceId: 'here', attempt: 'same', lastSeenAt: new Date(Date.now() - AUTO_RUNNING_SILENT_MS - 1).toISOString() });
  const polled = (await (await get()).json()).job;
  assert.deepEqual(polled.inputs, inputs);
  assert.equal(inputExpiryLabel(polled), null);
  owned = false;
  assert.equal((await get()).status, 404);
  assert.equal(calls.length, count + 1, 'Ownership is checked before reading expiry');
});

test('a temporary worker restart retries the read-only expiry batch without touching source activity', async () => {
  const requests = [], inputs = { expired: false, restore: 'archive', expires_at: 123456 };
  const worker = compile('../src/lib/worker.ts', {
    '@/lib/api-response': { readApiPayload: response => response.json() },
  }, {
    process: { env: {} }, AbortSignal,
    setTimeout: callback => { callback(); },
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return requests.length === 1 ? new Response('Restarting', { status: 503 }) : Response.json({ items: { [id]: inputs } });
    },
  });
  assert.deepEqual(await worker.observationInputStatuses([id]), { [id]: inputs });
  assert.equal(requests.length, 2);
  assert.ok(requests.every(request => request.url.endsWith('/storage/input-status') && request.method === 'POST'
    && request.cache === 'no-store' && JSON.parse(request.body)[0] === id));
});
test('releasing submitted inputs treats a job the server never had as released', async () => {
  const requests = [];
  const worker = compile('../src/lib/worker.ts', { '@/lib/api-response': { readApiPayload: response => response.json() } }, {
    process: { env: {} }, AbortSignal, setTimeout: callback => { callback(); },
    fetch: async (url, options) => { requests.push({ url, ...options }); return new Response('Job not found', { status: requests.length === 1 ? 404 : 409 }); },
  });
  await worker.releaseSubmittedInputs(id, 'https://apps.aavso.org/v2/exoplanets/1/');
  assert.equal(requests.length, 1, 'A 404 is not retried: a browser-run observation has no server inputs');
  await assert.rejects(() => worker.releaseSubmittedInputs(id, 'https://apps.aavso.org/v2/exoplanets/1/'), /returned 409/, 'Other failures still retry');
});
function compile(path, mocks, globals = {}) {
  const exports = {};
  const code = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(code, { exports, require: name => mocks[name] ?? (name.startsWith('node:') ? nativeRequire(name) : undefined), Response, Error, Date, ...globals });
  return exports;
}

async function inputsRoute({ owned = true, signedIn = true, state = 'ready', kind = 'upload', expired = true, input = 'original ZIP', restoreFails = false, over = null } = {}) {
  const root = await mkdtemp(join(tmpdir(), 'input-restore-')), calls = [];
  const job = { id, user_id: 'owner', state, progress: 18, message: 'Data identified', source_name: 'original.zip',
    source_size: 12, checksum_sha256: createHash('sha256').update('original ZIP').digest('hex'), artifacts: [{ path: 'output/report.txt' }] };
  const query = async (sql, values) => {
    calls.push({ sql, values });
    if (!owned) return { rows: [] };
    if (sql.includes("state='uploading'")) job.state = 'uploading';
    if (sql.includes('execution=NULL')) { job.state = values[2]; job.message = values[4]; }
    if (sql.includes("WHERE id=$1 AND state='uploading'")) job.state = values[1];
    return { rows: [{ ...job }] };
  };
  const mocks = {
    '@/lib/archive-providers': { isArchiveSource: name => name.startsWith('LCO-') },
    '@/lib/db': { query, transaction: async operation => { calls.push({ transaction: true }); return operation({ query }); } },
    "@/lib/site-update": { SITE_UPDATING: "The site is updating. Try again in a few minutes.", siteUpdating: async () => false },
    "@/lib/source-allowance": { sourceAllowanceRefusal: async owner => { calls.push({ allowance: owner }); return over; },
      reclaimForAutoRetry: async (owner, job) => { calls.push({ reclaim: [owner, job.id] }); } },
    '@/lib/session': { assertSameOrigin() {}, requireUser: async () => { if (!signedIn) throw new Response('Sign in', { status: 401 }); return { id: 'owner', observerCode: 'TEST' }; } },
    '@/lib/jobs': { serializeJob: job => job },
    '@/lib/storage': { requireStorageSpace: async () => {} },
    '@/lib/worker': {
      observationInputs: async (_id, action) => { calls.push({ status: action ?? 'read' }); return { expired, restore: kind, expires_at: 100 }; },
      restoreObservationInputs: async (jobId, observer) => {
        calls.push({ restore: jobId, observer });
        if (restoreFails) throw Error('Offline');
        return { state: 'queued', progress: 0, message: 'Restoring observation inputs' };
      },
    },
  };
  const route = compile('../src/app/api/jobs/[id]/inputs/route.ts', mocks, { process: { env: { EXOPLANET_WORLD_DATA_ROOT: root }, cwd: () => root } });
  const context = { params: Promise.resolve({ id }) };
  return { root, calls, job,
    get: () => route.GET(new Request('https://example.test/inputs'), context),
    post: (action = 'restore', auto = false) => route.POST(new Request('https://example.test/inputs', { method: 'POST', body: JSON.stringify({ action, auto }) }), context),
    put: () => route.PUT(new Request('https://example.test/inputs', { method: 'PUT', body: input }), context),
    close: () => rm(root, { recursive: true, force: true }),
  };
}

test('an account over its allowance of unreduced data cannot get an expired observation\'s data again', async () => {
  const over = 'Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more.';
  for (const kind of ['archive', 'upload']) {
    const h = await inputsRoute({ kind, over });
    try {
      const response = await (kind === 'archive' ? h.post() : h.put());
      assert.equal(response.status, 409);
      assert.deepEqual(await response.json(), { error: over, storageLimit: true });
      assert.ok(!h.calls.some(call => call.restore || call.transaction), 'Nothing is claimed or queued');
      assert.equal((await h.get()).status, 200, 'Its status can still be read');
      assert.equal((await h.post('touch')).status, 200);
    } finally { await h.close(); }
  }
});

test('the allowance counts only unreduced server observations and never blocks on an unreachable worker', async () => {
  const calls = [];
  let rows = [{ id: 'a' }, { id: 'b' }], held = 0, offline = false;
  const env = {};
  const { sourceAllowanceRefusal, sourceLimitBytes } = compile('../src/lib/source-allowance.ts', {
    '@/lib/db': { query: async (sql, values) => { calls.push({ sql, values: [...values] }); return { rows }; } },
    '@/lib/worker': { sourceUsage: async ids => { calls.push({ usage: [...ids] }); if (offline) throw Error('offline'); return held; } },
  }, { process: { env }, Number });
  assert.equal(sourceLimitBytes(), 3 * 1024 ** 3);
  held = 3 * 1024 ** 3;
  assert.equal(await sourceAllowanceRefusal('owner'), null, 'Exactly the allowance is not over it');
  assert.deepEqual(calls[0].values, ['owner']);
  assert.match(calls[0].sql, /state NOT IN \('succeeded', 'deleting'\)/);
  assert.match(calls[0].sql, /execution->>'kind', ''\) <> 'local'/);
  assert.deepEqual(calls[1], { usage: ['a', 'b'] });
  held = 4.24 * 1024 ** 3;
  assert.equal(await sourceAllowanceRefusal('owner'), 'Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more.');
  offline = true;
  assert.equal(await sourceAllowanceRefusal('owner'), null);
  offline = false; rows = []; calls.length = 0;
  assert.equal(await sourceAllowanceRefusal('owner'), null);
  assert.equal(calls.length, 1, 'No observations means no worker request');
  env.EXOPLANET_WORLD_SOURCE_LIMIT_BYTES = String(5 * 1024 ** 3);
  rows = [{ id: 'a' }];
  assert.equal(await sourceAllowanceRefusal('owner'), null);
});

test('auto restore alone can request disk recovery on an owned archive job', async () => {
  for (const auto of [true, false]) {
    const h = await inputsRoute({ state: 'failed', kind: 'archive' });
    try {
      h.job.source_name = 'LCO-night.zip';
      assert.equal((await h.post('restore', auto)).status, 202);
      assert.deepEqual(h.calls.filter(call => call.reclaim), auto ? [{ reclaim: ['owner', id] }] : []);
    } finally { await h.close(); }
  }
});

test('server disk pressure only releases idle browser archive copies until the interrupted import fits', async () => {
  const rows = ['expired', 'upload', 'locked', 'busy', 'idle', 'older', 'later'].map(id => ({
    id, state: id === 'idle' ? 'failed' : 'ready', source_name: 'LCO-night.zip', attempt: 'attempt-' + id,
  }));
  rows.push({ id: 'personal', source_name: 'personal.zip', state: 'ready' });
  const demand = { id: 'short', state: 'failed', progress: 3, source_name: 'LCO-night.zip',
    error: 'This complete sequence needs about 4.6 GB free for import, review and reduction; 3.1 GB is available.' };
  const checked = [], reclaimed = [], lookedUp = [];
  let free = 16;
  const env = { EXOPLANET_WORLD_WORK_ROOT: '/work' };
  const checkSql = sql => {
    assert.match(sql, /user_id=\$1/);
    assert.match(sql, /state IN \('failed','ready'\)/);
    assert.match(sql, /submission IS NULL AND reviewed_by IS DISTINCT FROM 'person'/);
    assert.match(sql, /execution->>'runtime'='browser'/);
    assert.match(sql, /execution->>'phase'='computing'/);
    assert.match(sql, /artifacts/);
    assert.match(sql, /updated_at < now\(\) - interval '10 minutes'/);
    assert.doesNotMatch(sql, /UPDATE jobs|DELETE FROM/);
  };
  const { reclaimForAutoRetry } = compile('../src/lib/source-allowance.ts', {
    'node:fs/promises': { statfs: async root => {
      assert.equal(root, '/work');
      return { bavail: free * 1024, bsize: 1024 ** 2, blocks: 150 * 1024 };
    } },
    '@/lib/archive-providers': { isArchiveSource: name => name.startsWith('LCO-') },
    '@/lib/db': {
      query: async (sql, values) => {
        checkSql(sql);
        assert.deepEqual([...values], ['owner', demand.id]);
        assert.match(sql, /ORDER BY \(state='failed'\) DESC/);
        lookedUp.push('owner');
        return { rows };
      },
      transaction: fn => fn({ query: async (sql, [owner, id, state, attempt]) => {
        checkSql(sql);
        assert.equal(owner, 'owner');
        assert.match(sql, /FOR UPDATE SKIP LOCKED/);
        assert.match(sql, /execution->>'attempt'=\$4/);
        assert.equal(state, rows.find(row => row.id === id).state);
        assert.equal(attempt, 'attempt-' + id);
        checked.push(id);
        return { rows: id === 'locked' ? [] : [{ id }] };
      } }),
    },
    '@/lib/worker': {
      observationInputStatuses: async ids => {
        assert.ok(!ids.includes('personal'));
        return Object.fromEntries(ids.map(id => [id, { expired: id === 'expired', restore: id === 'upload' ? 'upload' : 'archive' }]));
      },
      observationInputs: async (id, action) => {
        assert.equal(action, 'reclaim');
        if (id === 'busy') throw Error('Busy');
        reclaimed.push(id);
        free++;
        return { expired: true, restore: 'archive' };
      },
    },
  }, { process: { env } });
  await reclaimForAutoRetry('owner', demand);
  free = 3.1;
  for (const change of [{ progress: 19 }, { state: 'ready' }, { submission: {} }, { execution: {} },
    { source_name: 'upload.zip' }, { error: 'Too few selected frames' }, { error: demand.error.replace('4.6', '200.0') }]) {
    await reclaimForAutoRetry('owner', { ...demand, ...change });
  }
  assert.deepEqual(lookedUp, []);
  await reclaimForAutoRetry('owner', demand);
  assert.deepEqual(lookedUp, ['owner']);
  assert.deepEqual(checked, ['locked', 'busy', 'idle', 'older']);
  assert.deepEqual(reclaimed, ['idle', 'older']);
  await reclaimForAutoRetry('owner', demand);
  assert.equal(lookedUp.length, 1);
});

test('auto imports reclaim failed archives then idle nights only until the next pick fits', async () => {
  const rows = ['new', 'old', 'upload', 'expired', 'busy', 'locked', 'failed', 'active'].map(id => ({
    id, source_name: 'LCO-' + id, idle: id !== 'active', state: id === 'failed' ? 'failed' : 'ready',
  }));
  const checked = [], released = [];
  const gib = 1024 ** 3;
  let held = 4.2 * gib;
  const { sourceAllowanceRefusal } = compile('../src/lib/source-allowance.ts', {
    '@/lib/archive-providers': { isArchiveSource: name => name.startsWith('LCO-') },
    '@/lib/db': {
      query: async () => ({ rows }),
      transaction: fn => fn({ query: async (sql, [owner, id]) => {
        assert.equal(owner, 'owner');
        assert.match(sql, /execution IS NULL AND submission IS NULL/);
        assert.match(sql, /FOR UPDATE SKIP LOCKED/);
        checked.push(id);
        return { rows: id === 'locked' ? [] : [{ id }] };
      } }),
    },
    '@/lib/worker': {
      sourceUsage: async () => held,
      observationInputStatuses: async ids => Object.fromEntries(ids.map(id =>
        [id, { expired: id === 'expired', restore: id === 'upload' ? 'upload' : 'archive' }])),
      observationInputs: async (id, action) => {
        assert.equal(action, 'reclaim');
        if (id === 'busy') throw new Response('Busy', { status: 409 });
        released.push(id);
        held -= gib;
        return { expired: true, restore: 'archive' };
      },
    },
  }, { process: { env: {} } });
  assert.match(await sourceAllowanceRefusal('owner'), /4.2 GB/);
  assert.deepEqual(checked, []);
  assert.equal(await sourceAllowanceRefusal('owner', true), null);
  assert.deepEqual(checked, ['failed', 'locked', 'busy', 'old']);
  assert.deepEqual(released, ['failed', 'old']);
  assert.equal(await sourceAllowanceRefusal('owner', true), null);
  assert.equal(released.length, 2);
  held = 8 * gib;
  rows.splice(0, rows.length, { id: 'active', idle: false }, { id: 'file', idle: true, source_name: 'original.zip' });
  assert.match(await sourceAllowanceRefusal('owner', true), /8.0 GB/);
  assert.equal(released.length, 2);
});

test('expired inputs are private, ownership checked, and status reads never renew their lifetime', async () => {
  for (const options of [{}, { owned: false }, { signedIn: false }]) {
    const h = await inputsRoute(options);
    try {
      const response = await h.get();
      assert.equal(response.status, options.owned === false ? 404 : options.signedIn === false ? 401 : 200);
      if (response.ok) { assert.equal(response.headers.get('cache-control'), 'private, no-store'); assert.equal((await response.json()).expired, true); }
      assert.equal(h.calls.some(call => call.status === 'touch' || call.restore), false);
    } finally { await h.close(); }
  }
});

test('archive recovery queues the original observation and preserves its saved results', async () => {
  const h = await inputsRoute({ kind: 'archive' });
  try {
    const response = await h.post(); assert.equal(response.status, 202);
    const { job } = await response.json();
    assert.equal(job.id, id); assert.equal(job.state, 'queued');
    assert.deepEqual(job.artifacts, [{ path: 'output/report.txt' }]);
    assert.deepEqual(h.calls.find(call => call.restore), { restore: id, observer: 'TEST' });
    assert.equal(h.calls.some(call => call.transaction), true);
  } finally { await h.close(); }
});

test('file recovery verifies the original checksum before queueing and rolls back rejected uploads', async () => {
  for (const input of ['original ZIP', 'changed ZIP!', 'short', 'an oversized ZIP']) {
    const h = await inputsRoute({ input });
    try {
      const response = await h.put(); const valid = input === 'original ZIP';
      assert.equal(response.status, valid ? 202 : 422, await response.text());
      assert.equal(h.calls.some(call => call.restore), valid);
      assert.equal(h.job.state, valid ? 'queued' : 'ready');
      assert.deepEqual(await readdir(join(h.root, id)), valid ? ['input.zip'] : []);
      if (valid) assert.equal(await readFile(join(h.root, id, 'input.zip'), 'utf8'), input);
    } finally { await h.close(); }
  }
});

test('recovery rejects other owners and active work, and a dispatch failure preserves the prior state', async () => {
  for (const [options, expected] of [[{ owned: false }, 404], [{ state: 'running' }, 409], [{ restoreFails: true }, 502]]) {
    const h = await inputsRoute(options);
    try { assert.equal((await h.post()).status, expected); assert.equal(h.job.state, options.state ?? 'ready'); }
    finally { await h.close(); }
  }
});

test('uploaded-source cleanup retains observations, results, active work and symlink targets', async () => {
  const root = await mkdtemp(join(tmpdir(), 'input-expiry-'));
  try {
    const ids = Array.from({ length: 5 }, (_, i) => id.slice(0, -1) + i);
    const jobs = ids.map((id, i) => ({ id, state: i === 1 ? 'uploading' : 'failed' }));
    for (const id of ids) {
      await mkdir(join(root, id)); await writeFile(join(root, id, 'input.zip'), 'raw');
      await writeFile(join(root, id, 'output.txt'), 'keep');
    }
    const outside = join(root, 'outside'); await writeFile(outside, 'external');
    await rm(join(root, ids[4], 'input.zip')); await symlink(outside, join(root, ids[4], 'input.zip'));
    const cleanup = compile('../src/lib/input-maintenance.ts', {
      '@/lib/db': { transaction: operation => operation({ query: async (_sql, [id]) => ({ rows: jobs.filter(job => job.id === id) }) }) },
      '@/lib/worker': {
        expiredInputUploads: async () => ids.map(job_id => ({ job_id })),
        observationInputs: async id => ({ expired: id !== ids[2], expires_at: id === ids[3] ? Date.now() / 1000 + 86400 : 1 }),
      },
    }, { process: { env: { EXOPLANET_WORLD_DATA_ROOT: root }, cwd: () => root } });
    assert.equal(await cleanup.expireUploadedInputs(), 3);
    assert.deepEqual(await readdir(join(root, ids[0])), ['output.txt']);
    for (const id of ids.slice(1)) assert.equal(await readFile(join(root, id, 'input.zip'), 'utf8'), id === ids[4] ? 'external' : 'raw');
    assert.equal(await readFile(outside, 'utf8'), 'external');
    assert.equal(jobs.length, 5);
  } finally { await rm(root, { recursive: true, force: true }); }
});

const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : [];
const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(resolve => setImmediate(resolve)); };
function componentHarness({ expired = true, restore = 'archive' } = {}) {
  let index = 0, effects = [], states = [], timers = [], callbacks = new Map(), requests = [], now = 1000000;
  const jsx = (type, props) => ({ type, props });
  const api = compile('../src/lib/api-response.ts', {});
  const components = compile('../src/components/observation-inputs.tsx', {
    react: {
      useState: initial => { const i = index++; if (!(i in states)) states[i] = initial; return [states[i], value => { states[i] = typeof value === 'function' ? value(states[i]) : value; }]; },
      useRef: value => { const i = index++; return states[i] ?? (states[i] = { current: value }); },
      useCallback: fn => fn,
      useMemo: (fn, deps) => { const i = index++; if (!states[i] || !deps.every((value, j) => Object.is(value, states[i].deps[j]))) states[i] = { deps, value: fn() }; return states[i].value; },
      useEffect: fn => effects.push(fn),
    },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'lucide-react': { Download: 'Download', LoaderCircle: 'LoaderCircle', Upload: 'Upload' },
    '@/lib/api-response': api,
  }, {
    fetch: async (url, options) => { requests.push({ url, ...options }); return Response.json(options?.method && options.body !== JSON.stringify({ action: 'touch' }) ? { job: { id, state: 'queued' } } : { expired, restore, expires_at: 1 }); },
    document: { visibilityState: 'visible' }, Date: { now: () => now },
    window: { setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout() {},
      addEventListener: (name, fn) => callbacks.set(name, fn), removeEventListener: name => callbacks.delete(name) },
  });
  const render = fn => { index = 0; effects = []; return fn(); };
  return { components, requests, callbacks, timers,
    hook: (job, local = false) => render(() => components.useObservationInputs(job, local)),
    view: props => nodes(render(() => components.ObservationInputRecovery(props))),
    mount: () => effects.forEach(fn => fn()), advance: () => { now += 300001; },
  };
}

test('recovery UI waits for an explicit archive click or the original file drop', async () => {
  for (const restore of ['archive', 'upload']) {
    const h = componentHarness({ restore }); let restored;
    const tree = h.view({ job: { id, sourceName: 'chosen.zip', target: 'WASP-12 b' }, inputs: { expired: true, restore }, onRestored: job => { restored = job; } });
    assert.equal(h.requests.length, 0);
    if (restore === 'archive') tree.find(node => node.type === 'button').props.onClick();
    else tree.find(node => node.type === 'label').props.onDrop({ preventDefault() {}, dataTransfer: { files: [new Blob(['original ZIP'])] } });
    await flush();
    assert.equal(h.requests[0].method, restore === 'archive' ? 'POST' : 'PUT');
    assert.equal(restored.id, id);
  }
});

test('a failed background restore keeps its reason visible beside the restore action', () => {
  const h = componentHarness();
  const tree = h.view({ job: { id, sourceName: 'LCO-night.zip', state: 'failed', error: 'Storage is low.' }, inputs: { expired: true, restore: 'archive' } });
  assert.equal(tree.find(node => node.props.role === 'alert').props.children, 'Storage is low.');
  assert.equal(tree.some(node => node.type === 'button'), true);
});

test('opening expired data does not auto-restore or touch it; browser files and results need no source check', async () => {
  const h = componentHarness();
  const job = { id, state: 'ready' };
  assert.equal(h.hook(job).checking, true); h.mount(); h.timers[0](); await flush();
  assert.equal(h.hook(job).inputs.expired, true);
  assert.equal(h.requests.length, 1); assert.equal(h.requests[0].method, undefined);
  const local = componentHarness(); assert.equal(local.hook(job, true).checking, false); local.mount();
  assert.equal(local.requests.length, 0);
  const completed = componentHarness(); assert.equal(completed.hook({ ...job, state: 'succeeded' }).checking, false); completed.mount();
  assert.equal(completed.requests.length, 0);
});

test('returning to the same observation checks again before reusing an old availability result', async () => {
  const h = componentHarness({ expired: false }), job = { id, state: 'ready' };
  h.hook(job); h.mount(); h.timers[0](); await flush();
  assert.equal(h.hook(job).checking, false);
  h.hook(undefined);
  assert.equal(h.hook(job).checking, true);
});

test('only opening and actual interaction renew source retention, with no polling timer', async () => {
  const h = componentHarness({ expired: false });
  h.hook({ id, state: 'ready' }); h.mount(); h.timers[0](); await flush();
  assert.equal(h.requests.filter(call => call.method === 'POST').length, 1);
  h.callbacks.get('pointerdown')(); await flush(); assert.equal(h.requests.length, 2);
  h.advance(); h.callbacks.get('keydown')(); await flush();
  assert.equal(h.requests.filter(call => call.method === 'POST').length, 2);
  assert.equal(h.timers.length, 1);
});

test('early source release requires an idle owned archive and the current browser attempt', async () => {
  const h = await inputsRoute({ kind: 'archive', over: 'No room' });
  try {
    assert.equal((await h.post('offload')).status, 409);
    h.job.source_name = 'LCO-night.zip';
    h.job.execution = {runtime: 'browser', attempt: 'another-tab'};
    assert.equal((await h.post('offload')).status, 409);
    h.job.execution = null;
    h.job.state = 'running';
    assert.equal((await h.post('offload')).status, 409);
    h.job.state = 'ready';
    const result = await h.post('offload');
    assert.equal(result.status, 200);
    assert.equal((await result.json()).job.inputs.restore, 'archive');
    assert.equal(h.calls.filter(call => call.status === 'offload').length, 1);
    assert.ok(!h.calls.some(call => call.restore || call.allowance));
  } finally { await h.close(); }
});
