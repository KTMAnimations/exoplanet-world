# Reproducible discovery comparisons

Use `scripts/benchmark-discovery-paired.py` for an offline, fixed-input comparison of two source snapshots. It never uses the application queue or creates observations. The smaller `benchmark-discovery.py` and `benchmark-discovery-corpus.py` run named-reference regressions through initial screening and the additional-sector/joint scientific functions. They explicitly execute a deferred follow-up stage when the initial result leaves it pending; source attribution and live queue scheduling remain separate endpoints.

## What the endpoints mean

- **Detection:** period within 0.1% of the injected/published value and epoch within one true transit duration. Half/double-period aliases are reported separately. This criterion is fixed before an experiment.
- **Eligibility:** requested period range and at least two events, each supported by at least two archive-quality cadences. Compute this from timestamps before detrending, clipping, search masks, or internal algorithm period caps. A search failure does not remove an eligible case.
- **Retention:** a detected reference survives numerical screening for further review. `not_evaluated` is incomplete review, not a flux pass. Search-only results have `retained: null`.
- **Source attribution, novelty and planet validation:** separate endpoints. Flux injection/recovery does not establish them. The offline paired harness deliberately reports them as unevaluated.

The default preparation selects 500 distinct SPOC hosts, 100 each from sectors 1, 9, 37, 61 and 98, in a deterministic TIC hash order without looking at flux or labels. All sectors and realizations of one TIC share a deterministic 60/20/20 development/tuning/sealed-test split. These are SPOC-selected targets, not a sky-random sample or a mixed-extraction benchmark.

Eight physical, finite-exposure transit injections per host give 4,000 cases. Periods span 0.65–15 days, durations 0.5–7 hours subject to a duty-cycle bound, nominal depths approximately 100–12,800 ppm, and impact parameters 0–0.85. Limb darkening is fixed at `[0.3, 0.2]`; seven exposure subsamples are used. Injection precedes local detrending and multiplies real corrected/raw flux. It does not measure upstream extraction losses. Selection, injection seeds, source files, input bytes, scorer and dependency versions are recorded.

Each host also supplies an unmodified curve, an inverted curve and a half-day block-permutation control. Unmodified curves have unknown labels and never count as false positives. The two structured controls retain only some noise properties; their trigger rates are not a field false-positive probability. Compare real catalogued FP/FA references separately, scoring only the labelled signal rather than every peak on the star.

## Commands

Use the worker's scientific Python environment. Keep snapshots and outputs outside the live work directory.

```sh
python scripts/benchmark-discovery-paired.py prepare \
  --output /tmp/discovery-corpus --hosts 500 --download-workers 4

python scripts/benchmark-discovery-paired.py run \
  --source /path/to/pinned-baseline \
  --manifest /tmp/discovery-corpus/manifest.json \
  --output /tmp/discovery-baseline --workers 8 --partition all

python scripts/benchmark-discovery-paired.py run \
  --source /path/to/frozen-experiment \
  --manifest /tmp/discovery-corpus/manifest.json \
  --output /tmp/discovery-experiment --workers 8 --partition all

python scripts/benchmark-discovery-paired.py compare \
  --baseline /tmp/discovery-baseline --experiment /tmp/discovery-experiment \
  --output /tmp/discovery-comparison.json
```

Normally iterate on `--partition development`, freeze the algorithm and scoring policy, and then open the sealed test once. Do not tune thresholds after inspecting sealed outcomes. Existing named-reference tests are development/regression data, including the historical split formerly called validation.

`--vet-matched` runs numerical reports for recovered injections and all non-injection cases. Supply frozen stellar metadata in each manifest input's `star` field. Missing stellar properties remain explicit; do not fill them with arbitrary values to force a physical fit. The runner persists separate baseline/enhanced cadence evidence for the guarded search and uses each candidate's declared lane during vetting. Legacy source snapshots use their original report implementation.

