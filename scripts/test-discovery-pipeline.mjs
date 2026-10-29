import test from "node:test";
import assert from "node:assert/strict";
import { discoveryInbox } from "../src/lib/discovery-pipeline.ts";

const signal = (rank, changes = {}) => ({ tic: "123", rank, period_days: 3, depth_ppm: 1000, transits: 4,
  status: "review", flux_status: "clear", catalog_status: "checked", reason: "", ...changes });
const survey = signals => ({ entries: [{ job_id: "job-1", sector: 2, signals }] });
const fresh = { flags: [], catalog_assessment: { status: "unmatched", matches: [] } };
const dips = (...items) => ({ items: items.map(id => typeof id === "string" ? { id, decision: null, ...fresh } : { ...fresh, ...id }), total: items.length, has_more: false });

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

test("previous reports and unchecked catalog coverage cannot enter the new-candidate queue", () => {
  const items = discoveryInbox(survey([signal(1, { catalog_class: "confirmed" }), signal(2, { catalog_class: "unresolved" }), signal(3)]),
    dips({ id: "known", catalog_assessment: { status: "known", matches: [{ name: "KOI-3741.01" }] } },
      { id: "missing", catalog_assessment: undefined }, { id: "failed", catalog_assessment: { status: "incomplete", matches: [] } },
      { id: "alias", flags: ["known-period"] }, "new-around-known-host"), null);
  assert.deepEqual(items.map(item => item.key), ["job-1:3", "new-around-known-host"]);
});
