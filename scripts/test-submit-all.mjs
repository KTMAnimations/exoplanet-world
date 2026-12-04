import test from "node:test";
import assert from "node:assert/strict";
import { resultsUnsaved, submittable, submitByDefault } from "../src/lib/submit-all.ts";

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

test("a browser run whose results have not reached the account is not ready to send", () => {
  assert.equal(resultsUnsaved({ id: "local", synced: false }), true);
  assert.equal(resultsUnsaved({ id: "saved", synced: true }), false);
  assert.equal(resultsUnsaved({ id: "read-from-account", synced: false, accountResults: true }), false);
  assert.equal(resultsUnsaved({ id: "account-run" }), false);
});
