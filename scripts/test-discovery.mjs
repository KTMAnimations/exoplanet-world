import test from "node:test";
import assert from "node:assert/strict";
import { hashDiscoveryPassword, checkDiscoveryPassword, discoveryToken, verifyDiscoveryToken, validDiscoveryConfig, DISCOVERY_SECONDS } from "../src/lib/discovery-security.ts";
import { discoveryCatalogClass, discoveryFollowupEligible, parseDiscoveryIds, chartPoints, needsDiscoveryReview, discoveryCatalogAssessment, discoveryFollowupAssessment, discoverySignalSummary, discoveryGroup, discoveryDecision, discoveryActivity } from "../src/lib/discovery.ts";

import { capitalized, checkResult, investigationActivity, investigationSource } from "../src/lib/investigations.ts";

const secret = "test-only-signing-key-".repeat(3);
const hash = await hashDiscoveryPassword("test-only-password");
test("password verification requires a salted server hash", async () => {
  assert.equal(await checkDiscoveryPassword("test-only-password", hash), true);
  assert.equal(await checkDiscoveryPassword("incorrect", hash), false);
  assert.equal(await checkDiscoveryPassword("", ""), false);
  assert.equal(validDiscoveryConfig(hash, "short"), false);
  assert.notEqual(hash, await hashDiscoveryPassword("test-only-password"));
});
test("unlock is bound to account, signed-in session, current secret and password hash", () => {
  const now = 1700000000000;
  const token = discoveryToken("owner-a", "session-a", hash, secret, now);
  assert.equal(verifyDiscoveryToken(token, "owner-a", "session-a", hash, secret, now), true);
  for (const [owner, session, passwordHash, signing] of [
    ["owner-b", "session-a", hash, secret], ["owner-a", "session-b", hash, secret],
    ["owner-a", "session-a", hash.replace(/.$/, hash.endsWith("0") ? "1" : "0"), secret], ["owner-a", "session-a", hash, secret + "rotated"],
  ]) assert.equal(verifyDiscoveryToken(token, owner, session, passwordHash, signing, now), false);
  assert.equal(verifyDiscoveryToken(token, "owner-a", "session-a", hash, secret, now + DISCOVERY_SECONDS * 1000), false);
  assert.equal(verifyDiscoveryToken(token, "owner-a", "", hash, secret, now), false);
  assert.equal(verifyDiscoveryToken(token.replace(/^./, "Z"), "owner-a", "session-a", hash, secret, now), false);
  assert.equal(verifyDiscoveryToken(token.split(".")[0] + "." + "é".repeat(43), "owner-a", "session-a", hash, secret, now), false);
  assert.throws(() => discoveryToken("a", "b", "", secret));
});
test("catalog/search target input is numeric and bounded", () => {
  assert.deepEqual(parseDiscoveryIds("4206066, 000123;4206066", "tic"), ["4206066", "123"]);
  assert.deepEqual(parseDiscoveryIds("97,98", "sector"), ["97", "98"]);
  for (const value of ["", "../secret", "1,2,3,4", "-1", "1e10", "9007199254740993"]) assert.throws(() => parseDiscoveryIds(value, "tic"));
  assert.throws(() => parseDiscoveryIds("1,2,3,4,5", "sector"));
  assert.throws(() => parseDiscoveryIds("1000", "sector"));
});
test("missing values never turn into zero in plots", () => {
  assert.deepEqual(chartPoints([[0, 1], [1, null], [2, NaN], [3, .99], [null, 1]]), [[0, 1], [3, .99]]);
});

