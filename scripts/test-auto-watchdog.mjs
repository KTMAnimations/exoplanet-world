import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import * as watchdog from "../src/lib/auto-watchdog.ts";
import * as queue from "../src/lib/auto-queue.ts";
import { AUTO_STALL_MS, AUTO_WATCH_GAP_MS, WHOLE_QUEUE, autoFitting, autoMoveStep, autoStatusDue, autoStatusLine, autoStopNotes, autoStopped, autoWatchTick, parseAutoWatch, probeSite, watchedJob } from "../src/lib/auto-watchdog.ts";

const MINUTE = 60_000;
//checks once a minute returns first action
function watch(minutes, subjects, { saved = null, keep = [], paused = () => false, start = 0 } = {}) {
  let state = saved;
  for (let minute = start; minute <= start + minutes; minute += 1) {
    const result = autoWatchTick(state, subjects(minute), keep, minute * MINUTE, paused(minute));
    state = result.watch;
    if (result.action) return { minute, action: result.action, state };
  }
  return { minute: null, action: null, state };
}

test("an observation with nothing changing is reloaded after a quarter of an hour, then set aside", () => {
  const stuck = () => [{ id: "a", mark: "ready|18|Ready for frame and star review" }, { id: WHOLE_QUEUE, mark: "queue" }];
  const first = watch(40, stuck, { keep: ["a"] });
  assert.deepEqual([first.minute, first.action.kind, first.action.id, first.action.stalls], [15, "reload", "a", 1]);
  assert.equal(first.action.waited, AUTO_STALL_MS);
  //page returns and observation reports same thing
  const second = watch(40, stuck, { saved: first.state, keep: ["a"], start: 16 });
  assert.deepEqual([second.minute, second.action.kind, second.action.id, second.action.stalls], [30, "set-aside", "a", 2]);
  //third stall sets it aside as failed
  const third = watch(40, stuck, { saved: second.state, keep: ["a"], start: 31 });
  assert.deepEqual([third.minute, third.action.kind, third.action.stalls], [45, "set-aside", 3]);
});

test("an observation that gets a little further after each reload is still set aside", () => {
  const first = watch(40, () => [{ id: "a", mark: "opening" }], { keep: ["a"] });
  assert.equal(first.action.kind, "reload");
  const second = watch(40, minute => [{ id: "a", mark: minute < 18 ? "opening" : "reviewing" }], { saved: first.state, keep: ["a"], start: 16 });
  assert.deepEqual([second.minute, second.action.kind, second.action.stalls], [33, "set-aside", 2], "Its count is kept while it is in the queue");
});

test("anything that changes is progress", () => {
  const moving = minute => [{ id: "a", mark: `running|${minute}` }, { id: WHOLE_QUEUE, mark: `queue|${minute}` }];
  assert.equal(watch(120, moving, { keep: ["a"] }).action, null);
  //fit reports through log while message stays
  assert.notEqual(watchedJob({ state: "running", message: "Fitting", log: "Z=-297.8(96.16%)" }), watchedJob({ state: "running", message: "Fitting", log: "Z=-297.7(96.20%)" }));
  assert.equal(watchedJob({ state: "ready", progress: 18, message: "Ready" }), watchedJob({ state: "ready", progress: 18, message: "Ready", updatedAt: "later" }), "A heartbeat is not progress");
  assert.equal(watchedJob(undefined), "-");
});

test("the queue with nothing being worked on is reloaded, less often while nothing changes", () => {
  const idle = () => [{ id: WHOLE_QUEUE, mark: "3 waiting" }];
  const first = watch(200, idle);
  assert.deepEqual([first.minute, first.action.kind, first.action.id], [15, "reload", WHOLE_QUEUE]);
  const second = watch(200, idle, { saved: first.state, start: 16 });
  assert.equal(second.minute, 45, "Half an hour after the first");
  const third = watch(200, idle, { saved: second.state, start: 46 });
  assert.equal(third.minute, 105, "Then an hour");
  const fourth = watch(200, idle, { saved: third.state, start: 106 });
  assert.equal(fourth.minute, 165, "And an hour from then on");
  assert.equal(fourth.action.kind, "reload", "The queue as a whole is never given up on");
  //count restarts once it moves
  const moved = watch(1, () => [{ id: WHOLE_QUEUE, mark: "2 waiting" }], { saved: fourth.state, start: 166 });
  assert.equal(moved.state.entries[WHOLE_QUEUE].stalls, 0);
});

