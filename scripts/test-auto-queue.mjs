import test from "node:test";
import assert from "node:assert/strict";
import { autoRetryLater, recheckImports, catalogRetryAt, AUTO_STALL_NOTE, withoutStallNote, autoOpeningMessage, autoQueueSummary, autoReviewStop, autoStopPaused, retryFailedAuto, retryFailedImports, AUTO_ELSEWHERE_NOTE, AUTO_RUNNING_SILENT_MS, AUTO_HELD_NOTE, AUTO_INTERRUPTIONS, AUTO_RECLAIMS, AUTO_RETRIES, autoFailure, badDataReason, bulkBadData, AUTO_IMPORT_LIMIT, addAutoImport, autoImportKey, autoImportOutcome, parseAutoImports, removeAutoImport, settleAutoImport, AUTO_QUEUE_LIMIT, autoCandidate, autoQueueCounts, autoReady, autoStep, currentAutoItem, enqueueAuto, parseAutoQueue, reconcileAuto, resolveAutoQueue, updateAutoItem } from "../src/lib/auto-queue.ts";

const item = (id, changes = {}) => ({ id, name: `${id}.zip`, addedAt: 1, state: "waiting", execution: "browser", ...changes });

test("automatic imports can warm one queued target without changing their request or size limit", async () => {
  const { autoImportBody } = await import("../src/lib/auto-queue.ts");
  const run = { key: "lco:one", runId: "one", state: "waiting", name: "WASP-1", query: { target: "WASP-1 b" } };
  const next = { ...run, key: "liverpool:two", runId: "two", name: "WASP-19" };
  const body = { runId: run.runId, query: run.query, confirmImport: false, auto: true };
  const list = [run, { ...next, state: "failed" }, { ...next, state: "review" }, { ...next, checkAt: 123 }];
  assert.deepEqual(JSON.parse(autoImportBody(run, list, false)), body);
  assert.deepEqual(JSON.parse(autoImportBody(run, [...list, next], true)), { ...body, confirmImport: true, nextTarget: next.name });
  assert.deepEqual(JSON.parse(autoImportBody(run, [run, { ...next, name: "x".repeat(81) }], false)), body);
  const large = { ...run, query: "a".repeat(900) };
  assert.deepEqual(JSON.parse(autoImportBody(large, [large, { ...next, name: "é".repeat(70) }], false)), { ...body, query: large.query });
});

test("compressed imports interrupted by shared FITS settings retry once after an update", async () => {
  const { autoDownloadTurn } = await import("../src/lib/auto-queue.ts");
  for (const [archive, error] of [
    ["ESO", "Lossless compression check failed."],
    ["ESO", "Saved ESO downloads differ from the selected sequence. Start a new import."],
    ["NOIRLab", "Saved NOIRLab frame is unreadable. Start a new import."],
    ["NOIRLab", "This NOIRLab image geometry is not verified yet."],
    ["NOIRLab", "Lossless compression check failed for a NOIRLab frame."],
  ]) {
    const account = { id: "night", state: "failed", progress: 11, sourceName: archive + "-night.zip", error };
    const failed = item("night", { state: "failed", attempts: AUTO_RETRIES, note: error + " Tried 3 times.", retriedAt: Date.now() });
    const facts = () => ({ account, stored: false });
    const [retry] = reconcileAuto([failed], facts);
    assert.equal(retry.state, "waiting");
    assert.equal(autoReady(retry, facts()), true);
    assert.equal(autoStep(retry, undefined, account).kind, "again");
    const active = { ...account, id: "running", state: "running", updatedAt: new Date().toISOString() };
    assert.deepEqual(autoDownloadTurn([retry], [account, active], new Set(), false).candidates, []);
    const exhausted = { ...retry, attempts: AUTO_RETRIES };
    const stop = autoStep(exhausted, undefined, account);
    assert.equal(stop.state, "failed");
    const delivered = reconcileAuto([exhausted], () => ({ account: { ...account, state: "ready", error: null } }))[0];
    assert.equal(delivered.attempts, undefined);
    const restore = { ...account, inputs: { expired: true, restore: "archive" } };
    const expired = { ...failed, note: "Source data expired and could not be fetched again. Tried 3 times." };
    const [next] = reconcileAuto([expired], () => ({ account: restore }));
    assert.equal(next.state, "waiting");
    assert.equal(autoStep(next, undefined, restore).kind, "fetch");
    assert.equal(reconcileAuto([expired], facts)[0].state, "failed");
    assert.equal(reconcileAuto(parseAutoQueue(JSON.stringify([{ ...exhausted, ...stop }])), facts)[0].state, "failed");
    for (const override of [{ stored: true }, { account: { ...account, progress: 19 } },
      { account: { ...account, state: "cancelled" } }, { account: { ...account, execution: { runtime: "browser" } } },
      { account: { ...account, sourceName: "LCO-night.zip" } }, { account: { ...account, reviewedBy: "person" } }])
      assert.equal(reconcileAuto([failed], () => ({ ...facts(), ...override }))[0].state, "failed");
    assert.equal(reconcileAuto([{ ...failed, bad: "Wrong filter" }], facts)[0].state, "failed");
    assert.equal(reconcileAuto([{ ...failed, note: "Different error" }], facts)[0].state, "failed");
  }
});

test("one prior calibration stop can search for matching dome flats before publication", () => {
  const error = "A NOIRLab flat frame is saturated or underexposed. Choose another night.";
  const account = { state: "failed", sourceName: "NOIRLab-night.zip", progress: 3, error };
  const failed = item("old", { state: "failed", note: error, bad: "Unusable flat frames" });
  const facts = () => ({ account, stored: false });
  const [retry] = reconcileAuto([failed], facts);
  assert.equal(retry.state, "waiting");
  assert.equal(retry.flatRecovery, "pending");
  assert.deepEqual(autoStep(retry, undefined, account), { kind: "again", delivery: true });
  const tried = { ...retry, flatRecovery: "tried" };
  const result = autoStep(tried, undefined, account);
  assert.equal(result.bad, "Unusable flat frames");
  assert.equal(reconcileAuto([{ ...tried, ...result }], facts)[0].state, "failed");
  for (const change of [{ state: "cancelled" }, { reviewedBy: "person" }, { reviewedBy: "auto" }, { progress: 19 },
    { inputs: { expired: true } }, { execution: { runtime: "browser" } }, { sourceName: "LCO-night.zip" }, { error: "Different" }])
    assert.equal(reconcileAuto([failed], () => ({ account: { ...account, ...change } }))[0].state, "failed");
  assert.equal(reconcileAuto([failed], () => ({ account, stored: true }))[0].state, "failed");
  assert.equal(autoStep(retry, account, account, true).bad, "Unusable flat frames");
});

test("SOAR detector updates revisit only automatic tracking failures and missed targets", async () => {
  const { NOIRLAB_RETRY_VERSION } = await import("../src/lib/auto-queue.ts");
  const job = { state: "ready", sourceName: "NOIRLab-night.zip", telescope: "SOAR 4.1 m" };
  const old = item("old", { state: "failed", noirlabRetryVersion: 6, bad: "Target star not found",
    note: "The target star was not located on the solved image. Select it yourself." });
  const error = "EXOTIC lost the target star in 19 of 189 frames. Check the target position and image alignment.";
  const lost = { ...old, note: error, bad: "Target lost", rotationRecovery: "tried" };
  const failed = { ...job, state: "failed", error, reviewedBy: "auto", execution: { runtime: "browser", deviceId: "here", attempt: "a" } };
  for (const [item, account] of [[old, job], [lost, failed]]) {
    const facts = () => ({ account, stored: true });
    const [retry] = reconcileAuto([item], facts);
    assert.equal(retry.state, "waiting");
    assert.equal(retry.bad, undefined);
    assert.equal(retry.noirlabRetryVersion, NOIRLAB_RETRY_VERSION);
    assert.equal(autoStep(retry, account, account, true).kind, item === old ? "review" : "restore");
    assert.equal(reconcileAuto([{ ...item, noirlabRetryVersion: NOIRLAB_RETRY_VERSION }], facts)[0].state, "review");
    for (const override of [{ telescope: "CTIO 0.9 m" }, { sourceName: "Liverpool-night" }, { reviewedBy: "person" }, { state: "cancelled" }])
      assert.equal(reconcileAuto([item], () => ({ account: { ...account, ...override }, stored: true }))[0].state, "review");
    assert.equal(reconcileAuto([{ ...item, execution: "server" }], facts)[0].state, "review");
  }
  const copy = { ...failed, inputs: { expired: false } };
  const [reclaim] = reconcileAuto([lost], () => ({ account: copy, stored: false }), Date.now(), "here");
  assert.equal(autoStep(reclaim, undefined, copy, false, "here").kind, "reclaim");
  const timeout = { ...old, note: "Plate solving failed. Local Astrometry.net did not finish within its time limit.", bad: undefined };
  assert.equal(reconcileAuto([timeout], () => ({ account: job, stored: true }))[0].state, "failed");
});

test("a confirmed missing browser archive is refetched without moving the reduction or retrying indefinitely", () => {
  const current = item("night", { state: "working", attempts: AUTO_RETRIES });
  const failed = { state: "failed", attempt: "first", adoptReceipt: "proof", sourceUnavailable: true,
    sourceName: "MicroObservatory-test.zip", progress: 1, error: "Original file unavailable. Reconnect it." };
  assert.deepEqual(autoStep(current, failed, failed, true), { kind: "recover-archive", attempt: "first" });
  assert.equal(autoStep({ ...current, sourceAttempts: AUTO_RETRIES }, failed, failed, true).kind, "recover-archive");
  assert.equal(autoStep({ ...current, sourceAttempts: AUTO_RETRIES + 1 }, failed, failed, true).state, "failed");
  assert.equal(autoStep(current, failed, { state: "succeeded" }, true).state, "done");
  assert.equal(autoStep(current, failed, { state: "cancelled" }, true).state, "review");
  assert.equal(autoStep({ ...current, execution: "server" }, failed, failed, true).state, "failed");
  for (const changes of [{ sourceName: "uploaded.zip" }, { adoptReceipt: undefined }, { attempt: undefined }, { sourceUnavailable: false }]) {
    assert.notEqual(autoStep(current, { ...failed, ...changes }, failed, true).kind, "recover-archive");
  }
});

test("older missing-file failures recheck the local original once before recovery", () => {
  const stalled = item("night", { state: "failed", attempts: AUTO_RETRIES, note: "Stopped" });
  const failed = { state: "failed", sourceName: "MicroObservatory-night.zip", progress: 1, message: "Could not open Local processing",
    error: "A requested file or directory could not be found at the time an operation was processed.",
    execution: { runtime: "browser", attempt: "a", deviceId: "this" } };
  const facts = () => ({ account: failed, stored: true });
  const [retry] = reconcileAuto([stalled], facts);
  assert.equal(retry.state, "waiting");
  assert.equal(retry.execution, "browser");
  assert.equal(autoStep(retry, failed, failed, true).kind, "restore");
  assert.equal(autoStep(retry, undefined, failed, false, "this").kind, "reclaim");
  assert.equal(reconcileAuto([{ ...retry, state: "failed" }], facts)[0].state, "failed");
  assert.equal(reconcileAuto([{ ...stalled, bad: "Too few frames" }], facts)[0].state, "failed");
  for (const changes of [{ sourceName: "upload.zip" }, { progress: 30 }, { message: "Could not restore the saved review" },
    { error: "Missing review file" }, { state: "cancelled" }, { execution: null }]) {
    assert.equal(reconcileAuto([stalled], () => ({ account: { ...failed, ...changes }, stored: true }))[0].state, "failed");
  }
});

test("mixed detector gains stop the current fit without marking frames as bad", () => {
  const current = item("night", { state: "working" });
  const note = "Select frames with the same detector gain before retrying.";
  assert.equal(autoReviewStop({ message: note }).state, "review");
  for (const key of ["GAIN", "CCDGAIN"]) {
    const error = `Retained science frames have different ${key}; reduce each detector/filter group separately.`;
    const failed = { state: "failed", sourceName: "LCO-night.zip", progress: 19, error };
    const step = autoStep(current, failed, undefined, true);
    assert.deepEqual(step, { kind: "settle", state: "review", note });
    assert.equal(autoCandidate(failed, true), false);
    assert.equal(badDataReason(failed), null);
    const queue = parseAutoQueue(JSON.stringify([{ ...current, ...step }, item("next")]));
    assert.equal(queue[0].state, "review");
    assert.equal(currentAutoItem(queue).id, "next");
  }
  assert.equal(autoFailure({ error: "Could not fetch a GAIN header." }).kind, "retry");
});

test("legacy orbit failures get one automatic retry with the new solver", () => {
  const now = Date.parse("2026-12-31T21:00:00Z");
  const error = "Failed to find a solution in 10000 loops";
  const failed = { state: "failed", progress: 75, error, reviewedBy: "auto", sourceName: "LCO-K2-22-night.zip",
    updatedAt: "2026-12-31T17:15:25Z", execution: { runtime: "browser", deviceId: "here", attempt: "old" },
    inputs: { expired: true, restore: "archive" } };
  const previous = item("night", { state: "failed", attempts: 2, note: error + " Tried 3 times." });
  const recover = (account, stored = false) => reconcileAuto([previous], () => ({ account, stored }), now, "here")[0];
  assert.equal(recover({ ...failed, inputs: undefined }), previous);
  for (const progress of [75, 76]) {
    const account = { ...failed, progress };
    const retry = recover(account);
    assert.equal(retry.state, "waiting");
    assert.equal(autoCandidate(account, false, "here", now), true);
    assert.equal(autoCandidate({ ...account, execution: undefined, updatedAt: undefined }, true, "here", now, account), true);
    assert.equal(autoCandidate(account, true, "here", now, null), false);
    assert.equal(autoCandidate({ ...account, inputs: undefined }, false, "here", now), false);
    assert.equal(bulkBadData(account, "Bad data"), null);
    assert.equal(autoStep(retry, undefined, account, false, "here", now).kind, "reclaim");
    assert.equal(autoStep(retry, undefined, { ...account, execution: null, state: "ready" }).kind, "fetch");
    assert.equal(autoStep(retry, account, account, true).kind, "restore");
    const stopped = autoStep({ ...retry, attempts: 1 }, account, account, true);
    assert.equal(stopped.state, "review");
    assert.equal(parseAutoQueue(JSON.stringify([{ ...retry, ...stopped }]))[0].state, "review");
    assert.equal(autoStep(retry, account, { ...account, state: "succeeded" }, true).state, "done");
    assert.equal(autoStep(retry, account, { ...account, reviewedBy: "person" }, true).state, "review");
    assert.equal(bulkBadData(account), null);
  }
  for (const change of [{ reviewedBy: "person" }, { submission: {} }, { state: "cancelled" },
    { sourceName: "user.zip" }, { updatedAt: "2026-12-31T19:00:00Z" }, { updatedAt: undefined },
    { inputs: { restore: "upload", expired: true } }, { progress: 24 }]) {
    assert.notEqual(recover({ ...failed, ...change }).state, "waiting");
  }
  assert.equal(autoFailure({ ...failed, progress: 24 }).kind, "retry");
  assert.equal(autoCandidate({ ...failed, updatedAt: "2026-12-31T19:00:00Z" }, false, "here", now), false);
  assert.equal(autoStep(item("other"), { ...failed, error: "NetworkError" }, failed, true).kind, "restore");
});

test("old WD 1856 grid failures restore once from browser storage or the archive", () => {
  const now = Date.parse("2027-01-01T03:00:00Z");
  const error = "QhullError: QH6154 Qhull precision error: Initial simplex is flat (facet 1 is coplanar with the interior point)";
  const failed = { state: "failed", progress: 24, error, reviewedBy: "auto", sourceName: "LCO-WD 1856+534 b-2024-08-06.zip",
    updatedAt: "2026-12-31T16:05:33Z", execution: { runtime: "browser", deviceId: "here", attempt: "old" },
    inputs: { expired: true, restore: "archive" } };
  const note = "Limb darkening could not be calculated with the available stellar parameters.";
  const previous = item("night", { state: "failed", exhausted: true, attempts: 2, note });
  const recover = (account, entry = previous, local) => resolveAutoQueue([entry], () => ({ account, local, stored: !!local }), now, "here")[0];
  const retry = recover(failed);
  assert.equal(retry.state, "waiting");
  assert.equal(retry.dwarfRecovery, true);
  assert.equal(retry.exhausted, undefined);
  assert.equal(recover(failed, retry), retry);
  assert.equal(autoReady(retry, { account: failed, stored: false }, "here", now), true);
  assert.equal(autoCandidate(failed, false, "here", now), true);
  assert.equal(autoStep(retry, undefined, failed, false, "here", now).kind, "reclaim");
  assert.equal(autoStep(retry, undefined, { ...failed, execution: null, state: "ready" }).kind, "fetch");
  const account = { ...failed, sourceName: "LCO-WD 1856+534-2023-11-18.zip", inputs: undefined };
  const local = { ...account, attempt: "old", execution: undefined, updatedAt: undefined };
  assert.equal(autoCandidate(local, true, "here", now, account), true);
  assert.equal(autoCandidate(local, true, "elsewhere", now, account), false);
  assert.equal(recover(account, previous, local).state, "waiting");
  assert.equal(autoStep(retry, local, account, true, "here").kind, "restore");
  assert.equal(autoStep(retry, { ...local, sourceUnavailable: true, adoptReceipt: "saved" }, account, true, "here").kind, "recover-archive");
  assert.equal(autoStep(retry, local, { ...account, state: "succeeded" }, true).state, "done");
  assert.equal(autoStep(retry, local, { ...account, reviewedBy: "person" }, true).state, "review");
  const stopped = autoStep({ ...retry, attempts: 1 }, local, account, true);
  assert.equal(stopped.state, "review");
  assert.equal(recover(account, { ...previous, ...stopped }, local).state, "waiting");
  const [again] = parseAutoQueue(JSON.stringify([{ ...retry, ...stopped }]));
  assert.equal(recover(account, again, local).state, "failed");
  assert.equal(recover(failed, { ...previous, dwarfRecovery: true }).state, "failed");
  for (const change of [{ reviewedBy: "person" }, { submission: {} }, { state: "cancelled" }, { execution: null },
    { sourceName: "LCO-WD 1856+535 b-2024-08-06.zip" }, { updatedAt: "2027-01-01T02:05:00Z" },
    { inputs: undefined }, { error: "ValueError: WD 1856+534 limb darkening is unavailable for this passband." }]) {
    const other = { ...failed, ...change };
    assert.equal(recover(other), previous);
    if (other.state === "failed") assert.equal(autoCandidate(other, false, "here", now), false);
  }
  assert.equal(recover({ ...failed, progress: 25 }), previous);
  for (const change of [{ reviewedBy: "person" }, { submission: {} }, { attempt: "different" }, { sourceName: "other.zip" }])
    assert.equal(recover(account, previous, { ...local, ...change }), previous);
  assert.equal(autoFailure({ progress: 24, error: "WD 1856+534 limb darkening requires stellar parameters and uncertainties." }).kind, "person");
});

test("older exhausted gain and limb-darkening failures retain their specific cause", () => {
  for (const [progress, error] of [[24, "QhullError: QH6154 Qhull precision error: Initial simplex is flat"],
    [19, "Retained science frames have different GAIN; reduce each detector/filter group separately."]]) {
    const account = { state: "failed", progress, error, reviewedBy: "auto", sourceName: "LCO-night.zip",
      execution: { runtime: "browser", deviceId: "here", attempt: "old" } };
    const previous = item("night", { state: "failed", attempts: 2, note: error + " Tried 3 times." });
    const [review] = reconcileAuto([previous], () => ({ account, stored: true }));
    assert.equal(review.state, "review");
    assert.equal(parseAutoQueue(JSON.stringify([review]))[0].state, "review");
    assert.equal(autoCandidate(account, false, "here"), false);
    assert.equal(bulkBadData(account), null);
  }
});

test("a flat limb-darkening grid needs review without repeating the run or blaming the frames", () => {
  const error = "QhullError: QH6154 Qhull precision error: Initial simplex is flat (facet 1 is coplanar with the interior point)";
  const job = { state: "failed", progress: 24, sourceName: "LCO-WD 1856+534 b-2024-08-06.zip", error };
  const current = item("night", { state: "working" });
  const step = autoStep(current, job, undefined, true);
  assert.deepEqual(step, { kind: "settle", state: "review", note: "Limb darkening could not be calculated. Review the stellar parameters." });
  assert.equal(parseAutoQueue(JSON.stringify([{ ...current, ...step }]))[0].state, "review");
  assert.equal(autoCandidate(job, true), false);
  assert.equal(badDataReason(job), null);
  for (const other of [{ progress: 30 }, { progress: undefined }, { error: "QhullError: QH6006 other error" }, { error: "NetworkError" }]) {
    assert.deepEqual(autoStep(current, { ...job, ...other }, undefined, true), { kind: "restore", count: "attempts" });
  }
});

test("a review that skipped the candidate lookup gets exactly one new attempt", () => {
  const message = "Insufficient candidate information: Stellar or orbital parameters are missing. Review fit parameters.";
  const previous = item("night", { state: "review", rechecked: true, note: message });
  const [retry] = parseAutoQueue(JSON.stringify([previous]));
  assert.equal(retry.state, "waiting");
  const stopped = { ...retry, ...autoReviewStop({ message }) };
  assert.equal(parseAutoQueue(JSON.stringify([stopped]))[0].state, "review");
  assert.equal(parseAutoQueue(JSON.stringify([{ ...previous, ...autoReviewStop({ message }) }]))[0].state, "review");
});

test("legacy catalog checks use a complete designation or reopen once instead of waiting forever", () => {
  const message = "Insufficient candidate information: Stellar or orbital parameters are missing. Review fit parameters.";
  const old = item("unnamed", autoReviewStop({ message }));
  const ready = { state: "ready", target: "TOI-123", sourceName: "LCO-night.zip" };
  const resolve = (entry, account = ready) => resolveAutoQueue([entry], () => ({ stored: false, account }), 120)[0];
  for (const entry of [old, { ...old, state: "waiting", checkAt: 0 }]) {
    const identified = resolve(entry, { ...ready, target: "TOI-123.01" });
    assert.deepEqual([identified.state, identified.candidate, identified.checkAt], ["waiting", "TOI-123.01", 0]);
    assert.equal(resolve(identified), identified);
    const retry = resolve(entry);
    assert.equal(autoReady(retry, { account: ready, stored: false }), true);
    const [saved] = parseAutoQueue(JSON.stringify([{ ...retry, ...autoReviewStop({ message }) }]));
    const closed = resolve(saved);
    assert.deepEqual([closed.state, closed.exhausted, closed.checkAt, closed.bad], ["failed", true, undefined, undefined]);
    assert.equal(resolve(closed), closed);
    for (const protectedJob of [{ reviewedBy: "person" }, { submission: {} }, { state: "cancelled" }]) {
      assert.equal(resolve(entry, { ...ready, ...protectedJob }).state, "failed");
    }
    assert.equal(resolve(entry, { ...ready, state: "succeeded" }).state, "done");
  }
});