test("review decisions change the queue while retaining follow-up selections", () => {
  assert.equal(needsDiscoveryReview({ status: "review" }), true);
  for (const disposition of ["known", "rejected"]) assert.equal(needsDiscoveryReview({ status: "review", review: { disposition } }), false);
  assert.equal(needsDiscoveryReview({ status: "concern", review: { disposition: "follow-up" } }), true);
  assert.equal(needsDiscoveryReview({ status: "known" }), false);
});
test("catalog outages cannot be presented as a successful absence of matches", () => {
  assert.match(discoveryCatalogAssessment({ matches: [] }, { checks: [] }), /incomplete/);
  assert.match(discoveryCatalogAssessment({ matches: [] }, { checks: [{ status: "unavailable" }] }), /incomplete/);
  assert.match(discoveryCatalogAssessment({ matches: [] }, { checks: [{ status: "checked" }] }), /No period match/);
  assert.match(discoveryCatalogAssessment({ matches: [{ name: "Known planet" }] }, { checks: [{ status: "unavailable" }] }), /Known planet.*unavailable/);
});
test("another signal's follow-up cannot be credited to the selected signal", () => {
  const followup = { status: "measured", prediction: { signals: [{ rank: 1 }] }, sectors: [{ sector: 2, signals: [{ rank: 1 }] }] };
  assert.match(discoveryFollowupAssessment({ rank: 1 }, followup), /measured/);
  assert.equal(discoveryFollowupAssessment({ rank: 2 }, followup), "Not evaluated for this signal");
  assert.match(discoveryFollowupAssessment({ rank: 1 }, { status: "unavailable" }), /unavailable/);
});
test("missing measurements cannot be presented as zero-percent dimming", () => {
  for (const depth_ppm of [null, 0]) assert.equal(discoverySignalSummary({ period_days: 8, depth_ppm, transits: 0 }), "8.0000-day trial period · depth unavailable");
  assert.match(discoverySignalSummary({ period_days: 8, depth_ppm: -100, transits: 2 }), /no measured dimming/);
  assert.equal(discoverySignalSummary({ period_days: 8, depth_ppm: 1000, transits: 2 }), "0.100% dimming · 8.0000-day period · 2 measurable events");
});
test("legacy TCE sector bitmasks stay out of catalog labels", () => {
  assert.equal(discoveryCatalogAssessment({ matches: [{ source: "TCE", name: `TCE 123.1 (sectors ${"0".repeat(100)}1)` }] }, { checks: [{ status: "checked" }] }), "TCE 123.1");
});
test("incomplete checks never enter the automatic shortlist", () => {
  const signal = { status: "review", flux_status: "clear", reason: "Flux tests passed" };
  assert.equal(discoveryGroup(signal), "incomplete");
  assert.equal(discoveryGroup({ ...signal, catalog_status: "checked" }), "shortlist");
  assert.equal(discoveryGroup({ ...signal, status: "concern" }), "screened");
  assert.equal(discoveryGroup({ ...signal, status: "known" }), "reported");
  assert.equal(discoveryDecision(signal), "Catalog checks incomplete");
  assert.equal(discoveryGroup({ ...signal, review: { disposition: "follow-up" } }), "shortlist");
  assert.match(discoveryDecision({ ...signal, review: { disposition: "follow-up" } }), /Kept by you/);
});
test("frozen covariance review controls the shortlist while preserving raw flux status", () => {
  const base = { matches: [], vetting: { status: "concern" }, covariance_review: {
    version: "whole-native-GLS-review-v4-validation-preflight-20261025",
    alert: true, score: 2.2, threshold: 1.5, origin: "native",
  } };
  assert.equal(discoveryFollowupEligible(base), true);
  const signal = { status: "review", flux_status: "concern", catalog_status: "checked",
    catalog_class: "unmatched", followup_eligible: true, covariance_alert: true, covariance_score: 2.2,
    reason: "Frozen covariance review score passed" };
  assert.equal(discoveryGroup(signal), "shortlist");
  assert.match(discoveryDecision(signal), /Covariance review passed/);
  assert.match(discoveryDecision({ ...signal, covariance_score: null }), /score unavailable/);
  assert.doesNotMatch(discoveryDecision({ ...signal, covariance_score: null }), /passed/);
  assert.equal(discoveryFollowupEligible({ ...base, covariance_review: { ...base.covariance_review, alert: false } }), false);
  assert.equal(discoveryGroup({ ...signal, status: "concern", covariance_alert: false, followup_eligible: false }), "screened");
});

test("a catalog identity never hides a flux warning or turns a reported false positive into a planet", () => {
  const signal = { status: "known", flux_status: "concern", catalog_status: "checked", catalog_class: "confirmed", reason: "Significant secondary eclipse" };
  assert.equal(discoveryGroup(signal), "reported");
  assert.equal(discoveryDecision(signal), "Known planet · Significant secondary eclipse");
  assert.equal(discoveryDecision({ ...signal, catalog_class: "rejected", flux_status: "clear" }), "Reported false positive");
  assert.equal(discoveryDecision({ ...signal, flux_status: "not_evaluated" }), "Known planet · Flux checks incomplete");
});
test("pause requested during processing never claims that nothing is running", () => {
  const survey = { state: "paused", activity: { state: "processing", pause_after_current: true }, active_search: { state: "running", stage: "vetting", progress: 90, message: "Running LEO-Vetter" } };
  const activity = discoveryActivity(survey);
  assert.equal(activity.title, "Checking signal quality");
  assert.equal(activity.progress, 90);
  assert.equal(activity.pauseAfterCurrent, true);
  assert.equal(discoveryActivity({ state: "paused", message: "Paused", activity: { state: "paused" } }).title, "Paused");
  assert.equal(discoveryActivity({ state: "running", activity: { state: "waiting_for_observations" } }).progress, undefined);
  assert.match(discoveryActivity({ state: "running", activity: { state: "queued" } }).title, /Queued/);
});


test("inactive shared surveys report suspended work rather than observation processing", () => {
  const state = { state: "paused", shared: true, enabled: false, active_search: { state: "paused", progress: 62 }, activity: { state: "inactive", pause_after_current: false } };
  assert.equal(discoveryActivity(state).title, "Paused");
  assert.equal(discoveryActivity(state).progress, undefined);
  assert.equal(discoveryActivity(state).pauseAfterCurrent, false);
  assert.equal(discoveryActivity({ ...state, activity: { state: "pausing" } }).title, "Pausing");
  assert.equal(discoveryActivity({ ...state, state: "running", activity: { state: "processing" }, active_search: { state: "running", stage: "searching", progress: 62 } }).title, "Searching for repeated dips");
});


