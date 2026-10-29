import test from "node:test";
import assert from "node:assert/strict";
import { discoveryInbox } from "../src/lib/discovery-pipeline.ts";

const signal = (rank, changes = {}) => ({ tic: "123", rank, period_days: 3, depth_ppm: 1000, transits: 4,
  status: "review", flux_status: "clear", catalog_status: "checked", reason: "", ...changes });
const survey = signals => ({ entries: [{ job_id: "job-1", sector: 2, signals }] });
const dips = (...items) => ({ items: items.map(id => typeof id === "string" ? { id, decision: null } : id), total: items.length, has_more: false });

test("one inbox alternates search methods and retains stable signal identities", () => {
  const items = discoveryInbox(survey([signal(1), signal(2), signal(3)]), dips("a", "b"), dips("c"));
  assert.deepEqual(items.map(item => item.key), ["job-1:1", "a", "c", "job-1:2", "b", "job-1:3"]);
  assert.equal(items[0].entry.job_id, "job-1");
  assert.equal(items[2].dip.id, "c");
});

test("saved decisions and unfinished or flagged checks stay out of the new-review queue", () => {
  const items = discoveryInbox(survey([signal(1), signal(2, { review: { disposition: "follow-up" } }),
    signal(3, { review: { disposition: "rejected" } }), signal(4, { catalog_status: "unavailable" }),
    signal(5, { status: "concern" }), signal(6, { review: { disposition: "known" } })]),
    dips("a", { id: "kept", decision: { decision: "keep" } }), dips({ id: "dismissed", decision: { decision: "dismiss" } }));
  assert.deepEqual(items.map(item => item.key), ["job-1:1", "a"]);
});

test("a partial outage preserves available work and duplicate groups appear only once", () => {
  assert.deepEqual(discoveryInbox(null, dips("a", "a"), dips("a", "b")).map(item => item.key), ["a", "b"]);
  assert.deepEqual(discoveryInbox(null, null, null), []);
});