test("outages retry at increasing intervals without occupying the worker or marking the data bad", () => {
  for (const message of ["Comparison-star check failed. Gaia lookup failed; Gaia color and quality checks are unavailable.",
    "Comparison-star check failed. AAVSO comparison-star lookup is unavailable.",
    "Comparison-star check failed. VSX lookup failed. Known-variable screening is incomplete.",
    "Comparison-star check failed. Gaia catalog lookup is unavailable.",
    "Plate solving failed. Gaia catalog lookup is unavailable. Try again shortly.",
    "The catalog lookup did not finish.", "Comparison-star checks did not finish. Try again shortly.",
    "The target check did not finish.", "Could not check published transit times.",
    "Could not check for other planets’ transits in these frames.",
    "Target catalog unavailable. Try again shortly."]) {
    let run = item("blocked", { state: "failed", note: message, stops: 4, retriedAt: 100 });
    [run] = parseAutoQueue(JSON.stringify([run]));
    assert.equal(run.state, "waiting");
    const ready = { account: { state: "ready" }, stored: true };
    run = item("blocked");
    let now = 50_000_000;
    for (const minutes of [1, 3, 10, 30, 30, 30]) {
      run = { ...run, ...autoReviewStop({ message }, run, now) };
      assert.equal(run.state, "waiting");
      assert.equal(run.bad, undefined);
      assert.equal(currentAutoItem([run, item("next")], entry => autoReady(entry, ready, "here", now)).id, "next");
      now += minutes * 60_000;
      assert.equal(autoReady(run, ready, "here", now - 1), false);
      assert.equal(autoReady(run, ready, "here", now), true);
    }
  }
});

test("a second tab waits for the observation lock without consuming recovery attempts", async () => {
  const { autoOpenFailure } = await import("../src/lib/auto-queue.ts");
  const message = "This observation is open in another tab.";
  const ready = { account: { state: "ready" }, stored: true };
  const [reopened] = reconcileAuto([item("held", { state: "failed", note: message })], () => ready, 2000, "here");
  assert.equal(reopened.state, "waiting");
  const later = { ...reopened, ...autoOpenFailure(reopened, message, 2000) };
  assert.equal(autoReady(later, ready, "here", 61999), false);
  assert.equal(autoReady(later, ready, "here", 62000), true);
  assert.equal(later.openAttempts, 0);
  assert.equal(later.attempts, undefined);
});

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
  assert.deepEqual(autoQueueCounts(items), { waiting: 0, working: 0, done: 1, failed: 1, bad: 1 });
  assert.deepEqual(autoQueueCounts([...items, { ...items[2], id: "d", bad: "Target saturated throughout" }]), { waiting: 0, working: 0, done: 1, failed: 1, bad: 2 });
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

test("finished history cannot push new work or recovery attempts out of a saved queue", () => {
  const completed = Array.from({ length: 601 }, (_, i) => item(`past-${i}`, { state: "done" }));
  const failed = item("failed", { state: "failed", exhausted: true, note: "No transit in these frames." });
  const first = enqueueAuto([...completed, failed], { id: "new", name: "first", execution: "browser" }, 600);
  const saved = [...first, item("retry", { recovery: "registration", attempts: 1 })];
  const read = parseAutoQueue(JSON.stringify(saved));
  assert.equal(read.length, saved.length);
  assert.deepEqual(read.slice(-3), saved.slice(-3));
  assert.equal(currentAutoItem(read)?.id, "new");
  const advanced = parseAutoQueue(JSON.stringify(updateAutoItem(read, "new", { state: "done" })));
  assert.equal(currentAutoItem(advanced)?.id, "retry");
  assert.deepEqual(autoQueueCounts(advanced), { waiting: 1, working: 0, done: 602, failed: 0, bad: 1 });
});

test("resuming keeps pending checks and restarts only retryable observations", () => {
  const items = [item("a", { state: "done" }), item("b", { state: "working" }), item("c"), item("d", { state: "review" }), item("e", { state: "failed" })];
  assert.deepEqual(retryFailedAuto(items).map(entry => entry.state), ["done", "working", "waiting", "review", "waiting"]);
  const untouched = items.slice(0, 3);
  assert.equal(retryFailedAuto(untouched), untouched);
  assert.equal(updateAutoItem(items, "c", { state: "waiting" }), items);
});

test("a downloaded observation runs before one still downloading, and the one a person has open is left alone", () => {
  const items = [item("downloading"), item("open"), item("ready"), item("later")];
  const facts = { downloading: { account: { state: "running", progress: 4 }, stored: false }, open: { account: { state: "ready", progress: 18 }, stored: false },
    ready: { account: { state: "ready", progress: 18 }, stored: false }, later: { stored: true } };
  const ready = entry => autoReady(entry, facts[entry.id]);
  assert.equal(currentAutoItem(items, ready, "open").id, "ready");
  assert.equal(currentAutoItem(items, ready).id, "open");
  //nothing ready so queue waits
  assert.equal(currentAutoItem([item("downloading")], ready), null);
  //started run stays current
  assert.equal(currentAutoItem([item("downloading"), item("ready"), item("later", { state: "working" })], ready, "later").id, "later");
  //held elsewhere so ready only for server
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
  for (const state of ["succeeded", "cancelled"]) assert.equal(autoCandidate({ state, progress: 100 }, true), false);
  //failed runs retry unless data blocks
  assert.equal(autoCandidate({ state: "failed", progress: 60, error: "The browser science worker stopped. Retry to restore the observation." }, true), true);
  assert.equal(autoCandidate({ state: "failed", progress: 5, error: "Could not download an LCO image. Retry the import; no frames were skipped." }, false), true);
  assert.equal(autoCandidate({ state: "failed", progress: 60, error: "No usable target measurement was found in any retained frame." }, true), false);
  assert.equal(autoCandidate({ state: "failed", progress: 60, error: "NASA recognizes the selected identity but has no transiting-planet parameter row." }, true), false);
  assert.equal(autoCandidate({ state: "failed", progress: 60, error: "EXOTIC stopped.", execution: { runtime: "browser" } }, false), false);
  assert.equal(autoCandidate({ state: "running", progress: 40 }, true), false);
});

test("a delayed refusal keeps the exhausted run clearable while other deletions finish", () => {
  const now = 1_000_000;
  const stop = item("refused", { state: "failed", exhausted: true, reviewReason: "Too few usable frames", recovery: "registration" });
  const other = item("confirmed", { state: "failed", bad: "Target saturated throughout" });
  const pending = resolveAutoQueue([stop, other, item("gone")], () => undefined, now, null, new Set(["refused", "confirmed"]));
  assert.deepEqual(pending, [stop, other]);
  const listed = resolveAutoQueue(pending, id => id === "refused" ? { account: { state: "ready" }, stored: false } : undefined, now + 5000);
  assert.deepEqual(listed, [stop]);
  assert.equal(autoQueueSummary(listed, []), "1 bad data");
  assert.equal(retryFailedAuto(listed), listed);
  assert.deepEqual(resolveAutoQueue(listed, () => undefined, now + 6000), []);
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
    ["import-failed", "waiting", undefined], ["stopped", "review", "Stopped."], ["kept", "waiting", undefined], ["running", "working", undefined]]);
  assert.equal(reconcileAuto(next, id => known[id] ?? { stored: true }, now), next);
  //failed import retries after a pause
  assert.equal(autoReady(item("import-failed"), known["import-failed"], null, now), true);
  assert.equal(autoReady(item("import-failed", { retriedAt: now - 5_000 }), known["import-failed"], null, now), false);
  assert.equal(autoReady(item("import-failed", { retriedAt: now - 90_000 }), known["import-failed"], null, now), true);
  //keep stopped entry unless tab sees it
  const stopped = [item("a", { state: "failed", note: "The tab closed during computation." }), item("b", { state: "review", note: "Choose an EXOTIC filter." })];
  const stale = { account: { state: "running", progress: 40, execution: { runtime: "browser" } }, stored: true };
  assert.equal(reconcileAuto(stopped, () => stale, now), stopped);
  assert.deepEqual(reconcileAuto(stopped, () => ({ ...stale, local: { state: "running", progress: 40 } }), now), []);
  assert.deepEqual(reconcileAuto(stopped, () => ({ account: { state: "running", progress: 40 }, stored: false }), now), []);
});

test("a saved queue is read back and anything else is dropped", () => {
  const saved = [item("a"), { id: "broken" }, item("b", { state: "nonsense" }), item("c", { execution: "laptop" })];
  assert.deepEqual(parseAutoQueue(JSON.stringify(saved)).map(entry => entry.id), ["a"]);
  assert.deepEqual(parseAutoQueue("not json"), []);
  assert.deepEqual(parseAutoQueue(JSON.stringify({ id: "a" })), []);
  assert.deepEqual(parseAutoQueue(null), []);
});

test("frames that expired before an observation's turn are fetched again from the archive; an upload needs its file", () => {
  const archive = { state: "ready", progress: 18, inputs: { expired: true, restore: "archive" } };
  const upload = { state: "ready", progress: 18, inputs: { expired: true, restore: "upload" } };
  for (const execution of ["browser", "server"]) {
    const queued = item("a", { execution });
    assert.deepEqual(autoStep(queued, undefined, archive), { kind: "fetch" }, execution);
    assert.deepEqual(autoStep(queued, undefined, { ...archive, state: "failed", error: "Import failed." }), { kind: "fetch" }, execution);
    assert.deepEqual(autoStep(queued, undefined, upload), { kind: "settle", state: "failed", note: "Source data expired. Upload the file again." }, execution);
    assert.equal(autoStep({ ...queued, attempts: AUTO_RETRIES }, undefined, archive).state, "failed", execution);
    //held frames or saved copy open normally
    assert.notEqual(autoStep(queued, undefined, { ...archive, inputs: { expired: false, restore: "archive" } }).kind, "fetch", execution);
  }
  assert.deepEqual(autoStep(item("a"), undefined, archive, true), { kind: "open" });
  //wait a minute after a fetch request
  assert.equal(autoReady(item("a"), { account: archive, stored: false }, null, 1_000_000), true);
  assert.equal(autoReady(item("a", { retriedAt: 990_000 }), { account: archive, stored: false }, null, 1_000_000), false);
  assert.equal(autoReady(item("a", { retriedAt: 900_000 }), { account: archive, stored: false }, null, 1_000_000), true);
  //rerun rows stopped on expired frames
  const stopped = item("a", { state: "failed", note: "Restore this observation's inputs before opening browser execution." });
  const [again] = parseAutoQueue(JSON.stringify([stopped]));
  assert.equal(again.state, "waiting");
  assert.equal(again.refetched, true);
  assert.deepEqual(parseAutoQueue(JSON.stringify([{ ...stopped, refetched: true }]))[0].state, "failed");
});

test("temporary space and archive failures never exhaust an expired download", () => {
  const now = 1_900_000;
  const failed = item("a", { state: "failed", attempts: AUTO_RETRIES, retriedAt: now,
    note: "Source data expired and could not be fetched again. Tried 3 times." });
  const job = { id: "a", sourceName: "NOIRLab-night.zip", state: "failed", progress: 3, inputs: { expired: true, restore: "archive" },
    error: "This complete sequence needs about 2.3 GB free for import, review and reduction; 2.3 GB is available." };
  const recover = (account, stored = false, entry = failed) => reconcileAuto([entry], () => ({ account, stored }), now)[0];
  for (const [error, wait] of [[job.error, 300_000], ["Storage is low. Try again when space is available.", 300_000],
    ["NOIRLab is responding too slowly.", 60_000]]) {
    const account = { ...job, error };
    const queued = recover(account);
    assert.equal(queued.state, "waiting");
    assert.equal(queued.note, undefined);
    assert.equal(queued.deliveryAttempts, 1);
    assert.equal(autoReady(queued, { account, stored:false }, null, now + wait - 1), false);
    assert.equal(autoReady(queued, { account, stored:false }, null, now + wait), true);
    for (const deliveryAttempts of [1, 3, 12]) {
      assert.deepEqual(autoStep({ ...queued, deliveryAttempts }, undefined, account), { kind:"fetch", delivery:true });
    }
    assert.equal(autoStep(queued, undefined, { ...account, inputs: { expired:false }, state:"ready" }).kind, "open");
    assert.equal(autoStep(queued, undefined, { ...account, error:"Wrong digest." }).state, "failed");
  }
  for (const change of [{ sourceName:"file.zip" }, { progress:19 }, { reviewedBy:"person" }, { inputs:{ expired:false } },
    { inputs:{ expired:true, restore:"upload" } }, { execution:{ runtime:"browser" } }, { error:"Wrong digest." }]) {
    assert.equal(recover({ ...job, ...change }).state, "failed");
  }
  assert.equal(recover(job, true).state, "failed");
  assert.equal(recover(job, false, { ...failed, bad:"Target lost" }).state, "review");
  assert.equal(recover(job, false, { ...failed, note:"Stopped." }).state, "failed");
});

test("an archive import waits for the account's download, then opens in this browser", () => {
  const queued = item("a");
  assert.deepEqual(autoStep(queued, undefined, { state: "queued", progress: 4, message: "Downloading FITS 3 of 90" }), { kind: "wait", message: "Downloading FITS 3 of 90" });
  assert.deepEqual(autoStep(queued, undefined, { state: "queued", progress: 2, message: "Waiting for FITS inspection" }), { kind: "wait", message: "Waiting for FITS inspection" });
  assert.deepEqual(autoStep(queued, undefined, { state: "ready", progress: 18 }), { kind: "open" });
  //failed import retries a set count
  const failedImport = { state: "failed", progress: 6, error: "Could not download an LCO image. Retry the import; no frames were skipped." };
  assert.deepEqual(autoStep(queued, undefined, failedImport), { kind: "again" });
  assert.deepEqual(autoStep({ ...queued, attempts: AUTO_RETRIES }, undefined, failedImport),
    { kind: "settle", state: "failed", note: `Could not download an LCO image. Retry the import; no frames were skipped. Tried ${AUTO_RETRIES + 1} times.` });
  assert.deepEqual(autoStep(queued, undefined, { state: "failed", progress: 6, error: "At least five frames are needed for a reduction." }),
    { kind: "settle", state: "failed", note: "At least five frames are needed for a reduction.", bad: "Too few frames" });
  //record not loaded so request fails
  assert.deepEqual(autoStep(queued, undefined, undefined), { kind: "wait", message: "Opening" });
  //zip saved in browser opens without record
  assert.deepEqual(autoStep(queued, undefined, undefined, true), { kind: "open" });
  assert.deepEqual(autoStep(queued, undefined, { state: "running", progress: 8, execution: { runtime: "browser" } }, true), { kind: "open" });
  //held elsewhere so lane goes to next
  assert.deepEqual(autoStep(queued, undefined, { state: "ready", progress: 18, execution: { runtime: "browser" } }), { kind: "settle", state: "waiting", note: AUTO_ELSEWHERE_NOTE });
});

test("a browser observation is reviewed when ready and finished only once its results are saved", () => {
  const working = item("a", { state: "working" });
  assert.deepEqual(autoStep(working, { state: "queued", progress: 3, message: "Reading FITS headers 3 of 90" }, undefined), { kind: "wait", message: "Reading FITS headers 3 of 90" });
  assert.deepEqual(autoStep(working, { state: "ready", progress: 18 }, undefined), { kind: "review" });
  assert.deepEqual(autoStep(working, { state: "running", progress: 40, message: "Registered 30 of 90 frames" }, undefined), { kind: "wait", message: "Registered 30 of 90 frames" });
  assert.deepEqual(autoStep(working, { state: "succeeded", progress: 100, synced: false, syncError: "" }, undefined), { kind: "wait", message: "Saving results" });
  assert.deepEqual(autoStep(working, { state: "succeeded", progress: 100, synced: true, syncError: "" }, undefined), { kind: "settle", state: "done" });
  assert.deepEqual(autoStep(working, { state: "succeeded", progress: 100, synced: false, syncError: "offline" }, undefined),
    { kind: "settle", state: "waiting", saving: true, note: "offline" });
  assert.deepEqual(autoStep(working, { state: "cancelled", progress: 40 }, undefined), { kind: "settle", state: "review", note: "Stopped." });
});

test("a saved fit reopens for upload only and stays unfinished until the account has it", () => {
  const local = { state: "succeeded", synced: false, syncError: "offline" };
  const old = item("night", { state: "done", note: "Results not saved to the account: offline" });
  const known = { account: { state: "ready" }, stored: true, unsaved: true };
  assert.equal(autoCandidate(local, true), true);
  assert.equal(autoCandidate({ ...local, accountResults: true }, true), false);
  assert.equal(autoCandidate(local, false), false);
  const [pending] = reconcileAuto([old], () => known);
  assert.equal(pending.state, "waiting");
  assert.equal(pending.saving, true);
  assert.equal(autoStep(pending, undefined, known.account, true).kind, "open");
  assert.equal(autoStep(pending, local, known.account, true).saving, true);
  assert.equal(autoStep(pending, { ...local, syncError: "" }, known.account, true).message, "Saving results");
  const inProgress = [{ ...pending, openAfter: 60000, note: "offline" }];
  assert.equal(reconcileAuto(inProgress, () => ({ ...known, local })), inProgress);
  assert.equal(autoReady(inProgress[0], known, null, 12000), false);
  const [saved] = reconcileAuto(inProgress, () => ({ ...known, unsaved: false, local: { ...local, synced: true } }));
  assert.equal(saved.state, "done");
  assert.equal(saved.note, undefined);
  assert.equal(saved.saving, undefined);
  assert.equal(autoStep(pending, local, { state: "succeeded" }, true).state, "done");
  assert.equal(reconcileAuto([old], () => ({ ...known, account: { state: "cancelled" } }))[0].state, "done");
});

test("a run cut off by a reload is restored each time, and a failed run is run again unless its data is the reason", () => {
  const working = item("a", { state: "working" });
  const interrupted = { state: "failed", progress: 40, message: "Browser run interrupted", error: "The tab closed during computation. Retry to restore the observation." };
  assert.deepEqual(autoStep(working, interrupted, undefined), { kind: "restore", count: "interruptions" });
  //later reloads restore too
  assert.deepEqual(autoStep({ ...working, interruptions: 3, attempts: AUTO_RETRIES }, interrupted, undefined), { kind: "restore", count: "interruptions" });
  assert.deepEqual(autoStep({ ...working, interruptions: AUTO_INTERRUPTIONS }, interrupted, undefined),
    { kind: "settle", state: "failed", note: "The tab closed during computation. Retry to restore the observation." });

  //non data failures rerun then give up
  const stoppedWorker = { state: "failed", progress: 83, message: "EXOTIC stopped", error: "The browser science worker stopped. Retry to restore the observation." };
  assert.deepEqual(autoStep(working, stoppedWorker, undefined), { kind: "restore", count: "attempts" });
  assert.deepEqual(autoStep({ ...working, attempts: 1 }, stoppedWorker, undefined), { kind: "restore", count: "attempts" });
  assert.deepEqual(autoStep({ ...working, attempts: AUTO_RETRIES }, stoppedWorker, undefined),
    { kind: "settle", state: "failed", note: `The browser science worker stopped. Retry to restore the observation. Tried ${AUTO_RETRIES + 1} times.` });

  //data is the cause so no rerun
  const unmeasurable = { state: "failed", progress: 60, message: "EXOTIC stopped", error: "No usable target measurement was found in any retained frame." };
  assert.deepEqual(autoStep(working, unmeasurable, undefined), { kind: "settle", state: "failed", note: unmeasurable.error, bad: "Target not measurable" });
  assert.equal(autoStep({ ...working, note: "Target warning accepted: LCO flags the target as saturated in 9 of 12 frames sampled across the night." }, unmeasurable, undefined).bad, "Target saturated");
  assert.equal(autoStep(working, { state: "failed", error: "EXOTIC stopped: the predicted mid-transit is outside these frames." }, undefined).bad, "No transit in these frames");
  assert.equal(autoStep(working, { state: "failed", error: "Fewer than 12 usable measurements remain. Review the selected stars and frame exclusions." }, undefined).bad, "Too few usable measurements");
  assert.equal(badDataReason(unmeasurable), "Target not measurable");
  assert.equal(badDataReason({ ...unmeasurable, state: "ready" }), null);
  assert.equal(badDataReason(stoppedWorker), null);

  //person must supply something so queue stops
  assert.deepEqual(autoStep(working, { state: "failed", error: "NASA recognizes the selected identity but has no transiting-planet parameter row." }, undefined),
    { kind: "settle", state: "review", note: "NASA recognizes the selected identity but has no transiting-planet parameter row." });
  //stale page files hold queue until reload
  assert.deepEqual(autoStep(working, { state: "failed", error: "Scientific files unavailable. Reload this page." }, undefined),
    { kind: "wait", message: "Reload this page to continue", needsReload: true });
  assert.deepEqual(autoFailure({ error: "The site was updated while this observation was open. Try again to restore it.", message: "Browser science stopped" }), { kind: "retry" });
  assert.deepEqual(autoFailure({ error: "EXOTIC reduction failed: LostTarget: EXOTIC lost the target star in 57 of 60 frames: it was measuring empty sky." }), { kind: "data", reason: "Target lost" });
});

test("a pick refused while the site updates waits without using up its tries", () => {
  for (const status of [503, 409]) {
    assert.deepEqual(autoImportOutcome(status, { error: "The site is updating. Try again in a few minutes.", updating: true }),
      { kind: "later", hold: true, message: "Waiting for a site update." });
  }
  assert.equal(autoImportOutcome(503, { error: "Unavailable" }).hold, undefined);
});

test("a predicted transit miss remains protected until verified", () => {
  const none = autoReviewStop({ message: "The nearest is TRAPPIST-1 e, about 3.4 h outside them.", bad: "No transit in these frames" });
  assert.deepEqual(none, { state: "failed", bad: "No transit in these frames", note: "The nearest is TRAPPIST-1 e, about 3.4 h outside them." });
  assert.deepEqual(autoReviewStop({ message: "", bad: "No transit in these frames" }), { state: "failed", bad: "No transit in these frames" });
  assert.deepEqual(autoReviewStop({ message: "Choose the observation filter." }), { state: "review", note: "Choose the observation filter.", rechecked: true });
  const items = [{ id: "a", name: "TRAPPIST-1", addedAt: 1, execution: "browser", ...none }, { id: "b", name: "B", addedAt: 2, state: "review", execution: "browser", note: "Choose the observation filter." }];
  assert.deepEqual(autoQueueCounts(items), { waiting: 0, working: 0, done: 0, failed: 0, bad: 2 });
  assert.equal(retryFailedAuto(items), items, "Try failed again does not run a night with no transit a second time");
});

