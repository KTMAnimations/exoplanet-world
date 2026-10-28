import test from "node:test";
import assert from "node:assert/strict";
import { hashDiscoveryPassword, checkDiscoveryPassword, discoveryToken, verifyDiscoveryToken, validDiscoveryConfig, DISCOVERY_SECONDS } from "../src/lib/discovery-security.ts";
import { discoveryCatalogClass, discoveryFollowupEligible, parseDiscoveryIds, chartPoints, needsDiscoveryReview, discoveryCatalogAssessment, discoveryFollowupAssessment, discoverySignalSummary, discoveryGroup, discoveryDecision, discoveryActivity } from "../src/lib/discovery.ts";

import { capitalized, checkResult, investigationActivity, investigationOrigin, investigationSource, knownAs, nextStep, outcomeText, queueText } from "../src/lib/investigations.ts";
import { plainFinding } from "../src/lib/plain-findings.ts";
import { consensusLine } from "../src/lib/consensus.ts";
import { investigationConsensus } from "../src/lib/investigations.ts";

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
  assert.match(discoveryDecision(signal), /Passed the automated review/);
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
  assert.equal(discoveryDecision({ ...signal, flux_status: "not_evaluated" }), "Known planet · Light-curve tests incomplete");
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
    assert.match(discoveryDecision(signal), /A catalogued signal has this period/);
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

test("investigations name the catalogued object a signal is", () => {
  assert.equal(investigationOrigin({ catalog_class: "confirmed", catalog_match: { name: "TOI-261.01", source: "Confirmed", disposition: "CP" } }), "Known planet TOI-261.01");
  assert.equal(investigationOrigin({ catalog_class: "rejected", catalog_match: { name: "TOI 366.01", source: "TOI", disposition: "FP" } }), "Reported false positive TOI 366.01");
  assert.equal(investigationOrigin({ catalog_class: "unresolved", catalog_match: { name: "TOI 1234.01", source: "TOI", disposition: "PC" } }), "Known TESS candidate TOI 1234.01");
  assert.equal(investigationOrigin({ catalog_class: "unresolved", catalog_match: { name: "TCE 1.1", source: "TCE", disposition: null } }), "Earlier TESS pipeline signal TCE 1.1");
  assert.equal(investigationOrigin({ catalog_class: "unresolved", catalog_match: null }), "No catalog match at these transit times");
  assert.equal(investigationOrigin({ catalog_class: "unresolved" }), "Known TESS candidate", "Records not yet rechecked keep the old meaning");
  assert.equal(investigationOrigin({ catalog_class: "unmatched" }), "No catalog match");
  assert.deepEqual(checkResult("clear", "catalog"), ["Checked", "open"], "A known planet is not a pass");
  assert.equal(knownAs({ catalog_class: "confirmed", catalog_match: { name: "TOI-261.01", source: "Confirmed", disposition: "CP" } }), "Planet TOI-261.01");
  assert.equal(knownAs({ catalog_class: "unresolved", catalog_match: { name: "TOI 1234.01", source: "TOI", disposition: "PC" } }), "TESS candidate TOI 1234.01");
  assert.equal(knownAs({ catalog_class: "unresolved", catalog_match: { name: "CTOI 46627823.01", source: "CTOI", disposition: "PC" } }), "Community candidate CTOI 46627823.01");
  assert.equal(knownAs({ catalog_class: "unresolved", catalog_match: null }), "Not catalogued");
  assert.equal(knownAs({ catalog_class: "unmatched" }), "Not catalogued");
  assert.equal(knownAs({ catalog_class: "unmatched", catalog_candidate: { name: "TIC 1.01", source: "TCE" } }), "TESS pipeline signal, never a TOI");
  const queued = { id: "q", tic: "1", rank: 1, state: "queued", message: "Queued", progress: 0, catalog_class: "unmatched", updated_at: 0, history: [], parent_job: null, source_job: null, period_days: 1 };
  assert.equal(queueText({ ...queued, queue_position: 12 }, true), "#12 in queue");
  assert.equal(queueText({ ...queued, queue_position: 12 }, false), "Paused", "No place shown while processing is paused");
  assert.equal(queueText({ ...queued, wait_reason: "details" }, true), "Waiting for search details");
  assert.equal(queueText({ ...queued, job_id: "j", wait_reason: "worker" }, true), "Up next", "Admitted, waiting for a free worker");
  assert.equal(discoveryCatalogClass([{ source: "TOI", disposition: "CP", identity_confirmed: false, match_confidence: "ephemeris_candidate" }]), "confirmed");
  assert.equal(discoveryCatalogClass([{ source: "TOI", disposition: "CP", identity_confirmed: false, match_confidence: "inconsistent_ephemeris" }]), "unresolved");
});
test("worker findings read in plain words, and unknown ones pass through", () => {
  assert.equal(plainFinding("7 possible sources, 0 cleared. 1 within 1 TESS pixel. RUWE 9.3."),
    "7 nearby stars could cause the dip; 0 ruled out. 1 within one TESS pixel (21″). The target may be a double star (Gaia RUWE 9.3).");
  assert.equal(plainFinding("1 possible source, all cleared."), "1 nearby star could cause the dip; all ruled out.");
  assert.equal(plainFinding("Known planet WASP-159 at 0″ (VSX)."), "Known planet WASP-159.");
  assert.equal(plainFinding("VSX eclipsing binary V690 Pup at 36″, 2× period."), "Known eclipsing binary V690 Pup, 36″ away, at 2× this period.");
  assert.equal(plainFinding("2 nights may overlap; timing too uncertain."), "2 nights of images may cover a transit; predicted times too uncertain to tell.");
  assert.equal(plainFinding("dominated by single event; signal too weak"), "One transit makes most of the signal; the dip is too weak to trust");
  assert.equal(plainFinding("No usable timing errors; too few transits to fit."), "No transit-time uncertainties published, and too few transits to measure them.");
  assert.equal(plainFinding("Centroid test passed"), "The dip is centred on the target star");
  assert.equal(plainFinding("Skipped after a failed transit check."), "Not checked: the dip failed a light-curve check.");
  assert.equal(plainFinding("Known planet TOI-261.01"), "Known planet TOI-261.01");
  assert.equal(plainFinding("Something new."), "Something new.");
  assert.equal(plainFinding(null), "");
});
test("investigation rows name the source once and capitalize worker messages", () => {
  assert.equal(investigationSource({ tic: "150101799", catalog_candidate: { name: "TIC 150101799.01", source: "TCE" } }), "TESS pipeline signal (TCE)");
  assert.equal(investigationSource({ tic: "452864692", catalog_candidate: { name: "TOI-7094.01", source: "TOI" } }), "TIC 452864692 · TESS candidate");
  assert.equal(investigationSource({ tic: "1", catalog_candidate: null }), null);
  assert.equal(capitalized("sinusoidal variations"), "Sinusoidal variations");
  assert.equal(capitalized(""), "");
  assert.equal(capitalized(null), "");
  assert.deepEqual(checkResult("not_evaluated"), ["Unresolved", "open"], "A check that ran but could not settle is not 'Not checked'");
  assert.deepEqual(checkResult("something-new"), ["Not checked", "open"]);
});

