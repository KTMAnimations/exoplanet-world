import test from "node:test";
import assert from "node:assert/strict";
import { AUTO_QUEUE_LIMIT, autoCandidate, autoQueueCounts, autoReady, autoStep, currentAutoItem, enqueueAuto, parseAutoQueue, reconcileAuto, retryStoppedAuto, updateAutoItem } from "../src/lib/auto-queue.ts";

const item = (id, changes = {}) => ({ id, name: `${id}.zip`, addedAt: 1, state: "waiting", execution: "browser", ...changes });

test("the queue works on one observation at a time, oldest first", () => {
  let items = [];
  for (const id of ["a", "b", "c"]) items = enqueueAuto(items, { id, name: `${id}.zip`, execution: "browser" }, 5);
  assert.deepEqual(items.map(entry => [entry.id, entry.state]), [["a", "waiting"], ["b", "waiting"], ["c", "waiting"]]);
  assert.equal(currentAutoItem(items).id, "a");
  items = updateAutoItem(items, "a", { state: "working" });
  assert.equal(currentAutoItem(items).id, "a");
  items = updateAutoItem(items, "a", { state: "done" });
  assert.equal(currentAutoItem(items).id, "b");
  items = updateAutoItem(updateAutoItem(items, "b", { state: "review", note: "Plate solving failed." }), "c", { state: "failed" });
  assert.equal(currentAutoItem(items), null);
  assert.deepEqual(autoQueueCounts(items), { waiting: 0, working: 0, done: 1, review: 1, failed: 1 });
});

test("an observation is queued once, and a finished one can be queued again", () => {
  const queued = enqueueAuto([], { id: "a", name: "a.zip", execution: "browser" });
  assert.equal(enqueueAuto(queued, { id: "a", name: "a.zip", execution: "browser" }), queued);
  const finished = updateAutoItem(queued, "a", { state: "failed", note: "Import failed." });
  const again = enqueueAuto(finished, { id: "a", name: "a.zip", execution: "server" });
  assert.deepEqual(again.map(entry => [entry.state, entry.execution, entry.note]), [["waiting", "server", undefined]]);
});

test("the queue refuses more than its limit of unfinished observations", () => {
  let items = [];
  for (let index = 0; index < AUTO_QUEUE_LIMIT; index++) items = enqueueAuto(items, { id: `job-${index}`, name: "x.zip", execution: "browser" });
  assert.equal(enqueueAuto(items, { id: "one-more", name: "x.zip", execution: "browser" }), items);
  items = updateAutoItem(items, "job-0", { state: "done" });
  assert.equal(enqueueAuto(items, { id: "one-more", name: "x.zip", execution: "browser" }).length, AUTO_QUEUE_LIMIT + 1);
});

test("switching auto mode on again retries the observations it stopped on", () => {
  const items = [item("a", { state: "done" }), item("b", { state: "working" }), item("c"), item("d", { state: "review" }), item("e", { state: "failed" })];
  assert.deepEqual(retryStoppedAuto(items).map(entry => entry.id), ["a", "b", "c"]);
  const untouched = items.slice(0, 3);
  assert.equal(retryStoppedAuto(untouched), untouched);
  assert.equal(updateAutoItem(items, "c", { state: "waiting" }), items);
});

test("a downloaded observation runs before one still downloading, and the one a person has open is left alone", () => {
  const items = [item("downloading"), item("open"), item("ready"), item("later")];
  const facts = { downloading: { account: { state: "running", progress: 4 }, stored: false }, open: { account: { state: "ready", progress: 18 }, stored: false },
    ready: { account: { state: "ready", progress: 18 }, stored: false }, later: { stored: true } };
  const ready = entry => autoReady(entry, facts[entry.id]);
  assert.equal(currentAutoItem(items, ready, "open").id, "ready");
  assert.equal(currentAutoItem(items, ready).id, "open");
  // Nothing is ready: the queue waits without starting on a download.
  assert.equal(currentAutoItem([item("downloading")], ready), null);
  // One already started stays the current one.
  assert.equal(currentAutoItem([item("downloading"), item("ready"), item("later", { state: "working" })], ready, "later").id, "later");
  // An account copy held by another device is not ready for this browser, but is for the server.
  const held = { account: { state: "ready", progress: 18, execution: { runtime: "browser" } }, stored: false };
  assert.equal(autoReady(item("held"), held), false);
  assert.equal(autoReady(item("held", { execution: "server" }), held), true);
  assert.equal(autoReady(item("gone"), undefined), false);
});