test("a review stopped under older rules runs once more, and a stop under the current rules stays", () => {
  const entry = (id, note, more = {}) => ({ id, name: id, addedAt: 1, execution: "browser", state: "review", note, ...more });
  const older = ["Planet not identified. Enter the full planet designation.",
    "No predicted mid-transit of HAT-P-1 b falls in these frames; the nearest is about 20.4 hours after them. EXOTIC fits a transit near its predicted midpoint, so check the planet and its mid-transit time and period, or use an observation taken during a transit.",
    "NASA’s entry pairs the period from Knudstrup et al. 2024 with the transit time from Yalçınkaya et al. 2024, so EXOTIC’s predicted time for WASP-50 b is one no publication gives. Yalçınkaya et al. 2024’s own period puts the nearest mid-transit about 21.1 hours after these frames; use an observation that includes it.",
    "These frames end about 1.2 hours before the predicted mid-transit of WASP-52 b, so they cover only the start of the transit. EXOTIC fits around the previous predicted transit, a full orbit earlier, so it cannot fit this one; use an observation that includes the mid-transit."];
  const read = parseAutoQueue(JSON.stringify([...older.map((note, index) => entry(`old-${index}`, note)),
    entry("kept", "Choose the observation filter."), entry("current", older[0], { rechecked: true })]));
  assert.deepEqual(read.slice(0, 4).map(item => [item.state, item.note, item.rechecked]), older.map(() => ["waiting", undefined, true]));
  assert.deepEqual(read.slice(4).map(item => item.state), ["review", "review"]);
  //after rerun stop reflects current rules
  const again = parseAutoQueue(JSON.stringify(read.map(item => item.state === "waiting" ? { ...item, ...autoReviewStop({ message: older[0] }) } : item)));
  assert.ok(again.every(item => item.state === "review"));
});

test("Try again puts failed observations and refused imports back in the queue, and leaves bad data and reviews alone", () => {
  const items = [
    { id: "a", name: "A", addedAt: 1, state: "failed", execution: "browser", note: "The archive did not answer. Tried 3 times.", attempts: 2, retriedAt: 5, interruptions: 3 },
    { id: "b", name: "B", addedAt: 2, state: "failed", execution: "browser", note: "At least five frames are needed for a reduction.", bad: "Too few frames" },
    { id: "c", name: "C", addedAt: 3, state: "review", execution: "browser", note: "Planet not identified." },
    { id: "d", name: "D", addedAt: 4, state: "done", execution: "server" },
  ];
  const again = retryFailedAuto(items);
  assert.deepEqual(again[0], { id: "a", name: "A", addedAt: 1, state: "waiting", execution: "browser" });
  assert.deepEqual(again.slice(1), items.slice(1));
  assert.equal(retryFailedAuto(again), again);
  //failed import retried with tries cleared
  assert.deepEqual(autoStep(again[0], undefined, { state: "failed", progress: 3, error: "This complete sequence needs about 1.5 GB free for import, review and reduction; 1.4 GB is available." }), { kind: "again", delivery: true });
  const picks = [
    { key: "liverpool:x", provider: "liverpool", runId: "x", name: "X", addedAt: 1, state: "failed", note: "The archive did not answer.", refusals: 120 },
    { key: "liverpool:y", provider: "liverpool", runId: "y", name: "Y", addedAt: 2, state: "waiting", refusals: 4, query: { target: "Y" } },
  ];
  const picked = retryFailedImports(picks);
  assert.deepEqual(picked, [{ key: "liverpool:x", provider: "liverpool", runId: "x", name: "X", addedAt: 1, state: "waiting" }, picks[1]]);
  assert.equal(retryFailedImports(picked), picked);
});

test("a server observation follows the account's record", () => {
  const server = item("a", { state: "working", execution: "server" });
  assert.deepEqual(autoStep(server, undefined, undefined), { kind: "wait", message: "Opening" });
  assert.deepEqual(autoStep(server, undefined, { state: "running", progress: 6, message: "Extracting files 2 of 9" }), { kind: "wait", message: "Extracting files 2 of 9" });
  assert.deepEqual(autoStep(server, undefined, { state: "ready", progress: 18 }), { kind: "review" });
  assert.deepEqual(autoStep(server, undefined, { state: "succeeded", progress: 100 }), { kind: "settle", state: "done" });
  assert.deepEqual(autoStep(server, undefined, { state: "failed", progress: 60, error: "EXOTIC stopped." }), { kind: "again" });
  assert.deepEqual(autoStep({ ...server, attempts: AUTO_RETRIES }, undefined, { state: "failed", progress: 60, error: "EXOTIC stopped." }),
    { kind: "settle", state: "failed", note: `EXOTIC stopped. Tried ${AUTO_RETRIES + 1} times.` });
});

test("any number of archive datasets can be picked, each once, without asking the server", () => {
  let picks = [];
  for (let index = 0; index < 60; index++) picks = addAutoImport(picks, { provider: "liverpool", runId: `run-${index}`, name: `TRAPPIST-1 ${index}`, query: { target: "TRAPPIST-1" } }, index);
  assert.equal(picks.length, 60);
  assert.equal(addAutoImport(picks, { provider: "liverpool", runId: "run-3", name: "again" }), picks, "A dataset already waiting is not added twice");
  assert.equal(addAutoImport(picks, { provider: "lco", runId: "run-3", name: "LCO run" }).length, 61, "The same id in another archive is a different dataset");
  assert.deepEqual(removeAutoImport(picks, autoImportKey("liverpool", "run-3")).map(pick => pick.runId).slice(2, 5), ["run-2", "run-4", "run-5"]);
  assert.equal(removeAutoImport(picks, "liverpool:absent"), picks);
  assert.deepEqual(parseAutoImports(JSON.stringify(picks)), picks);
  assert.deepEqual(parseAutoImports(JSON.stringify([{ ...picks[0], provider: "elsewhere" }, { ...picks[1], key: "liverpool:other" }, null, picks[2]])), [picks[2]]);
  assert.deepEqual(parseAutoImports("not json"), []);
  let full = [];
  for (let index = 0; index < AUTO_IMPORT_LIMIT + 5; index++) full = addAutoImport(full, { provider: "microobservatory", runId: `run-${index}`, name: "night" });
  assert.equal(full.length, AUTO_IMPORT_LIMIT);
});

test("an active archive download leaves reductions running and gives a due retry the next turn", async () => {
  const { autoDownloadTurn, currentAutoItems } = await import("../src/lib/auto-queue.ts");
  const now = Date.now();
  const active = { id: "active", sourceName: "NOIRLab-test.zip", progress: 8, state: "running", updatedAt: new Date(now).toISOString() };
  const failed = { id: "partial", sourceName: "ESO-test.zip", progress: 5, state: "failed",
    error: "ESO could not deliver the next FITS frame. Verified 70 of 205 frames. Retry; completed frames are saved." };
  const expired = { id: "expired", sourceName: "LCO-test.zip", state: "ready", inputs: { expired: true, restore: "archive" } };
  const partial = item("partial"), restore = item("expired", { execution: "server" }), ready = item("ready"), working = item("working", { state: "working" });
  const queue = [working, partial, restore, ready];
  const select = turn => currentAutoItems(turn.candidates, () => true, { lanes: 3, memory: 10 });
  for (const job of [active, { ...active, state: "queued" }]) {
    const turn = autoDownloadTurn(queue, [job, failed, expired], new Set(), false, now);
    assert.deepEqual(select(turn), [working, ready]);
    assert.equal(autoDownloadTurn([], [job], new Set(), false, now).canImport([]), false);
  }
  const clear = [{ ...active, state: "ready" }, failed, expired];
  const next = autoDownloadTurn(queue, clear, new Set(), false, now);
  assert.deepEqual(select(next), [working, ready]);
  assert.equal(next.delivery, partial);
  const retry = autoDownloadTurn([partial], clear, new Set(), false, now);
  assert.equal(retry.canImport(select(retry)), false);
  assert.equal(retry.canImport([]), false);
  const delayed = autoDownloadTurn([{ ...partial, retriedAt: now - 1000 }, restore], clear, new Set(), false, now);
  assert.deepEqual(select(delayed), [restore]);
  assert.equal(delayed.canImport(select(delayed)), false);
  assert.deepEqual(select(autoDownloadTurn(queue, clear, new Set(["partial"]), true, now)), [working, partial, ready]);
  assert.deepEqual(select(autoDownloadTurn(queue, [active, failed, expired], new Set(), false, now + 121_000)), [working, partial, ready]);
});

test("archive retries use one download slot even with every browser worker busy", async () => {
  const { autoDownloadTurn, currentAutoItems, fitAutoDisk } = await import("../src/lib/auto-queue.ts");
  const running = item("reducing", { state: "working", memoryRetry: true });
  const retry = item("retry"), later = item("later"), ready = item("next");
  const order = [running, retry, later, ready], now = Date.now();
  for (const archive of ["NOIRLab", "LCO", "ESO", "Liverpool", "MicroObservatory"]) {
    const account = { id: "retry", state: "failed", sourceName: archive + "-night.zip", sourceSize: 0, progress: 3,
      error: "Storage is low. Try again when space is available." };
    const waiting = { ...account, id: later.id };
    const turn = (overrides, other = [], stored = [], starting = false) => autoDownloadTurn(order,
      [{ ...account, ...overrides }, waiting, ...other], new Set(stored), starting, now);
    const next = turn({});
    const lanes = fitAutoDisk(currentAutoItems(next.candidates, () => true, { lanes: 1, memory: 1 }), 40e9, 40e9, () => 10e9);
    assert.deepEqual(lanes, [running]);
    assert.equal(next.delivery, retry);
    assert.equal(next.canImport(lanes), false);
    assert.equal(autoStep(retry, undefined, account).kind, "again");
    assert.equal(turn({ state: "ready", inputs: { expired:true, restore:"archive" } }).delivery, retry);
    assert.equal(turn({ updatedAt: new Date(now).toISOString() }).delivery, later);
    assert.equal(turn({}, [], [], true).delivery, undefined);
    assert.equal(turn({}, [], [retry.id]).delivery, later);
    assert.equal(turn({ progress: 20 }).delivery, undefined);
    assert.equal(turn({ reviewedBy: "person" }).delivery, undefined);
    assert.equal(turn({ state: "ready" }).delivery, later);
    assert.equal(turn({ state: "running", updatedAt:new Date(now).toISOString() }).delivery, undefined);
    const full = [1, 2, 3].map(i => item(String(i)));
    const jobs = full.map(({ id }) => ({ ...account, id, state:"ready", progress:18 }));
    const capped = autoDownloadTurn([running, retry, ...full], [account, ...jobs], new Set(), false, now);
    assert.equal(capped.delivery, undefined);
    assert.equal(capped.canImport(lanes), false);
  }
});

test("three delayed archive deliveries allow a fresh import without rushing a retry", async () => {
  const { autoDownloadTurn } = await import("../src/lib/auto-queue.ts");
  const now = 4_000_000;
  const delayed = Array.from({ length: 6 }, (_, index) => item(String(index), { deliveryAttempts: 3, retriedAt: now - 5000 }));
  const jobs = delayed.map(({ id }) => ({ id, sourceName: "ESO-run.zip", state: "failed", progress: 5,
    error: "ESO could not deliver the next FITS frame. Verified 20 of 25 frames." }));
  jobs[1] = { ...jobs[1], sourceName: "NOIRLab-run.zip", error: "Storage is low. Try again when space is available." };
  jobs[2] = { ...jobs[2], sourceName: "LCO-run.zip", error: "LCO’s archive is temporarily unavailable." };
  const turn = (entries, time = now, stored = []) => autoDownloadTurn(entries, jobs, new Set(stored), false, time);
  const queue = delayed.slice(0, 3);
  assert.deepEqual(turn(queue).candidates, []);
  assert.equal(turn(queue).canImport([]), true);
  assert.equal(turn(queue, now + 594_999).canImport([]), true);
  const due = turn(queue, now + 595_000);
  assert.deepEqual(due.candidates, []);
  assert.equal(due.delivery, queue[0]);
  assert.equal(due.canImport([]), false);
  assert.equal(due.canImport(due.candidates), false);
  assert.equal(turn([...queue, item("fresh")]).canImport([]), false);
  assert.equal(turn([...queue, item("paused", { openAfter: now + 2000 })]).canImport([]), true);
  assert.equal(turn(queue, now, ["0"]).canImport([]), false);
  assert.equal(turn(delayed).canImport([]), false);
  assert.equal(autoDownloadTurn(queue, jobs, new Set(), true, now).canImport([]), false);
  const running = { id: "active", sourceName: "NOIRLab-other.zip", state: "running", progress: 9, updatedAt: new Date(now).toISOString() };
  assert.equal(autoDownloadTurn(queue, [...jobs, running], new Set(), false, now).canImport([]), false);
});

test("a busy account does not restart the archive outage delay", async () => {
  const { autoRetryPause } = await import("../src/lib/auto-queue.ts");
  const now = Date.now();
  const partial = item("night", { retriedAt: now - 610_000, deliveryAttempts: 3 });
  const account = { state: "failed", sourceName: "ESO-test.zip", error: "ESO could not deliver the next FITS frame." };
  const [waiting] = updateAutoItem([partial], partial.id, autoRetryPause(409, "Waiting for your other download to finish.", now));
  assert.equal(waiting.retriedAt, partial.retriedAt);
  assert.equal(waiting.deliveryAttempts, 3);
  assert.equal(autoReady(waiting, { account }, undefined, now + 1000), false);
  assert.equal(autoReady(waiting, { account }, undefined, now + 30_000), true);
  assert.deepEqual(autoRetryPause(503, "Archive unavailable.", now), { state: "waiting", retriedAt: now });
});

test("the account download finishing wakes a waiting import without bypassing other limits", async () => {
  const { activeAutoDownload, autoImportPause, remainingImportPause } = await import("../src/lib/auto-queue.ts");
  const job = { id: "first", sourceName: "NOIRLab-WASP-4.zip", progress: 3, state: "running" };
  const active = activeAutoDownload([job]);
  assert.equal(active, job.id);
  assert.equal(activeAutoDownload([{ ...job, id: "next", state: "queued" }, job]), job.id);
  const message = "Waiting for your other download to finish.";
  const busy = autoImportPause(message, active, 1000);
  assert.equal(remainingImportPause(busy, active, 2000), 59_000);
  assert.equal(remainingImportPause(busy, active, 61_000), 0);
  for (const change of [{ state: "failed" }, { state: "ready" }, { state: "cancelled" }, { progress: 19 },
    { execution: { kind: "local", runtime: "browser" } }, { sourceName: "upload.zip" }]) {
    const next = activeAutoDownload([{ ...job, ...change }]);
    assert.equal(next, undefined);
    assert.equal(remainingImportPause(busy, next, 2000), 0);
  }
  for (const other of ["The worker queue is full.", "Storage is low.", "The site is updating.", ""]) {
    const pause = autoImportPause(other, active, 1000);
    assert.equal(remainingImportPause(pause, undefined, 2000), 29_000);
  }
  assert.equal(remainingImportPause(autoImportPause(message, undefined, 1000), undefined, 2000), 29_000);
});

test("storage pauses release early for another night without expediting the blocked dataset", async () => {
  const { autoImportPause, remainingImportPause, heldSourceCount } = await import("../src/lib/auto-queue.ts");
  const jobs = [{ state: "ready" }, { state: "running" }, { state: "succeeded" }, { state: "deleting" }, { state: "running", execution: { kind: "local" } }];
  const held = heldSourceCount(jobs);
  assert.equal(held, 2);
  const full = autoImportOutcome(409, { storageLimit: true, error: "Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more." });
  const pause = autoImportPause(full, undefined, 1000, { held });
  assert.equal(remainingImportPause(pause, undefined, 1500, held), 29_500);
  assert.equal(remainingImportPause(pause, undefined, 1500, held + 1), 29_500);
  for (const change of [{ state: "succeeded" }, { execution: { kind: "local" } }, { state: "deleting" }]) {
    const count = heldSourceCount([{ ...jobs[0], ...change }, ...jobs.slice(1)]);
    assert.equal(remainingImportPause(pause, undefined, 1500, count), 0);
  }
  const error = "Storage is low. Try again when space is available.";
  const low = autoImportOutcome(409, { busy: true, error });
  const picks = [{ key: "large", state: "waiting" }, { key: "smaller", state: "waiting" }];
  const list = settleAutoImport(picks, "large", low, 1000);
  assert.equal(list[0].checkAt, 31_000);
  assert.equal(list[1], picks[1]);
  let storageWaits;
  for (const delay of [2000, 8000, 30_000, 30_000]) {
    const next = autoImportPause(low, undefined, 1000, { held, storageWaits });
    assert.equal(remainingImportPause(next, undefined, 1000, 0), delay);
    storageWaits = next.storageWaits;
  }
  for (const other of [autoImportOutcome(409, { busy: true, error: "The worker queue is full." }), autoImportOutcome(409, { error }), autoImportOutcome(503, error)]) {
    assert.equal(remainingImportPause(autoImportPause(other, undefined, 1000, { held }), undefined, 1500, 0), 29_500);
  }
});

test("a refused import keeps its place, and only a real refusal fails it", () => {
  const job = { id: "job-1" };
  assert.deepEqual(autoImportOutcome(202, { job }), { kind: "imported", job });
  assert.equal(autoImportOutcome(200, {}).kind, "failed");
  //server limits and faults get waited out
  //busy server keeps a retry waiting
  assert.equal(autoRetryLater(409, "Waiting for your other download to finish."), true);
  assert.equal(autoRetryLater(409, "The worker queue is full. Try importing in a moment."), true);
  assert.equal(autoRetryLater(409, "Only a stopped observation can be retried."), false);
  assert.equal(autoRetryLater(404, "Waiting for your other download to finish."), false);
  assert.deepEqual(autoImportOutcome(409, "The worker queue is full. Try importing in a moment."), { kind: "later", message: "The worker queue is full. Try importing in a moment." });
  assert.equal(autoImportOutcome(409, { error: "Ten of your observations are still opening. Wait for one to finish, or remove one from Observations." }).kind, "later");
  for (const status of [429, 500, 502, 503, 504]) assert.equal(autoImportOutcome(status, "").kind, "later");
  //worker busy so pick keeps its tries
  assert.deepEqual(autoImportOutcome(409, { error: "Waiting for your other download to finish.", busy: true }),
    { kind: "later", hold: true, message: "Waiting for your other download to finish." });
  //account at allowance waits for reductions
  const full = autoImportOutcome(409, { storageLimit: true, error: "Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more." });
  assert.deepEqual(full, { kind: "later", hold: true, message: "Your unreduced observations hold 4.2 GB of source data. Reduce or delete one to get more." });
  let held = addAutoImport([], { provider: "liverpool", runId: "a".repeat(64), name: "Night" });
  for (let attempt = 0; attempt < 500; attempt += 1) held = settleAutoImport(held, held[0].key, full);
  assert.equal(held[0].state, "waiting");
  assert.equal(held[0].refusals, undefined);
  //already imported data leaves the list
  assert.deepEqual(autoImportOutcome(409, { confirmationRequired: true, history: [{ id: "there" }], matches: [] }), { kind: "present" });
  assert.deepEqual(autoImportOutcome(409, { confirmationRequired: true }), { kind: "present" });
  assert.deepEqual(settleAutoImport(addAutoImport([], { provider: "lco", runId: "a", name: "A" }, 1), "lco:a", { kind: "present" }), []);
  //confirm import when aavso did not answer
  assert.deepEqual(autoImportOutcome(409, { confirmationRequired: true, history: [], matches: [], submissionCheckError: "AAVSO did not answer." }), { kind: "confirm" });
  //found copy keeps it out
  assert.deepEqual(autoImportOutcome(409, { confirmationRequired: true, history: [{ id: "there" }], matches: [], submissionCheckError: "AAVSO did not answer." }), { kind: "present" });
  assert.deepEqual(autoImportOutcome(409, { confirmationRequired: true, history: [], matches: [{ id: "18957" }], submissionCheckError: "NASA did not answer." }), { kind: "present" });
  //drop old failures on read
  const saved = [{ provider: "lco", runId: "a", key: "lco:a", name: "A", addedAt: 1, state: "failed", note: "Already in your workspace." },
    { provider: "lco", runId: "b", key: "lco:b", name: "B", addedAt: 2, state: "failed", note: "This dataset cannot be imported." }];
  assert.deepEqual(parseAutoImports(JSON.stringify(saved)).map(item => item.runId), ["b"]);
  assert.deepEqual(autoImportOutcome(422, { error: "At least five frames are needed for a reduction." }), { kind: "failed", message: "At least five frames are needed for a reduction." });
  assert.equal(autoImportOutcome(401, "").kind, "failed");

  let picks = addAutoImport(addAutoImport([], { provider: "lco", runId: "a", name: "A" }, 1), { provider: "lco", runId: "b", name: "B" }, 2);
  picks = settleAutoImport(picks, "lco:a", { kind: "later", message: "The worker queue is full." });
  assert.deepEqual(picks.map(pick => [pick.runId, pick.state, pick.refusals]), [["a", "waiting", 1], ["b", "waiting", undefined]]);
  picks = settleAutoImport(picks, "lco:a", { kind: "imported" });
  assert.deepEqual(picks.map(pick => pick.runId), ["b"]);
  picks = settleAutoImport(picks, "lco:b", { kind: "failed", message: "Too few frames." });
  assert.deepEqual(picks.map(pick => [pick.state, pick.note]), [["failed", "Too few frames."]]);
  //adding again from archive list retries
  assert.deepEqual(addAutoImport(picks, { provider: "lco", runId: "b", name: "B" }, 9).map(pick => [pick.state, pick.note]), [["waiting", undefined]]);
  //refused import must not block the rest
  let stuck = addAutoImport([], { provider: "lco", runId: "c", name: "C" });
  for (let attempt = 0; attempt < 200 && stuck[0].state === "waiting"; attempt++) stuck = settleAutoImport(stuck, "lco:c", { kind: "later", message: "The worker queue is full." });
  assert.deepEqual([stuck[0].state, stuck[0].note], ["failed", "The worker queue is full."]);
});

test("a silent Auto run stays queued between discovery and reclaim without spending another attempt", () => {
  const now = Date.parse("2026-12-30T11:00:00Z");
  for (const state of ["running", "queued"]) {
    const account = { state, progress: 58, sourceName: "NOIRLab-night.zip", reviewedBy: "auto",
      execution: { runtime: "browser", deviceId: "former", attempt: "original", lastSeenAt: new Date(now - 30 * 60_000).toISOString() } };
    const facts = { account, stored: false };
    assert.equal(autoCandidate(account, false, "return", now), true);
    const entries = enqueueAuto([], { id: "night", name: "night", execution: "browser" });
    const kept = reconcileAuto(entries, () => facts, now, "return");
    assert.equal(kept, entries);
    assert.equal(autoReady(kept[0], facts, "return", now), true);
    assert.deepEqual(autoStep(kept[0], undefined, account, false, "return", now), { kind: "reclaim", attempt: "original" });
    assert.equal(reconcileAuto(kept, () => facts, now + 5_000, "return"), entries);
    const spent = [item("night", { state: "failed", reclaims: AUTO_RECLAIMS })];
    assert.equal(reconcileAuto(spent, () => facts, now, "return"), spent);
    assert.deepEqual(reconcileAuto(entries, () => facts, now - 1, "return"), []);
    for (const changes of [{ reviewedBy: "person" }, { execution: null }, { execution: { ...account.execution, attempt: null } }])
      assert.deepEqual(reconcileAuto(entries, () => ({ ...facts, account: { ...account, ...changes } }), now, "return"), []);
    assert.deepEqual(reconcileAuto(entries, () => ({ ...facts, local: account, stored: true }), now, "return"), []);
  }
});

