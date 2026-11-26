# Discovery covariance search: independent accuracy and cost study

The new method reduces labelled false alerts and recovers more injected planets,
but it does not establish safer known-planet retention. Its full review policy
also promotes a new scrambled control. The original research recommendation
was to leave it disabled. **The user subsequently chose to deploy the full
frozen policy with these measured tradeoffs.** Newly processed shared searches
with one SPOC sector and the benchmark's 0.5–15 day range now use it for review
priority. Native detections and LEO measurements remain in each result; other
input domains retain the native review decision.

The engineering result is useful independently: an exact covariance scoring
kernel uses **14.8 times less CPU** and **68.6 times less scoring-state memory**
than the initial dense implementation in a controlled microbenchmark. This is a
scoring-stage result, not a survey throughput claim.

## Independent validation

The classifier was fitted on 219 development hosts with five folds separated by
TIC, including all realizations of each host in its fold. It uses whole native
and covariance assessments associated by blind period/event overlap. It never
selects passing individual checks from different hypotheses. Regularization is
0.03 and its uncalibrated review-logit threshold was frozen at 1.5.

Validation selected 600 new labelled hosts and 48 random hosts from complete SPOC
inventories in sectors 15, 20, 31, 42, 54, 65, 76, 87, 91 and 101. Hash selection
excluded all 812 previously examined hosts before photometry. Catalogue strata
were 300 CP/KP, 150 FP/FA and 150 published eclipsing binaries. Multiple signals
and pre-filter coverage determine the eligible denominators below.

Both arms received identical FITS bytes, decoded cadences, stellar metadata and
blind 0.5–15 day range for **all 1,128 planned realizations**. Catalogue timing
entered scoring only after search. No actual searches failed.

| Matched-signal review endpoint | Native baseline | Full frozen model | Selective model |
|---|---:|---:|---:|
| Known planets retained | 178/308 | 178/308 | 181/308 |
| Labelled negatives retained, including half/double aliases | 42/297 | 24/297 | 39/297 |
| Physically injected planets retained | 64/220 | 78/220 | 78/220 |
| Inversion controls triggering review | 0/48 | 0/48 | 0/48 |
| Block-permutation controls triggering review | 1/48 | 1/48* | 0/48 |

\* The full model removes the original control alert but promotes a different host.
These control counts are not field false-alarm probabilities. Unmodified random
stars are unlabelled: their review triggers changed from three to three, with one
host gained and another lost. They are not labelled negatives.

The full model removes 30 negative alerts and adds 12, a net **42.9% reduction**.
The paired host-bootstrap 95% rate-change interval is **−10.40 to −2.01 percentage
points**. It gains 23 known planets and loses 23: the corresponding interval is
**−4.28 to +4.32 points**. The predeclared two-point non-inferiority margin is not
established. Injected recovery gains 18 and loses four, a net increase of 14;
the interval is **+2.22 to +10.71 points**. That is 21.9% higher recovery, or 9.0%
fewer injection-stage false negatives, within this injection population.

The selective model's known-planet interval is **−2.96 to +4.95 points** and its
negative-alert interval **−4.39 to +2.36 points**. It passes both control gates,
but fails the predeclared accuracy gates. No thresholds were retuned on these
hosts. The bootstrap uses 20,000 paired host resamples with seed 772941.

The random cohort planned 384 injections. There were 152 unavailable constructions
due to missing measured stellar inputs and one physically invalid intersecting
orbit. All stay explicit. Of 231 constructed injections, 220 have at least two
pre-filter events with two observed cadences each. There are 975 completed search
realizations and 153 unavailable constructions, not 153 search failures.

## Cost and selective execution

The optional cascade requires measured stellar inputs and either an existing
above-threshold native assessment or excess robust variability:
`1.4826 * MAD(unfiltered normalized flux) / median(formal error) >= 2.0`.
Unrouted cases keep their original native reviews. This gate uses no catalogue
labels, injected timing or covariance-search outcomes. It was chosen on development
hosts and frozen before inspecting validation review outcomes.

| Cached-input cohort | Native CPU seconds | Native + full covariance | Native + selective covariance |
|---|---:|---:|---:|
| 600 labelled hosts | 1,900.61 | 3,735.79 | 3,410.20 |
| 48 unmodified random hosts | 127.19 | 257.58 | 165.04 |

The selective pass routes 11 of 48 unmodified random hosts and adds 29.8% measured
component CPU on that sample. It routes 448 of 600 enriched catalogue hosts and
adds 79.4%. This distinction matters for survey planning. The enriched catalogue
is not representative of the sky's planet prevalence.

The skip costs are reconstructed from separately measured components, not a live
end-to-end dispatcher benchmark. Gate reconstruction, including FITS loading and
reinjection, costs 7.34 CPU seconds across all realizations; whole-assessment
association costs 4.61 seconds and scoring 0.135 seconds. Process startup,
concurrent helper load and reduced benchmark process priority are separate from
scientific CPU. These results do not establish live targets per hour.

## Exact fast scoring

For fixed covariance `C`, let `A=C^-1`, `a1=A*1`, and
`r=A*y-a1*(1^T*A*y)/(1^T*a1)`. A positive-drop box union `b` has
`q=-b^T*r` and `D=b^T*A*b-(b^T*a1)^2/(1^T*a1)`.
Its fitted depth is `q/D` and conditional SNR is `q/sqrt(D)`.

The first implementation materialized a dense precision matrix. The replacement
uses the celerite factorization, a backward information recurrence and an ordered
segment tree. It includes every cross-event term, the actual irregular cadence
positions, heteroscedastic errors and the constant nuisance projection. It does
not whiten only the data or assume independent events in final scores.

A paired microbenchmark uses the same 6,362 measured samples, fixed covariance,
55,664 single-event templates and 1,000 periodic unions. Three repeats rotate
execution order after JIT warmup:

| Engine | Setup CPU seconds | Total scoring CPU seconds | Allocated scoring state |
|---|---:|---:|---:|
| Dense inverse/prefix | 0.8804 | 0.8950 | 308.9 MiB |
| Bounded inverse band + native union solves | 0.4121 | 0.4832 | 7.2 MiB |
| Semiseparable segment tree | 0.00863 | 0.06062 | 4.5 MiB |

This excludes noise fitting, periodic proposal folding and physical-model fitting.
Allocated state is not total process RSS. The portable tree has a 128 MiB default
budget and refuses unsupported factorization state.

