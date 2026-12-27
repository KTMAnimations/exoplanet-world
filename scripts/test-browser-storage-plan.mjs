import test from "node:test";
import assert from "node:assert/strict";
import { browserStoragePlan, downloadObservation, ENDED_IDLE_MS, LOCAL_IDLE_MS, SETTLE_MS } from "../src/lib/browser-storage-plan.ts";

const now = Date.parse("2026-12-27T06:00:00Z");
const ago = ms => new Date(now - ms).toISOString();
const user = "u1", other = "u2";
const job = (id, changes = {}) => ({ id, userId: user, state: "ready", updatedAt: ago(60_000), registered: true, ...changes });
const plan = (jobs, account, extra = {}) => browserStoragePlan({ jobs, downloads: [], userId: user, account, now, ...extra });
const kinds = steps => steps.map(step => `${step.kind}:${step.id}:${step.why ?? ""}`);

test("finished results not yet in the account always stay", () => {
  const unsaved = job("a", { state: "succeeded", synced: false, updatedAt: ago(3 * LOCAL_IDLE_MS) });
  assert.deepEqual(plan([unsaved], []), []);
});

test("runs deleted from the account are forgotten after they settle", () => {
  assert.deepEqual(kinds(plan([job("a", { updatedAt: ago(SETTLE_MS + 1) })], [])), ["forget:a:deleted from account"]);
  assert.deepEqual(plan([job("a", { updatedAt: ago(SETTLE_MS - 1000) })], []), []);
  //new upload not yet registered
  assert.deepEqual(plan([job("a", { registered: false, updatedAt: ago(SETTLE_MS + 1) })], []), []);
});

test("missing from an unknown or truncated list proves nothing", () => {
  const old = job("a", { updatedAt: ago(SETTLE_MS + 1) });
  assert.deepEqual(plan([old], null), []);
  const full = Array.from({ length: 1000 }, (_, i) => ({ id: `x${i}`, state: "succeeded" }));
  assert.deepEqual(plan([old], full), []);
});

test("runs that finished elsewhere or ended are forgotten", () => {
  const elsewhere = job("a", { state: "queued", updatedAt: ago(SETTLE_MS + 1) });
  assert.deepEqual(kinds(plan([elsewhere], [{ id: "a", state: "succeeded" }])), ["forget:a:finished elsewhere"]);
  const failed = job("b", { state: "failed", updatedAt: ago(ENDED_IDLE_MS + 1) });
  assert.deepEqual(kinds(plan([failed], [{ id: "b", state: "failed" }])), ["forget:b:run ended"]);
  //auto mode still plans a retry
  assert.deepEqual(plan([failed], [{ id: "b", state: "failed" }], { queued: new Set(["b"]) }), []);
  //recent failure may be retried here
  assert.deepEqual(plan([job("b", { state: "failed" })], [{ id: "b", state: "failed" }]), []);
});

test("copies idle six hours go for every account", () => {
  const stale = job("a", { userId: other, state: "running", updatedAt: ago(LOCAL_IDLE_MS + 1) });
  assert.deepEqual(kinds(plan([stale], [])), ["forget:a:idle six hours"]);
  const waiting = job("b", { state: "ready", updatedAt: ago(LOCAL_IDLE_MS - 60_000) });
  assert.deepEqual(plan([waiting], [{ id: "b", state: "ready" }]), []);
});

test("other accounts are judged only by age", () => {
  const theirs = job("a", { userId: other, state: "failed", updatedAt: ago(ENDED_IDLE_MS + 1) });
  assert.deepEqual(plan([theirs], [{ id: "a", state: "failed" }]), []);
});

test("snapshots of results the account holds are dropped", () => {
  const held = job("a", { state: "succeeded", synced: true, accountResults: true, hasSnapshot: true });
  assert.deepEqual(kinds(plan([held], [{ id: "a", state: "succeeded" }])), ["slim:a:"]);
  assert.deepEqual(plan([{ ...held, hasSnapshot: false }], [{ id: "a", state: "succeeded" }]), []);
});

test("downloads with no observation go once dead", () => {
  const download = (id, observation, updatedAt, owner = user) => ({ id, userId: owner, observation, updatedAt });
  const downloads = [
    download("download:u1:gone", "gone", now - SETTLE_MS - 1),             //deleted from account
    download("download:u1:live", "live", now - 60_000),                     //transfer in progress
    download("download:u2:old", "old", now - LOCAL_IDLE_MS - 1, other),     //another account long idle
    download("prefetch:fresh", "fresh", null),                              //old row with no time
    download("download:u1:a", "a", now - SETTLE_MS - 1),                    //observation still saved
  ];
  const steps = browserStoragePlan({ jobs: [job("a")], downloads, userId: user, account: [{ id: "a", state: "ready" }, { id: "live", state: "queued" }], now });
  assert.deepEqual(kinds(steps), ["drop-download:download:u1:gone:deleted from account", "drop-download:download:u2:old:idle six hours"]);
});

test("forgetting an observation leaves its download rows to the same step", () => {
  const steps = browserStoragePlan({ jobs: [job("a", { updatedAt: ago(LOCAL_IDLE_MS + 1) })],
    downloads: [{ id: "download:u1:a", userId: user, observation: "a", updatedAt: now - LOCAL_IDLE_MS - 1 }], userId: user, account: [{ id: "a", state: "ready" }], now });
  assert.deepEqual(kinds(steps), ["forget:a:idle six hours"]);
});

test("download ids name their observation", () => {
  assert.equal(downloadObservation("download:u1:abc", "u1"), "abc");
  assert.equal(downloadObservation("download:u1:recovered:abc:123", "u1"), "abc");
  assert.equal(downloadObservation("download:u2:abc", "u1"), null);
});