test("auto mode never stops on an observation another browser holds: it takes back an idle one and waits for a busy one", () => {
  const now = Date.parse("2026-12-24T22:00:00Z"), ago = minutes => new Date(now - minutes * 60_000).toISOString();
  const held = (deviceId, changes = {}, seen = ago(1)) => ({ state: "ready", sourceName: "Liverpool-night.zip", execution: { runtime: "browser", deviceId, attempt: "attempt-1", lastSeenAt: seen }, ...changes });
  const working = item("a", { state: "working" });
  //tab crashed so browser has no copy
  assert.deepEqual(autoStep(working, undefined, held("here"), false, "here", now), { kind: "reclaim", attempt: "attempt-1" });
  assert.equal(autoReady(item("a"), { account: held("here"), stored: false }, "here", now), true);
  assert.equal(autoCandidate(held("here"), false, "here", now), true);
  //silent other browser means observation moves here
  assert.deepEqual(autoStep(working, undefined, held("there", {}, ago(11)), false, "here", now), { kind: "reclaim", attempt: "attempt-1" });
  assert.equal(autoReady(item("a"), { account: held("there", {}, ago(11)), stored: false }, "here", now), true);
  assert.equal(autoCandidate(held("there", {}, ago(11)), false, "here", now), true);
  //active other browser so queue runs others
  for (const [account, device] of [[held("there"), "here"], [held("here", {}, undefined), null], [held("here", { execution: { kind: "local", deviceId: "here", attempt: "attempt-1" } }), "here"]]) {
    assert.deepEqual(autoStep(working, undefined, account, false, device, now), { kind: "settle", state: "waiting", note: AUTO_ELSEWHERE_NOTE });
    assert.equal(autoReady(item("a"), { account, stored: false }, device, now), false);
    assert.equal(autoCandidate(account, false, device, now), false);
  }
  //copy in another tab is not taken
  assert.deepEqual(autoStep(working, undefined, held("here", { state: "running", progress: 40 }), false, "here", now), { kind: "settle", state: "waiting", note: AUTO_ELSEWHERE_NOTE });
  //browser closed mid run is taken back
  for (const state of ["running", "queued"]) {
    const left = held("safari", { state, progress: 44 }, ago(31));
    assert.deepEqual(autoStep(working, undefined, left, false, "chrome", now), { kind: "reclaim", attempt: "attempt-1" }, state);
    assert.equal(autoCandidate(left, false, "chrome", now), true, state);
    assert.equal(autoReady(item("a"), { account: left, stored: false }, "chrome", now), true, state);
  }
  //a quiet half hour is still running
  for (const [account, device] of [[held("safari", { state: "running", progress: 44 }, ago(29)), "chrome"], [held("here", { state: "running", progress: 44 }, ago(20)), "here"]]) {
    assert.deepEqual(autoStep(working, undefined, account, false, device, now), { kind: "settle", state: "waiting", note: AUTO_ELSEWHERE_NOTE });
    assert.equal(autoCandidate(account, false, device, now), false);
  }
  assert.equal(AUTO_RUNNING_SILENT_MS, 30 * 60_000);
  //server imports are never taken
  assert.equal(autoCandidate({ state: "running", progress: 10, execution: null }, false, "chrome", now), false);
  //reclaim each reload up to a limit
  assert.deepEqual(autoStep({ ...working, reclaimed: true }, undefined, held("here"), false, "here", now), { kind: "reclaim", attempt: "attempt-1" });
  assert.deepEqual(autoStep({ ...working, reclaims: AUTO_RECLAIMS - 1 }, undefined, held("here"), false, "here", now), { kind: "reclaim", attempt: "attempt-1" });
  assert.deepEqual(autoStep({ ...working, reclaims: AUTO_RECLAIMS }, undefined, held("here"), false, "here", now),
    { kind: "settle", state: "failed", note: `Could not open this observation in this browser. Tried ${AUTO_RECLAIMS} times.` });
  //refused or unanswered try waits a minute
  assert.equal(autoReady(item("a", { retriedAt: now - 10_000 }), { account: held("here"), stored: false }, "here", now), false);
  assert.equal(autoReady(item("a", { retriedAt: now - 61_000 }), { account: held("here"), stored: false }, "here", now), true);
  //released so it opens like normal
  assert.deepEqual(autoStep({ ...working, reclaims: 1 }, undefined, { state: "ready", execution: null }, false, "here", now), { kind: "open" });
  //failed run whose copy was cleared
  const failedHere = held("here", { state: "failed", progress: 19, error: "Local disk storage failed. Free space or reopen this observation to recover its last saved state." }, ago(60 * 24 * 8));
  assert.equal(autoReady(item("a"), { account: failedHere, stored: false }, "here", now), true);
  assert.deepEqual(autoStep(working, undefined, failedHere, false, "here", now), { kind: "reclaim", attempt: "attempt-1" });
  assert.equal(autoReady(item("a", { retriedAt: now - 10_000 }), { account: failedHere, stored: false }, "here", now), false);
  assert.equal(autoReady(item("a"), { account: held("there", { state: "failed" }, ago(60 * 24)), stored: false }, "here", now), true);
  assert.equal(autoReady(item("a"), { account: held("there", { state: "failed" }), stored: false }, "here", now), false);

  //older rule stops now wait or run
  const stopped = [item("a", { state: "review", note: AUTO_HELD_NOTE }), item("b", { state: "review", note: AUTO_HELD_NOTE }), item("c", { state: "review", note: "Choose an EXOTIC filter." })];
  const facts = id => ({ account: id === "b" ? held("there") : held("here"), stored: false });
  assert.deepEqual(reconcileAuto(stopped, facts, now, "here").map(entry => [entry.id, entry.state, entry.note]),
    [["a", "waiting", undefined], ["b", "waiting", AUTO_ELSEWHERE_NOTE], ["c", "review", "Choose an EXOTIC filter."]]);
  //copy was saved locally so requeue it
  const saved = id => ({ account: held("there"), stored: id === "a", local: id === "b" ? { state: "ready" } : undefined });
  assert.deepEqual(reconcileAuto(stopped, saved, now, null).map(entry => [entry.id, entry.state, entry.note]), [["a", "waiting", undefined], ["b", "waiting", undefined], ["c", "review", "Choose an EXOTIC filter."]]);
  assert.deepEqual(autoStep(item("a", { state: "working" }), undefined, held("there"), true, null, now), { kind: "open" });
  //other browser finished or went silent
  const elsewhere = [item("b", { note: AUTO_ELSEWHERE_NOTE })];
  assert.equal(reconcileAuto(elsewhere, () => ({ account: held("there"), stored: false }), now, "here"), elsewhere);
  for (const account of [{ state: "ready", execution: null }, held("there", {}, ago(11))])
    assert.deepEqual(reconcileAuto(elsewhere, () => ({ account, stored: false }), now, "here").map(entry => [entry.state, entry.note]), [["waiting", undefined]]);
});

test("add all takes only shown datasets the queue can add and the list does not call unusable", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = (await import("typescript")).default, vm = await import("node:vm");
  const exports = {};
  //switch as the page holds it
  const outcomes = await import("../src/lib/auto-outcome.ts");
  const mode = { enabled: false, setEnabled(value) { mode.enabled = value; } };
  const jsx = { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) };
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/components/auto-picks.tsx", import.meta.url), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
    { exports, require: name => name === "react/jsx-runtime" ? jsx : name === "@/lib/auto-outcome" ? outcomes : name === "@/lib/auto-mode" ? { useAutoMode: () => ({ enabled: mode.enabled, setEnabled: mode.setEnabled }) } : {} });
  const waiting = new Set(["queued"]), running = new Set(["job-running"]);
  const picks = { find: (_, id) => waiting.has(id) ? { state: "waiting" } : undefined, job: () => undefined, queued: ids => ids.some(id => running.has(id)), add() {}, remove() {} };
  const rows = [
    { id: "full", timing: { rank: 0 } }, { id: "partial", timing: { rank: 2 } }, { id: "unknown", timing: { rank: 3 } }, { id: "untimed" },
    { id: "none", timing: { rank: 4 } }, { id: "short", timing: { rank: 5 } }, { id: "few", timing: { rank: 8 } },
    { id: "flagged", badData: true }, { id: "blocked", import_error: "No public frames." }, { id: "queued" },
    { id: "held", history: [{ id: "job-ready" }] }, { id: "running", history: [{ id: "job-running" }] }, { id: "sent", submitted: true },
  ];
  const taken = rows.filter(run => exports.autoPickAddable(picks, "liverpool", run, run.history, run.submitted)).map(run => run.id);
  assert.deepEqual(taken, ["full", "partial", "unknown", "untimed"]);
  for (const failure of [{ exhausted: true }, { bad: "Target saturated throughout" }, { note: "Choose the observation filter." }]) {
    const stopped = { ...picks, find: () => ({ state: "failed", ...failure }) };
    assert.equal(exports.autoPickAction(stopped, "liverpool", "held"), "remove");
    assert.equal(exports.autoPickAddable(stopped, "liverpool", { id: "held" }), false);
  }
  assert.equal(exports.autoPickAction({ ...picks, find: () => ({ state: "failed" }) }, "liverpool", "retry"), "add");
  assert.equal(rows.some(run => exports.autoPickAddable(undefined, "liverpool", run)), false, "Auto mode off: nothing to add");
  let added = 0;
  const button = exports.AutoPickAll({ count: 1234, onAdd: () => { added += 1; } });
  assert.deepEqual([button.type, button.props.children.join(""), button.props.disabled], ["button", "Add 1,234 to queue", false], "Shown with auto mode off");
  button.props.onClick();
  assert.equal(added, 1);
  assert.equal(mode.enabled, false, "Adding leaves the switch alone; the queue waits until auto mode is on");
  mode.enabled = true;
  exports.AutoPickAll({ count: 3, onAdd: () => { added += 1; } }).props.onClick();
  assert.deepEqual([added, mode.enabled], [2, true], "With auto mode on, a press only adds");
  assert.equal(exports.AutoPickAll({ count: 0, onAdd() {} }), null);
  assert.equal(exports.ARCHIVE_PAGE, 12, "Lists open with a dozen rows and one press queues a dozen at most");
  assert.equal(exports.AutoPickAll({ count: 2, disabled: true, onAdd() {} }).props.disabled, true);
  //queued screen gives way to next page
  assert.equal(exports.autoPickShown(12, 0), 12, "Something on screen can still be added");
  assert.equal(exports.autoPickShown(12, 11), 12);
  assert.equal(exports.autoPickShown(12, 12), 24, "The first dozen are queued: the next page is shown");
  assert.equal(exports.autoPickShown(12, 100), 108, "Shown through the page holding the next dataset");
  assert.equal(exports.autoPickShown(36, 13), 36, "Rows a person asked for stay shown");
  assert.equal(exports.autoPickShown(12, -1), 12, "Nothing left to add: the list is not opened to its end");
});

test("a row stopped because the account no longer listed it as this browser's runs once more", () => {
  const stopped = item("night", { state: "review", rechecked: true, note: "Plate solving failed. Local observation not found." });
  const [again] = parseAutoQueue(JSON.stringify([stopped]));
  assert.deepEqual(again, { id: "night", name: "night.zip", addedAt: 1, execution: "browser", state: "waiting", rechecked: true, resynced: true });
  const second = { ...again, state: "review", note: "Plate solving failed. Local observation not found." };
  //plate solving stop earns one more run
  const [third] = parseAutoQueue(JSON.stringify([second]));
  assert.deepEqual(third, { ...again, presolved: true });
  const last = { ...third, state: "review", note: "Plate solving failed. Local observation not found." };
  assert.deepEqual(parseAutoQueue(JSON.stringify([last])), [{ ...last, state: "failed" }]);
});

test("unusable NOIRLab calibration stops once while transport errors retry", () => {
  for (const [error, reason] of [["A NOIRLab flat frame is saturated or underexposed. Choose another night.", "Unusable flat frames"],
    ["A NOIRLab bias frame records light. Choose another night.", "Unusable bias frames"]]) {
    const job = {state:"failed", progress: 10, error};
    assert.deepEqual(autoFailure(job), {kind:"data", reason});
    assert.equal(autoStep(item("night"), undefined, job).bad, reason);
    assert.equal(autoCandidate(job, false), false);
  }
  assert.equal(autoFailure({error:"NOIRLab could not deliver the next FITS frame."}).kind, "retry");
});

test("earlier local NOIRLab memory and solve stops retry once when ready", () => {
  const ready = () => ({stored: true, local: {state: "ready", sourceName: "NOIRLab-night"}});
  for (const note of ["Not enough memory to finish this operation.", "Plate solving did not finish. Select the target and comparison stars yourself.",
    "Plate solving failed. Local Astrometry.net could not match this star field.",
    "Plate solving failed. Local Astrometry.net did not finish within its time limit."]) {
    const old = item("night", { state: "failed", note, stops: 1 });
    const [retry] = reconcileAuto([old], ready);
    assert.equal(retry.state, "waiting");
    assert.equal(retry.memoryRetry, note.startsWith("Not enough memory"));
    const failed = parseAutoQueue(JSON.stringify([{ ...retry, ...autoReviewStop({ message: note }, retry) }]));
    assert.equal(reconcileAuto(failed, ready)[0].state, failed[0].bad ? "review" : "failed");
    assert.equal(reconcileAuto([{ ...old, noirlabRetried: true }], ready)[0].state, "waiting");
    assert.equal(reconcileAuto([{...old, noirlabRetryVersion:2}], ready)[0].state, retry.memoryRetry ? "failed" : "waiting");
    for (const change of [{bad:"bad data"}, {execution:"server"}, {note:"Stopped."}, {noirlabRetryVersion:4}])
      assert.equal(reconcileAuto([{ ...old, ...change }], ready)[0].state, "failed");
    assert.equal(reconcileAuto([old], () => ({...ready(), local:{state:"ready", sourceName:"MicroObservatory-night"}}))[0].state, "failed");
  }
});

test("older Liverpool stops get a single retry with restored reference recovery", () => {
  const ready = () => ({ stored: true, account: { state: "ready", sourceName: "Liverpool-night" } });
  for (const note of [AUTO_STALL_NOTE, "Plate solving did not finish. Select the target and comparison stars yourself.",
    "Plate solving failed. Local Astrometry.net could not match this star field.",
    "Plate solving failed. The observation changed or its browser transfer expired. Open it again from Observations.",
    "Plate solving failed. Local Astrometry.net did not finish within its time limit."]) {
    const failure = { state: "failed", note, stops: 1, reindexed: true,
      ...(note.includes("match this") ? { bad: "Star field not recognised" } : {}) };
    const old = item("night", failure);
    const [again] = reconcileAuto(parseAutoQueue(JSON.stringify([old])), ready);
    assert.equal(again.state, "waiting");
    assert.equal(again.bad, undefined);
    assert.equal(again.stops, undefined);
    const second = parseAutoQueue(JSON.stringify([{ ...again, ...failure, reindexed: false }]));
    assert.equal(reconcileAuto(second, ready)[0].state, failure.bad ? "review" : "failed");
    for (const change of [{ bad: "Target lost" }, { execution: "server" }, { note: "Stopped." }, { reviewRecovery: true }])
      assert.equal(reconcileAuto([{ ...old, ...change }], ready)[0].state, change.bad || failure.bad ? "review" : "failed");
    const other = () => ({ account: { state: "ready", sourceName: "LCO-night" }, stored: false });
    assert.equal(reconcileAuto([old], other)[0].state, note.includes("transfer expired") ? "waiting" : failure.bad ? "review" : "failed");
    assert.equal(reconcileAuto([old], () => ({ ...ready(), account: { ...ready().account, state: "cancelled" } }))[0].state, failure.bad ? "review" : "failed");
  }
});

test("an old server launcher failure gets one automatic recovery with available or restorable inputs", () => {
  const error = "EXOTIC exited with code 1.\nfrom local_results import worker_digest\nfrom .archive_providers import PROVENANCE\nImportError: attempted relative import with no known parent package";
  const account = { state: "failed", reviewedBy: "auto", error, progress: 20, inputs: { expired: true, restore: "archive" } };
  const old = item("night", { execution: "server", state: "failed", note: `${error} Tried 3 times.`, attempts: 2 });
  const [next] = reconcileAuto([old], () => ({ account }));
  assert.equal(next.state, "waiting");
  assert.equal(next.launcherRecovery, true);
  assert.equal(autoStep(next, undefined, account).kind, "fetch");
  assert.equal(autoStep(next, undefined, { ...account, inputs: { expired: false } }).kind, "again");
  assert.equal(autoStep({ ...next, attempts: next.attempts + 1 }, undefined, account).kind, "settle");
  for (const override of [{ reviewedBy: "person" }, { state: "cancelled" }, { inputs: null }, { progress: 30 },
    { execution: { runtime: "browser" } }, { error: "EXOTIC exited with code 1." }, { inputs: { expired: true, restore: "upload" } }]) {
    assert.equal(reconcileAuto([old], () => ({ account: { ...account, ...override } }))[0].state, "failed");
  }
  for (const override of [{ launcherRecovery: true }, { note: "Stopped." }, { bad: "Target lost" }])
    assert.equal(reconcileAuto([{ ...old, ...override }], () => ({ account }))[0].state, override.bad ? "review" : "failed");
});