Qualification includes 4,000 interval/union comparisons against independent public
native solves on irregular, gapped, heterogeneous-error data with two kernels.
Maximum relative denominator error is 2.41e−13. Small matrices are also checked
against independent dense inverses. Every actual fitted covariance in the
benchmark receives additional native checks.

A separate 5,000-draw known-Gaussian-covariance check gives event chi-square mean
6.008 for six degrees of freedom and odd/even standardized scatter 1.008. This
qualifies the conditional algebra, not search-selected significance, estimated
noise uncertainty or astrophysical planet probabilities.

## Comparison with the other developer's branch

The [full branch comparison](discovery-branch-comparison.md) remains applicable.
The fetched remote revision is `62889fb4d5e8a19c884b00081d3008d28636f00f` on
`discovery/final-integration`. On 186 identical development inputs it costs
10,420.38 CPU seconds versus 837.09 for native main: **12.45 times as much**.
It detects 93/109 known signals versus 85/109, while complete native flux passes
on labelled negatives increase from 5/87 to 17/87.

The comparison executes the reference plus all nine default preservation profiles,
original/fitted native checks and its qualified weak-check shortcut. It does not
silently substitute the shared single search for the full branch pipeline.
RAVEN, extractions and multiple-sector work are separate endpoints. The branch's
clear-native-or-model policy means RAVEN cannot remove those 17 native full passes.

The new covariance diagnostics and learned review policy are not the same endpoint
as a complete LEO flux pass. They are not advertised as such. The independent
validation here compares the frozen policy with main; development cross-validation
is not presented as an independent win over the remote branch.

## Research insights and limits