test("observations with their data and no run are taken; reports, runs and other devices' copies are not", () => {
  assert.equal(autoCandidate({ state: "ready", progress: 18, sourceName: "LCO-night.zip" }, false), true);
  assert.equal(autoCandidate({ state: "ready", progress: 18, sourceName: "AAVSO_report.txt" }, false), false);
  assert.equal(autoCandidate({ state: "running", progress: 4, sourceName: "LCO-night.zip" }, false), false);
  assert.equal(autoCandidate({ state: "queued", progress: 2, sourceName: "night.zip" }, true), true);
  assert.equal(autoCandidate({ state: "ready", progress: 18, execution: { runtime: "browser" } }, false), false);
  assert.equal(autoCandidate({ state: "ready", progress: 18, execution: { runtime: "browser" } }, true), true);
  for (const state of ["succeeded", "failed", "cancelled"]) assert.equal(autoCandidate({ state, progress: 100 }, true), false);
  assert.equal(autoCandidate({ state: "running", progress: 40 }, true), false);
});

test("the queue follows the observations: deleted, started by hand, finished or failed elsewhere", () => {
  const now = 1_000_000;
  const items = [item("deleted", { addedAt: now - 120_000 }), item("just-added", { addedAt: now - 1_000 }), item("by-hand"), item("finished", { state: "review", note: "Choose the observation filter." }),
    item("import-failed"), item("stopped"), item("kept"), item("running", { state: "working" })];
  const known = { "by-hand": { account: { state: "running", progress: 40 }, stored: false }, finished: { account: { state: "succeeded", progress: 100 }, stored: false },
    "import-failed": { account: { state: "failed", progress: 5, error: "The archive returned no frames." }, stored: false }, stopped: { account: { state: "cancelled", progress: 5 }, stored: false },
    kept: { account: { state: "ready", progress: 18 }, stored: false }, running: { account: { state: "running", progress: 40 }, stored: false } };
  const next = reconcileAuto(items, id => known[id], now);
  assert.deepEqual(next.map(entry => [entry.id, entry.state, entry.note]), [["just-added", "waiting", undefined], ["finished", "done", "Choose the observation filter."],
    ["import-failed", "failed", "The archive returned no frames."], ["stopped", "review", "Stopped."], ["kept", "waiting", undefined], ["running", "working", undefined]]);
  assert.equal(reconcileAuto(next, id => known[id] ?? { stored: true }, now), next);
});

test("a saved queue is read back and anything else is dropped", () => {
  const saved = [item("a"), { id: "broken" }, item("b", { state: "nonsense" }), item("c", { execution: "laptop" })];
  assert.deepEqual(parseAutoQueue(JSON.stringify(saved)).map(entry => entry.id), ["a"]);
  assert.deepEqual(parseAutoQueue("not json"), []);
  assert.deepEqual(parseAutoQueue(JSON.stringify({ id: "a" })), []);
  assert.deepEqual(parseAutoQueue(null), []);
});