Use `--vet-all` when evaluating a detector or timing-refinement change: it runs
complete numerical vetting for every realization, so the injected truth cannot
determine which cases receive review. `--whole-review` also applies the frozen
covariance review and complete protected flux checks for its proposed timings.
`review_retained` records the review decision; `retained` additionally requires
clear flux tests in this mode. Neither endpoint establishes the transit source,
novelty or planetary validation. All fitted timing hypotheses are graded after
review. The driver saves its exact scorer and hashes Python and frozen JSON
review code before and after each run.

To restore the exact public inputs on another computer, use the saved manifest:

```sh
python scripts/benchmark-discovery-paired.py fetch \
  --manifest /path/to/frozen-manifest.json --output /tmp/restored-corpus
```

Every download must match the pinned SHA-256. A reprocessed or unavailable archive product is an error rather than an automatic replacement. A custom manifest may include QLP or TESS-SPOC products supported by `science.load_curve`; report those cohorts separately and include real files rather than describing a SPOC-only test as mixed-pipeline validation.

## October 28 yield experiments

The [results and adoption decisions](discovery-yield-results.md) include a small
fresh mixed-pipeline study, existing-corpus regression, optional GP feasibility,
target-ordering and extraction diagnostics, and an investigation-handoff replay.
No single recovery percentage estimates new-planet probability.

Restore the public, byte-pinned history inputs without refreshing target choice,
stellar properties or missing cases, then run the two declared arms:

```sh
python scripts/benchmark-discovery-yield.py fetch \
  --manifest docs/discovery-yield-inputs.json --output /tmp/discovery-yield-inputs
python scripts/benchmark-discovery-yield.py run \
  --manifest /tmp/discovery-yield-inputs/manifest.json \
  --output /tmp/discovery-yield-development --partition development --workers 2
```

For a new experiment, freeze code after development before opening `test`.
The committed study's test hosts have already been inspected; future changes
must not call them a newly sealed sample. The receipt records the exact original
executed prototype sources. Current scripts include later isolation and replay
guards, so a rerun has its own source/scorer identity. Native-vetting retention
in this small study is not a calibrated final review or source decision.

`scripts/benchmark-discovery-nuance.py` needs a separate optional environment;
it does not add dependencies to production. `benchmark-discovery-priority.py`
measures forced-timing scheduling proxies, not blind recovery.
`build-discovery-dossiers.py` assembles retained reports into a new output
directory without editing the originals. `rescore-discovery-paired.py` replays
scoring over immutable numerical reports, verifies saved input/source/timestamp
hashes, and only recovers the specific historical normalized-reference adapter
error. Never use a scoring replay to hide a scientific execution failure.

## Reading a comparison

Check completion, identical input and coverage hashes, identical eligibility, and identical scorer hashes first. Source files are hashed before and after each run; changing the implementation while it runs invalidates the result. Reports list every gained and lost injection and stratify recovery by host split, period, duration, nominal depth and sector. Confidence intervals resample hosts, keeping their dependent injections together. Search-measurement and numerical-vetting equality are also checked for the retained baseline ranks.

A release comparison must adjudicate every lost known reference and every baseline recovery loss. A higher aggregate count cannot hide a loss in shallow, long-period, short-duration or two-event cases. Keep a loss-producing search out of the primary lane; the reference guard preserves the original detections while additional searches contribute evidence. Source/novelty decisions need their own calibrated controls and must not be credited to the recovery score.

The 2026-10-22 comparison uses an explicit zero-loss regression criterion: preserve every strict baseline recovery, every retained named reference and the baseline candidate measurements/numerical metrics/statuses. No noninferiority margin is fitted after seeing outcomes. Sealed-test recovery and host-cluster intervals must be reported separately from development and tuning. Control trigger rates and candidate counts measure workload; the search-only corpus does not support an acceptance guarantee for post-vetting false survivors. Additional source/validation calibration remains a separate task.

## Public catalogue recovery and review-priority study