test("every screen states what catalogs currently call a signal in the same words", () => {
  const binary = { catalog: "TESS EB catalog", period_days: 1.577227, period_ratio: 2, url: "u" };
  const uncategorized = "a TESS pipeline signal that never became a TOI";
  assert.equal(consensusLine("binary", { binary, uncategorized }), "Eclipsing binary (TESS EB catalog: 1.5772 d, twice this period)");
  assert.equal(consensusLine("confirmed", { match: { name: "TOI-261.01", source: "Confirmed", disposition: "CP" }, uncategorized }), "Confirmed planet TOI-261.01");
  assert.equal(consensusLine("unresolved", { match: { name: "TOI 371.01", source: "TOI", disposition: "PC" }, uncategorized }), "TESS candidate TOI 371.01: not yet confirmed or ruled out");
  assert.equal(consensusLine("unresolved", { match: { name: "CTOI 1.01", source: "CTOI", disposition: "PC" }, uncategorized }), "Community candidate CTOI 1.01: not yet a TOI");
  assert.equal(consensusLine("unmatched", { uncategorized }), "Uncategorized: a TESS pipeline signal that never became a TOI");
  assert.match(consensusLine("unmatched", { binary: { ...binary, period_ratio: null }, uncategorized }), /catalogued eclipsing binary at 1\.5772 d, so this could be a third body/,
    "A binary at another period leaves the signal open: possibly a third body");
  assert.equal(investigationConsensus({ catalog_class: "binary", catalog_match: null, binary_catalog: binary, catalog_candidate: { name: "TIC 150101799.01", tic: "150101799", source: "TCE", disposition: "TCE", period_days: .7886, duration_hours: 1, missing: [], provenance: { url: "", checked_at: 0 } } }),
    "Eclipsing binary (TESS EB catalog: 1.5772 d, twice this period)");
  assert.equal(investigationConsensus({ catalog_class: "unresolved", catalog_candidate: { name: "TOI-7094.01", tic: "1", source: "TOI", disposition: "PC", period_days: 2, duration_hours: 1, missing: [], provenance: { url: "", checked_at: 0 } } }),
    "TESS candidate TOI-7094.01: not yet confirmed or ruled out");
  const matches = [{ source: "TCE", name: "TCE 1.1", period: .7886, epoch: 1, disposition: null, identity_confirmed: false, match_confidence: "ephemeris_candidate" }];
  assert.equal(discoveryCatalogClass(matches, { period_days: 1.577227 }, .78864), "binary");
  assert.equal(discoveryCatalogClass([{ ...matches[0], source: "TOI", disposition: "PC" }], { period_days: 1.577227 }, .78864), "unresolved", "A TESS candidate keeps its say");
  assert.equal(discoveryGroup({ status: "review", flux_status: "clear", catalog_status: "checked", catalog_class: "binary" }), "reported");
  assert.equal(discoveryDecision({ status: "review", flux_status: "clear", catalog_status: "checked", catalog_class: "binary" }), "Catalogued eclipsing binary");
});

test("an unfinished investigation says what it found and what it needs next", () => {
  assert.equal(outcomeText({ state: "needs_followup", science_state: "flagged" }), "Failed a check");
  assert.equal(outcomeText({ state: "needs_followup", science_state: "source_unresolved" }), "Unclear which star");
  assert.equal(outcomeText({ state: "needs_followup", science_state: "awaiting_data" }), "Needs more data");
  assert.equal(outcomeText({ state: "needs_followup" }), "Needs follow-up", "Older reports keep the general word");
  assert.equal(outcomeText({ state: "ready" }), "Ready for review");
  assert.match(nextStep({ state: "ready" }), /reported to ExoFOP as a community candidate/);
  assert.match(nextStep({ state: "needs_followup", science_state: "flagged" }), /argues against a planet/);
  assert.match(nextStep({ state: "reported" }), /already categorize/);
  assert.equal(nextStep({ state: "queued" }), null);
  const done = { id: "d", tic: "1", rank: 1, state: "needs_followup", science_state: "flagged", message: "", progress: 100, catalog_class: "unmatched", updated_at: 0, history: [], parent_job: null, source_job: null, period_days: 1 };
  assert.equal(queueText(done, true), "Failed a check");
});