- [nuance](https://arxiv.org/abs/2402.06835) motivates fitting transit templates
  with correlated noise. Our fast kernel is a separately qualified implementation;
  we do not claim to reproduce its entire pipeline or its reported timings.
- [Ivashtenko & Zackay](https://arxiv.org/html/2501.03019v2) and
  [Robnik et al.](https://arxiv.org/html/2601.07465v2) make the distinction between
  Gaussian matched filtering, non-Gaussian defects and individual-event evidence
  important. More search views or Gaussian SNR alone do not establish reliability.
- [Hadjigeorghiou & Armstrong](https://arxiv.org/html/2310.15833v1) model source
  positions, aperture blending and the TESS PRF. Existing SPOC centroid columns
  could support inexpensive follow-up, but a nonzero shift alone is unsafe:
  real on-target planets can move the aperture's combined centroid. A proper
  source model is needed before using that information as a veto.
- The remote RAVEN runner explicitly requires its released models, real FFI
  feature domain, PRF grids and catalogue context. Applying its probabilities
  directly to these targeted SPOC inputs would not be a fair supported comparison.
  Source-aware inference should be a selective follow-up, with unavailable coverage
  explicit rather than filled with invented measurements.

This experiment uses single-sector SPOC photons compressed to five-minute weighted
samples, a 0.5–12 hour box bank, an approximate proposal fold followed by exact
joint rescoring of 100 separated periods, and six physical hypotheses. It is not
an exhaustive search proof or full-cadence native-vetting parity. Covariance
hyperparameters are fitted under the blind null and held fixed during physical
fits. Circular fits and point catalogue radii do not marginalize stellar,
eccentricity, timing-variation or source-attribution uncertainty. Catalogue
label/ephemeris errors are not corrected after seeing our outputs.

**Study decision before the user's rollout choice:** retain the fast native
implementation and enable neither experimental review policy. There is evidence
of better injected recovery and fewer labelled false alerts; there is not yet
evidence of a safe simultaneous improvement across all required endpoints.
The subsequently deployed policy is the full frozen model at threshold 1.5;
the selective model remains off. It adds about 102.5% measured cached-input
component CPU on 48 unmodified random hosts. This is an expected processing
cost, not a live targets-per-hour measurement. All 1,460 examined hosts are
now development/regression material for future choices and must not be
described as fresh validation again.

## Reproduction and canonical evidence

The [covariance package](../services/worker/app/discovery/covariance/) and
`benchmark-discovery-covariance.py` pin source, input, scorer and environment hashes.
The portable adapter passes input/cadence, seed and score parity on two complete
long/ordinary-sector cases. Numerical and harness checks include truth isolation,
failed-search denominator preservation, arbitrary interval unions and independent
dense covariance references. No live helper environment is modified by installing
the optional isolated research dependency.

New canonical evidence is archived privately under:
`/opt/exoplanet-world/runtime/work/local-helper-archives/discovery-covariance-research-2026-10-25/`.
It contains the new inputs, inventories, raw arms, frozen models/plans, development
and validation results, numerical qualifications, source snapshots and receipts.
Duplicate older inputs remain in their previously verified archives, referenced
by SHA-256 `c2b93df48939d8de09ff8a0bf2da83559f09d76ae572d2c2295c49785de36ed3`
and `26c64f4990b1f4f7ad9eaf022f0c4ba0d14a8b533bba2772255c73158f8cd067`.
Reproducible dependency/runtime caches are not scientific evidence.

The new archive is `evidence-v1.tar.gz`, 923,144,989 bytes, SHA-256
`e24cd6ae7cf7d1418ef5484ec7ac11fc202727d619ae1ddf3cd32d640d483f4c`.
Its manifest verifies 5,401 retained files plus the manifest itself. The adjacent
`receipt-v1.json` records independent full server readback before local bulk
cleanup. Frozen-policy evaluators and coefficients are in that archive; the
portable CLI reproduces raw searches and its separately named diagnostic rule.
The optional numerical and benchmark suites pass 33 tests in the recorded
research environment. Production worker requirements and decisions are unchanged.

## Missing odd/even feature correction (27 October 2026)

Production feature encoding diverged from the frozen training transform when
`odd_even_sigma_full_covariance` was null or absent. The training code used zero;
production converted null to NaN before applying `or 0`, then `min(30, NaN)`
returned 30. Missing evidence therefore became the maximum discrepancy penalty.
The correction applies the training fallback before numeric conversion. Measured
odd/even discrepancies retain their original values and cap; model coefficients,
thresholds and raw scientific measurements are unchanged.

Against the archived development pool, all 2,892 covariance feature vectors now
match the archived research transform exactly, including 168 null measurements.
Of those, 98 assessments were score-eligible and 23 change alert decision under
the frozen final model. These are candidate assessments, including duplicates,
not a count of unique planets or independent accuracy evidence. Re-fitting the
original five host-separated development folds reproduces every archived score
with maximum absolute error zero. The regression fixture for TIC 94986319 includes
a null odd/even measurement and an independently calculated archived-model score.
The review version records the correction; prior saved reports remain identifiable
and are not silently rewritten or automatically rerun.

A separate bounded development experiment tested a shallow histogram-boosted
classifier with the same features, labels and five TIC folds: depth 3, eight
leaves, 100 iterations, minimum 20 samples per leaf, learning rate .08, L2=1,
seed 20261027, no early stopping, mean-one versions of the original relative
host/class/source weights, and fixed raw-score threshold 1.5. It retained 76/109
known planets and 68/180 injections, versus 73/109 and 61/180 for the reproduced
linear baseline, while labelled negatives increased from 3/87 to 4/87. Inverted
control alerts fell from 1/33 to 0/33; block-permuted alerts remained 0/33.
These development results do not qualify a deployment or provide field precision.
Only the encoding correction is part of the production fix.


The [paired development comparison](discovery-review-interactions-paired.json)
keeps all signals and injection realizations of each TIC together. The nonlinear
model gains seven known signals but loses four; its conditional 95% host-resampling
interval for recovery change is −3.64 to +9.35 percentage points. Injections gain
nine and lose two, with interval −0.55 to +7.95 points. Labelled negatives gain
two alerts and lose one, with interval −2.30 to +5.75 points. None establishes a
reliable improvement. These intervals condition on the fitted out-of-fold models;
they omit model-selection and retraining uncertainty and are not independent
validation. Unlabelled random hosts remain a workload endpoint, not negatives.

Use `scripts/compare-discovery-review-predictions.py --pool POOL --before BASELINE
--after ALTERNATIVE --output REPORT` to reproduce the paired comparison. All inputs
must be the complete development prediction sets; the evaluator rejects holdout
rows and missing prediction identities. Its source hashes, random seed and 10,000
host resamples are recorded in the report. The current alternative remains an
offline experiment, with no production rollout justified by these results.


## Frozen additive-review regression (27 October 2026)

A second policy preserves every current linear-model alert and adds an alert when
an eligible whole-assessment tree score reaches the fixed 1.5 threshold. The tree
was fitted only on the same 219 development hosts, with the settings above. Its
model hash, policy and regression gates were frozen before replaying cached
outcomes. Development retention becomes 80/109 known planets and 70/180 injections,
with labelled negative alerts increasing from 3/87 to 5/87.

The [cached regression receipt](discovery-review-interactions-regression.json)
reconstructs native/GLS associations from their saved rank identities, avoiding
FITS downloads or any new searches/fits. All 8,803 archived linear-model scores
reproduce exactly. It covers all 1,128 planned cases on 648 hosts, disjoint from
the 219 training hosts. These evaluation hosts were previously inspected: the
replay is **regression evidence, not fresh independent validation**.

| Endpoint | Current frozen model | Tree replacement | Additive rule |
|---|---:|---:|---:|
| Known signals retained | 178/308 | 198/308 | 202/308 |
| Labelled negatives alerted | 24/297 | 30/297 | 33/297 |
| Injections retained | 78/220 | 87/220 | 88/220 |
| Inverted controls alerted | 0/48 | 1/48 | 1/48 |
| Block-permuted controls alerted | 1/48 | 1/48 | 1/48 |

The additive rule gains 24 known signals and ten injections without demotions,
but adds nine labelled negative alerts and a new inverted control. It fails the
predeclared gates of at most a two-percentage-point negative-alert increase and
no new structured-control hosts. It is not deployed. Unmatched alerted hypotheses
rise from 173 to 263; these include duplicate hypotheses and aliases and remain
unlabelled, so they cannot be called either planets or false positives. This
cohort does not measure field alert precision. Scoring the cached assessments
took 1.91 seconds after loading and integrity verification.

The compact [replay bundle](discovery-review-interactions-replay.tar.gz) preserves
the exact source, frozen experimental model, settings and input checksums. Extract
it into an isolated local directory. Restore the four canonical evidence members
listed below under their local filenames, then run its `replay_regression.py`
from the repository root using the scientific Python environment and the frozen
plan's scikit-learn version. It verifies its model, feature code, input hashes,
training-host exclusion and all original scores before reporting the comparison.
The bundle's SHA256 is recorded in the receipt; the model is an offline artifact,
not imported by application code.

| Canonical covariance archive member under `discovery-gls-research-20261025/` | Local replay filename |
|---|---|
| `unseen-native-v4/report.json` | `regression-native.json` |
| `unseen-gls-v4/report.json` | `regression-gls.json` |
| `unseen-combined-manifest.json` | `regression-manifest.json` |
| `unseen-evaluation/predictions.json` | `regression-original-predictions.json` |

The canonical archive is the same server-side evidence archive documented above;
only these approximately 252 MB of cached reports are needed for replay. No new
photometry or population-scale run was launched for this experiment.


### Bounded support and warning-flag diagnostic

Inspection of the failed additive replay found that the newly promoted inverted
control has covariance SNR 5.26, below the already-defined 7.1 eligibility check,
while its native assessment has isolation and fit concerns. All nine added
labelled-negative cases have at least one promoted hypothesis with eligible
covariance support; four of those cases have no native concern flags.

A fixed [development 2×2 comparison](discovery-review-support-study.json) tested
requiring existing `gp_eligible` support for new promotions and constraining each
native concern flag to be nonincreasing in the tree score, with all other features
held fixed. `native_clear` was constrained nondecreasing. Tree parameters, five
host folds, baseline alerts and threshold 1.5 stayed fixed; no parameter sweep ran.

| Additive review policy | Known positives / 109 | Labelled negatives / 87 | Injections / 180 |
|---|---:|---:|---:|
| Original tree | 80 | 5 | 70 |
| Original tree, covariance-supported promotions | 80 | 4 | 68 |
| Constrained tree | 80 | 5 | 70 |
| Constrained tree, covariance-supported promotions | 80 | 4 | 68 |

All four preserve the baseline's control alerts without new development control
hosts. Constraining warning flags gives no aggregate benefit here; the support
requirement removes one added negative and two added injection recoveries, with
no lost known positives. It cannot remove the nine eligible false alerts in the
previous regression, so it does not repair that failed gate. This ends this small
classifier branch; none of these variants is deployed. The constrained fit took
1.39 seconds and reproduced every original linear-model cross-validation score.
The [source/diagnostic bundle](discovery-review-support-study.tar.gz) supplements
the original replay bundle; its checksum is in the comparison report.

The next source-evidence diagnostic follows the distinction in
[NASA's vetting overview](https://exoplanet.ipac.caltech.edu/docs/PurposeOfKOITable.html)
between light-curve morphology, centroid offsets, and contamination identified by
matching another object's ephemeris. The four false positives passing native
shape checks motivate that test; this does not yet establish their individual
astrophysical causes or demonstrate a source-vetting improvement.

### Source localization controls: a failed prerequisite

Two of the four shape-clear false alerts have explicit nearby-eclipsing-binary
and centroid-offset dispositions in public ExoFOP records:
[TOI-1353.01](https://exofop.ipac.caltech.edu/tess/target.php?id=279177746) and
[TOI-1395.01](https://exofop.ipac.caltech.edu/tess/target.php?id=468472950).
At the archived blind native hypothesis timing, the existing simple difference
centroid is respectively 1.175 and 1.980 pixels from the target WCS position.
These selected cases establish neither general accuracy nor a rejection rule.

The [bounded control receipt](discovery-source-controls.json) retains input URLs,
SHA256 values, blind timing, measurements and the exact experiment script hash.
Two fixed phase shifts per cutout, with the original events masked, each received
zero, 500 or 2,000 electrons/s of artificial dimming at the target position.
The artificial spatial profile is an explicitly simplified static Gaussian
(sigma 0.8 pixels), not a calibrated TESS PRF or a physical planet-depth model.
No thresholds were adjusted. Twelve measurements took 3.55 seconds locally.

All eight nonzero on-target injections received **ambiguous** localization;
the four zero-injection controls lacked sufficient phase-control support.
Even without noise, the fixed 3-by-3 positive-weight centroid is biased by
0.147 and 0.098 pixels at these two subpixel target positions. Event-bootstrap
covariance does not capture that deterministic bias, so stronger injections
can make the target appear more statistically inconsistent rather than less.
This rules out using this diagnostic's current covariance-distance threshold
as an automatic rejection criterion. It does not measure a population false
rejection rate, and no production threshold or classifier was changed.

The [replay bundle](discovery-source-control-replay.tar.gz) contains the script
and compact timing/input manifests; public FITS files are downloaded separately.
The current investigation flow uses a separate LEO/transit-diffImage PRF source
check. This finding concerns `source_attribution.py`, also used by explicit
pixel review, and must not be generalized to that separate PRF implementation.
A suitable next comparison must test fitted source positions with appropriate
position-systematic uncertainty against these same controls before applying
them to automatic alert decisions.

### PRF calibration-grid prerequisite

Before comparing the separate investigation PRF fitter against the pixel
controls, inspection found an indexing defect in the pinned upstream
[`tessprfmodel.py`](https://github.com/stevepur/transit-diffImage/blob/2b13199132ce67f437b8cd9bb4eb128bd78e0d81/transitDiffImage/tessprfmodel.py).
The installed file matches that revision byte for byte (hash recorded in the
[diagnostic receipt](discovery-prf-grid-diagnostic.json)). The nested five-row,
five-column calibration loop stores each tile at index `i`, overwriting earlier
columns, rather than storing all 25 distinct tiles. The subsequent weighted sum
therefore retains only the final column's five images, with 20 empty slots.

`scripts/check-discovery-prf-grid.py` reproduces this with positive synthetic
calibration images: changing the shape of every tile in each of the first four
columns produces exactly zero change in the assembled PRF; changing the fifth
column changes it. It verifies that all 25 unique files were requested, so this
is an assembly error rather than missing downloads. The test needs no network
or light-curve search. It measures calibration assembly, not a false-alert rate.

No library or production behavior is changed by this diagnostic. Correct grid
assembly and meaningful localization controls are prerequisites to trusting a
comparison with the existing fitter. Its centroid initializer also assumes a
21-by-21 image; the available 11-by-11 TPFs cannot be substituted without
explicitly addressing that difference.

The production correction is now implemented in `discovery/tess_prf.py`: all
25 tiles enter the same inverse-distance weighting, normalization and detector
coordinate convention, while LEO's fitter and offset threshold remain unchanged.
Source version `flux-supported-source-2-complete-prf-grid` invalidates reuse of
older source checks. Investigation version 9 schedules reassessment through the
normal bounded queue; immutable previous reports remain available.

Four targeted tests verify each of the 25 tiles affects the model, compare its
weighted combination to an independent calculation, reject invalid calibration
data, and recover synthetic target/offset positions with the existing fitter to
0.01 pixel. These are implementation tests, not independent survey accuracy or
real-pixel completeness measurements. The 46 investigation and 22 candidate
tests cover integration and reuse; the investigation test explicitly verifies
the adapter is installed only during the source check and restored afterward.

### Cached-pixel comparison after the grid correction

The [14-case receipt](discovery-prf-localization-comparison.json) and
`scripts/compare-discovery-prf-localization.py` compare old and corrected PRFs
against the same cached 11-by-11 images. A bounded multistart position fit with
analytically fitted nonnegative amplitude and constant background accommodates
these small cutouts; this is explicitly not the production 21-by-21 initializer
or an end-to-end LEO decision. Detector coordinates come from FITS physical WCS,
and original blind timing and calibration-file hashes are retained.

| Observed false alert | Old offset, pixels | Corrected offset, pixels |
|---|---:|---:|
| TIC279177746 | 1.1851 | 1.1808 |
| TIC468472950 | 2.0815 | 2.0637 |

Both remain visibly off-target; correcting the grid does not materially change
this two-case conclusion. Eight on-target PRF injections at the two predefined
phase shifts and amplitudes recover within 0.011 pixel under the corrected
model, versus 0.027–0.047 pixel using the old model. The injections are generated
with the corrected fitting PRF, so this is a model-consistency check, **not**
independent astrophysical validation or a completeness estimate. Four paired
zero-injection controls are retained without calling their fitted positions
sources. No classification threshold is chosen from these cases.

The run, including downloading the camera-4/CCD-3 calibration grid once, took
11.88 seconds. Real positive controls and independently calibrated source
uncertainty remain necessary before claiming a recovery/false-alert improvement.

### Three predetermined real positive controls

The [positive-control receipt](discovery-prf-positive-controls.json) retains the
selection plan, complete selection audit, pixel hashes and old/corrected fits.
Before inspecting pixels, select the first three ascending TIC IDs among frozen
sector-76 positive inputs whose blind rank-1 hypothesis matches a positive
reference (period relative tolerance 0.001; modulo epoch within one reference
duration). Missing downloads are not replaced. All three selected downloads and
fits succeeded. This deliberately conditions on successful transit recovery and
cannot measure search completeness; the reused cohort is not fresh validation.

| Frozen positive control | Events | Old offset, pixels | Corrected offset, pixels |
|---|---:|---:|---:|
| TIC27318774 / TOI4471.01 | 8 | 0.2156 | 0.2112 |
| TIC28230919 / TOI1144.01 | 6 | 0.3153 | 0.3071 |
| TIC141205978 / TOI3862.01 | 10 | 0.0846 | 0.0614 |

All are nearer the target than the two examined false alerts, but three
positives and two selected negatives do not establish a cutoff or population
accuracy. The real positive offsets are larger than the matched-model injection
offsets, reinforcing the need for real-image and registration uncertainty.
No threshold is selected, and the bounded cutout fitter remains diagnostic.
The comparison took 24.05 seconds including new camera calibration downloads;
the three TPF downloads occupied approximately 143 MB, within the local budget.
The [replay bundle](discovery-prf-positive-replay.tar.gz) includes exact script
and input/timing manifests. Large FITS inputs remain at the recorded public URLs.

### Current-survey versus historical roster benchmark endpoints

The historical full-roster catalog harness ran native search and LEO vetting;
it did not execute the deployed covariance review stage. Its historical
non-concern count must not be presented as current-survey accuracy.
`scripts/benchmark-discovery-catalog.py` now has explicit `--review-policy native`
(the default, preserving historical scientific semantics) and
`--review-policy current-survey`. New run descriptors use schema 3 and cannot
resume under an older descriptor or a different policy with the same name.

Current-survey mode invokes production covariance review after native vetting,
with the same shared-survey qualification flags. It scores the selected timing
hypotheses through production investigation eligibility, with catalog identities
withheld during search and review. It retains covariance stage metadata,
including out-of-domain/failure states, stage runtime, and fingerprints of the
covariance Python files and frozen model JSON. This endpoint remains entry into
investigation, not source validation or a planet-classification probability.
Missing stellar inputs, unsuccessful searches and pre-filter coverage remain in
the existing per-host records; no new result has been inferred from old counts.

Seven targeted tests cover native compatibility, model promotions/rejections,
incomplete checks, mode validation, qualification flags, and actual host-runner
ordering/recording before scoring. The next bounded current-pipeline run must
use a new experiment name. A `sealed-test` string by itself does not establish
independence after prior reuse; historical host exposure must be audited before
claiming a fresh independent validation cohort.

### Bounded current-survey integration pilot

The [two-host execution receipt](discovery-current-pilot.json) runs the deployed
search, LEO vetting, covariance review and investigation-eligibility endpoint on
hash-verified cached positive TIC27318774 and negative TIC279177746. Both hosts
were already examined; this is integration/cost evidence, not fresh validation.
The fixed plan allowed two concurrent single-threaded workers and 180 wall
seconds per host. Both completed: 11.72 and 18.53 seconds including imports.

| Host | Native search | LEO vetting | Covariance review | Matched transit | Current review |
|---|---:|---:|---:|---|---|
| TIC27318774, KP | 4.85 s | 1.82 s | 4.11 s | Detected | Retained |
| TIC279177746, FP | 5.26 s | 3.57 s | 8.71 s | Detected | Withheld |

Both have complete covariance-stage metadata. The positive has one selected
alert (rank 1); the negative has no selected alerts, including its half/double
period hypotheses. The native matched hypotheses were clear in both cases,
demonstrating why native-only counts cannot describe the current review policy.
The harness now also retains all selected alert ranks and alias-review ranks,
so aliases and unmatched hypotheses can be audited without rerunning search.

The [replay bundle](discovery-current-pilot-replay.tar.gz) retains the original
plan, harness at execution, complete result records, execution receipt and
bounded runner. FITS bytes are fetched from plan URLs and checked against their
hashes. Reproduction requires the recorded scientific revision; neither a
timeout nor a failed download is replaced with a more favorable host. Seven
endpoint/integration tests pass. No new population recovery or false-alert rate
is inferred from this pair, and no application release is changed by this pilot.

### Fixed 32-host current-pipeline regression panel

A [larger bounded panel](discovery-current-panel.json) selects by fixed SHA256
order within the previously examined 648-host manifest: 12 positive hosts,
8 FP/FA hosts, 8 published EB hosts and 4 unlabelled hosts. The plan is recorded
before new outcomes; no host is replaced. All 32 FITS hashes matched, and all
32 search/vetting/covariance stages completed. Four single-threaded workers
used a 90-second per-host experimental wall limit; no timeout occurred.
Median host wall time was 11.59 seconds and maximum 19.06 seconds.

| Covered reference signals | Detected (strict match) | Native eligibility | Current eligibility |
|---|---:|---:|---:|
| 13 positive signals on 12 hosts | 7 | 4 | 5 |
| 16 negative signals on 16 hosts, including aliases | 11 | 2 | 1 |

Current review gained one matched positive without losing a native positive
and removed one matched negative without adding one in this panel. All four
unlabelled hosts had no selected alerts; they are **not** certified negatives.
Native eligibility uses the production entry rule with covariance annotations
removed and covariance-only hypotheses excluded, rather than conflating every
unfinished native assessment with an alert. Strict positive matches use the
frozen period/epoch criteria; negative matching also includes half/double aliases.

Eight eligible positive references were not retained under that strict endpoint:
six lack a strictly matching detected hypothesis, two have such a hypothesis
but no matching selected review alert. This is not proof that all six transits
are absent: TIC172598832 has an alerted near-matching period with an epoch
discrepancy, and TIC137151335 has a matching covariance hypothesis whose alternate
timing is selected for review. The receipt includes nearest-period candidates
for each miss so reference timing, event-group representation and absent
detection can be audited separately before changing search or score thresholds.

This reused, enriched regression panel does not supply independent accuracy,
field precision or a complete-roster result. Its main finding is that the
remaining positive misses require detection/timing analysis, not just more
source-location filtering. The [1.6 MB replay bundle](discovery-current-panel-replay.tar.gz)
contains all outcomes, plan, execution/download receipts and grading scripts;
approximately 63 MB of FITS inputs remain referenced by public URLs and hashes.
Three grading tests cover covariance/native separation, negative aliases,
positive alias exclusion, unknown labels and incomplete observational coverage.

### Published timing sensitivity for every panel positive

The [timing audit](discovery-panel-timing-audit.json) queries NASA PS default
solutions for all 12 positive hosts, not just the misses. Unique TIC plus period
within 1% establishes identity without consulting recovered timing; all 13
reference signals have a unique default solution and a usable epoch. Original
durations and frozen coverage are preserved. The frozen panel scores are not
rewritten. NASA documents the default parameter set and reference fields in its
[PS column definitions](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html).

Exactly one outcome changes: TOI-1933.01 / HATS-40 b already has a selected alert
consistent with the PS default ephemeris from Bento et al. (2018), but not the
frozen TOI epoch/period. The fixed-reference count remains 7/13 detected and
5/13 retained; published-timing sensitivity yields 8/13 detected and 6/13
retained. This is reference sensitivity, not a detection improvement. Five
references still lack a strict matching hypothesis under published timing:
TOI-2392 b, Kepler-433 b, TOI-1435 b, Kepler-1520 b and WASP-132 c.

TOI-4311 b has a matching hypothesis without a selected alert. Kepler-93 b has
a matching, alerted covariance hypothesis, but its event group is represented
by another alerted timing just outside the strict matching tolerance; that
distinction remains explicit rather than silently changing the scoring rule.
These cases motivate separate investigation of weak/absent detections and
timing representation, not simply lowering review thresholds.

The [small replay supplement](discovery-panel-timing-replay.tar.gz) supplies
the exact PS rows, query/hash receipt and auditor; combined with the panel bundle
it needs no photons or search rerun. Three tests verify that sensitivity leaves
frozen values intact, ambiguous identities cannot be chosen by fit agreement,
and duplicate/non-default source rows are rejected.

### Event-level evidence at published timing

A [label-informed depth diagnostic](discovery-known-timing-depths.json) measures
all 13 positive references, including recovered controls, on the same FITS
photons. It compares the production two-day detrend with an optimistic trend
protecting all available published companion windows. Each event uses a local
out-of-transit baseline, retaining its depth, diagonal variance and cadence
counts. Neither published timing nor these measurements enter blind detection.

| Reference without a strict matching detection | Protected diagonal SNR | Minimum after leaving out one event |
|---|---:|---:|
| TOI-2392 b | −0.07 | −2.24 |
| Kepler-433 b | 5.44 | 3.88 |
| TOI-1435 b | 2.63 | 2.04 |
| Kepler-1520 b | 3.23 | 2.80 |
| WASP-132 c | 21.79 | 5.09 |

These are **not blind-search significances or discovery limits**: diagonal
errors omit correlated noise, local baselines can be biased, only listed
companions are masked, and timing is supplied. Still, they distinguish a weak
single-sector reference measurement from a strong stable signal plainly lost
by search. Protecting published windows does not materially strengthen four
of the five absent references. WASP-132 c's unusually high aggregate is driven
by one approximately 27,000 ppm event among 21; its event-mean depth is
1,684 ± 1,271 ppm using between-event scatter. All events remain visible.
Its blind hypotheses are dominated by strong long-period/alias peaks; this
motivates checking robustness to isolated dips without clipping real transits.

Recovered controls HATS-7 b and HATS-40 b have protected diagonal SNRs 14.66
and 17.51, retaining 12.01 and 15.37 after every single-event omission. The
receipt also retains all other controls and the two detected/non-selected
references. No threshold was adjusted and no reference removed from the
benchmark denominator. Two tests distinguish a single dominating dip from
repeatable dips without deleting either from the diagnostic. The full
measurement took approximately three seconds; the
[replay supplement](discovery-known-timing-replay.tar.gz) supplies exact code
and timing inputs.

### Fixed isolated-dip ablation: diversion confirmed, no inner-planet recovery

The [WASP-132 ablation](discovery-isolated-dip-ablation.json) selects the deepest
adequately sampled one-hour interval using only initially detrended flux and
errors. No reference timing enters interval selection or either blind search.
The selected center is BTJD 3089.541599; 31 cadences are omitted only in the
experimental arm, with an explicit mask hash. The original FITS and original
search remain intact. Both arms use the same 0.5–15 day search and stellar
inputs; published timing is joined only after both searches finish.

Removing that interval moves the matching outer planet from native rank 2
(7.130206 days) to rank 1 (7.131411 days), replacing the initial 8.596494-day
alias. **The inner planet at 1.011536 days is not recovered in either arm.**
The complete two-arm search took 4.49 seconds. This supports the diagnosis of
search diversion by a deep event but does not demonstrate improved planet
recovery. It does not justify a production clipping rule, and no wider-window
sweep or model-score evaluation on altered photons was run.

The [replay supplement](discovery-isolated-dip-replay.tar.gz) contains the fixed
script and input/timing manifests. Two tests verify data-only interval selection,
nonmutation of input flux and refusal to treat sparse samples as a full event.
This ablation is diagnostic and does not change the deployed pipeline or frozen
panel scores.

### Paper-sector comparison separates search misses from review suppression

The [WASP-132 discovery paper](https://arxiv.org/abs/2205.02501) used sectors
11 and 38, including a TLS search on 2-minute sector 11 and 20-second sector 38
PDCSAP data. Our earlier missed reference used sector 65. The new
[receipt](discovery-paper-coverage.json) compares the unchanged current pipeline
on those two public products, individually and together. This tests input
coverage, not a replication of TLS or the paper's full validation procedure.

| Input | Runtime | WASP-132 c detected | Retained for review |
| --- | ---: | --- | --- |
| Sector 11, 2-minute | 10.32 s | Yes | No |
| Sector 38, 20-second | 44.66 s | No | No |
| Both sectors | 88.12 s | No | No |

All arms completed inside their fixed 120-second wall limits. The outer planet
was detected and retained in every arm. The combined enhanced search actually
covered both sectors; its preserved reference lane and covariance review used
sector 38. Thus additional input did not preserve the sector-11 recovery.
This is a concrete limitation of selecting one reference sector, alongside
the combined search's miss; it is not evidence for discarding either sector.

In sector 11, the inner planet's native assessment is clear, but its frozen
review logit is 0.254866, below 1.5. Recomputing the score from stored metrics
matches to 1e-12. There is no associated covariance hypothesis. The receipt
includes every additive feature contribution; unavailable covariance support
contributes -0.936064 in the standardized model. These are accounting terms,
not causal explanations or probabilities. No model threshold was changed.

The [replay supplement](discovery-paper-coverage-replay.tar.gz) preserves raw
outputs (including upstream diagnostic text), the exact executed script,
input URLs/hashes and timing manifests. The committed runner now directs
upstream diagnostic prints to stderr to keep future JSON outputs parseable;
the numerical results above came from the archived original runner.
This selected, previously inspected host cannot establish population recovery
or false-positive rates. The next comparison should separately test preserving
per-sector hypotheses and review of native signals without covariance matches,
with negative controls, before any production policy change.

### Fixed native-without-covariance rescue: small gain, two unlabelled alerts

The [cached ablation](discovery-unmatched-native.json) tests one rule: preserve
the existing decision, additionally retaining a **clear**, complete native
assessment meeting its existing MES/event thresholds when no covariance
hypothesis matches it. It does not rescue failed/incomplete native assessments,
change any threshold, or override a matched covariance assessment. All archived
baseline logits reproduced exactly. The 1,128-case replay took about two seconds;
153 unavailable injection constructions remain explicit.

| Matched references | Current | Alternative |
| --- | ---: | ---: |
| Labelled positives | 178/308 | 179/308 |
| Labelled negatives | 24/297 | 24/297 |
| Injected transits | 78/220 | 78/220 |
| Inverted controls with alerts | 0/48 | 0/48 |
| Permuted controls with alerts | 1/48 | 1/48 |

The recovered reference is TOI 880.02. Three hypotheses are added in total:
the other two, on TIC 186000935 and 75490265, do not match a labelled reference.
They are **unlabelled**, so unchanged labelled-negative counts do not prove zero
additional false positives. Their identities and scores are retained for review.

The [current-panel check](discovery-unmatched-native-panel.json) changes no
decisions on the fixed 32-host panel. On the separately selected paper-sector
WASP-132 case it retains the previously suppressed inner planet, while preserving
the outer planet. This does not solve the combined-sector search miss.

These are reused regression sets, not fresh evaluation. This rule remains
experimental pending assessment of its extra alerts and independent evaluation;
no production review policy changed. The committed checker verifies cache
hashes and input/coverage agreement before replay, and two tests exercise its
eligibility requirements and asymmetric positive/negative alias grading.

### The two extra alerts align with secondary eclipses hidden by masking

The [paired re-vetting receipt](discovery-secondary-rescue.json) resolves the
two alerts' immediate failure mechanism without assigning new catalogue labels.
TIC 186000935 is the frozen TOI 1304.01 false-positive host; TIC 75490265 is a
frozen TESS-EBs host. Their rescued rank-2 periods match the rank-1 periods,
but their phases are 0.464364 and 0.528883 relative to the primary. Rank 1's
independently recorded secondary phases are 0.464028 and 0.529058, respectively.
This is strong association evidence for secondary eclipses, not additional
planet discoveries. Primary-only strict timing grading did not count them as
labelled negatives, exposing a limitation in the benchmark's interpretation.

Reference-lane vetting masks earlier ranks, including these primary eclipses,
before testing the later signal. The paired experiment retains fixed rank-2
timings and the same photon table. Its alternative leaves related-period events
visible using the existing covariance companion policy's 1% integer-ratio
criterion. It otherwise retains previous-companion masking. No new threshold,
catalogue-specific veto, or search timing was introduced.

| TIC | Original-mask assessment | Related events visible |
| --- | --- | --- |
| 186000935 | Clear | Concern: secondary, non-unique, weak/invalid transits |
| 75490265 | Clear | Concern: secondary, non-unique, weak/invalid transits, sinusoidal, CHI |
| 34077285 (TOI 880.02) | Clear | Clear |

All three original-mask assessments reproduce stored MES, retained MES,
secondary significance and secondary depth to absolute tolerance 1e-10.
The receipt retains complete check lists and metrics for both arms. Two unit
tests cover symmetric integer-period relationships and unrelated companions.
This evidence rejects deploying the simple unmatched-native rescue alone.
A guarded rescue must obtain a complete assessment with related events visible;
it cannot infer a pass from the old masked assessment or from catalogue identity.
These three selected cases are not an independent performance estimate. No
production policy or frozen benchmark labels changed.

The integer-ratio criterion is deliberately broad: WASP-132's two real periods
also satisfy its approximate 7:1 test. A proposed test that expected otherwise
failed and was corrected to reflect the actual policy. This does not establish
that re-vetting would reject the real inner planet, but it makes that paired
control mandatory before adopting the guard. Period proximity alone must not
be treated as proof of a secondary eclipse.

### WASP-132 rejects the broad guard; same-period-only check remains experimental

The [WASP-132 paired control](discovery-wasp132-guard.json) took 5.52 seconds.
Keeping the outer planet visible changed the real inner planet's native
assessment from clear to concern. MES fell from 8.1916 to 0.5692 and retained
MES from 7.8399 to 0.6131. Its weak, non-unique, CHI and secondary checks failed.
The original-mask arm reproduced archived MES and secondary metrics within
1e-10. Thus the broad integer-ratio guard defeats the proposed recovery on this
positive control and must not be adopted as tested.

The [narrower diagnostic](discovery-sameperiod-guard.json) leaves only
**same-period** previous signals visible (symmetric 1% relative tolerance),
retaining the original mask for different periods, including integer ratios.
It requires complete re-vetting; same-period proximity alone is not a rejection.
For these four cases its mask is identical to one of the already measured arms,
so no new fits were needed. Both inferred secondary eclipses remain concerns;
TOI 880.02 and WASP-132 c retain clear assessments. The checker refuses to reuse
an arm whose mask differs, and tests exercise this requirement and symmetry.

This narrower rule was chosen after examining these cases. Their outcomes are
development evidence, not an independent performance gain. No production
policy changed. The next evaluation must freeze the rule before checking new
hosts and include same-period secondaries in negative interpretation; the
primary-only matching score is insufficient to judge extra-alert purity.

### Prospective rescue cohort frozen before running the rule

The [48-host plan](discovery-rescue-prospective-plan.json) selects 16 confirmed
positive hosts, 16 TOI false-positive/false-alarm hosts, and 16 TESS-EB hosts by
seeded hash order, using catalogue identity, labels and extraction availability
only. It excludes all 219 frozen-model training hosts and all 648 hosts from
the reused regression cohort. EB hosts appearing anywhere in the TOI roster
are excluded from the EB stratum to avoid ambiguous host-level labels. Two
tests verify deterministic selection, exclusions, extraction scope, disjoint
strata and refusal to silently shrink a missing stratum.

**This is not an untouched independent test.** All 32 selected TOI hosts appeared
in the earlier catalogue-wide search manifest. Other historical exposure is
not exhaustively reconstructed, including for the 16 EB hosts. Training-set
exclusion alone cannot erase that history. The plan records this limitation
alongside source hashes and every selected host before rescue outcomes exist.

The rule preserves current alerts and adds only complete, eligible, clear
native assessments without covariance matches that pass the same-period
re-vetting guard. The fixed resource limit is 48 hosts, four workers, 60 seconds
per host including transfer, 900 seconds overall, and 512 MiB of new downloads.
Failures remain explicit; no replacement hosts or automatic expansion are
allowed. If the panel has no eligible rescue proposals it is uninformative,
not a passing validation. There is no production promotion gate based solely
on this panel. No scientific run has been claimed for this plan yet.

### Prospective run complete: no rescue proposals, so no validation of the rule

The [completed receipt](discovery-rescue-prospective-result.json) records all
48 hosts completing without pipeline failures or timeouts. Median host wall
time was 12.59 seconds; downloads totalled 95,958,720 bytes. The 52 planned
references include four unadjudicated references on selected hosts; 48 have
adjudicated labels, of which 13 fail coverage/search eligibility. These remain
explicit in the receipt rather than entering the scored denominator.

| Coverage-eligible references | Detected | Current retained | Alternative retained |
| --- | ---: | ---: | ---: |
| Positive (13) | 11 | 9 | 9 |
| Negative (22) | 14 | 1 | 1 |

**There were zero eligible rescue proposals.** This cohort does not validate
the guard's sensitivity or safety, and unchanged counts are not an improvement.
The frozen no-expansion rule is honoured: no replacement or additional hosts
were selected. These small enriched counts are not population precision.

Four separate [implementation controls](discovery-rescue-runner-controls.json)
verify that the actual runner exercises its branch correctly: it proposes and
rejects the two inferred secondary eclipses, and proposes and passes TOI 880.02
and WASP-132 c. These previously inspected cases are excluded from the 48-host
cohort. They verify implementation, not independent scientific performance.
The [replay archive](discovery-rescue-prospective-replay.tar.gz) preserves all
raw outputs, hashes, execution receipts and runner code. No production review
change is justified by this experiment. The narrow rule remains experimental;
further work should target the larger search/coverage losses rather than
expanding this panel to find a favourable rescue outcome.

### Loss audit distinguishes coverage, reference timing and review decisions

The [published-timing sensitivity audit](discovery-rescue-timing-audit.json)
checks all 16 positive references against unique NASA Planetary Systems default
rows matched by TIC and period within 1%. Original durations and unresolved
identities remain unchanged. This is a separate sensitivity analysis, not a
replacement for the frozen panel score. Matching detections change from 11 to
12 across all 16 references; matching selected alerts remain 9. No search was
rerun and no classifier threshold changed.

| Reference | Observed failure or limitation |
| --- | --- |
| TOI 1338.01 | 95.174-day period exceeds the 15-day search; zero covered events in the selected sector. |
| TOI 1443.01 | 23.541-day period exceeds the search; one covered event. |
| TOI 1630.01 | Period is in range, but only one covered event; periodic recovery is unscorable. |
| TOI 6970.01 | Near-period hypotheses around 11.690 d fail the frozen 11.714 d identity tolerance; native non-unique/bad-fit concerns and model veto remain. No unique NASA default TIC match was available. |
| TOI 1422.01 | Published timing matches already-alerted group members, but not the group's selected representative. |
| TOI 2014.01 / HAT-P-67 b | Detected; native large-radius and secondary concerns, then model veto. Native radius estimate is 23.59 Earth radii against a 22-Earth-radius check threshold. |
| TOI 1450.01 | Detected; native weak/non-unique/fit-consistency concerns. |

For TOI-1422, selected rank 4 has P=12.962232 d while alerted members 10, 12
and 14 have P≈12.990169 d. The latter match the default published timing;
rank 4 does not. The existing selector prefers stronger native status but
breaks equal-status ties by input order, so this is not simply absence of an
alert. The receipt explicitly records the selected rank, matching members and
their alert flags without counting group membership as strict timing recovery.

The [TOI-1422 follow-up paper](https://arxiv.org/abs/2511.11492) reports timing
variations up to five hours and includes the panel's sector 84. The
[TOI-1450 discovery paper](https://arxiv.org/abs/2405.10400) describes a binary
host with a roughly 2.01-day photometric rotation signal alongside the
2.04-day planet. These support investigating timing and variability explicitly;
they do not justify changing labels or declaring the stored fits correct.

The [audit replay](discovery-rescue-timing-replay.tar.gz) includes the exact
NASA TAP query, response hash, all returned defaults and the audit script.
Three existing timing-audit tests pass. The script now reports its actual
reference count instead of the original panel's hard-coded 13 and records
published-timing group membership separately. Next, representative selection
can be evaluated on cached panels without changing any event-group alert
decision; changing detection thresholds is not required to test that issue.

### Equal-status representative selection uses the existing review ranking

The [cached ablation](discovery-representative-score.json) compares the old
input-order tie-break with the highest existing finite review score after
native check-status priority. It selects one whole qualified, alerted assessment;
it never combines checks, changes group membership, promotes a withheld score,
or treats score as timing uncertainty. Exact score ties retain stable order.

Across the 32-host and 48-host panels (80 hosts, 574 groups), four representatives
change. All four remain eligible before and after, with no alert-group count
change. In the first panel, frozen strict positive matches rise from 5/13 to
6/13 (Kepler-93 b); published-timing matches rise from 6/13 to 7/13. In the
second, frozen matches remain 9/13 while published-timing matches rise from
9/13 to 10/13 (TOI-1422 b). Negative matches remain 1/16 and 1/22. The other
two representative changes preserve their reference matches.

This supports improving representative choice on these cases, not a claim of
new planet detections or independent population accuracy. Model scores are
classification evidence, not a guarantee of more accurate timing. The
production selector now implements this tie-break; the replay freezes the old
policy explicitly so it stays reproducible. Production and experimental
selection agree across all 574 cached groups. Eleven timing tests and 88
covariance/investigation tests passed, including whole-assessment identity,
status precedence, stable exact ties, and excluding nonfinite/withheld scores.