`benchmark-discovery-catalog.py` separately measures blind search on a frozen NASA
TOI roster. A roster row is not necessarily a confirmed planet: CP/KP,
unconfirmed PC/APC, and adjudicated FP/FA signals have separate endpoints.
The October 23 snapshot contains 8,151 signals on 7,826 distinct TIC hosts.
The primary experiment uses the latest supported single sector for every host;
a preselected 600-host secondary experiment uses up to eight sectors. Failures,
out-of-range periods and missing coverage remain in the all-roster denominator.
The conditional coverage denominator requires two predicted events with at least
two usable cadences each; it does not guarantee sufficient transit depth.

For a current-policy rerun, copy the original `toi-roster.json` into a new
experiment root and pass `--hosts-manifest` pointing to the original prepared
`*-hosts.json`, together with `--partition all --sectors 1 --review-policy
current-survey`. This reuses every listed host, product selection, stellar value
and reference without refreshing archive metadata; `--limit` does not subset a
frozen manifest. Use `--prepare-only` first. The harness rejects duplicate hosts,
missing reference signals, incompatible partitions/sector limits, and changed
resume settings before overwriting the experiment's saved host manifest.
This alone freezes product identities, not the bytes served later by the archive.
Before a paired run, create a byte-pinned manifest:

```sh
python scripts/freeze-discovery-catalog-inputs.py \
  --hosts /path/to/original-hosts.json \
  --outcomes /path/to/original-outcomes.jsonl \
  --output /tmp/pinned-hosts.json
```

Pass that output as `--hosts-manifest`. The runner rejects missing historical
hashes before downloading and changed bytes before loading the light curve.
Missing input identities stay in the full host manifest and become explicit
failed cases, never silently excluded or replaced. The sidecar receipt hashes
the source manifest, outcome stream and pinned output. The October 27 audit
found byte identities for 7,822 of 7,826 historical hosts; the other four had
failed before input recording. This is input availability, not recovery accuracy.
Reused roster hosts are regression evidence, not
a fresh independent test, even if their old partition says `sealed-test`.

### Bounded current-policy operational check (October 27)

`run-discovery-roster-smoke.py` ran the first 12 frozen hosts, without selecting
on outcomes, against source `0e73bd0`. Four workers had a 300-second total cap
and 75-second per-host cap. All 12 completed in 48.65 seconds, including download
and process startup; per-host wall times were 5.03–27.42 seconds. All input
hashes matched. Cleanup removed 28,091,582 temporary bytes. This small sample
does not establish full-roster throughput or tail latency.

Six SPOC hosts completed covariance review; four QLP and two TESS-SPOC hosts
used native checks because the covariance model is outside its evaluated domain.
Across the full frozen manifest, those extraction counts are 5,882 SPOC,
1,504 QLP and 440 TESS-SPOC: model validation cannot be extrapolated to the
1,944 non-SPOC hosts.

The smoke batch contains 15 references: ten unconfirmed PC, four CP and one FP.
Seven PC signals met the fixed coverage/scope criteria, two were detected and
none retained for review. The FP was detected and not alerted. No CP reference
was coverage-eligible, so this batch cannot estimate confirmed-planet recall.
There were zero review alerts, which provides no precision estimate.
TOI-7127.01 was detected but has incomplete native trapezoid uncertainty checks
(asymmetry and odd/even); do not describe its missing review as proof of a false
signal. Raw scores, results and logs remain in
`discovery-roster-smoke-replay.tar.gz`; `discovery-roster-smoke.json` is the summary.
The replay preserves the exact executed runner, whose hash matches the plan;
the committed runner additionally provides `--summarize`.

