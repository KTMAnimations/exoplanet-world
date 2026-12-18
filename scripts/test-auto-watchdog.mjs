import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { AUTO_STALL_MS, AUTO_WATCH_GAP_MS, WHOLE_QUEUE, autoFitting, autoMoveStep, autoStatusLine, autoWatchTick, parseAutoWatch, watchedJob } from "../src/lib/auto-watchdog.ts";

const MINUTE = 60_000;
/** Looks once a minute, as the page does, and returns the first action with the minute it came in. */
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
  // The page comes back and the observation reports the same thing.
  const second = watch(40, stuck, { saved: first.state, keep: ["a"], start: 16 });
  assert.deepEqual([second.minute, second.action.kind, second.action.id, second.action.stalls], [30, "set-aside", "a", 2]);
  // It runs once more, and a third stall sets it aside again, which ends it as failed.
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
  // A fit reports through its log while its message stays the same.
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
  // Once it moves, the count starts again.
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

test("expected waits and time asleep are not stalls", () => {
  const stuck = () => [{ id: "a", mark: "stuck" }, { id: WHOLE_QUEUE, mark: "queue" }];
  // A release holding new work, or another tab running the queue.
  const paused = watch(60, stuck, { keep: ["a"], paused: minute => minute < 40 });
  assert.equal(paused.minute, 54, "The quarter hour starts when the pause ends");
  // The computer sleeps for eight hours part-way through.
  let state = watch(10, stuck, { keep: ["a"] }).state;
  const woke = autoWatchTick(state, stuck(), ["a"], 10 * MINUTE + 8 * 60 * MINUTE, false);
  assert.equal(woke.action, null);
  assert.equal(woke.watch.entries.a.since, 10 * MINUTE + 8 * 60 * MINUTE);
  const late = autoWatchTick(woke.watch, stuck(), ["a"], woke.watch.at + AUTO_WATCH_GAP_MS, false);
  assert.equal(late.action, null, "A look up to three minutes late still counts");
  assert.equal(late.watch.entries.a.since, woke.watch.entries.a.since);
  // A clock set back.
  assert.equal(autoWatchTick({ at: 99 * MINUTE, entries: { a: { mark: "stuck", since: 0, stalls: 0 } } }, stuck(), ["a"], 50 * MINUTE).action, null);
});

test("counts last while the observation is in the queue and no longer", () => {
  const first = watch(40, () => [{ id: "a", mark: "stuck" }], { keep: ["a"] });
  // It goes back to waiting for its further run: no longer a subject, still in the queue.
  const waiting = autoWatchTick(first.state, [], ["a"], 16 * MINUTE);
  assert.equal(waiting.watch.entries.a.stalls, 1);
  const back = watch(40, () => [{ id: "a", mark: "stuck" }], { saved: waiting.watch, keep: ["a"], start: 17 });
  assert.deepEqual([back.minute, back.action.kind], [31, "set-aside"], "The quarter hour starts when it is worked on again");
  // Removed from the queue, it is forgotten.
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
  // Someone is using the page: it stays as it is, and the queue carries on under it.
  assert.equal(autoMoveStep({ outdated: true, idle: false, fitting: false }), "stay");
  assert.equal(autoMoveStep({ outdated: true, idle: false, fitting: true }), "stay");
  // A fit here would start over: nothing new is begun until it ends, then the page reloads.
  assert.equal(autoMoveStep({ outdated: true, idle: true, fitting: true }), "hold");
  assert.equal(autoMoveStep({ outdated: true, idle: true, fitting: false }), "reload");
});

test("only a fit this tab runs holds the page back", () => {
  assert.equal(autoFitting([{ state: "running", progress: 40, controlledHere: true }]), true);
  assert.equal(autoFitting([{ state: "queued", progress: 19, controlledHere: true }]), true);
  // Opening and inspecting can start again after a reload; a server run carries on without the page.
  assert.equal(autoFitting([{ state: "running", progress: 12, controlledHere: true }]), false);
  assert.equal(autoFitting([{ state: "running", progress: 60, controlledHere: true, serverMode: true }]), false);
  assert.equal(autoFitting([{ state: "running", progress: 60 }]), false);
  assert.equal(autoFitting([{ state: "succeeded", progress: 100, controlledHere: true }]), false);
});

test("the queue's summary line counts every state", () => {
  const items = [{ state: "working" }, { state: "waiting" }, { state: "waiting" }, { state: "done" }, { state: "review" }, { state: "failed" }, { state: "failed", bad: "Too short for a transit" }];
  assert.equal(autoStatusLine(items, [{ state: "waiting" }, { state: "failed" }]), "1 running, 2 waiting, 1 to import, 1 done, 1 need review, 1 failed, 1 bad data");
});

test("auto mode decides nothing past the frame checks before the transit's length is known", () => {
  // A review resumed from a saved draft has its plate solve and stars already. Unless every step waits for the
  // transit-window lookup, it reaches EXOTIC before a sequence of two minutes can be told from a usable one.
  const source = readFileSync(new URL("../src/components/observation-selection.tsx", import.meta.url), "utf8");
  const decision = source.slice(source.indexOf("const autoDecision = "), source.indexOf("const takeAutoStep = "));
  const gate = decision.indexOf("siblingsChecked !== siblingKey"), short = decision.indexOf("if (tooShort && transitUnusable)");
  assert.ok(gate > 0 && short > gate, "the lookup is waited for before the too-short check");
  for (const later of ['if (step === "frames")', 'step: "stars"', 'step: "confirm"', 'step: "start"']) assert.ok(decision.indexOf(later) > gate, later);
  assert.equal(decision.split("siblingsChecked !== siblingKey").length, 2, "one wait, outside any one step");
});