test("one action at a time, and the observation is named before the queue", () => {
  const both = () => [{ id: WHOLE_QUEUE, mark: "queue" }, { id: "a", mark: "stuck" }, { id: "b", mark: "stuck" }];
  const first = watch(40, both, { keep: ["a", "b"] });
  assert.deepEqual([first.minute, first.action.id], [15, "a"]);
  assert.ok(Object.values(first.state.entries).every(entry => entry.since === 15 * MINUTE), "The others start again with it");
  assert.deepEqual([first.state.entries.b.stalls, first.state.entries[WHOLE_QUEUE].stalls], [0, 0]);
});

test("a stalled opening waits for a progressing fit without losing elapsed time", () => {
  const open = { id: "a", mark: "Opening" };
  let state = null;
  for (let minute = 0; minute <= 20; minute++) {
    const jobs = [open, { id: "b", mark: `running|${minute}` }];
    const result = autoWatchTick(state, jobs, ["a", "b"], minute * MINUTE, false, ["b"]);
    assert.equal(result.action, null);
    state = result.watch;
  }
  assert.equal(state.entries.a.stalls, 0);
  assert.equal(autoWatchTick(state, [open], ["a"], 21 * MINUTE, false, ["manual"]).action, null);
  const recovered = autoWatchTick(state, [open], ["a"], 21 * MINUTE);
  assert.equal(recovered.action.id, "a");
  assert.equal(recovered.action.waited, 21 * MINUTE);
  for (let minute = 21; minute <= 35; minute++) {
    const result = autoWatchTick(state, [open, { id: "b", mark: "running|20" }], ["a", "b"], minute * MINUTE, false, ["a", "b"]);
    assert.equal(result.action?.id, minute === 35 ? "a" : undefined);
    state = result.watch;
  }
});

test("expected waits and time asleep are not stalls", () => {
  const stuck = () => [{ id: "a", mark: "stuck" }, { id: WHOLE_QUEUE, mark: "queue" }];
  //release holding work or other tab running
  const paused = watch(60, stuck, { keep: ["a"], paused: minute => minute < 40 });
  assert.equal(paused.minute, 54, "The quarter hour starts when the pause ends");
  //computer sleeps eight hours mid run
  let state = watch(10, stuck, { keep: ["a"] }).state;
  const woke = autoWatchTick(state, stuck(), ["a"], 10 * MINUTE + 8 * 60 * MINUTE, false);
  assert.equal(woke.action, null);
  assert.equal(woke.watch.entries.a.since, 10 * MINUTE + 8 * 60 * MINUTE);
  const late = autoWatchTick(woke.watch, stuck(), ["a"], woke.watch.at + AUTO_WATCH_GAP_MS, false);
  assert.equal(late.action, null, "A look up to three minutes late still counts");
  assert.equal(late.watch.entries.a.since, woke.watch.entries.a.since);
  //clock set back
  assert.equal(autoWatchTick({ at: 99 * MINUTE, entries: { a: { mark: "stuck", since: 0, stalls: 0 } } }, stuck(), ["a"], 50 * MINUTE).action, null);
});

test("counts last while the observation is in the queue and no longer", () => {
  const first = watch(40, () => [{ id: "a", mark: "stuck" }], { keep: ["a"] });
  //goes back to waiting for further run
  const waiting = autoWatchTick(first.state, [], ["a"], 16 * MINUTE);
  assert.equal(waiting.watch.entries.a.stalls, 1);
  const back = watch(40, () => [{ id: "a", mark: "stuck" }], { saved: waiting.watch, keep: ["a"], start: 17 });
  assert.deepEqual([back.minute, back.action.kind], [31, "set-aside"], "The quarter hour starts when it is worked on again");
  //removed from queue so forgotten
  assert.deepEqual(autoWatchTick(back.state, [], [], 32 * MINUTE).watch.entries, {});
});

test("a saved watch that cannot be read starts afresh", () => {
  assert.equal(parseAutoWatch(null), null);
  assert.equal(parseAutoWatch("{"), null);
  assert.equal(parseAutoWatch('{"at":"x","entries":{}}'), null);
  assert.deepEqual(parseAutoWatch('{"at":5,"entries":{"a":{"mark":"m","since":1,"stalls":2},"b":{"mark":3}}}'), { at: 5, entries: { a: { mark: "m", since: 1, stalls: 2 } } });
  assert.equal(autoWatchTick(null, [{ id: "a", mark: "stuck" }], ["a"], 1e12).action, null, "The first look only records what it sees");
});

