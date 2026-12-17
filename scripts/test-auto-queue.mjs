import test from "node:test";
import assert from "node:assert/strict";
import { AUTO_QUEUE_LIMIT, autoQueueCounts, autoStep, clearFinishedAuto, currentAutoItem, enqueueAuto, parseAutoQueue, removeAutoItem, updateAutoItem } from "../src/lib/auto-queue.ts";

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

test("removing and clearing leave unfinished observations queued", () => {
  const items = [item("a", { state: "done" }), item("b", { state: "working" }), item("c"), item("d", { state: "review" })];
  assert.deepEqual(clearFinishedAuto(items).map(entry => entry.id), ["b", "c"]);
  assert.deepEqual(removeAutoItem(items, "b").map(entry => entry.id), ["a", "c", "d"]);
  assert.equal(removeAutoItem(items, "missing"), items);
  assert.equal(updateAutoItem(items, "c", { state: "waiting" }), items);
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
  assert.deepEqual(autoStep(queued, undefined, { state: "ready", progress: 18 }), { kind: "open" });
  assert.deepEqual(autoStep(queued, undefined, { state: "failed", progress: 6, error: "The archive returned no frames." }),
    { kind: "settle", state: "failed", note: "The archive returned no frames." });
  // A ZIP saved in this browser has no account record until it is opened.
  assert.deepEqual(autoStep(queued, undefined, undefined), { kind: "open" });
  // The account says a browser holds it: open that copy here instead of waiting for the account.
  assert.deepEqual(autoStep(queued, undefined, { state: "running", progress: 8, execution: { runtime: "browser" } }), { kind: "open" });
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