test("routine status copy is omitted without hiding failures or quantitative progress", () => {
  for (const message of ["Paused. Completed results are saved.", "No active viewers. Resume to continue."])
    assert.equal(discoveryActivity({ state: "paused", message, activity: { state: "paused" } }).detail, undefined);
  assert.equal(discoveryActivity({ state: "paused", message: "Discovery storage is full.", activity: { state: "paused" } }).detail, "Discovery storage is full.");
  const activity = { state: "processing" };
  assert.equal(discoveryActivity({ state: "running", activity, active_search: { state: "running", stage: "catalogs", message: "TIC 123 · Checking catalogs" } }).detail, undefined);
  assert.equal(discoveryActivity({ state: "running", activity, active_search: { state: "running", stage: "searching", message: "TIC 123 · Searching signal 2 of 3" } }).detail, "Searching signal 2 of 3");
});


test("storage waits preserve the actionable cause without duplicate status text", () => {
  const message = "Discovery storage limit reached. Saved results are retained. Contact support.";
  for (const state of [
    { state: "waiting", wait_reason: "storage", message, activity: { state: "waiting" } },
    { state: "running", active_search: { state: "queued", message }, activity: { state: "waiting_for_storage" } },
  ]) {
    assert.equal(discoveryActivity(state).title, "Waiting for storage space");
    assert.equal(discoveryActivity(state).detail, message);
    assert.equal(discoveryActivity(state).progress, undefined);
  }
  assert.equal(discoveryActivity({ state: "running", active_search: { state: "paused", message: "Waiting for storage space" }, activity: { state: "waiting_for_storage" } }).detail, undefined);
});


test("published unresolved detections enter Monitoring without claiming novelty", () => {
  for (const matches of [[{ source: "TCE", disposition: "Automated signal; not a confirmed planet" }], [{ source: "TOI", disposition: "PC" }]]) {
    assert.equal(discoveryCatalogClass(matches), "unresolved");
    const signal = { status: "known", flux_status: "clear", catalog_status: "checked", catalog_class: discoveryCatalogClass(matches), followup_eligible: discoveryFollowupEligible({ matches }) };
    assert.equal(needsDiscoveryReview(signal), true);
    assert.equal(discoveryGroup(signal), "incomplete");
    assert.match(discoveryDecision(signal), /published detection/i);
    assert.equal(needsDiscoveryReview({ ...signal, review: { disposition: "rejected" } }), false);
    assert.equal(discoveryGroup({ ...signal, review: { disposition: "follow-up" } }), "shortlist");
  }
  for (const matches of [[{ source: "Confirmed" }], [{ source: "TOI", disposition: "FP" }], [{ source: "TOI", disposition: "CP" }, { source: "TCE" }]])
    assert.equal(discoveryFollowupEligible({ matches }), false);
  assert.equal(discoveryFollowupEligible({ matches: [{ source: "TCE" }], vetting: { status: "concern" } }), false);
});


test("investigation status distinguishes retry backoff from waiting for work", () => {
  const item = { state: "queued", message: "CTOI catalog unavailable." };
  assert.equal(investigationActivity({ ...item, wait_reason: "retry" }, true), "Retry scheduled");
  assert.equal(investigationActivity({ ...item, wait_reason: "retry" }, false), "Paused");
  assert.equal(investigationActivity({ ...item, wait_reason: "observations" }, true), "Waiting for reductions to finish");
  assert.equal(investigationActivity({ ...item, wait_reason: "worker" }, true), "Queued");
  assert.equal(investigationActivity({ ...item, wait_reason: "storage" }, true), "Waiting for storage");
  assert.equal(investigationActivity({ ...item, pause_reason: "storage" }, true), "Queued", "An expired storage wait is not current");
  assert.equal(investigationActivity({ ...item, state: "running" }, true), "Investigating");
  assert.equal(investigationActivity({ ...item, state: "ready" }, false), "Ready for review");
});

test("investigation rows name the source once and capitalize worker messages", () => {
  assert.equal(investigationSource({ tic: "150101799", catalog_candidate: { name: "TIC 150101799.01", source: "TCE" } }), "SPOC TCE");
  assert.equal(investigationSource({ tic: "452864692", catalog_candidate: { name: "TOI-7094.01", source: "TOI" } }), "TIC 452864692 · TOI");
  assert.equal(investigationSource({ tic: "1", catalog_candidate: null }), null);
  assert.equal(capitalized("sinusoidal variations"), "Sinusoidal variations");
  assert.equal(capitalized(""), "");
  assert.equal(capitalized(null), "");
  assert.deepEqual(checkResult("not_evaluated"), ["Unresolved", "open"], "A check that ran but could not settle is not 'Not checked'");
  assert.deepEqual(checkResult("something-new"), ["Not checked", "open"]);
});