test("an archive import waits for the account's download, then opens in this browser", () => {
  const queued = item("a");
  assert.deepEqual(autoStep(queued, undefined, { state: "queued", progress: 4, message: "Downloading FITS 3 of 90" }), { kind: "wait", message: "Downloading FITS 3 of 90" });
  assert.deepEqual(autoStep(queued, undefined, { state: "queued", progress: 2, message: "Waiting for FITS inspection" }), { kind: "wait", message: "Waiting for FITS inspection" });
  assert.deepEqual(autoStep(queued, undefined, { state: "ready", progress: 18 }), { kind: "open" });
  assert.deepEqual(autoStep(queued, undefined, { state: "failed", progress: 6, error: "The archive returned no frames." }),
    { kind: "settle", state: "failed", note: "The archive returned no frames." });
  // The account's record has not reached this page yet: asking for the files now would be refused.
  assert.deepEqual(autoStep(queued, undefined, undefined), { kind: "wait", message: "Opening" });
  // A ZIP saved in this browser opens from here, with or without an account record.
  assert.deepEqual(autoStep(queued, undefined, undefined, true), { kind: "open" });
  assert.deepEqual(autoStep(queued, undefined, { state: "running", progress: 8, execution: { runtime: "browser" } }, true), { kind: "open" });
  // Another device holds it.
  assert.equal(autoStep(queued, undefined, { state: "ready", progress: 18, execution: { runtime: "browser" } }).state, "review");
});

test("a browser observation is reviewed when ready and finished only once its results are saved", () => {
  const working = item("a", { state: "working" });
  assert.deepEqual(autoStep(working, { state: "queued", progress: 3, message: "Reading FITS headers 3 of 90" }, undefined), { kind: "wait", message: "Reading FITS headers 3 of 90" });
  assert.deepEqual(autoStep(working, { state: "ready", progress: 18 }, undefined), { kind: "review" });
  assert.deepEqual(autoStep(working, { state: "running", progress: 40, message: "Registered 30 of 90 frames" }, undefined), { kind: "wait", message: "Registered 30 of 90 frames" });
  assert.deepEqual(autoStep(working, { state: "succeeded", progress: 100, synced: false, syncError: "" }, undefined), { kind: "wait", message: "Saving results" });
  assert.deepEqual(autoStep(working, { state: "succeeded", progress: 100, synced: true, syncError: "" }, undefined), { kind: "settle", state: "done" });
  assert.deepEqual(autoStep(working, { state: "succeeded", progress: 100, synced: false, syncError: "offline" }, undefined),
    { kind: "settle", state: "done", note: "Results not saved to the account: offline" });
  assert.deepEqual(autoStep(working, { state: "cancelled", progress: 40 }, undefined), { kind: "settle", state: "review", note: "Stopped." });
});

test("a run cut off by a reload is restored once, then reported as failed", () => {
  const interrupted = { state: "failed", progress: 40, message: "Browser run interrupted", error: "The tab closed during computation. Retry to restore the observation." };
  assert.deepEqual(autoStep(item("a", { state: "working" }), interrupted, undefined), { kind: "restore" });
  assert.deepEqual(autoStep(item("a", { state: "working", retried: true }), interrupted, undefined),
    { kind: "settle", state: "failed", note: "The tab closed during computation. Retry to restore the observation." });
  assert.deepEqual(autoStep(item("a", { state: "working" }), { state: "failed", progress: 83, message: "EXOTIC stopped", error: "The fit did not converge." }, undefined),
    { kind: "settle", state: "failed", note: "The fit did not converge." });
});

test("a server observation follows the account's record", () => {
  const server = item("a", { state: "working", execution: "server" });
  assert.deepEqual(autoStep(server, undefined, undefined), { kind: "wait", message: "Opening" });
  assert.deepEqual(autoStep(server, undefined, { state: "running", progress: 6, message: "Extracting files 2 of 9" }), { kind: "wait", message: "Extracting files 2 of 9" });
  assert.deepEqual(autoStep(server, undefined, { state: "ready", progress: 18 }), { kind: "review" });
  assert.deepEqual(autoStep(server, undefined, { state: "succeeded", progress: 100 }), { kind: "settle", state: "done" });
  assert.deepEqual(autoStep(server, undefined, { state: "failed", progress: 60, error: "EXOTIC stopped." }), { kind: "settle", state: "failed", note: "EXOTIC stopped." });
});