test("LCO frame alignment takes one alternate reference instead of repeating the same selection", async () => {
  const { bulkBadData } = await import("../src/lib/auto-queue.ts");
  const error = "EXOTIC reduction failed: Could not align the star-selection frame with the earliest retained frame. Choose another frame or exclude the earliest frame.";
  const account = { state: "failed", progress: 19, sourceName: "LCO-night.zip", telescope: "LCO ELP 0m4a", error,
    reviewedBy: "auto", execution: { runtime: "browser", deviceId: "here", attempt: "first" } };
  const facts = { local: account, account, stored: true };
  const start = item("night");
  const stop = autoStep(start, account, account, true);
  assert.equal(stop.kind, "settle");
  assert.equal(stop.bad, "Reference alignment failed");
  assert.equal(bulkBadData(account, stop.bad), null);
  const stopped = { ...start, state: stop.state, note: stop.note, bad: stop.bad };
  const [next] = reconcileAuto([stopped], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(next.recovery, "reference");
  assert.equal(next.lcoMaskRecovery, "pending");
  assert.equal(autoStep(next, account, account, true).kind, "restore");
  const tried = { ...next, lcoMaskRecovery: "tried" };
  const repeat = autoStep(tried, account, account, true);
  assert.equal(repeat.kind, "settle");
  const [review] = reconcileAuto([{ ...tried, state: repeat.state, note: repeat.note, bad: repeat.bad }], () => facts);
  assert.equal(review.state, "review");
  assert.equal(review.bad, undefined);
  assert.equal(review.reviewReason, "Reference alignment failed");
  const saved = parseAutoQueue(JSON.stringify([review]));
  assert.equal(saved[0].state, "review");
  assert.equal(reconcileAuto(saved, () => facts), saved);
  assert.equal(currentAutoItem([...saved, item("next")]).id, "next");

  for (const change of [{ reviewedBy: "person" }, { submission: {} }, { state: "running" },
    { error: "A different failure" }, { execution: undefined }]) {
    const [held] = reconcileAuto([stopped], () => ({ ...facts, account: { ...account, ...change } }));
    assert.equal(held.state, "review");
  }
  const [manual] = reconcileAuto([stopped], () => ({ ...facts, local: { ...account, reviewedBy: "person" } }));
  assert.equal(manual.state, "review");
  const [server] = reconcileAuto([{ ...stopped, execution: "server" }], () => facts);
  assert.equal(server.state, "review");
  assert.equal(autoFailure({ ...account, sourceName: "NOIRLab-night.zip" }).kind, "person");
  assert.equal(autoFailure({ ...account, error: "Could not align the preview." }).kind, "retry");
});

test("LCO target losses get one new reference even after the older mask retry", () => {
  const error = "EXOTIC lost the target star in 8 of 60 frames. Check the target position and image alignment.";
  const account = { state: "failed", sourceName: "LCO-WASP-1 b-2023-11-03.zip", error, telescope: "LCO ELP 0m4a",
    reviewedBy: "auto", execution: { runtime: "browser", deviceId: "this", attempt: "first" } };
  const old = item("night", { state: "failed", note: error, bad: "Target lost", rotationRecovery: "tried", iooRecovery: "tried", microRecovery: "tried" });
  const facts = { account, stored: true };
  const [next] = reconcileAuto([old], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(next.lcoMaskRecovery, "pending");
  assert.equal(autoStep(next, account, account, true).kind, "restore");
  assert.equal(autoStep({ ...next, lcoMaskRecovery: "tried" }, account, account, true).bad, "Target lost");
  const [legacy] = reconcileAuto([{ ...old, lcoMaskRecovery: "tried" }], () => facts);
  assert.equal(legacy.state, "waiting");
  assert.equal(legacy.recovery, "reference");
  const [exhausted] = reconcileAuto([{ ...old, lcoMaskRecovery: "tried", recovery: "reference" }], () => facts);
  assert.equal(exhausted.state, "review");
  assert.equal(exhausted.bad, undefined);
  assert.equal(exhausted.reviewReason, "Target lost");
  const saved = parseAutoQueue(JSON.stringify([exhausted]));
  assert.deepEqual(saved, [JSON.parse(JSON.stringify(exhausted))]);
  assert.equal(reconcileAuto(saved, () => facts), saved);
  const legacyTab = entries => parseAutoQueue(JSON.stringify(entries.map(entry => ({ ...entry, state: "failed" }))));
  const [rewritten] = legacyTab(saved);
  assert.equal(rewritten.state, "review");
  assert.equal(reconcileAuto([rewritten], () => facts)[0].state, "review");
  const [early] = reconcileAuto([old], () => ({ local: account, stored: true, account: { ...account, state: "running" } }));
  assert.equal(early.state, "review");
  assert.equal(reconcileAuto([early], () => facts)[0].recovery, "reference");
  assert.equal(reconcileAuto(legacyTab([early]), () => facts)[0].recovery, "reference");
  assert.equal(legacyTab([{ ...early, reviewReason: "Unknown" }])[0].state, "failed");
  assert.equal(legacyTab([{ ...early, bad: "Frame times unusable" }])[0].state, "failed");
  for (const override of [{ reviewedBy: "person" }, { execution: null }, { sourceName: "other.zip" }, { telescope: "Other" },
    { state: "cancelled" }, { error: "Another problem" }])
    assert.equal(reconcileAuto([old], () => ({ ...facts, account: { ...account, ...override } }))[0].state, "review");
  assert.equal(reconcileAuto([old], () => ({ ...facts, local: { ...account, state: "succeeded" } }))[0].state, "done");
  const resume = (inputs, device = "this", changes = {}) => reconcileAuto([{ ...old, ...changes }],
    () => ({ account: { ...account, inputs }, stored: false }), 10000, device)[0];
  assert.equal(resume(undefined).state, "review");
  assert.equal(resume({ expired: true }).state, "review");
  assert.equal(resume({ expired: false }, "other").state, "review");
  assert.equal(resume({ expired: false }, "this", { reclaims: AUTO_RECLAIMS }).state, "review");
  const restored = resume({ expired: false });
  assert.equal(restored.lcoMaskRecovery, "pending");
  assert.equal(autoStep(restored, undefined, account, false, "this").kind, "reclaim");
});

test("LCO timing reviews run once with available originals and keep all other stops for review", () => {
  const account = { state: "ready", sourceName: "LCO-TOI-3884 b-2023-06-06.zip", telescope: "LCO ELP 0m4a" };
  const facts = () => ({ account, stored: true });
  for (const bad of ["Mid-transit not in these frames", "Too few usable frames", "Too little transit coverage", "No transit in these frames"]) {
    const failure = autoReviewStop({ bad, message: "No predicted mid-transit of TOI-3884 b falls in these frames." });
    const old = item("night", failure);
    const [retry] = reconcileAuto([old], facts);
    assert.equal(retry.state, "waiting");
    assert.equal(retry.recovery, "coverage");
    assert.equal(autoStep(retry, account, account, true).kind, "review");
    const [kept] = reconcileAuto([{ ...retry, ...failure }], facts);
    assert.equal(kept.state, "review");
    assert.equal(kept.bad, undefined);
    const saved = parseAutoQueue(JSON.stringify([kept]));
    assert.equal(saved[0].reviewReason, bad);
    assert.equal(reconcileAuto(saved, facts), saved);
    for (const change of [{ reviewedBy: "person" }, { state: "cancelled" }, { submission: { state: "submitted" } },
      { sourceName: "ESO-night.zip" }, { execution: { runtime: "server" } }])
      assert.equal(reconcileAuto([old], () => ({ account: { ...account, ...change }, stored: true }))[0].state, "review");
    assert.equal(reconcileAuto([old], () => ({ account, stored: false }))[0].state, "review");
    const expired = { ...account, inputs: { expired: true, restore: "archive" } };
    const [queued] = reconcileAuto([old], () => ({ account: expired, stored: false }));
    assert.equal(autoStep(queued, undefined, expired).kind, "fetch");
  }
});

test("exhausted imports stay clearable after a reload", () => {
  const pick = { key: "lco:one", runId: "one", provider: "lco", name: "WASP-1", addedAt: 3, state: "waiting" };
  const [stop] = settleAutoImport([pick], pick.key, { kind: "failed", message: "No comparison stars were suggested." });
  assert.equal(stop.state, "failed");
  assert.equal(stop.exhausted, true);
  assert.equal(stop.bad, undefined);
  const saved = parseAutoImports(JSON.stringify([stop]));
  assert.equal(saved[0].state, "failed");
  assert.equal(retryFailedImports(saved), saved);
  assert.equal(autoQueueSummary([], saved), "1 bad data");
});

test("restored MicroObservatory target losses recheck cloud flags only once in Auto", () => {
  const error = "EXOTIC lost the target star in 50 of 60 frames. Check the target position and image alignment.";
  const account = { state: "failed", sourceName: "MicroObservatory-night.zip", error, reviewedBy: "auto", execution: { runtime: "browser" } };
  const old = item("night", { state: "failed", note: error, bad: "Target lost", rotationRecovery: "tried", iooRecovery: "tried" });
  const facts = { account, stored: true };
  const [next] = reconcileAuto([old], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(next.microRecovery, "pending");
  assert.equal(autoStep(next, account, account, true).kind, "restore");
  for (const microRecovery of ["review", "tried"]) {
    assert.equal(autoStep({ ...next, microRecovery }, account, account, true).bad, "Target lost");
    assert.equal(reconcileAuto([{ ...old, microRecovery }], () => facts)[0].state, "review");
  }
  for (const override of [{ reviewedBy: "person" }, { execution: null }, { sourceName: "night.zip" }])
    assert.equal(reconcileAuto([old], () => ({ ...facts, account: { ...account, ...override } }))[0].state, "review");
  assert.equal(reconcileAuto([old], () => ({ account, stored: false }))[0].state, "review");
});

test("only former Auto Liverpool target losses with local originals get one validation retry", () => {
  const error = "EXOTIC lost the target star in 51 of 60 frames. Check the target position and image alignment.";
  const account = { state: "failed", telescope: "Liverpool Telescope", sourceName: "Liverpool-night.zip", error,
    reviewedBy: "auto", execution: { runtime: "browser" } };
  const old = item("night", { state: "failed", note: error, bad: "Target lost", rotationRecovery: "tried" });
  const facts = { account, stored: true };
  const [next] = reconcileAuto([old], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(next.iooRecovery, "pending");
  assert.equal(next.bad, undefined);
  assert.equal(autoStep(next, undefined, account, true).kind, "open");
  assert.deepEqual(autoStep(next, account, account, true), { kind: "restore", count: "attempts" });
  for (const iooRecovery of ["review", "tried"]) {
    assert.equal(autoStep({ ...next, iooRecovery }, account, account, true).bad, "Target lost");
    assert.equal(reconcileAuto([{ ...old, iooRecovery }], () => facts)[0].state, "review");
  }
  for (const changed of [{ reviewedBy: "person" }, { reviewedBy: undefined }, { state: "cancelled" },
    { execution: null }, { sourceName: "uploaded.zip" }, { telescope: "other" }, { error: "Other failure" }]) {
    assert.equal(reconcileAuto([old], () => ({ ...facts, account: { ...account, ...changed } }))[0].state, "review");
  }
  assert.equal(reconcileAuto([old], () => ({ ...facts, stored: false }))[0].state, "review");
  assert.equal(reconcileAuto([{ ...old, execution: "server" }], () => facts)[0].state, "review");
});

test("only an earlier stored SOAR target loss restarts with rotation correction", () => {
  const error = "EXOTIC lost the target star in 9 of 26 frames. Check the target position and image alignment.";
  const job = { state: "failed", sourceName: "NOIRLab-night", telescope: "SOAR 4.1 m", error };
  const old = item("night", { state: "failed", note: error, bad: "Target lost" });
  const ready = () => ({ stored: true, account: job });
  const [again] = reconcileAuto([old], ready);
  assert.equal(again.state, "waiting");
  assert.equal(again.bad, undefined);
  assert.equal(autoStep(again, undefined, job, true).kind, "open");
  assert.equal(autoStep(again, job, job, true).kind, "restore");
  const tried = { ...again, rotationRecovery: "tried" };
  assert.equal(autoStep(tried, job, job, true).bad, "Target lost");
  assert.equal(reconcileAuto([{ ...old, rotationRecovery: "tried" }], ready)[0].state, "review");
  for (const facts of [{ account: job, stored: false }, { stored: true, account: { ...job, telescope: "CTIO" } },
    { stored: true, account: { ...job, error: "Other error" } }, { stored: true, local: job, account: { state: "cancelled" } }]) {
    assert.equal(reconcileAuto([old], () => facts)[0].state, "review");
  }
});

test("the revised SOI match retries only obsolete field and stall decisions once", async () => {
  const { AUTO_STALL_NOTE, NOIRLAB_RETRY_VERSION } = await import("../src/lib/auto-queue.ts");
  const ready = () => ({ stored: true, account: { state: "ready", sourceName: "NOIRLab-night" } });
  const note = "Plate solving failed. Local Astrometry.net could not match this star field.";
  for (const failure of [{ note, bad: "Star field not recognised" }, { note: AUTO_STALL_NOTE }]) {
    const old = item("night", { state: "failed", noirlabRetryVersion: 3, ...failure });
    const [again] = reconcileAuto([old], ready);
    assert.equal(again.state, "waiting");
    assert.equal(again.bad, undefined);
    assert.equal(again.noirlabRetryVersion, NOIRLAB_RETRY_VERSION);
    assert.equal(reconcileAuto([{ ...again, ...failure, state: "failed" }], ready)[0].state, failure.bad ? "review" : "failed");
    assert.equal(reconcileAuto([{ ...old, bad: "Target lost" }], ready)[0].state, "review");
    assert.equal(reconcileAuto([old], () => ({ account: { state: "cancelled", sourceName: "NOIRLab-night" } }))[0].state, failure.bad ? "review" : "failed");
  }
});

test("paired detector solves reopen the affected SOAR timeouts and misses once", async () => {
  const { NOIRLAB_RETRY_VERSION, AUTO_STALL_NOTE } = await import("../src/lib/auto-queue.ts");
  const ready = { state: "ready", sourceName: "NOIRLab-WASP-22-2010-11-24.zip", telescope: "SOAR 4.1 m" };
  const facts = () => ({ stored: true, account: ready });
  for (const failure of [
    { note: "Plate solving failed. Local Astrometry.net did not finish within its time limit." },
    { note: "Plate solving failed. Local Astrometry.net could not match this star field.", bad: "Star field not recognised" },
  ]) {
    const old = item("night", { state: "failed", noirlabRetryVersion: 4, reindexed: true, reviewRecovery: true,
      stops: 2, retriedAt: 100, ...failure });
    const [retry] = reconcileAuto([old], facts, 200);
    assert.equal(retry.state, "waiting");
    assert.equal(retry.noirlabRetryVersion, NOIRLAB_RETRY_VERSION);
    assert.equal(retry.bad, undefined);
    assert.equal(autoReady(retry, facts(), null, 200), true);
    assert.equal(autoStep(retry, undefined, ready, true).kind, "open");
    assert.equal(reconcileAuto([{ ...retry, state: "failed", ...failure }], facts)[0].state, failure.bad ? "review" : "failed");
    for (const change of [{ telescope: "CTIO 1.0 m" }, { sourceName: "Liverpool-night.zip" }, { state: "cancelled" }])
      assert.equal(reconcileAuto([old], () => ({ account: { ...ready, ...change }, stored: true }))[0].state, failure.bad ? "review" : "failed");
    for (const change of [{ note: "Stopped." }, { note: AUTO_STALL_NOTE }, { execution: "server" }, { bad: "No transit" }])
      assert.equal(reconcileAuto([{ ...old, ...change }], facts)[0].state, failure.bad && !change.bad ? "review" : "failed");
    for (const state of ["succeeded", "cancelled"])
      assert.equal(reconcileAuto([old], () => ({ account: { ...ready, state }, local: ready, stored: true }))[0].state,
        state === "succeeded" ? "done" : failure.bad ? "review" : "failed");
  }
});

test("a night whose plate solve timed out runs once more after the small field indexes", () => {
  const note = "Plate solving failed. Local Astrometry.net did not finish within its time limit.";
  const stopped = item("night", { state: "failed", rechecked: true, presolved: true, note });
  const [again] = parseAutoQueue(JSON.stringify([stopped]));
  assert.deepEqual(again, { id: "night", name: "night.zip", addedAt: 1, execution: "browser", state: "waiting", rechecked: true, resynced: undefined, presolved: true, refetched: undefined, reindexed: true });
  const second = JSON.parse(JSON.stringify({ ...again, state: "failed", note }));
  assert.deepEqual(parseAutoQueue(JSON.stringify([second])), [second], "A second timeout stays failed");
  const unmatched = item("other", { state: "failed", rechecked: true, presolved: true, bad: "Star field not recognised", note: "Plate solving failed. Local Astrometry.net could not match this star field." });
  assert.deepEqual(parseAutoQueue(JSON.stringify([unmatched])), [unmatched]);
});

test("auto mode does not offer a NASA request among the ways to get data", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = (await import("typescript")).default, vm = await import("node:vm");
  const source = readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8");
  const start = source.indexOf("function RequestStep("), end = source.indexOf("\nfunction UploadStep(", start);
  const jsx = (type, props) => ({ type, props }), exports = {};
  vm.runInNewContext(ts.transpileModule(source.slice(start, end) + "\nexports.step = RequestStep;", { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, {
    exports, require: () => ({ jsx, jsxs: jsx }), useContext: () => null, useCallback: fn => fn, useEffect() {}, whenIdle() {}, ListingPreloadsContext: {},
    Link: "Link", Telescope: "Telescope", FileArchive: "FileArchive", ArrowRight: "ArrowRight", ArrowUpRight: "ArrowUpRight", NavigationProgress: "NavigationProgress",
    SubmittedObservationHistory: "SubmittedObservationHistory", PUBLIC_ARCHIVE_PATH: "/observations/new/archive", NASA_CHECKOUT_URL: "https://nasa.example/checkout", openNasaCheckout() {},
  });
  const flat = tree => Array.isArray(tree) ? tree.flatMap(flat) : tree && typeof tree === "object" ? [tree, ...flat(tree.props?.children)] : [];
  const links = queueing => flat(exports.step({ queueing, onCheckout() {}, onHaveData() {}, onBrowse() {} })).filter(node => node.type === "a" || node.type === "Link").map(node => node.props.href);
  assert.deepEqual(links(false), ["/observations/new/archive", "https://nasa.example/checkout"]);
  assert.deepEqual(links(true), ["/observations/new/archive"]);
});

test("a row that stopped at plate solving runs once more, so a sequence too short for a transit can be closed first", () => {
  for (const [note, bad] of [["Plate solving failed. Local Astrometry.net could not match this star field.", "Star field not recognised"],
    ["The target star was not located on the solved image. Select it yourself.", "Target star not found"],
    ["Plate solving did not finish. Select the target and comparison stars yourself.", undefined]]) {
    const stopped = item("night", { state: "review", rechecked: true, note });
    const [again] = parseAutoQueue(JSON.stringify([stopped]));
    assert.deepEqual(again, { id: "night", name: "night.zip", addedAt: 1, execution: "browser", state: "waiting", rechecked: true, resynced: undefined, presolved: true }, note);
    const second = { ...stopped, presolved: true };
    assert.deepEqual(parseAutoQueue(JSON.stringify([second])), [{ ...second, state: "failed", ...(bad ? { bad } : {}) }], "A second stop at plate solving ends as bad data or as a failure");
  }
  const other = item("other", { state: "review", rechecked: true, note: "Choose the observation filter." });
  assert.deepEqual(parseAutoQueue(JSON.stringify([other])), [other]);
});

test("a review that stops ends as bad data or as a failure, and waits for a person only when a person must act", () => {
  //frames cannot give a light curve
  for (const [message, bad] of [["Plate solving failed. Local Astrometry.net could not match this star field.", "Star field not recognised"],
    ["The target star was not located on the solved image. Select it yourself.", "Target star not found"],
    ["No comparison stars were suggested. Select them yourself.", "No comparison stars"],
    ["30 of 39 frames are flagged. Excluding them leaves 9, too few for EXOTIC.", "Too few usable frames"],
    ["No frame can serve as the reference image.", "No usable reference frame"]])
    assert.deepEqual(autoReviewStop({ message }), { state: "failed", bad, note: message });
  //only a person can clear these
  for (const message of ["Connect your AAVSO observer code.", "Choose the observation filter.", "Planet not identified. Enter the full planet designation.", "Left for you to review.", AUTO_HELD_NOTE])
    assert.deepEqual(autoReviewStop({ message }), { state: "review", note: message, rechecked: true });
  //anything else reruns once then fails
  const message = "Plate solving failed. Local observation not found.";
  const first = autoReviewStop({ message }, {}, 1_000_000);
  assert.deepEqual(first, { state: "waiting", note: message, stops: 1, retriedAt: 1_000_000 });
  assert.equal(autoStopPaused(first, 1_030_000), true);
  assert.equal(autoStopPaused(first, 1_061_000), false);
  assert.equal(autoStopPaused({}, 1_000_000), false);
  assert.deepEqual(autoReviewStop({ message }, first, 1_100_000), { state: "failed", note: message });
  //known outages wait through longer interruptions
  const busy = "Could not download this original frame. Service unavailable. Try again shortly.";
  let entry1 = {}, at = 1_000_000;
  for (const [stops, pause] of [[1, 60_000], [2, 180_000], [3, 600_000], [4, 1_800_000]]) {
    entry1 = { ...entry1, ...autoReviewStop({ message: busy }, entry1, at) };
    assert.deepEqual(entry1, { state: "waiting", note: busy, stops, retriedAt: at });
    assert.equal(autoStopPaused(entry1, at + pause - 1), true);
    assert.equal(autoStopPaused(entry1, at + pause), false);
    at += pause;
  }
  assert.deepEqual(autoReviewStop({ message: busy }, entry1, at), { state: "waiting", note: busy, stops: 4, retriedAt: at });
  assert.deepEqual(autoReviewStop({ message: "Try again shortly." }, entry1, at), { state: "failed", note: "Try again shortly." });
  //resume rows failed after old single rerun
  const older = [{ ...item("restart"), state: "failed", note: busy, stops: 1, retriedAt: 5 },
    { ...item("spent"), state: "failed", note: busy, stops: 4, retriedAt: 5 },
    { ...item("bad"), state: "failed", note: busy, bad: "Star field not recognised" },
    { ...item("other"), state: "failed", note: "Plate solving failed. Local observation not found.", stops: 1, retriedAt: 5 },
    //dropped requests and busy restores pass too
    { ...item("dropped"), state: "failed", note: "Plate solving failed. Local computation failed. Check your connection." },
    { ...item("busy"), state: "failed", note: "Wait for the current calculation to finish before restoring an observation." }];
  assert.deepEqual(parseAutoQueue(JSON.stringify(older)).map(entry => [entry.id, entry.state, entry.stops]),
    [["restart", "waiting", 1], ["spent", "waiting", 4], ["bad", "failed", undefined], ["other", "failed", 1], ["dropped", "waiting", 1], ["busy", "waiting", 1]]);
  //paused entry waits then becomes pickable
  const entry = { ...item("night"), ...first }, facts = { stored: true, account: { state: "ready" } };
  assert.equal(autoReady(entry, facts, null, 1_030_000), false);
  assert.equal(autoReady(entry, facts, null, 1_061_000), true);
  assert.deepEqual(retryFailedAuto([{ ...entry, state: "failed" }]), [{ id: "night", name: "night.zip", addedAt: 1, execution: "browser", state: "waiting" }]);
  //old waiting rows get sorted on read
  const saved = [item("a", { state: "review", rechecked: true, presolved: true, note: "No comparison stars were suggested. Select them yourself." }),
    item("b", { state: "review", rechecked: true, note: "The catalog lookup did not finish." }), item("c", { state: "review", rechecked: true, note: "Choose the observation filter." })];
  assert.deepEqual(parseAutoQueue(JSON.stringify(saved)).map(entry => [entry.id, entry.state, entry.bad]), [["a", "failed", "No comparison stars"], ["b", "waiting", undefined], ["c", "review", undefined]]);
});

test("a run is labelled by who made its review choices, and nothing else is accepted as a label", async () => {
  const { reviewedBy, reviewerOf } = await import("../src/lib/reviewed-by.ts");
  assert.equal(reviewerOf(true), "auto");
  assert.equal(reviewerOf(false), "person");
  assert.equal(reviewedBy("auto"), "auto");
  assert.equal(reviewedBy("person"), "person");
  for (const value of ["", "AUTO", "server", null, undefined, 1, {}]) assert.equal(reviewedBy(value), null);
});

test("the banner states one thing: the run in progress, else why the queue is not moving", async () => {
  const { autoActivity } = await import("../src/lib/auto-queue.ts");
  const pick = (key, changes = {}) => ({ key, provider: "liverpool", runId: key, name: "TRAPPIST-1", addedAt: 1, state: "waiting", ...changes });
  const base = { items: [], imports: [], lanes: [], serverImports: [], importing: null, importNote: null, updating: false, moving: false, elsewhere: false };
  //ruaa had thirteen imports during release
  const held = autoActivity({ ...base, items: [item("a", { state: "done" })], imports: Array.from({ length: 13 }, (_, n) => pick(`p${n}`)), updating: true });
  assert.equal(held.line, "Paused while the site updates");
  assert.equal(held.active, true);
  assert.equal(Math.round(held.percent), 7);
  assert.equal(autoActivity({ ...base, items: [item("a", { state: "working" })], updating: true,
    lanes: [{ name: "WASP-50", message: "Checking frames", percent: 20 }] }).line, "WASP-50: Checking frames");
  assert.equal(autoActivity({ ...base, imports: [pick("p")], importing: { name: "TRAPPIST-1", night: "2020-07-30" } }).line, "Starting the import of TRAPPIST-1, 2020-07-30");
  assert.equal(autoActivity({ ...base, items: [item("a", { state: "working" })], imports: [pick("p")],
    lanes: [{ name: "TRAPPIST-1", message: "Registered 2 of 66 frames", percent: 40 }],
    serverImports: [{ name: "TRAPPIST-1", message: "Downloading Liverpool FITS 122 of 228" }] }).line,
    "TRAPPIST-1: Registered 2 of 66 frames");
  assert.equal(autoActivity({ ...base, imports: [pick("p")], importNote: "Your unreduced observations hold 8.0 GB of source data.",
    serverImports: [{ name: "WASP-35", message: "Downloading LCO FITS 643 of 1596" }] }).line, "Importing WASP-35: Downloading LCO FITS 643 of 1596");
  assert.equal(autoActivity({ ...base, imports: [pick("p")], importNote: "The worker queue is full. Try importing in a moment." }).line,
    "Next import waits: The worker queue is full. Try importing in a moment.");
  //imports stay few ahead of runs
  assert.equal(autoActivity({ ...base, items: ["a", "b", "c"].map(id => item(id)), imports: [pick("p")], importNote: "Your unreduced observations hold 8.0 GB of source data." }).line, "Starting the next observation");
  assert.deepEqual(autoActivity({ ...base, items: [item("a")], elsewhere: true }), { line: "Running in another tab.", percent: 0, active: false });
  //settled runs and progress move the bar
  const moving = autoActivity({ ...base, items: [item("a", { state: "done" }), item("b", { state: "failed", bad: "Too few frames" }), item("c", { state: "working" }), item("d")],
    imports: [pick("p")], lanes: [{ name: "c", message: "EXOTIC", percent: 50 }] });
  assert.equal(moving.percent, 50);
  assert.equal(moving.line, "c: EXOTIC");
  assert.deepEqual(autoActivity({ ...base, items: [item("a", { state: "done" })] }), { line: "Queue finished", percent: 100, active: false });
});

test("the queue's summary counts what is left and what needs a person, not the run in progress or runs that succeeded", () => {
  const items = [item("a", { state: "working" }), item("b"), item("c", { state: "done" }), item("d", { state: "done" }), item("e", { state: "failed" }), item("f", { state: "failed", bad: "Transit outside observing window" })];
  assert.equal(autoQueueSummary(items, [{ state: "waiting" }]), "2 waiting · 1 failed · 1 bad data");
  assert.equal(autoQueueSummary(items, [], new Set(["c", "d"])), "1 waiting · 1 failed · 1 bad data");
  assert.equal(autoQueueSummary([item("a", { state: "working" })], []), "");
  assert.equal(autoQueueSummary([item("c", { state: "done" })], []), "");
  assert.equal(autoQueueSummary([], []), "");
});

test("a row being copied into the browser shows the measured transfer, not a bare Opening", () => {
  assert.equal(autoOpeningMessage(undefined), "Opening");
  assert.equal(autoOpeningMessage("Opening browser storage…"), "Opening");
  assert.equal(autoOpeningMessage("Control moved to another tab."), "Opening");
  const transfer = "Downloading frames 210 of 246";
  assert.equal(autoOpeningMessage(transfer), transfer);
});

test("the watchdog's set-aside note describes that pass only and goes once the observation moves again", () => {
  assert.equal(withoutStallNote(AUTO_STALL_NOTE), undefined);
  assert.equal(withoutStallNote(`Accepted the saturation warning · ${AUTO_STALL_NOTE}`), "Accepted the saturation warning");
  assert.equal(withoutStallNote("Too large for this browser. Run on the server."), "Too large for this browser. Run on the server.");
  assert.equal(withoutStallNote(undefined), undefined);
});

test("the next archive night is copied ahead only once every observation in hand has its own copy here", async () => {
  const { autoDownloadAhead } = await import("../src/lib/auto-queue.ts");
  const item = (id, state = "waiting", execution = "browser") => ({ id, name: id, execution, state, addedAt: 0 });
  const job = (id, state = "ready", sourceName = `LCO-WASP-${id}-2024-12-01.zip`, progress = 18) => ({ id, state, sourceName, progress });
  const items = [item("a", "working"), item("b"), item("c")];
  const jobs = [job("a", "running"), job("b"), job("c")];
  const none = new Set();
  //night in hand still downloading
  assert.equal(autoDownloadAhead(items, [items[0]], jobs, none, none), null);
  assert.deepEqual(autoDownloadAhead(items, [items[0]], jobs, new Set(["a"]), none), { id: "b", ready: true });
  //server importing night copies as frames arrive
  assert.deepEqual(autoDownloadAhead(items, [items[0]], [job("a", "running"), job("b", "running", undefined, 5)], new Set(["a"]), none), { id: "b", ready: false });
  //skip nights already copied here
  assert.equal(autoDownloadAhead(items, [items[0]], jobs, new Set(["a"]), new Set(["b"]))?.id, "c");
  //upload or server run comes first
  assert.equal(autoDownloadAhead(items, [items[0]], [job("a", "running"), job("b", "ready", "night.zip")], new Set(["a"]), none), null);
  assert.equal(autoDownloadAhead([items[0], item("b", "waiting", "server")], [items[0]], jobs, new Set(["a"]), none), null);
  assert.equal(autoDownloadAhead(items, [items[0]], [job("a", "running"), job("b", "succeeded", undefined, 100)], new Set(["a"]), none), null);
  //nothing in hand so take next night
  assert.equal(autoDownloadAhead(items, [], jobs, none, none), null);
  const first = { ...job("b", "running", "NOIRLab-WASP-29.zip", 4), sourceSize: 0 };
  const idle = (...entries) => autoDownloadAhead([items[1]], [], entries, none, none);
  assert.deepEqual(idle(first), {id: "b", ready: false});
  assert.equal(autoDownloadAhead(items, [], [first], none, none), null);
  assert.equal(autoDownloadAhead([items[1]], [], [first], none, new Set(["b"])), null);
  assert.equal(autoDownloadAhead([item("b", "waiting", "server")], [], [first], none, none), null);
  for (const change of [{progress: 19}, {sourceSize: 42}, {execution: {runtime: "browser"}}, {state: "ready"}, {sourceName: "night.zip"}]) {
    assert.equal(idle({...first, ...change}), null);
  }
});

test("during one LCO handoff only a growing LCO sequence can copy fresh frames", async () => {
  const { autoDownloadAhead } = await import("../src/lib/auto-queue.ts");
  const first = item("older", { state: "working" });
  const next = item("new");
  const opening = { id: first.id, sourceName: "LCO-older.zip", state: "ready", progress: 18, sourceSize: 0 };
  const incoming = { ...opening, id: next.id, sourceName: "LCO-new.zip", state: "running", progress: 6 };
  const none = new Set();
  const plan = (old = opening, job = incoming, lanes = [first], queued = next, saved = none) =>
    autoDownloadAhead([...lanes, queued], lanes, [old, job], none, saved);
  assert.deepEqual(plan(), { id: "new", ready: false, recent: true });
  for (const change of [{ state: "ready" }, { state: "failed" }, { state: "queued" }, { progress: 16 }, { progress: 1 },
      { sourceName: "NOIRLab-other.zip" }, { sourceSize: 100 }, { execution: { runtime: "browser" } }, { submission: {} }])
    assert.equal(plan(opening, { ...incoming, ...change }), null);
  for (const change of [{ inputs: { expired: true } }, { state: "failed" }, { submission: {} },
      { sourceName: "other.zip" }, { sourceSize: 100 }, { execution: { runtime: "browser" } }])
    assert.equal(plan({ ...opening, ...change }), null);
  for (const lanes of [[first, item("other")], [{ ...first, memoryRetry: true }], [{ ...first, state: "waiting" }]])
    assert.equal(plan(opening, incoming, lanes), null);
  assert.equal(plan(opening, incoming, [first], { ...next, memoryRetry: true }), null);
  for (const id of [first.id, next.id]) assert.equal(plan(opening, incoming, [first], next, new Set([id])), null);
  assert.deepEqual(autoDownloadAhead([first, next], [first], [opening, incoming], new Set([first.id]), none), { id: "new", ready: false });
});

test("a paused storage or archive retry leaves the next download free to copy", async () => {
  const { autoDownloadAhead } = await import("../src/lib/auto-queue.ts");
  const now = Date.now(), none = new Set();
  const waiting = id => ({ id, name:id, execution:"browser", state:"waiting", addedAt:0 });
  const paused = { ...waiting("retry"), deliveryAttempts:2, retriedAt:now - 90_000 };
  const incoming = { id:"next", state:"running", sourceName:"Liverpool-WASP-2.zip", progress:6, sourceSize:0 };
  const active = { ...waiting("active"), state:"working" };
  const queue = [paused, waiting(incoming.id)];
  for (const error of ["This complete sequence needs about 2.9 GB free for import, review and reduction; 2.2 GB is available.",
    "Liverpool could not deliver the next FITS frame."]) {
    const failed = { id:paused.id, state:"failed", sourceName:"Liverpool-WASP-1.zip", progress:3, error };
    const jobs = [failed, incoming];
    assert.deepEqual(autoDownloadAhead(queue, [], jobs, none, none), { id:"next", ready:false });
    assert.equal(autoDownloadAhead([active, ...queue], [active], jobs, none, none), null);
    assert.deepEqual(autoDownloadAhead([active, ...queue], [active], jobs, new Set(["active"]), none), { id:"next", ready:false });
    assert.equal(autoDownloadAhead([{ ...paused, retriedAt:now - 601_000 }, queue[1]], [], jobs, none, none), null);
    for (const change of [{sourceName:"upload.zip"}, {progress:19}, {execution:{runtime:"browser"}}, {error:"Damaged image."}]) {
      assert.equal(autoDownloadAhead(queue, [], [{ ...failed, ...change }, incoming], none, none), null);
    }
  }
});

test("Auto retries a busy workspace release after the account has the final status", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = (await import("typescript")).default, vm = await import("node:vm");
  const source = readFileSync(new URL("../src/components/auto-queue.tsx", import.meta.url), "utf8");
  const start = source.indexOf("useEffect(() => {", source.indexOf("const released = useRef"));
  const end = source.indexOf("const elsewhere =", start);
  const code = ts.transpileModule(source.slice(start, end), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const local = { id: "night", state: "failed", registered: true, controlledHere: true, attempt: "current" };
  const account = { id: "night", state: "running", execution: { attempt: "current" } };
  const calls = [], released = { current: new Set() };
  let busy = true;
  const render = () => vm.runInNewContext(code, {
    released, offloading: { current: new Map() }, useEffect: fn => fn(), enabled: true, reviews: [], retryOffload: 0,
    loaded: true, browserJobs: [local], jobs: [account], items: [item("night", { state: "failed" })],
    release: id => { calls.push(id); return !busy; }, offload() {}, onChanged() {},
  });
  render();
  assert.deepEqual(calls, []);
  account.state = "failed";
  render();
  assert.deepEqual(calls, ["night"]);
  busy = false;
  render();
  render();
  assert.deepEqual(calls, ["night", "night"]);
});

test("Clear queue beside the switch is a link that turns red on the first press and empties every unimported pick on the second", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = (await import("typescript")).default, vm = await import("node:vm");
  const source = readFileSync(new URL("../src/components/auto-queue.tsx", import.meta.url), "utf8");
  const start = source.indexOf("//same pause as submit all trash"), end = source.indexOf("\n//switch retries stopped observations", start);
  const jsx = (type, props) => ({ type, props }), exports = {};
  let picks = [], armed = false, lapse = null;
  vm.runInNewContext(ts.transpileModule(source.slice(start, end), { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, {
    exports, require: () => ({ jsx, jsxs: jsx }),
    useState: () => [armed, value => { armed = value; }], useEffect: effect => { lapse = effect(); },
    setTimeout: (callback, delay) => { assert.equal(delay, 3000); return { callback }; }, clearTimeout() {},
    useAutoImports: userId => { assert.equal(userId, "owner"); return { items: picks, change: update => { picks = update(picks); } }; },
  });
  const button = () => exports.AutoQueueClear({ userId: "owner" });
  const text = node => [].concat(node.props.children).flat(Infinity).join("");
  //nothing queued means no link
  assert.equal(button(), null);
  picks = Array.from({ length: 1234 }, (_, index) => ({ key: `lco:${index}`, provider: "lco", runId: String(index), name: "WASP-35 b", addedAt: 1, state: index % 2 ? "failed" : "waiting" }));
  assert.deepEqual([button().type, button().props.className, text(button())], ["button", "text-button auto-queue-clear", "Clear queue (1,234)"]);
  //first press only turns it red
  button().props.onClick();
  assert.equal(picks.length, 1234);
  assert.deepEqual([button().props.className, button().props.title], ["text-button auto-queue-clear auto-queue-clear--armed", "Press again to clear"]);
  //red lapses back without second press
  button();
  assert.equal(typeof lapse, "function");
  armed = false;
  assert.equal(button().props.className, "text-button auto-queue-clear");
  button().props.onClick();
  button().props.onClick();
  assert.deepEqual([picks.length, armed, button()], [0, false, null]);
});

test("turning auto mode off keeps every queued dataset and observation listed, only paused", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = (await import("typescript")).default, vm = await import("node:vm");
  const source = readFileSync(new URL("../src/components/auto-queue.tsx", import.meta.url), "utf8");
  const start = source.indexOf("const NONE: ReadonlySet<string>"), end = source.indexOf("\n//same pause as submit all trash", start);
  const jsx = (type, props) => ({ type, props }), exports = {};
  let enabled = true;
  const picks = Array.from({ length: 100 }, (_, index) => ({ key: `lco:${index}`, provider: "lco", runId: String(index), name: `TOI-${index} b`, addedAt: 1, state: "waiting" }));
  const queue = [item("waits"), item("runs", { state: "working" })];
  vm.runInNewContext(ts.transpileModule(source.slice(start, end) + "\nexports.rows = AutoPickRows; exports.row = AutoQueueRow; exports.retrying = useAutoRetrying;",
    { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, {
    exports, require: () => ({ jsx, jsxs: jsx }), X: "X", ARCHIVE_NAME: { lco: "LCO" }, removeAutoImport: list => list, Date,
    ...(await import("../src/lib/auto-outcome.ts")),
    useMemo: fn => fn(), useAutoMode: () => ({ enabled }), useAutoStage: () => null,
    useAutoImports: () => ({ items: picks, change() {} }), useAutoQueue: () => ({ items: queue, change() {} }),
  });
  const words = node => !node ? null : typeof node === "string" ? node : typeof node === "object" ? [].concat(node.props?.children ?? []).flat(Infinity).map(words).filter(Boolean).join("") : "";
  const view = () => ({ rows: exports.rows({ userId: "owner" }).props.children.length, retrying: [...exports.retrying("owner")],
    waits: words(exports.row({ item: queue[0], enabled })), runs: words(exports.row({ item: queue[1], enabled })) });
  assert.deepEqual(view(), { rows: 100, retrying: ["waits", "runs"], waits: "In the auto queue", runs: "Auto mode: running" });
  enabled = false;
  assert.deepEqual(view(), { rows: 100, retrying: ["waits", "runs"], waits: "In the auto queue", runs: "Auto mode paused" });
  for (const stop of [{ state: "review" }, { state: "failed", exhausted: true }]) {
    picks.push({ ...picks[0], ...stop, key: "lco:old" });
    const pill = exports.rows({ userId: "owner" }).props.children[0].props.children[0];
    assert.equal(pill.props.className, "job-state job-state--failed");
    assert.equal(words(pill), "bad data");
    const message = exports.row({ item: { ...stop, note: "Target lost" }, enabled });
    assert.match(message.props.className, /--stopped/);
    assert.equal(words(message), "Target lost");
    picks.pop();
  }
});

test("extra browser nights wait while browser storage is over its cap", async () => {
  const { autoDiskBudget, autoDiskNeed, fitAutoDisk } = await import("../src/lib/auto-queue.ts");
  assert.equal(autoDiskBudget(null), 15e9);
  assert.equal(autoDiskBudget(55e9), 15e9);
  assert.equal(autoDiskBudget(200e9), 30e9);
  assert.equal(autoDiskBudget(297e9), 40e9);
  assert.equal(autoDiskBudget(23.7e9, 13e9), 19.42e9);
  assert.equal(autoDiskBudget(12e9, 10e9), 10e9);
  assert.equal(autoDiskBudget(200e9, 39e9), 40e9);
  assert.equal(autoDiskNeed({ sourceSize: 2e9 }), 8e9);
  assert.equal(autoDiskNeed({ sourceSize: 2e9 }, true), 6e9);
  assert.equal(autoDiskNeed(undefined), 5e9);
  const item = (id, state, execution = "browser") => ({ id, name: id, execution, state, addedAt: 0 });
  const need = () => 8e9;
  const active = [item("a", "working"), item("b", "waiting"), item("c", "waiting")];
  assert.deepEqual(fitAutoDisk(active, 13e9, autoDiskBudget(23.7e9, 13e9), () => autoDiskNeed()).map(x => x.id), ["a", "b"]);
  active[1].state = "working";
  assert.deepEqual(fitAutoDisk(active, 13e9, autoDiskBudget(23.7e9, 13e9), () => autoDiskNeed()).map(x => x.id), ["a", "b"]);
  //first night always runs
  assert.deepEqual(fitAutoDisk([item("a", "waiting"), item("b", "waiting")], 30e9, 15e9, need).map(x => x.id), ["a"]);
  //running night blocks more when full
  assert.deepEqual(fitAutoDisk([item("a", "working"), item("b", "waiting")], 34e9, 15e9, need).map(x => x.id), ["a"]);
  //room for two more
  assert.deepEqual(fitAutoDisk([item("a", "working"), item("b", "waiting"), item("c", "waiting"), item("d", "waiting")], 5e9, 24e9, need).map(x => x.id), ["a", "b", "c"]);
  //server runs never wait on browser disk
  assert.deepEqual(fitAutoDisk([item("a", "working"), item("s", "waiting", "server")], 34e9, 15e9, need).map(x => x.id), ["a", "s"]);
});

test("add all queues a page oldest night first so the queue runs oldest to newest", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = (await import("typescript")).default, vm = await import("node:vm");
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/components/auto-picks.tsx", import.meta.url), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
    { exports, require: name => name === "react/jsx-runtime" ? { jsx: () => null, jsxs: () => null } : {} });
  const page = [{ id: "c", night: "2026-12-20" }, { id: "b", night: "2026-12-17" }, { id: "b2", night: "2026-12-17" }, { id: "a", night: "2021-08-30" }];
  assert.deepEqual(Array.from(exports.oldestFirst(page), run => run.id), ["a", "b", "b2", "c"]);
  assert.deepEqual(page.map(run => run.id), ["c", "b", "b2", "a"]);
});

test("a browser storage hiccup opening a night leaves it waiting twice before it fails", async () => {
  const { autoOpenFailure } = await import("../src/lib/auto-queue.ts");
  const hiccup = "Could not save browser data. Try again.";
  assert.deepEqual(autoOpenFailure({}, hiccup, 5), { state: "waiting", attempts: 1, retriedAt: 5 });
  assert.deepEqual(autoOpenFailure({ attempts: 1 }, "Browser storage is busy. Close other Exoplanet World tabs and retry.", 6), { state: "waiting", attempts: 2, retriedAt: 6 });
  assert.deepEqual(autoOpenFailure({ attempts: 2 }, hiccup), { state: "failed", note: hiccup });
  assert.deepEqual(autoOpenFailure({}, "Browser storage is full. Free some space."), { state: "failed", note: "Browser storage is full. Free some space." });
  assert.deepEqual(autoOpenFailure({}, "Could not open this observation"), { state: "failed", note: "Could not open this observation" });
  for (const interrupted of ["Original file unavailable. Reconnect it.", "Could not save the original input reference. Your previous copy is preserved.",
    "An original frame failed its integrity check. Retry downloading the observation."]) {
    assert.deepEqual(autoOpenFailure({}, interrupted, 8), { state: "waiting", openAttempts: 1, openAfter: 15008 });
    assert.equal(autoOpenFailure({ openAttempts: 4 }, interrupted, 8).state, "failed");
  }
  //server still preparing the night
  const refused = "Only an observation waiting for review can move to this browser.";
  assert.deepEqual(autoOpenFailure({}, refused, 7), { state: "waiting", attempts: 1, retriedAt: 7 });
  assert.deepEqual(autoOpenFailure({ attempts: 2 }, refused), { state: "failed", note: refused });
});

test("browser opens recover after an outage without spending EXOTIC retries or tying up a lane", async () => {
  const { autoOpenFailure } = await import("../src/lib/auto-queue.ts");
  const facts = { account: { state: "ready" }, stored: true };
  const message = "Could not open this observation. Try again.";
  const old = item("a", { state: "failed", note: message, attempts: 1 });
  let [next] = reconcileAuto([old], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(reconcileAuto([{ ...old, bad: "Target lost" }], () => facts)[0].state, "review");
  let now = 1000;
  for (const pause of [15_000, 60_000, 180_000, 600_000]) {
    next = { ...next, ...autoOpenFailure(next, message, now) };
    assert.equal(next.state, "waiting");
    assert.equal(next.attempts, 1);
    const ready = entry => autoReady(entry, facts, null, now + pause - 1);
    assert.equal(currentAutoItem([next, item("b")], ready).id, "b");
    now += pause;
    assert.equal(autoReady(next, facts, null, now), true);
  }
  const failed = { ...next, ...autoOpenFailure(next, message, now) };
  assert.equal(reconcileAuto([failed], () => facts)[0].state, "failed");
  for (const status of [408, 429, 500, 502, 503, 504]) assert.equal(autoRetryLater(status, "Temporarily unavailable"), true);
  for (const status of [400, 401, 403, 404, 413]) assert.equal(autoRetryLater(status, "Refused"), false);
});

test("overnight connection losses resume on a bounded schedule and allow another import", async () => {
  const { autoOpenFailure, canStartAutoImport, autoActivity } = await import("../src/lib/auto-queue.ts");
  const now = 4_000_000;
  const facts = { account: { state: "ready" }, stored: true };
  const delayed = ["Could not open this observation. Check your connection.", "The site is updating.",
    "Plate solving failed. Could not synchronize browser results. Your files remain in this browser."].map((message, index) => {
    const previous = item(String(index), { openAttempts: 4, attempts: 1 });
    const change = autoOpenFailure(previous, message, now);
    assert.deepEqual(change, { state: "waiting", openAttempts: 4, openAfter: now + 1_800_000 });
    const [entry] = parseAutoQueue(JSON.stringify([{ ...previous, ...change }]));
    assert.equal(autoReady(entry, facts, null, now), false);
    assert.equal(autoReady(entry, facts, null, now + 1_800_000), true);
    assert.equal(entry.attempts, 1);
    assert.equal(autoReviewStop({ message }, { stops: 4 }, now).state, "waiting");
    return entry;
  });
  assert.equal(canStartAutoImport(delayed, now), true);
  assert.equal(canStartAutoImport([...delayed, item("fresh")], now), false);
  assert.equal(canStartAutoImport([...delayed, ...delayed], now), false);
  assert.equal(canStartAutoImport(delayed, now + 1_800_000), false);
  assert.equal(canStartAutoImport(delayed.slice(0, 2), now + 1_800_000), true);
  const items = delayed.map(entry => ({ ...entry, openAfter: Date.now() + 60_000 }));
  const summary = autoActivity({ items, imports: [], lanes: [], serverImports: [], importing: null,
    importNote: null, updating: false, moving: false, elsewhere: false });
  assert.equal(summary.line, "Waiting to retry observations");
  assert.equal(summary.percent, 0);
  assert.equal(autoOpenFailure({ openAttempts: 4 }, "Access denied. Reload and try again.", now).state, "failed");
  assert.equal(autoOpenFailure({ openAttempts: 4 }, "Original file unavailable. Reconnect it.", now).state, "failed");
});

test("archive outages can recover after a whole night without weakening refusals or duplicate checks", () => {
  const [first] = addAutoImport([], { provider: "lco", runId: "a", name: "A" });
  for (const outcome of [autoImportOutcome(503, "Temporarily unavailable"), autoImportOutcome(429, ""),
    autoImportOutcome(409, { busy: true, error: "Storage is low. Try again when space is available." }),
    { kind: "later", message: "Could not reach the server to start this import." }]) {
    const [held] = settleAutoImport([{ ...first, refusals: 119 }], first.key, outcome, 1000);
    assert.equal(held.state, "waiting");
    assert.equal(held.checkAt, 301000);
    assert.equal(held.bad, undefined);
    assert.equal(recheckImports([held], 300999)[0].checkAt, 301000);
    const [ready] = recheckImports([held], 301000);
    assert.equal(ready.checkAt, undefined);
    assert.deepEqual(settleAutoImport([ready], ready.key, autoImportOutcome(409, { confirmationRequired: true })), []);
    assert.equal(settleAutoImport([ready], ready.key, autoImportOutcome(401, ""))[0].state, "failed");
  }
});

test("verified partial imports retry delivery separately from reduction attempts", () => {
  const job = { state: "failed", sourceName: "Liverpool-T1.zip", progress: 12, error: "Liverpool could not deliver the next FITS frame. Verified 17 of 90 frames. Retry; completed frames are saved." };
  const facts = { account: job, stored: false };
  const previous = item("night", { state: "failed", attempts: 2, retriedAt: 1000, note: job.error + " Tried 3 times." });
  const [entry] = reconcileAuto([previous], () => facts);
  assert.equal(entry.state, "waiting");
  assert.equal(entry.attempts, undefined);
  assert.equal(entry.deliveryAttempts, 2);
  for (const [count, minutes] of [[1, 1], [2, 3], [3, 10], [5, 10], [60, 10]]) {
    const next = { ...entry, deliveryAttempts: count };
    const at = next.retriedAt + minutes * 60_000;
    assert.equal(autoReady(next, facts, null, at - 1), false);
    assert.equal(autoReady(next, facts, null, at), true);
    assert.deepEqual(autoStep(next, undefined, job), { kind: "again", delivery: true });
    assert.equal(autoReady(next, { ...facts, account: { ...job, state: "ready" } }, null, at - 1), true);
    assert.deepEqual(autoStep(next, { state: "failed", error: "A reduction stopped." }, job), { kind: "restore", count: "attempts" });
  }
  for (const change of [{ progress: 19 }, { sourceName: "my-upload.zip" }, { error: "Liverpool refused the next FITS frame." },
    { error: "NOIRLab returned an incomplete image. Retry the import." }]) {
    assert.equal(autoStep({ ...previous, state: "waiting" }, undefined, { ...job, ...change }).state, "failed");
  }
});

test("storage shortages allow time for cleanup and leave later observations runnable", () => {
  const error = "This complete sequence needs about 12.6 GB free for import, review and reduction; 10.3 GB is available.";
  const account = { state: "failed", progress: 3, error };
  const known = { account, stored: false };
  const earlier = item("a", { state: "failed", attempts: 2, retriedAt: 1000, note: error + " Tried 3 times." });
  const [next] = reconcileAuto([earlier], () => known);
  assert.equal(next.state, "waiting");
  assert.equal(autoReady(next, known, null, 600_999), false);
  assert.equal(autoReady(next, known, null, 601_000), true);
  assert.deepEqual(autoStep(next, undefined, account), { kind: "again", delivery: true });
  const [spent] = reconcileAuto([{ ...earlier, attempts: 6, note: error + " Tried 7 times." }], () => known);
  assert.equal(spent.state, "waiting");
  assert.equal(spent.attempts, undefined);
  assert.equal(spent.deliveryAttempts, 6);
  const recent = { ...known, account: { ...account, updatedAt: new Date(1000).toISOString() } };
  assert.equal(autoReady(item("first"), recent, null, 60_999), false);
  assert.equal(autoReady(item("first"), recent, null, 61_000), true);
  for (const deliveries of [6, 7, 55, 150]) {
    const waiting = { ...spent, deliveryAttempts: deliveries };
    assert.equal(autoReady(waiting, known, null, 600_999), false);
    assert.equal(autoReady(waiting, known, null, 601_000), true);
    assert.equal(autoReady(waiting, { ...known, account: { state: "ready" } }, null, 2000), true);
    assert.deepEqual(autoStep(waiting, undefined, account), { kind: "again", delivery: true });
    assert.deepEqual(autoStep(waiting, undefined, { state: "ready" }), { kind: "open" });
  }
  const exhausted = { ...next, attempts: 2 };
  assert.equal(autoStep(exhausted, undefined, { ...account, progress: 80 }).state, "failed");
  assert.equal(autoStep(exhausted, account, undefined).state, "failed");
  assert.equal(reconcileAuto([earlier], () => ({ ...known, local: account }))[0].state, "failed");
  assert.equal(reconcileAuto([{ ...earlier, note: "Stopped." }], () => known)[0].state, "failed");
});

test("a night refused while the server prepared it rejoins the queue once the server has it ready", () => {
  const stopped = item("a", { state: "failed", note: "Only an observation waiting for review can move to this browser." });
  const facts = account => () => ({ account, stored: false });
  assert.deepEqual(reconcileAuto([stopped], facts({ state: "ready", execution: null }), 9_000).map(entry => [entry.state, entry.note, entry.attempts, entry.retriedAt]),
    [["waiting", undefined, 1, 9_000]]);
  //still downloading on the server
  assert.equal(reconcileAuto([stopped], facts({ state: "running", progress: 8, execution: null }), 9_000)[0].state, "failed");
  //tries used up or other failures stay
  assert.equal(reconcileAuto([{ ...stopped, attempts: AUTO_RETRIES }], facts({ state: "ready", execution: null }), 9_000)[0].state, "failed");
  assert.equal(reconcileAuto([{ ...stopped, note: "Plate solving did not finish." }], facts({ state: "ready", execution: null }), 9_000)[0].state, "failed");
});

test("older missing stellar measurements get one immediate catalog check", () => {
  const [pick] = addAutoImport([], { provider: "noirlab", runId: "night", name: "k2-303b", query: { target: "k2-303b" } });
  const note = "Published transit timing or fit parameters are missing.";
  const [restored] = parseAutoImports(JSON.stringify([{ ...pick, state: "review", note, checkAt: 999999 }]));
  assert.equal(restored.state, "waiting");
  assert.equal(restored.checkAt, undefined);
  assert.deepEqual(restored.query, pick.query);
  const checked = settleAutoImport([restored], pick.key, { kind: "review", message: note, temporary: false }, 120);
  const [again] = parseAutoImports(JSON.stringify(checked));
  assert.equal(again.state, "waiting");
  assert.equal(again.checkAt, catalogRetryAt(false, 120));
  assert.equal(parseAutoImports(JSON.stringify([{ ...pick, state: "review", note: "Stopped.", checkAt: 200 }]))[0].state, "waiting");
});

test("catalog checks survive reload and go behind new picks without blocking the queue", async () => {
  const { settleCatalogCheck, autoImportReady } = await import("../src/lib/auto-queue.ts");
  const pick = { provider: "lco", runId: "night", name: "TOI-900001.01", query: { start: "2026-06-01" } };
  const picks = addAutoImport(addAutoImport([], pick), { ...pick, runId: "next" });
  const decision = autoImportOutcome(409, { review: true, error: "Missing stellar parameters.", temporary: false });
  const saved = parseAutoImports(JSON.stringify(settleAutoImport(picks, picks[0].key, decision)));
  assert.equal(saved[0].state, "waiting");
  assert.deepEqual(saved[0].query, pick.query);
  assert.equal(saved.find(autoImportReady).runId, "next");
  assert.equal(autoQueueSummary([], saved), "2 waiting");
  assert.equal(recheckImports(saved, saved[0].checkAt - 1), saved);
  const due = recheckImports(saved, saved[0].checkAt);
  assert.deepEqual(due.map(item => item.runId), ["next", "night"]);
  assert.equal(due[1].state, "waiting");
  assert.equal(catalogRetryAt(true, 0), 300000);
  assert.equal(catalogRetryAt(false, 0), 21600000);
  const stop = autoReviewStop({ candidate: pick.name, temporary: true, message: "Candidate catalog request timed out." }, {}, 123);
  const [restored] = parseAutoQueue(JSON.stringify([item("night", stop)]));
  assert.equal(restored.state, "waiting");
  assert.equal(restored.candidate, pick.name);
  assert.equal(restored.checkAt, 300123);
  const known = { local: { state: "ready" }, stored: true };
  assert.equal(autoReady(restored, known, null, 300125), false);
  const list = [restored];
  assert.equal(settleCatalogCheck(list, "night", pick.name, 123, true, false), list);
  const deferred = settleCatalogCheck(list, "night", pick.name, 300123, false, true, 300125);
  assert.equal(deferred[0].state, "waiting");
  assert.equal(deferred[0].checkAt, 600125);
  const reopened = settleCatalogCheck(deferred, "night", pick.name, 600125, true, false);
  assert.equal(autoReady(reopened[0], known), true);
  assert.equal(reopened[0].note, undefined);
  const transient = autoImportOutcome(409, { review: true, temporary: true, error: "Catalog lookup unavailable. Auto mode will retry." });
  const delayed = parseAutoImports(JSON.stringify(settleAutoImport(picks, picks[0].key, transient, 100)));
  assert.equal(autoQueueSummary([], delayed), "2 waiting");
  assert.equal(delayed.find(autoImportReady).runId, "next");
  assert.equal(recheckImports(delayed, 300099), delayed);
  assert.deepEqual(recheckImports(delayed, 300100).filter(autoImportReady).map(item => item.runId), ["next", "night"]);
  const stopped = [{ ...delayed[0], state: "review" }];
  assert.equal(parseAutoImports(JSON.stringify(stopped))[0].state, "waiting");
});

test("verified unusable archive picks count as bad data while service errors stay distinct", async () => {
  const { autoStatusLine, autoStopNotes, autoStopped } = await import("../src/lib/auto-watchdog.ts");
  const warning = "NASA classifies this object as a false positive or false alarm. Review its status before reducing or submitting it.";
  const few = "At least five frames are needed for a reduction.";
  const bad = addAutoImport([], { provider: "lco", runId: "short", name: "A" });
  for (const [status, error, review, reason] of [[422, few, false, "Too few frames"], [409, warning, true, "Catalog false positive"]]) {
    const decision = autoImportOutcome(status, { error, review });
    const stopped = parseAutoImports(JSON.stringify(settleAutoImport(bad, bad[0].key, decision)));
    assert.equal(stopped[0].bad, reason);
    assert.equal(autoQueueSummary([], stopped), "1 bad data");
    assert.equal(retryFailedImports(stopped), stopped);
    assert.equal(autoStopped([], stopped), 0);
    assert.match(autoStatusLine([], stopped), /0 failed, 1 bad data/);
    assert.equal(autoStopNotes([], stopped), "");
  }
  assert.equal(autoReviewStop({ message: warning }).bad, "Catalog false positive");
  const refused = settleAutoImport(bad, bad[0].key, { kind: "failed", message: "Sign in again." });
  assert.equal(refused[0].bad, undefined);
  assert.equal(autoStopped([], refused), 1);
  assert.equal(retryFailedImports(refused)[0].state, "waiting");
});

test("individual refusals do not hold the next archive pick for an hour", async () => {
  const { autoImportReady } = await import("../src/lib/auto-queue.ts");
  const picks = addAutoImport(addAutoImport([], { provider: "lco", runId: "one", name: "A" }), { provider: "noirlab", runId: "two", name: "B" });
  const later = autoImportOutcome(409, { error: "Archive still preparing the dataset." });
  const waiting = settleAutoImport(picks, picks[0].key, later, 12);
  assert.equal(waiting.find(autoImportReady).name, "B");
  assert.equal(waiting[0].checkAt, 30012);
  const retried = recheckImports(waiting, 30012);
  assert.deepEqual(retried.filter(autoImportReady).map(item => item.name), ["B", "A"]);
  const twice = settleAutoImport(retried, picks[0].key, later, 30012);
  assert.equal(twice[1].checkAt, 90012);
  assert.equal(twice[1].refusals, 2);
});

test("sampled saturation gets a single full check and never overrides a manual review", () => {
  const account = { state: "ready", sourceName: "LCO-HAT-P-32 b-2022-12-15.zip", telescope: "LCO ELP 0m4a" };
  const old = item("partial", { state: "failed", bad: "Target saturated" });
  const facts = { account, stored: true };
  const [next] = reconcileAuto([old], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(next.recovery, "mask");
  for (const update of [{ account: { ...account, reviewedBy: "person" } }, { stored: false }, { local: { ...account, reviewedBy: "person" } }])
    assert.equal(reconcileAuto([old], () => ({ ...facts, ...update }))[0].state, "review");
  const [stopped] = reconcileAuto([{ ...old, recovery: "mask" }], () => facts);
  assert.equal(stopped.state, "review");
  assert.equal(reconcileAuto([stopped], () => facts)[0].state, "review");
  const confirmed = { ...old, bad: "Target saturated throughout", recovery: "mask" };
  assert.equal(reconcileAuto([confirmed], () => facts)[0].bad, confirmed.bad);
});

test("retry a previously blocked automatic reference only once with matching account evidence", () => {
  const account = { state: "failed", sourceName: "LCO-WASP-118b-2021-10-02.zip", telescope: "LCO TFN 0m4b",
    error: "EXOTIC lost the target star in 14 of 60 frames.", reviewedBy: "auto", execution: { runtime: "browser" } };
  const blocked = item("blocked", { state: "review", recovery: "reference", lcoMaskRecovery: "tried",
    note: "Left for you to review. Check the saved selection before retrying." });
  const facts = { account, stored: true, local: { ...account, state: "ready", error: null } };
  const [next] = reconcileAuto([blocked], () => facts);
  assert.equal(next.state, "waiting");
  assert.equal(next.referenceRechecked, true);
  assert.equal(reconcileAuto([{ ...blocked, referenceRechecked: true }], () => facts)[0].state, "review");
  for (const change of [{ reviewedBy: "person" }, { error: "Stopped." }, { state: "cancelled" }])
    assert.equal(reconcileAuto([blocked], () => ({ ...facts, account: { ...account, ...change } }))[0].state, "review");
});

test("previously excluded transit centers can check field alignment once", () => {
  const old = item("astrometry", { state: "review", recovery: "coverage", reviewReason: "Mid-transit not in these frames" });
  const account = { state: "ready", sourceName: "LCO-TOI-3884.zip", telescope: "LCO ELP 0m4a" };
  const facts = { account, stored: true };
  const [retry] = reconcileAuto([old], () => facts);
  assert.equal(retry.state, "waiting");
  assert.equal(retry.alignmentChecked, true);
  assert.equal(reconcileAuto([{ ...retry, ...old }], () => facts)[0].state, "review");
  const manual = { ...account, reviewedBy: "person" };
  assert.equal(reconcileAuto([old], () => ({ ...facts, account: manual }))[0].state, "review");
});

test("a lost target after restoring coverage gets one verified motion retry", () => {
  const error = "EXOTIC lost the target star in 14 of 134 frames. Check the target position and image alignment.";
  const account = { state: "failed", sourceName: "LCO-TOI-3884.zip", telescope: "LCO ELP 0m4a",
    execution: { runtime: "browser" }, reviewedBy: "auto", error };
  const old = item("motion", { state: "review", recovery: "coverage", alignmentChecked: true, reviewReason: "Target lost", note: error });
  const facts = { account, stored: true };
  const [retry] = reconcileAuto([old], () => facts);
  assert.equal(retry.state, "waiting");
  assert.equal(retry.recovery, "coverage");
  assert.equal(retry.motionChecked, true);
  assert.equal(autoStep(retry, account, account, true).kind, "restore");
  assert.equal(reconcileAuto([{ ...retry, ...old }], () => facts)[0].state, "review");
  for (const patch of [{ reviewedBy: "person" }, { error: "Stopped." }, { submission: {} }, { state: "cancelled" }])
    assert.notEqual(reconcileAuto([old], () => ({ ...facts, account: { ...account, ...patch } }))[0].state, "waiting");
});

test("saved LCO stops try a distinct recovery once, including offloaded archive inputs", () => {
  const account = { state: "ready", sourceName: "LCO-night.zip", telescope: "LCO ELP 1m0a", inputs: { expired: true, restore: "archive" } };
  const known = () => ({ account, stored: false });
  const at = 5000;
  for (const [reason, recovery, expected] of [
    ["Too few usable frames", "coverage", "registration"], ["Too short for a transit", undefined, "registration"],
    ["Target star not found", undefined, "locate"], [undefined, "coverage", "registration"],
  ]) {
    const old = item("night", { state: "review", recovery, reviewReason: reason,
      note: reason || "Left for you to review. Check the saved selection before retrying." });
    const [next] = resolveAutoQueue(parseAutoQueue(JSON.stringify([old])), known, at, "here");
    assert.deepEqual([next.state, next.recovery, next.bad], ["waiting", expected, undefined]);
    assert.equal(autoReady(next, known(), "here", at), true);
    assert.equal(autoStep(next, undefined, account, false, "here", at).kind, "fetch");
    const [stop] = resolveAutoQueue([{ ...next, state: "failed", bad: "Too few usable frames" }], known, at, "here");
    assert.deepEqual([stop.state, stop.exhausted, stop.bad], ["failed", true, undefined]);
    const saved = parseAutoQueue(JSON.stringify([stop, item("next")]));
    assert.equal(resolveAutoQueue(saved, known, at, "here"), saved);
    assert.equal(retryFailedAuto(saved), saved);
    assert.equal(currentAutoItem(saved).id, "next");
    assert.equal(autoQueueSummary(saved, []), "1 waiting · 1 bad data");
    assert.equal(resolveAutoQueue(saved, () => ({ account: { ...account, state: "succeeded" }, stored: false }), at)[0].state, "done");
    for (const change of [{ reviewedBy: "person" }, { submission: { state: "submitted" } }, { state: "cancelled" },
      { sourceName: "ESO-night.zip" }, { inputs: { expired: true, restore: "upload" } }]) {
      const [closed] = resolveAutoQueue([old], () => ({ account: { ...account, ...change }, stored: false }), at);
      assert.deepEqual([closed.state, closed.exhausted, closed.bad], ["failed", true, undefined]);
    }
    const snapshot = () => ({ account: { ...account, inputs: undefined }, stored: false });
    assert.equal(resolveAutoQueue([old], snapshot, at)[0].exhausted, undefined);
  }
});

test("only matching automatic failures restore once for detector grouping or field registration", () => {
  const now = Date.parse("2026-12-31T12:00:00Z");
  for (const [error, reason, expected] of [
    ["Retained science frames have different GAIN; reduce each detector/filter group separately.", undefined, "gain"],
    ["EXOTIC lost the target star in 8 of 60 frames.", "Target lost", "registration"],
    ["EXOTIC reduction failed: Could not align the star-selection frame with the earliest retained frame. Choose another frame or exclude the earliest frame.", "Reference alignment failed", "registration"],
  ]) {
    const account = { state: "failed", sourceName: "LCO-night.zip", telescope: "LCO ELP 1m0a", reviewedBy: "auto", progress: 19,
      error, execution: { runtime: "browser", attempt: "one", deviceId: "here", lastSeenAt: new Date(now).toISOString() },
      inputs: { expired: true, restore: "archive" } };
    const old = item("night", { state: "review", recovery: reason ? "reference" : undefined, reviewReason: reason,
      note: reason ? error : "Select frames with the same detector gain before retrying." });
    const remote = () => ({ account, stored: false });
    if (expected === "gain") {
      assert.equal(autoCandidate(account, false, "here", now, account), true);
      assert.equal(autoCandidate(account, false, "other", now, account), false);
      assert.equal(autoCandidate(account, true, "here", now, { ...account, reviewedBy: "person" }), false);
    }
    const reporting = () => ({ stored: true, local: { ...account, attempt: "one" }, account: { ...account, state: "running" } });
    assert.equal(resolveAutoQueue([old], reporting, now, "here")[0].exhausted, undefined);
    const [next] = resolveAutoQueue([old], remote, now, "here");
    assert.deepEqual([next.state, next.recovery, next.lcoMaskRecovery], ["waiting", expected, "pending"]);
    assert.deepEqual(autoStep(next, undefined, account, false, "here", now), { kind: "reclaim", attempt: "one" });
    assert.equal(autoStep(next, account, account, true, "here", now).kind, "restore");
    const again = { ...next, lcoMaskRecovery: "tried" };
    const step = autoStep(again, account, account, true, "here", now);
    assert.equal(step.kind, "settle");
    const [spent] = resolveAutoQueue([{ ...again, ...step }], remote, now, "here");
    assert.deepEqual([spent.state, spent.exhausted, spent.bad], ["failed", true, undefined]);
    assert.equal(resolveAutoQueue([old], remote, now, "other")[0], old);
    const available = () => ({ account, stored: true, local: account });
    assert.equal(resolveAutoQueue([old], available, now, "here")[0].recovery, expected);
    for (const change of [{ error: "Another error" }, { reviewedBy: "person" }, { submission: {} }, { attempt: "two" }]) {
      const [closed] = resolveAutoQueue([old], () => ({ ...available(), local: { ...account, ...change } }), now, "here");
      assert.equal(closed.state, "failed");
    }
  }
});

test("old generic alignment errors use the new field check once for the matching automatic run", () => {
  const error = "Could not align the star-selection frame with the earliest retained frame. Choose another frame or exclude the earliest frame.";
  const account = { state: "failed", progress: 19, sourceName: "LCO-night.zip", telescope: "LCO TFN 0m4b", error, reviewedBy: "auto",
    execution: { runtime: "browser", deviceId: "here", attempt: "same" }, inputs: { expired: true, restore: "archive" } };
  for (const note of [error, `${error} Tried 3 times.`]) {
    const old = item("old", { state: "failed", attempts: 2, recovery: "reference", note });
    const run = (entry, account, local) => resolveAutoQueue([entry], () => ({ account, local, stored: !!local }), 500, "here")[0];
    const snapshot = run(old, { ...account, inputs: undefined });
    assert.equal(snapshot.exhausted, undefined);
    const next = run(snapshot, account);
    assert.deepEqual([next.state, next.recovery, next.attempts], ["waiting", "registration", 0]);
    assert.equal(autoStep(next, undefined, account, false, "here").kind, "reclaim");
    const local = { ...account, attempt: "same" };
    assert.equal(autoStep(run(old, account, local), local, account, true, "here").kind, "restore");
    const repeat = { ...next, lcoMaskRecovery: "tried" };
    const step = autoStep(repeat, local, account, true, "here");
    const stopped = run({ ...repeat, ...step, state: step.state }, account, local);
    assert.equal(stopped.exhausted, true);
    assert.equal(run(stopped, account, local), stopped);
    for (const change of [{ error: "Another failure" }, { reviewedBy: "person" }, { sourceName: "ESO-night.zip" },
      { execution: null }, { submission: {} }]) assert.equal(run(old, { ...account, ...change }).state, "failed");
    assert.equal(run(old, account, { ...local, attempt: "different" }).state, "failed");
    assert.equal(run({ ...old, note: "Other issue" }, account).state, "failed");
  }
});

test("only a previous zero-match alignment can retry with defocused target measurements", () => {
  const job = { sourceName: "LCO-night.zip", state: "ready", telescope: "LCO TFN 0m4b", reviewedBy: "auto",
    execution: { runtime: "browser", deviceId: "here", attempt: "same" }, inputs: { expired: true, restore: "archive" } };
  const reason = "Too few usable frames", note = "Verified alignment in 0 of 296 frames. Insufficient transit coverage.";
  const old = item("old", { state: "failed", exhausted: true, recovery: "registration", reviewReason: reason, note });
  const run = (entry, account = job) => resolveAutoQueue([entry], () => ({ account, stored: false }), 500, "here")[0];
  const next = run(old);
  assert.deepEqual([next.state, next.recovery, next.annularChecked, next.exhausted], ["waiting", "registration", true, undefined]);
  assert.equal(autoStep(next, undefined, job, false, "here").kind, "reclaim");
  const stopped = run({ ...next, ...autoReviewStop({ message: note, bad: reason }, next) });
  assert.equal(stopped.exhausted, true);
  assert.equal(run(stopped), stopped);
  const inflight = { ...next, annularChecked: undefined };
  assert.equal(run({ ...inflight, ...autoReviewStop({ message: note, bad: reason }, inflight) }).annularChecked, true);
  for (const change of [{ annularChecked: true }, { note: note.replace("0 of", "34 of") }, { note: "No transit." }])
    assert.equal(run({ ...old, ...change }).state, "failed");
  for (const change of [{ submission: {} }, { reviewedBy: "person" }, { state: "cancelled" }, { inputs: undefined },
    { inputs: { expired: true, restore: "upload" } }]) assert.equal(run(old, { ...job, ...change }).state, "failed");
});

test("only untouched zero-match nights try a replacement reference once after an older target check", () => {
  const job = { sourceName: "LCO-night.zip", state: "ready", telescope: "LCO LSC 1m0a", frameCount: 74,
    execution: { runtime: "browser", deviceId: "here", attempt: "same" }, inputs: { expired: true, restore: "archive" } };
  const note = "Verified alignment in 0 of 74 frames. Insufficient transit coverage.";
  const old = item("old", { state: "failed", exhausted: true, recovery: "registration", annularChecked: true,
    reviewReason: "Too few usable frames", note });
  const run = (entry, account = job) => resolveAutoQueue([entry], () => ({ account, stored: false }), 500, "here")[0];
  const next = run(old);
  assert.deepEqual([next.state, next.alternateChecked, next.exhausted], ["waiting", true, undefined]);
  const again = run({ ...next, ...autoReviewStop({ message: note, bad: old.reviewReason }, next) });
  assert.equal(again.exhausted, true);
  assert.equal(run(again), again);
  for (const change of [{ submission: {} }, { reviewedBy: "person" }, { state: "cancelled" }, { frameCount: 75 },
    { frameCount: null }, { inputs: undefined }]) assert.equal(run(old, { ...job, ...change }), old);
  for (const change of [{ alternateChecked: true }, { note: note.replace("0 of", "74 of") }, { note: "Unrelated" }])
    assert.equal(run({ ...old, ...change }).state, "failed");
});

test("earlier partial registrations recheck broad stars once without reopening partial selections", () => {
  const job = { state: "ready", sourceName: "LCO-night.zip", frameCount: 160, telescope: "LCO OGG 2m0a",
    execution: { runtime: "browser", deviceId: "here", attempt: "same" }, inputs: { expired: true, restore: "archive" } };
  const note = "Verified alignment in 60 of 160 frames. Insufficient transit coverage.";
  const old = item("partial", { state: "failed", exhausted: true, recovery: "registration", annularChecked: true,
    alternateChecked: true, reviewReason: "Too few usable frames", note });
  const run = (entry, account = job) => resolveAutoQueue([entry], () => ({ account, stored: false }), 500, "here")[0];
  const next = run(old);
  assert.deepEqual([next.state, next.profileChecked, next.exhausted], ["waiting", true, undefined]);
  const repeated = run({ ...next, ...autoReviewStop({ message: note, bad: old.reviewReason }, next) });
  assert.equal(repeated.exhausted, true);
  assert.equal(run(repeated), repeated);
  for (const change of [{ frameCount: 161 }, { reviewedBy: "person" }, { submission: {} }, { state: "cancelled" },
    { sourceName: "NOIRLab-night.zip" }]) assert.equal(run(old, { ...job, ...change }), old);
  for (const change of [{ profileChecked: true }, { note: note.replace("60 of", "160 of") },
    { note: note.replace("60 of", "0 of") }, { recovery: "coverage" }]) assert.equal(run({ ...old, ...change }).state, "failed");
});

test("a late timing reply that cleared registration can reopen only once and never changes a manual selection", () => {
  const job = { state: "ready", sourceName: "LCO-night.zip", frameCount: 135, telescope: "LCO COJ 1m0a",
    execution: { runtime: "browser", deviceId: "here", attempt: "same" }, inputs: { expired: true, restore: "archive" } };
  const note = "The independent plate solution did not verify the selected target.";
  const old = item("timing", { state: "failed", exhausted: true, recovery: "registration", reviewReason: "Target star not found", note });
  const run = (entry, account = job) => resolveAutoQueue([entry], () => ({ account, stored: false }), 500, "here")[0];
  const next = run(old);
  assert.deepEqual([next.state, next.recovery, next.timingChecked], ["waiting", "registration", true]);
  const repeated = run({ ...next, ...autoReviewStop({ message: note, bad: old.reviewReason }, next) });
  assert.equal(repeated.exhausted, true);
  assert.equal(run(repeated), repeated);
  for (const change of [{ reviewedBy: "person" }, { submission: {} }, { state: "cancelled" },
    { sourceName: "NOIRLab-night.zip" }, { inputs: undefined }]) assert.equal(run(old, { ...job, ...change }), old);
  for (const change of [{ timingChecked: true }, { note: "Another reason." }, { recovery: "coverage" }])
    assert.equal(run({ ...old, ...change }).state, "failed");
});

test("a lost target after the old defocus check receives one width-aware fit", () => {
  const error = "EXOTIC lost the target star in 16 of 60 frames. Check the target position and image alignment.";
  const job = { sourceName: "LCO-night.zip", state: "failed", telescope: "LCO TFN 0m4b", reviewedBy: "auto", error,
    execution: { runtime: "browser", deviceId: "here", attempt: "same" }, inputs: { expired: true, restore: "archive" } };
  const old = item("old", { state: "failed", exhausted: true, recovery: "registration", annularChecked: true,
    reviewReason: "Target lost", note: error });
  const run = (entry, account = job, local) => resolveAutoQueue([entry], () => ({ account, stored: !!local, local }), 500, "here")[0];
  const next = run(old);
  assert.deepEqual([next.state, next.ringFitChecked, next.lcoMaskRecovery, next.exhausted], ["waiting", true, "pending", undefined]);
  const local = { ...job, attempt: "same" };
  assert.equal(autoStep(next, undefined, job, false, "here").kind, "reclaim");
  assert.equal(autoStep(run(old, job, local), local, job, true, "here").kind, "restore");
  const spent = run({ ...next, state: "failed", lcoMaskRecovery: "tried", note: error, bad: "Target lost" });
  assert.equal(spent.exhausted, true);
  assert.equal(run(spent), spent);
  assert.equal(run(old, job, { ...local, attempt: "different" }), old);
  for (const change of [{ annularChecked: false }, { note: "Other issue" }, { recovery: "reference" }, { ringFitChecked: true }])
    assert.equal(run({ ...old, ...change }).state, "failed");
  for (const change of [{ submission: {} }, { reviewedBy: "person" }, { state: "cancelled" }, { error: "Other issue" },
    { execution: null }, { inputs: { expired: true, restore: "upload" } }]) assert.equal(run(old, { ...job, ...change }), old);
});

test("unrecoverable science failures keep the reason and delayed catalog checks stay queued", () => {
  const known = () => ({ account: { state: "ready", sourceName: "ESO-night.zip" }, stored: false });
  const list = [item("limb", { state: "review", note: "Limb darkening could not be calculated. Review the stellar parameters." }),
    item("partial", { state: "failed", bad: "Too short for a transit" }),
    item("catalog", { state: "review", catalogChecked: true, candidate: "TOI-10001.01", checkAt: 7000 }),
    item("other")];
  const saved = resolveAutoQueue(list, known, 1000);
  assert.equal(saved[0].exhausted, true);
  assert.match(saved[0].note, /Limb darkening could not be calculated/);
  assert.equal(saved[1].reviewReason, "Too short for a transit");
  assert.equal(saved[2].checkAt, 7000);
  assert.equal(autoReady(saved[2], known(), "here", 8000), false);
  assert.equal(autoQueueSummary(saved, []), "2 waiting · 2 bad data");
  assert.deepEqual(saved.map(x => x.state), ["failed", "failed", "waiting", "waiting"]);
});

test("old numeric candidates recheck immediately and a ready response cannot loop on the same missing fit", async () => {
  const { settleCatalogCheck } = await import("../src/lib/auto-queue.ts");
  const candidate = "TOI-1410.01", message = "Insufficient candidate information: Stellar or orbital parameters are missing.";
  const old = item("night", { state: "review", catalogChecked: true, checkAt: 500000, candidate, note: message });
  const known = { account: { state: "ready", target: "TOI-1410" }, stored: true };
  const next = resolveAutoQueue(parseAutoQueue(JSON.stringify([old])), () => known, 200);
  assert.equal(next[0].checkAt, 0);
  assert.equal(resolveAutoQueue(next, () => known, 201), next);
  const outage = settleCatalogCheck(next, old.id, candidate, 0, false, true, 202);
  assert.equal(resolveAutoQueue(outage, () => known, 203)[0].checkAt, 300202);
  const reopened = settleCatalogCheck(outage, old.id, candidate, 300202, true, false);
  const [restored] = parseAutoQueue(JSON.stringify(reopened));
  assert.equal(autoReady(restored, known), true);
  const same = autoReviewStop({ candidate, message, temporary: false }, restored);
  assert.equal(same.state, "failed");
  assert.equal(same.exhausted, true);
  assert.equal(same.bad, undefined);
  assert.equal(autoReviewStop({ candidate, message, temporary: true }, restored).state, "waiting");
  assert.equal(autoReviewStop({ candidate: "TOI-1410.02", message, temporary: false }, restored).state, "waiting");
});

test("confirmed missing parameters fail after a fresh lookup while temporary outages can recover", async () => {
  const { settleCatalogCheck } = await import("../src/lib/auto-queue.ts");
  const name = "TOI-10001.01", message = "Insufficient candidate information: stellar radius.";
  const initial = item("night", autoReviewStop({ candidate: name, message, temporary: false }, {}, 100));
  const outage = settleCatalogCheck([initial], initial.id, name, initial.checkAt, false, true, initial.checkAt);
  assert.equal(outage[0].state, "waiting");
  const success = settleCatalogCheck(outage, initial.id, name, outage[0].checkAt, true, false);
  assert.equal(success[0].state, "waiting");
  assert.equal(success[0].checkAt, undefined);
  const failed = settleCatalogCheck(outage, initial.id, name, outage[0].checkAt, false, false);
  assert.equal(failed[0].exhausted, true);
  assert.equal(failed[0].checkAt, undefined);
  assert.equal(autoQueueSummary(failed, []), "1 bad data");
  const picks = addAutoImport([], { name, provider: "lco", runId: "night" });
  const decision = { kind: "review", message, temporary: false };
  const pending = settleAutoImport(picks, picks[0].key, decision, 100);
  const due = recheckImports(pending, pending[0].checkAt);
  const spent = parseAutoImports(JSON.stringify(settleAutoImport(due, picks[0].key, decision, 200)));
  assert.equal(spent[0].exhausted, true);
  assert.equal(autoQueueSummary([], spent), "1 bad data");
  assert.equal(recheckImports(spent, Number.MAX_SAFE_INTEGER), spent);
  assert.equal(retryFailedImports(spent), spent);
});

test("a completed browser inspection can recover when its account heartbeat stopped during FITS inspection", () => {
  const now = Date.parse("2027-01-01T00:00:00Z");
  const sourceName = "LCO-night.zip";
  const account = { state: "running", progress: 13, sourceName, telescope: null, inputs: { expired: false, restore: "archive" },
    execution: { runtime: "browser", deviceId: "here", attempt: "same", lastSeenAt: new Date(now - AUTO_RUNNING_SILENT_MS).toISOString() } };
  const saved = { sourceName, state: "ready", progress: 18, telescope: "LCO ELP 1m0a", attempt: "same" };
  for (const old of [item("local", { state: "review", reviewReason: "Too few usable frames" }),
    item("local", { state: "failed", exhausted: true, reviewReason: "Too short for a transit" })]) {
    const run = (facts, device = "here") => resolveAutoQueue([old], () => facts, now, device)[0];
    for (const facts of [{ account, stored: true, saved }, { account, stored: true, local: saved }]) {
      const next = run(facts);
      assert.deepEqual([next.state, next.recovery, next.exhausted], ["waiting", "registration", undefined]);
      assert.equal(autoStep(next, facts.local, account, true, "here", now).kind, facts.local ? "review" : "open");
      assert.notEqual(run(facts, "other").state, "waiting");
      const spent = { ...next, state: "failed", bad: "Too few usable frames" };
      assert.equal(resolveAutoQueue([spent], () => facts, now, "here")[0].exhausted, true);
    }
    for (const change of [{ state: "running" }, { reviewedBy: "person" }, { attempt: "other" }, { submission: {} },
      { sourceName: "LCO-another.zip" }, { telescope: "Another telescope" }]) {
      assert.notEqual(run({ account, stored: true, saved: { ...saved, ...change } }).state, "waiting");
    }
    const missing = run({ account, stored: false });
    assert.equal(autoStep(missing, undefined, account, false, "here", now).kind, "reclaim");
    const fitting = run({ account: { ...account, progress: 19 }, stored: false });
    assert.equal(fitting, old.exhausted ? old : undefined);
    for (const change of [{ submission: {} }, { reviewedBy: "person" }, { state: "cancelled" },
      { execution: { ...account.execution, lastSeenAt: new Date(now).toISOString() } }]) {
      assert.notEqual(run({ account: { ...account, ...change }, stored: false }).state, "waiting");
    }
  }
});

test("Liverpool reference alignment retries once on the owning browser with matching originals", () => {
  const error = "Could not align the star-selection frame with the earliest retained frame. Choose another frame or exclude the earliest frame.";
  const account = { state: "failed", progress: 19, error, sourceName: "Liverpool-GJ436 b-2025-01-01.zip",
    telescope: "Liverpool Telescope", reviewedBy: "auto", execution: { runtime: "browser", deviceId: "here", attempt: "a" } };
  const local = { ...account, attempt: "a" };
  const failed = item("night", { state: "failed", note: error + " Tried 3 times.", attempts: 2 });
  const facts = { account, local, stored: true };
  const resolve = (entry, known = facts, device = "here") => resolveAutoQueue([entry], () => known, 100, device)[0];
  assert.equal(autoCandidate(local, true, "here", 100, account), true);
  const queued = resolve(failed);
  assert.equal(queued.state, "waiting");
  assert.equal(queued.recovery, "first");
  assert.equal(queued.attempts, 0);
  assert.equal(resolve(failed, { ...facts, local: undefined, saved: local }).recovery, "first");
  assert.deepEqual(autoStep(queued, local, account, true, "here"), { kind: "restore", count: "attempts" });
  const step = autoStep({ ...queued, attempts: 1 }, local, account, true, "here");
  assert.equal(step.bad, "Reference alignment failed");
  const held = resolve({ ...queued, ...step, attempts: 1 });
  assert.equal(held.exhausted, true);
  assert.equal(resolve(held), held);
  assert.equal(autoQueueSummary([held], []), "1 bad data");
  assert.equal(bulkBadData(account, step.bad), null);
  for (const invalid of [{ reviewedBy: "person" }, { submission: { state: "submitted" } }, { attempt: "b" },
    { sourceName: "Liverpool-other.zip" }, { sourceUnavailable: true }]) {
    const other = { ...local, ...invalid };
    assert.equal(autoCandidate(other, true, "here", 100, account), false);
    assert.notEqual(resolve(failed, { ...facts, local: other })?.recovery, "first");
    assert.notEqual(autoStep(queued, other, account, true, "here").kind, "restore");
  }
  for (const change of [{ reviewedBy: "person" }, { submission: { state: "submitted" } }, { telescope: "other" },
    { execution: { ...account.execution, deviceId: "another" } }, { execution: null }]) {
    const other = { ...account, ...change };
    assert.equal(autoCandidate(local, true, "here", 100, other), false);
    assert.notEqual(resolve(failed, { ...facts, account: other })?.recovery, "first");
    assert.notEqual(autoStep(queued, local, other, true, "here").kind, "restore");
  }
  assert.equal(autoCandidate(local, false, "here", 100, account), false);
  assert.notEqual(resolve(failed, { account, stored: true })?.recovery, "first");
  assert.notEqual(resolve(failed, { account, stored: false })?.recovery, "first");
});

test("a saved result wins over a stale failure in this tab", () => {
  const account = { state: "succeeded", artifacts: [{ kind: "report" }] };
  const local = { state: "failed", error: "The browser science worker stopped." };
  for (const change of [{}, { recovery: "first", exhausted: true }, { bad: "Too few frames" }]) {
    const stale = item("old", { state: "failed", ...change });
    const [finished] = resolveAutoQueue([stale], () => ({ local, account, stored: true }), 100);
    assert.equal(finished.state, "done");
    assert.equal(autoQueueSummary([finished], []), "");
    assert.equal(retryFailedAuto([finished])[0], finished);
    assert.deepEqual(autoStep({ ...stale, state: "working" }, local, account, true), { kind: "settle", state: "done" });
  }
});

test("only retryable observations and imports count as failed", async () => {
  const { autoActivity, observationStop, retryableFailure } = await import("../src/lib/auto-queue.ts");
  const failed = (id, changes = {}) => item(id, { state: "failed", ...changes });
  const items = parseAutoQueue(JSON.stringify([
    failed("recover", { note: "The browser science worker stopped." }), failed("held", { exhausted: true }),
    failed("unknown", { bad: "Unverified stop" }), failed("alignment", { reviewReason: "Target lost" }),
    failed("saturated", { bad: "Target saturated throughout" }), item("finished", { state: "done" }),
    item("pending"), item("review", { state: "review", note: "Left for you to review." }),
  ]));
  const pick = (runId, changes) => ({ key: "lco:" + runId, runId, provider: "lco", state: "failed", name: runId, addedAt: 1, ...changes });
  const imports = parseAutoImports(JSON.stringify([pick("download", { note: "Interrupted download" }),
    pick("parameters", { exhausted: true }), pick("data", { note: "At least five frames are needed for a reduction." })]));
  const counts = autoQueueCounts(items, imports);
  assert.deepEqual(counts, { waiting: 1, working: 0, done: 1, failed: 2, bad: 7 });
  assert.equal(autoQueueSummary(items, imports), "1 waiting · 2 failed · 7 bad data");
  const retried = [...retryFailedAuto(items), ...retryFailedImports(imports)];
  const all = [...items, ...imports];
  assert.deepEqual(all.filter(retryableFailure).map(entry => entry.name), ["recover.zip", "download"]);
  assert.deepEqual(all.filter((entry, i) => entry !== retried[i]), all.filter(retryableFailure));
  assert.equal(autoQueueSummary(retried, []), "3 waiting · 7 bad data");
  const job = { state: "failed", reviewedBy: "auto" };
  assert.deepEqual(items.slice(0, 5).map(entry => observationStop(job, entry)), ["failed", "bad data", "bad data", "bad data", "bad data"]);
  for (const change of [{ submission: { state: "submitted" } }, { reviewedBy: "person" }, { state: "succeeded" },
    { state: "cancelled" }, { error: "EXOTIC lost the target star in 9 of 10 frames." }])
    assert.equal(bulkBadData({ ...job, ...change }, "Target saturated throughout"), null);
  const activity = { items: [], imports: [], lanes: [], serverImports: [], importing: null, importNote: null, updating: false, moving: false, elsewhere: false };
  assert.deepEqual(autoActivity({ ...activity, items: [items[1], items[4]] }), { line: "Queue finished", percent: 100, active: false });
  assert.deepEqual(autoActivity({ ...activity, imports: [imports[0]] }), { line: "Retry available", percent: 100, active: false });
});

test("a restored stopped queue finishes and restarting it leaves exhausted observations alone", async () => {
  const { autoQueueProgress, currentAutoItems, observationStop } = await import("../src/lib/auto-queue.ts");
  const { autoStatusLine, autoStopped } = await import("../src/lib/auto-watchdog.ts");
  const entries = (prefix, count, stop) => Array.from({ length: count }, (_, i) => item(prefix + i, { state: "failed", ...stop }));
  const stopped = entries("alignment", 35, { exhausted: true, reviewReason: "Too few usable frames", recovery: "registration",
    note: "The usable frames do not establish transit coverage for independent alignment." });
  const retry = entries("interrupted", 3, { note: "The browser science worker stopped." });
  const bad = entries("saturated", 3, { bad: "Target saturated throughout" });
  const job = { state: "ready", sourceName: "LCO-night.zip" };
  const restore = items => resolveAutoQueue(parseAutoQueue(JSON.stringify(items)), () => ({ account: job, stored: true }), 500);
  const items = restore([...stopped, ...retry, ...bad]);
  const progress = items => autoQueueProgress({ items, imports: [], jobs: [], stage: null, updating: false, moving: false });
  assert.equal(autoStatusLine(items, []), "0 running, 0 waiting, 0 to import, 0 done, 3 failed, 38 bad data");
  assert.equal(autoStopped(items, []), 3);
  assert.deepEqual(currentAutoItems(items), []);
  assert.equal(items.filter(entry => observationStop(job, entry) === "failed").length, 3);
  assert.deepEqual(progress(items), { summary: "3 failed · 38 bad data", failed: 3,
    activity: { line: "Retry available", percent: 100, active: false }, serverImports: [] });
  const resumed = restore(retryFailedAuto(items));
  assert.equal(progress(resumed).summary, "3 waiting · 38 bad data");
  assert.equal(progress(resumed).failed, 0);
  assert.deepEqual(resumed.slice(0, stopped.length), stopped);
  assert.deepEqual(resumed.slice(-bad.length), bad);
  assert.equal(currentAutoItem(resumed).id, retry[0].id);
});

test("reselecting a dataset or correcting a report cannot be replaced by Retry", async () => {
  const { autoOutcome } = await import("../src/lib/auto-outcome.ts");
  const aligned = "The report includes 421 measurements from images that failed to align. Reduce the original images again before submitting.";
  const changed = "This LCO sequence changed. Search again before importing it.";
  const retained = "EXOTIC needs at least 12 retained science frames; 6 selected.";
  for (const note of [aligned, changed, retained, "The copy in this browser was lost and the account has no other. Add the data again.",
    "Source data expired. Upload the file again.", "Sign in again, then add it to the queue.", "Choose the observation filter.",
    "The saved reference frame is flagged. Review it before changing the selected stars."]) {
    const entries = parseAutoQueue(JSON.stringify([item("old", { state: "failed", note })]));
    assert.equal(autoOutcome(entries[0]), "bad", note);
    assert.equal(retryFailedAuto(entries), entries);
    const account = { state: "failed", error: note, progress: 40 };
    assert.notEqual(autoStep(item("old"), account, undefined).kind, "restore");
    assert.equal(bulkBadData(account), null);
  }
  assert.equal(autoOutcome({ state: "failed", note: retained, bad: "Too few frames" }), "bad");
  const picks = addAutoImport([], { provider: "lco", runId: "old", name: "A" });
  const resolved = settleAutoImport(picks, picks[0].key, autoImportOutcome(409, { error: changed }));
  assert.equal(autoQueueSummary([], resolved), "1 bad data");
  assert.equal(retryFailedImports(resolved), resolved);
  assert.equal(resolved[0].checkAt, undefined);
  assert.equal(resolved[0].note, changed);
});