test("a page moves onto a newer release only when nobody is using it, and not while a fit runs in it", () => {
  assert.equal(autoMoveStep({ outdated: false, idle: true, fitting: false }), "stay");
  //page in use so queue carries on
  assert.equal(autoMoveStep({ outdated: true, idle: false, fitting: false }), "stay");
  assert.equal(autoMoveStep({ outdated: true, idle: false, fitting: true }), "stay");
  //fit would restart so hold then reload
  assert.equal(autoMoveStep({ outdated: true, idle: true, fitting: true }), "hold");
  assert.equal(autoMoveStep({ outdated: true, idle: true, fitting: false }), "reload");
});

test("only the queue owner advances stall timers across tabs and ownership changes", async () => {
  const code = ts.transpileModule(readFileSync(new URL("../src/components/auto-watchdog.tsx", import.meta.url), "utf8"), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  let now = 0;
  const storage = new Map(), stalls = [], reloads = [], statuses = [], reviews = [];
  const item = { id: "one", name: "night", execution: "browser", state: "working" };
  const lane = { id: item.id, message: "Opening", percent: null };
  function openTab(name, owner) {
    const tab = new EventTarget(), timers = new Map(), refs = [], effects = [];
    let cursor = 0;
    const stage = { userId: "user", owner, elsewhere: !owner, lanes: owner ? [lane] : [], imports: { importing: null } };
    tab.localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) };
    tab.location = { reload: () => reloads.push(name) };
    const schedule = (fn, delay) => { timers.set(fn, delay); return () => timers.delete(fn); };
    const mocks = {
      react: {
        useRef: initial => refs[cursor++] ??= { current: initial },
        useEffect: (fn, deps) => {
          const previous = effects[cursor];
          if (!deps || !previous || deps.some((val, i) => val !== previous.deps[i])) {
            previous?.clean?.();
            effects[cursor] = { deps, clean: fn() };
          }
          cursor++;
        },
      },
      "@/lib/auto-queue": queue,
      "@/lib/auto-mode": { useAutoMode: () => ({ enabled: true }), useAutoStage: () => stage, useSiteUpdating: () => false,
        useAutoImports: () => ({ items: [] }), useAutoQueue: () => ({ items: [item] }), useAutoMoving: () => false,
        setAutoMoving() {}, setSiteBuild() {}, siteOutdated: () => false, currentSiteBuild: () => "current",
        reportAutoReview: (_, id) => reviews.push([name, id]) },
      "@/lib/auto-watchdog": { ...watchdog, probeSite: async () => ({ up: true, build: "current" }) },
      "@/lib/background-timer": { backgroundTimeout: schedule },
      "@/lib/client-log": { canReloadForUpdate: () => true, reportClientProblem(event) {
        if (event.kind === "auto-status") statuses.push(name);
        if (event.kind === "auto-stall") stalls.push([name, event.jobId, now / MINUTE]);
      } },
      "@/lib/reload-holds": { reloadClosesSomething: () => false, reloadCutsWork: () => false },
    };
    const exports = {};
    vm.runInNewContext(code, { exports, require: key => mocks[key], window: tab, document: { visibilityState: "visible" },
      setTimeout: schedule, Date: { now: () => now } });
    const render = (browserJobs = []) => { cursor = 0; exports.AutoWatchdog({ user: { id: "user" }, jobs: [], browserJobs }); };
    render();
    return {
      render,
      owner(value) { Object.assign(stage, { owner: value, elsewhere: !value, lanes: value ? [lane] : [] }); render(); },
      async fire(delay = MINUTE) {
        assert.deepEqual([...timers.values()], [delay]);
        const fn = timers.keys().next().value;
        timers.delete(fn);
        fn();
        await new Promise(resolve => setImmediate(resolve));
      },
      close() { for (const effect of effects) effect?.clean?.(); },
    };
  }
  const first = openTab("first", true), second = openTab("second", false);
  try {
    for (let minute = 0; minute <= 15; minute++) {
      now = minute * MINUTE;
      await first.fire();
      await second.fire();
      //simulate a passive older browser
      storage.set("exoplanet-world:auto-watch:user", JSON.stringify({ at: now, entries: {} }));
    }
    assert.deepEqual(stalls, [["first", "one", 15]]);
    assert.ok(statuses.includes("second"));
    first.owner(false);
    second.owner(true);
    await first.fire(1500);
    assert.deepEqual(reloads, []);
    for (let minute = 16; minute <= 30; minute++) {
      now = minute * MINUTE;
      await second.fire();
      await first.fire();
    }
    assert.deepEqual(stalls[1], ["second", "one", 30]);
    assert.deepEqual(reviews, [["second", "one"]]);
    await second.fire(1500);
    assert.deepEqual(reloads, ["second"]);
    for (let minute = 31; minute <= 45; minute++) {
      now = minute * MINUTE;
      await second.fire();
    }
    second.render([{ id: "other", controlledHere: true, state: "running", progress: 42 }]);
    await second.fire(1500);
    assert.deepEqual(reloads, ["second"]);
  } finally { first.close(); second.close(); }
});

