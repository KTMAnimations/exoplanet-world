import test from "node:test";
import assert from "node:assert/strict";
import { submittable, submitByDefault, submittedSameNight, tickedByDefault } from "../src/lib/submit-all.ts";

const job = (id, changes = {}) => ({ id, state: "succeeded", observedAt: "2026-11-01", artifacts: [{ kind: "report", sha256: "a" }],
  quality: { radiusRatio: 0.1, radiusRatioUncertainty: 0.01, transitOutsideFrames: false }, submission: null, ...changes });

test("only finished reductions with a report that AAVSO does not hold are offered, oldest night first", () => {
  const jobs = [job("later", { observedAt: "2026-11-20" }), job("earlier", { observedAt: "2026-10-02" }),
    job("retry", { observedAt: "2026-11-05", submission: { state: "failed" } }), job("withdrawn", { observedAt: "2026-11-06", submission: { state: "removed" } }),
    job("sent", { submission: { state: "submitted" } }), job("sending", { submission: { state: "submitting" } }),
    job("unconfirmed", { submission: { state: "uncertain" } }), job("running", { state: "running" }), job("no-report", { artifacts: [{ kind: "plot" }] })];
  assert.deepEqual(submittable(jobs).map(item => item.id), ["earlier", "retry", "withdrawn", "later"]);
});

test("a weak fit or a transit EXOTIC did not place in the frames starts unticked", () => {
  assert.equal(submitByDefault(job("strong")), true);
  assert.equal(submitByDefault(job("weak", { quality: { radiusRatio: 0.05, radiusRatioUncertainty: 0.03, transitOutsideFrames: false } })), false);
  assert.equal(submitByDefault(job("outside", { quality: { radiusRatio: 0.1, radiusRatioUncertainty: 0.01, transitOutsideFrames: true } })), false);
  assert.equal(submitByDefault(job("unmeasured", { quality: null })), false);
});

test("a night AAVSO already holds, or a second run of one night, starts unticked", () => {
  const run = (id, changes = {}) => ({ id, state: "succeeded", target: "HAT-P-32 b", telescope: "Cecilia", observedAt: "2026-11-03T04:00:00Z",
    artifacts: [{ kind: "report" }], quality: { radiusRatio: 0.1, radiusRatioUncertainty: 0.01, transitOutsideFrames: false }, submission: null, ...changes });
  const sent = run("sent", { submission: { state: "submitted" } });
  const again = run("again"), fresh = run("fresh", { observedAt: "2026-11-05T04:00:00Z" }), twin = run("twin", { observedAt: "2026-11-05T05:00:00Z" });
  const other = run("other", { target: "WASP-12 b" }), scope = run("scope", { telescope: "Donald", observedAt: "2026-11-07T04:00:00Z" });
  const jobs = [sent, again, fresh, twin, other, scope];
  assert.equal(submittedSameNight(again, jobs), sent);
  assert.equal(submittedSameNight(run("x", { target: " hat-p-32 B " }), jobs), sent);
  for (const job of [fresh, other, scope, sent]) assert.equal(submittedSameNight(job, jobs), null, job.id);
  assert.equal(submittedSameNight(again, [run("failed", { submission: { state: "failed" } }), again]), null);
  assert.equal(submittedSameNight(run("undated", { observedAt: null }), jobs), null);
  assert.deepEqual([...tickedByDefault(submittable(jobs), jobs)].sort(), ["fresh", "other", "scope"]);
});