The bounded TOI-7127.01 diagnostic reproduced every candidate and score exactly
while recording upstream `lmfit` fit results. All seven fixed-ingress grid fits
had finite uncertainties and 60–305 slope samples. The preferred free-ingress
fit collapsed to `qin=0.003870725876845782`, with **zero** ingress/egress samples;
it and the four dependent half/odd/even fits reported success but no covariance
or parameter error bars. This is an unresolved shape/timing constraint, not an
application exception or evidence that the transit is false.
[lmfit documents](https://lmfit.github.io/lmfit-py/fitting.html) that parameters
with no local effect can make the covariance singular despite optimizer success.
Selecting a less-preferred fixed-ingress fit solely to obtain finite errors
would impose a different assumption and is not an approved recovery policy.
`diagnose-discovery-trapezoid.py`, `discovery-trapezoid-diagnostic.json` and its
replay archive preserve the unmodified-fit diagnostic. Temporary downloaded
data was removed. A physically justified exposure-integrated or profile-based
uncertainty treatment would require separate validation against real positives
and negatives before affecting alerts; no scientific policy changed here.

### Exposure integration development ablation

Finite exposure averaging changes observed transit shape, as described by
[Kipping (2010)](https://arxiv.org/abs/1004.3741). The offline module
`scripts/discovery_integrated_trapezoid.py` integrates LEO's piecewise-linear
periodic trapezoid analytically over a boxcar. Two numerical tests compare dense
quadrature at transit edges and phase wraps and check zero-duration/periodic
limits. It does not modify installed LEO or application code.

`check-discovery-exposure-integration.py` compared original and integrated fits
on three selected development cases with pinned original FITS hashes, unchanged
search settings and thresholds, three workers and a 120-second per-case cap.
All six arms completed; the slowest pair took 33.32 seconds. Both QLP products
record 200-second exposures in frozen MAST metadata and matching FITS TIMEDEL;
the SPOC control records a 120-second TIMEDEL, treated as a boxcar approximation.
No cadence spacing was substituted for missing exposure metadata.

| Reference | Original review | Integrated review |
| --- | --- | --- |
| TOI-7127.01, unconfirmed PC | Withheld: incomplete asymmetry/odd-even | Retained: native checks clear |
| TOI-2775.01, labelled FP | Withheld: secondary eclipse | Withheld: secondary eclipse |
| Kepler-93 b, confirmed | Retained, covariance rank 9 | Retained, covariance rank 9 |

TOI-7127.01 now has finite timing/depth uncertainties, but its fitted ingress
fraction `0.0001058 ± 0.062748` remains near a boundary and poorly constrained.
Finite covariance alone does not demonstrate calibrated uncertainty coverage.
This result does not validate the unconfirmed signal or establish population
recovery/false-positive performance. The Kepler-93 result preserves its selected
covariance alert, not every native measurement. Broader controls and uncertainty
coverage checks are required before activation. No production change was made.
The raw paired results, execution receipt and exact scripts are retained in
`discovery-exposure-integration-replay.tar.gz`; the summary is
`discovery-exposure-integration.json`. All experiment downloads were removed.

### Uncertainty coverage gate: exposure-fit change rejected

`check-discovery-trapezoid-coverage.py` generated 32 fixed-seed Gaussian-noise
realizations in each of two ingress regimes using TOI-7127.01's actual sampling,
reported errors and original fit window. Other true parameters came from the
integrated development fit. The regimes use its near-zero ingress fraction and
a resolved fraction of 0.2. Each realization runs LEO's complete seven-start
trapezoid fit with exposure integration. This deliberately optimistic,
model-correct, conditional experiment does not model correlated stellar noise,
selection effects or population performance.

All 64 fits produced finite error bars, but the nominal one-sigma epoch intervals
contained the injected truth in only **10/32** trials in each regime. Period
coverage was 13/32 (unresolved) and 8/32 (resolved). A second paired 64-trial arm
used signed rather than absolute residuals, preserving the squared objective;
it produced identical period/epoch coverage. Sampling, true parameters, seeds
and error arrays matched across arms. The two runs took 12.51 and 11.40 seconds,
each under a 90-second cap, and their temporary downloads were removed.

**Do not deploy this exposure-fit change.** The recovered review alert in the
three-case ablation depends on finite errors that fail this uncertainty check.
This does not disprove exposure integration as a physical model; it rejects
treating the current optimizer's covariance as adequate validation. Signed
residuals alone did not solve the issue. A robust fitting/profile-interval method
needs its own coverage tests before a wider real-control comparison or activation.
`discovery-trapezoid-coverage.json` records every parameter's finite/coverage
counts; the accompanying replay archive preserves all 128 trials and scripts.

Two further fixed-seed diagnostics tested numerical scaling rather than
threshold changes. Centering both time and epoch on the original search epoch
left period/epoch coverage unchanged. Centered signed-residual fits using
`least_squares`, Jacobian scaling and 1,000 evaluations per fit yielded finite
intervals in only 23/32 unresolved and 25/32 resolved trials; epoch coverage was
9/32 in each regime. These arms took 12.41 and 15.83 seconds. They are rejected
as fixes for the uncertainty issue.

An 11.84-second objective diagnostic repeated the default 64 trials with
chi-square recorded at fitted and injected parameters. Only one unresolved
trial was worse than the injected objective (excess chi-square 0.693); all 32
resolved trials improved on it. This does not prove global optimality, but
failure to beat the injected model cannot explain the widespread undercoverage.
The next uncertainty investigation must address nonquadratic/boundary likelihood
behavior rather than assuming coordinate centering or a solver switch fixes it.
All 192 additional trials, numerical settings and executed scripts are preserved
in `discovery-trapezoid-scaling-replay.tar.gz`, summarized in
`discovery-trapezoid-scaling.json`. Each arm retained the 90-second cap and
removed its downloaded cache. No application thresholds or code were changed.

A final 19.98-second profile diagnostic held the true epoch fixed and fitted
the nuisance parameters from four ingress starts, then released the epoch from
each successful fit. All other trial definitions remained fixed. At the
exploratory delta-chi-square-one cutoff, nominal truth membership was 7/32
unresolved and 10/32 resolved. One unresolved trial had an inconsistent negative
profile delta (the constrained objective beat the supposedly free minimum);
excluding it leaves **6/32** and **10/32** consistent truth memberships. Each
regime also had one unavailable profile, retained in its denominator. Four
unresolved constrained fits were worse than the known injected objective,
showing that nuisance optimization remains a limitation.

This specific multistart/profile implementation and cutoff are rejected for
activation. These results are not a universal rejection of profile likelihood:
the nonregular model, nuisance optimization and interval calibration remain
unresolved. The test uses known truth only to evaluate interval membership,
never to claim blind transit recovery. `discovery-trapezoid-profile.json` and
its replay archive retain all trials and these failure counts. No application
change was made; experimental exposure integration remains disabled.

### Full-roster loss accounting, historical native search

`audit-discovery-roster-coverage.py` streamed all 7,826 historical host outcomes
and reconciled them with the frozen manifest. All 8,151 signals remain counted;
7,822 hosts completed and four failed. Three tests cover missing/failed/scorer
records, alias-only detections, unconfirmed labels and duplicate outcomes.
`discovery-roster-coverage-audit.json` binds the exact manifest and outcome hashes
and provides disjoint counts by disposition, overlapping diagnostics and example
identities. This is the older native single-sector search, **not current-policy
accuracy or review-alert precision**.

| Historical outcome | CP/KP confirmed or known | PC/APC unconfirmed | FP/FA labelled false |
| --- | ---: | ---: | ---: |
| All reference signals | 1,421 | 5,310 | 1,415 |
| Eligible, strict detection | 819 | 2,918 | 612 |
| Eligible, no strict detection | 292 | 1,416 | 600 |
| Outside 0.5–15-day search | 218 | 704 | 141 |
| In range, fewer than two observed events | 70 | 190 | 47 |
| Reference not scorable | 19 | 81 | 15 |
| Host execution incomplete | 3 | 1 | 0 |

Five additional signals have no disposition and remain separate in the receipt.
For CP/KP, 19 scorable signals were below 0.5 days and 199 above 15 days. Only
four of the 292 eligible strict misses had a reported half/double alias. These
counts use frozen catalogue timing and measured event coverage; timing errors,
low signal-to-noise and extraction quality may still explain individual misses.
Detecting a labelled false signal is not a false review alert, and unconfirmed
signals must not be counted as proven planets. The audit prioritizes both
eligible detection misses and expanded observational/search coverage over
continued tuning of the single unresolved-ingress case. Re-evaluation with the
current policy is required before claiming a present-day detection rate.

### Current-policy targeted regression on historical misses and controls

`plan-discovery-missed-signal-check.py` selected distinct hosts in fixed TIC-hash
order from three historical strata: 24 missed CP/KP hosts, 16 recovered CP/KP
hosts and 24 detected FP/FA hosts. Selection used only historical outcomes; all
references on each host stayed in the run. The 64-host plan includes 48 SPOC,
15 QLP and one TESS-SPOC product, with original byte hashes enforced.
This is targeted reused regression data, not independent accuracy or field
precision. Scientific worker source `0e73bd0` matched the current worker source
at execution; subsequent changes in this work were offline scripts/docs only.

All 64 hosts completed in 213.38 seconds under a 300-second total cap, four
workers and a 75-second per-host cap. All historical coverage fields matched.
Cleanup removed 180,584,663 temporary bytes. Two tests cover deterministic
stratum selection and retaining missing current outcomes in target denominators.

| Stratum target signals | Historical strict detections | Current strict detections | Current strict review alerts |
| --- | ---: | ---: | ---: |
| 26 historically missed CP/KP signals | 0 | 6 | 2 |
| 16 previously recovered CP/KP signals | 16 | 16 | 15 |
| 24 detected FP/FA signals | 24 | 24 | 9 |

Multi-planet hosts explain the 26 signals on 24 missed-positive hosts. Current
review eligibility differs from historical native non-concern status, so the
table compares only detections directly across versions. Additional signals on
these hosts are retained in the paired receipt. Do not infer field precision
from the 17 matched planet alerts and nine matched false-signal alerts.

Eight of the nine labelled false alerts are QLP native-clear assessments outside
the SPOC covariance model's evaluated domain. The remaining one is a SPOC
covariance-origin alert. This identifies mixed-extraction validation and source
checks as concrete next priorities; suppressing QLP alerts without positive
controls would hide a coverage loss. Two recovered planet signals have matching
alerted hypotheses but a different selected representative fails the fixed
strict timing criterion; these remain strict review misses, not relabelled gains.
All raw results and scripts are preserved in `discovery-missed-signal-replay.tar.gz`;
`discovery-missed-signal-plan.json` and `discovery-missed-signal-result.json` contain
the frozen selection and paired accounting. No scientific policy changed.

### QLP control inventory for the next comparison

The historical latest-sector selection contains only 11 eligible CP/KP signals
using QLP, all previously detected, versus 599 eligible FP/FA signals (287
detected) and 687 unconfirmed signals (445 detected). Those counts reflect
product selection: confirmed hosts often received SPOC products preferentially.
They are not a representative QLP population or an adequate broad validation set.

`audit-discovery-qlp-controls.py` instead inspected all 210 saved archive
inventory files, without requesting photometry or looking at new outcomes.
Of 1,280 CP/KP hosts, 1,203 have a frozen QLP product entry; 1,007 have one in
the original selected sector. There are 1,042 hosts with a scorable confirmed
reference inside 0.5–15 days and a QLP entry, including 865 with a same-sector
entry. These are metadata availability counts, not measured cadence coverage
or successful-download counts. Prefer same-sector comparisons to avoid changing
both extraction and observation coverage at once.

The derived inventory preserves stellar values and all reference signals,
records original products/sectors, and never carries a SPOC byte hash over to
an alternate QLP product. Two tests check this separation, same-sector preference,
preservation of caller data and exclusion of unconfirmed/missing-timing references
from the scorable confirmed count. The verified manifest and source inventory
hashes are retained in `discovery-qlp-control-inventory-replay.tar.gz`, with a
summary in `discovery-qlp-control-inventory.json`. Byte hashes must be measured
and frozen on download before paired scientific execution. Reused host history
must be disclosed; alternate extraction alone does not make a host independent.

A bounded public ExoFOP lookup for the nine labelled false-alert causes timed
out. Their individual rejection reasons are therefore **not established** by
this audit. Clear one-dimensional flux checks do not identify whether the cause
is blending, a binary, instrumental behavior or another limitation. Pixel/source
evidence and matched positive controls remain necessary; no QLP suppression or
extension of the SPOC-trained policy is authorized by these inventory counts.

### Frozen QLP transfer pilot, offline only

`check-discovery-qlp-transfer.py` froze 16 same-sector confirmed QLP hosts in
TIC-hash order, the eight QLP false-alert sentinels, and eight additional
label-selected QLP negatives. It ran the current native path and an explicitly
experimental domain extension of the existing covariance policy on the same
bytes. QLP metadata stayed QLP; only the offline applicability predicate changed.
Model weights, threshold and search range were unchanged; reference labels were
withheld from the search and review policy.
New alternate-product hashes were recorded before the experimental arm and
checked on reload. This is reused, enriched development data, not independent
validation or field precision.

All 32 paired hosts completed in 188.74 seconds, using four workers, a
300-second total cap and 90-second per-host cap. Input identities and coverage
matched across arms. Cleanup removed 99,907,520 temporary bytes.

| Coverage-eligible reference signals | Native detections → transfer | Native alerts → transfer |
| --- | ---: | ---: |
| 18 confirmed signals | 9 → 12 | 6 → 7 |
| 8 selected false-alert sentinels | 8 → 8 | 8 → 5 |
| 8 additional FP/FA controls | 7 → 7 | 2 → 2 |

The confirmed hosts contain 19 confirmed references; the remaining one is not
coverage-eligible and stays in the receipt. No previously retained confirmed
signal was lost in this pilot. The additional controls added no false-alert
gains, but seven labelled false signals still alert across the two negative
strata. This narrow result supports further frozen validation; it does not
qualify the transferred model for production or establish alert purity.

The plan, paired summary, environment, raw outputs and exact executed scripts
are preserved in `discovery-qlp-transfer-plan.json`,
`discovery-qlp-transfer-result.json` and `discovery-qlp-transfer-replay.tar.gz`.
Two accounting tests ensure a failed arm remains planned rather than becoming a
planet loss and changed input bytes invalidate the comparison. Production
applicability remains SPOC-only; no application code was changed.

`benchmark-discovery-controls.py` selects a separate background cohort before
looking at flux. These TOI-unreported stars are not certified nonplanets. Their
alert counts measure review workload, not population specificity or the expected
false alarms among 900 randomly chosen stars.

`benchmark-discovery-eb.py` adds independently catalogued nonplanetary signals
from [TESS-EBs on MAST](https://archive.stsci.edu/hlsp/tess-ebs), excluding all
TOI and background-cohort hosts. Only the published primary eclipse and explicitly
scored half/double aliases are negative labels; other signals on the host are
unlabelled. A deterministic TIC hash selects hosts before flux inspection, then
the latest supported sector among that catalogue's sectors 1–26 is used.
Missing published eclipse widths stay unscorable. The epoch conversion uses
`bjd0 + 2457000`, explicitly documented in
[Prša et al., Table 1](https://arxiv.org/html/2110.13382#S6.T1);
the CSV contains reduced BJD values despite the abbreviated MAST README wording.
Duration is the published polychain phase width times period, converted to hours.
The selected 2-minute target population does not represent all TESS stars.

`study-discovery-priority.py` is an **offline experiment**, with no application
policy changes. It fits a regularized logistic score to development-host LEO
metrics and check states. CP/KP are positive training labels; FP/FA and optional
published EB signals are negative labels. PC/APC and unreported stars are not
assigned invented truth labels. Host/class weighting and balanced negative-catalog
strata limit duplicate-host and class-size effects. The score is an uncalibrated
review-priority logit, not a probability that a planet exists.

Thresholds are chosen on the tuning partition only. Existing tuning review
decisions for CP/KP/PC/APC are protected, no labelled false candidate is added,
and background-host review workload has a declared additional-fraction cap.
The study may return a disabled policy if it finds no admissible improvement.
Raw detections, LEO metrics and LEO verdicts remain unchanged in every case.

```sh
python scripts/study-discovery-priority.py train \
  --root /tmp/catalog-experiment --name baseline-single-sector \
  --eb eb-baseline --output /tmp/priority-freeze.json

python scripts/study-discovery-priority.py evaluate \
  --root /tmp/catalog-experiment --freeze /tmp/priority-freeze.json \
  --partition sealed-test --output /tmp/priority-sealed.json
```

Training refuses a final freeze until every declared roster/control/EB host has
a complete outcome record, including recorded failures. `--provisional` permits
interim development/tuning work but cannot open sealed outcomes. A freeze binds
the exact script, model, thresholds, scientific-settings hashes and outcome-file
prefix hashes. Evaluation checks those identities. Confidence intervals resample
hosts, keeping dependent signals together. Exact and alias-inclusive detection,
review retention, raw flux passes, known false signals, background workload and
every changed known-reference decision are reported separately. A favourable
tuning result is not independent evidence and does not authorize activation.

For execution-only acceleration of an already running catalogue experiment,
`resume-discovery-benchmark.py` preserves the original source, host manifest,
`run_host` function, inputs, search, thresholds and scorer. It fingerprints a
separate upstream-guarded SES window implementation, bypasses the optional search
cache and retries raced capacity inventories. Complete prior outcomes, including
failures, are retained. A partially written last line is preserved separately
before repair. Stop and verify the previous owned process group before resuming;
the command rejects a live `--previous-pid`. Validate numerical parity before
activation. Records disclose the execution change; mixed timings are not one
uniform speed benchmark. Operational retry results must also be reported
separately from first-pass failures rather than silently replacing them.

`retry-discovery-benchmark.py` implements that separate bounded recovery pass.
It waits for every first-pass host and selects one retry using execution
state/error only, across all declared partitions. Data-quality failures and
CPU/wall-budget failures are excluded. Scientific source and scoring-harness
hashes must still match. A process lock prevents duplicate retry writers, and
previously measured public input bytes must retain their hashes.

```sh
python scripts/retry-discovery-benchmark.py run \
  --root /tmp/catalog-experiment --name baseline-single-sector \
  --source /path/to/original-source --catalog-harness /path/to/original-harness.py \
  --ses-accelerator /path/to/verified-leo-ses.py --workers 1

python scripts/retry-discovery-benchmark.py materialize \
  --root /tmp/catalog-experiment --name baseline-single-sector \
  --output-name baseline-single-sector-recovered
```

Materialization creates a new dataset, settings and host manifest. Every original
host stays in the denominator; attempted recoveries carry the first-pass error
and retry outcome. The original outcome file is unchanged. Use the recovered
dataset explicitly for a study and report its first-pass/retry/effective counts
alongside the original results. Recovery after one operational retry is a
different execution endpoint, not evidence of a better transit classifier.

Measure search-only and complete search-plus-numerical-report performance separately. The default run measures offline search throughput, excluding catalog/archive latency, source checks, plots, and follow-up. Use a fixed subset and the same source/input/scorer at 1, 2, 4 and 8 workers for scaling; BLAS/OpenMP threads are limited to one per worker. Record CPU time, wall time, p50/p95 case duration, peak resident memory and concurrent machine load. Do not call a contended laptop's wall-time ratio an isolated hardware speedup. Deferred plots and metadata indexing should have separate engineering comparisons with unchanged scientific outputs.

For the previous one-target-per-process execution model, add `--cold-workers` to the legacy `run` command. It starts a fresh scientific process for every case, including imports. Compare that with a persistent pool only as an execution-model comparison, and also report equal-worker results. `--vet-matched` uses the legacy source's full report renderer and the current source's headless numerical reports. It measures cached-input load/search/vetting/report storage, not network acquisition or the live queue. Worker RSS is a per-process high-water mark, not aggregate memory. Use repeated or reversed run order to expose background-load effects.