test("a held unattended tab wakes on drain and rechecks work and input before reloading", async () => {
  const code = ts.transpileModule(readFileSync(new URL("../src/components/auto-watchdog.tsx", import.meta.url), "utf8"), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  for (const interrupt of ["none", "retired worker", "input", "dialog", "fit", "offline", "elsewhere", "deployment"]) {
    const waiting = interrupt === "none" ? [] : [{ id: "retired", needsReload: true }];
    const stage = { lanes: [{ id: "one" }, ...waiting], imports: { importing: {} } };
    const tab = new EventTarget(), page = { visibilityState: "hidden" };
    const refs = [], effects = [], scheduled = new Map();
    let moving = false, reloads = 0, cursor = 0, blocked = false, online = true, updating = false;
    const user = { id: "user" }, browserJobs = [];
    const mocks = {
      react: {
        useRef: initial => refs[cursor++] ??= { current: initial },
        useEffect: (fn, deps) => {
          const previous = effects[cursor];
          if (!deps || !previous || deps.some((val, i) => val !== previous.deps[i])) {
            previous?.clean?.();
            effects[cursor] = { deps, clean: fn() };
          }
          cursor++;
        },
      },
      "@/lib/auto-queue": queue,
      "@/lib/auto-mode": { useAutoMode: () => ({ enabled: true }), useAutoStage: () => stage, useSiteUpdating: () => updating,
        useAutoImports: () => ({ items: [] }), useAutoQueue: () => ({ items: [] }), useAutoMoving: () => moving,
        setAutoMoving: value => { moving = value; }, setSiteBuild() {}, siteOutdated: () => true, currentSiteBuild: () => "next" },
      "@/lib/auto-watchdog": { ...watchdog, probeSite: async () => ({ up: online, build: online ? "next" : null }) },
      "@/lib/background-timer": { backgroundTimeout: (fn, delay) => { scheduled.set(fn, delay); return () => scheduled.delete(fn); } },
      "@/lib/client-log": { canReloadForUpdate: () => true, reportClientProblem() {}, reloadForUpdateOnce: () => { reloads++; return true; } },
      "@/lib/reload-holds": { reloadClosesSomething: () => blocked },
    };
    const exports = {};
    vm.runInNewContext(code, { exports, require: name => mocks[name], window: tab, document: page });
    const render = () => { cursor = 0; exports.AutoWatchdog({ user, jobs: [], browserJobs }); };
    const fire = async delay => {
      assert.deepEqual([...scheduled.values()], [delay], interrupt);
      const fn = scheduled.keys().next().value;
      scheduled.delete(fn);
      fn();
      await new Promise(resolve => setImmediate(resolve));
      render();
    };
    render();
    await fire(MINUTE);
    assert.equal(moving, true);
    stage.lanes = waiting;
    render();
    assert.deepEqual([...scheduled.values()], [MINUTE]);
    stage.imports.importing = null;
    render();
    if (interrupt === "offline") online = false;
    await fire(0);
    if (online) {
      if (interrupt === "input") { page.visibilityState = "visible"; tab.dispatchEvent(new Event("keydown")); }
      if (interrupt === "dialog") blocked = true;
      if (interrupt === "fit") browserJobs.push({ state: "running", progress: 30, controlledHere: true });
      if (interrupt === "elsewhere") stage.elsewhere = true;
      if (interrupt === "deployment") updating = true;
      render();
      await fire(1500);
    }
    const expected = interrupt === "none" || interrupt === "retired worker";
    assert.equal(reloads, Number(expected), interrupt);
    assert.equal(moving, expected || interrupt === "fit", interrupt);
    for (const entry of effects) entry?.clean?.();
    assert.equal(scheduled.size, 0);
  }
});

test("only a fit this tab runs holds the page back", () => {
  assert.equal(autoFitting([{ state: "running", progress: 40, controlledHere: true }]), true);
  assert.equal(autoFitting([{ state: "queued", progress: 19, controlledHere: true }]), true);
  //open and inspect restart after reload
  assert.equal(autoFitting([{ state: "running", progress: 12, controlledHere: true }]), false);
  assert.equal(autoFitting([{ state: "running", progress: 60, controlledHere: true, serverMode: true }]), false);
  assert.equal(autoFitting([{ state: "running", progress: 60 }]), false);
  assert.equal(autoFitting([{ state: "succeeded", progress: 100, controlledHere: true }]), false);
});

test("the queue's summary line counts every state", () => {
  const items = [{ state: "working" }, { state: "waiting" }, { state: "waiting" }, { state: "done" }, { state: "review" }, { state: "failed" }, { state: "failed", bad: "Too short for a transit" }];
  assert.equal(autoStatusLine(items, [{ state: "waiting" }, { state: "failed" }]), "1 running, 2 waiting, 1 to import, 1 done, 1 need review, 1 failed, 1 bad data, 1 not imported");
});

test("a queue stopped on failures still reports, with why, so it can be seen remotely", () => {
  const items = [{ state: "done" }, { state: "failed", note: "Local computation failed. Try again." }, { state: "failed", note: "Local computation failed. Try again." },
    { state: "failed", bad: "Too short for a transit" }, { state: "review", note: "Plate solving failed." }];
  const imports = [{ state: "failed", note: "This LCO sequence changed. Search again before importing it." }, { state: "waiting" }];
  //bad data never needs another try
  assert.equal(autoStopped(items, imports), 4);
  assert.equal(autoStopped([{ state: "failed", bad: "Too short for a transit" }, { state: "done" }], [{ state: "waiting" }]), 0);
  assert.equal(autoStopNotes(items, imports), "2x Local computation failed. Try again. ; 1x Plate solving failed. ; 1x This LCO sequence changed. Search again before importing it.");
  assert.equal(autoStopNotes([{ state: "failed" }], []), "1x no reason recorded");
  //moving queue every ten minutes
  assert.equal(autoStatusDue(true, 0, 9 * 60_000), false);
  assert.equal(autoStatusDue(true, 3, 10 * 60_000), true);
  //stopped queue every half hour
  assert.equal(autoStatusDue(false, 3, 29 * 60_000), false);
  assert.equal(autoStatusDue(false, 3, 30 * 60_000), true);
  //first look after load reports at once
  assert.equal(autoStatusDue(false, 1, Date.now()), true);
  //empty queue stays quiet
  assert.equal(autoStatusDue(false, 0, Date.now()), false);
});

test("auto mode decides nothing past the frame checks before the transit's length is known", () => {
  //steps wait for transit window lookup first
  const source = readFileSync(new URL("../src/components/observation-selection.tsx", import.meta.url), "utf8");
  const decision = source.slice(source.indexOf("const autoDecision = "), source.indexOf("const takeAutoStep = "));
  const gate = decision.indexOf("siblingsChecked !== siblingKey"), short = decision.indexOf("if (tooShort && transitUnusable)");
  assert.ok(gate > 0 && short > gate, "the lookup is waited for before the too-short check");
  for (const later of ['if (step === "frames")', 'step: "stars"', 'step: "confirm"', 'step: "start"']) assert.ok(decision.indexOf(later) > gate, later);
  assert.equal(decision.split("siblingsChecked !== siblingKey").length, 2, "one wait, outside any one step");
});

test("a site check that never answers gives up, so the watchdog keeps checking", async () => {
  //request that hangs until aborted
  const hung = (url, init) => new Promise((resolve, reject) => init?.signal?.addEventListener("abort", () => reject(init.signal.reason)));
  const started = Date.now();
  //abort timers do not hold node open
  const awake = setTimeout(() => {}, 5000);
  assert.deepEqual(await probeSite(hung, 50), { up: false, build: null });
  clearTimeout(awake);
  assert.ok(Date.now() - started < 2000, "gave up near its limit");
  const healthy = async () => ({ json: async () => ({ service: "exoplanet-world-web", build: "abc123" }) });
  assert.deepEqual(await probeSite(healthy), { up: true, build: "abc123" });
  const other = async () => ({ json: async () => ({ service: "something-else" }) });
  assert.deepEqual(await probeSite(other), { up: false, build: null });
});
