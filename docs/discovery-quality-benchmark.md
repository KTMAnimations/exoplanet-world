# Discovery quality and processing benchmark

`scripts/benchmark-discovery-quality.py` prepares a fresh deterministic corpus
and measures the native search plus complete numerical vetting on frozen input
bytes. It runs outside the live survey and creates no observations. Generated
inputs/results belong in temporary storage during execution, with durable
evidence archived on the private server.

The [full remote-branch comparison and expanded accuracy research](discovery-branch-comparison.md)
documents the same-photon comparison, new independent cohorts, frozen review
models, their limitations and the private evidence location.

The 25 October 2026 experiment uses 60 unique, hash-selected SPOC hosts across
sectors 1, 9, 37, 61 and 98. Each host supplies eight injected transits, an
unmodified light curve, an inversion and a half-day block permutation. All
realizations and sectors of a TIC share a 60/20/20 development/tuning/held-out
assignment. A separate catalogue cohort selects 160 CP/KP hosts, 80 FP/FA hosts
and 80 TESS-EB hosts from those same public inventories. Cohorts are disjoint;
selection uses catalogue availability and labels before looking at flux.

## Population and endpoints

Version 2 injections use planet radii of 0.75, 1.1, 1.6, 2.4, 3.5, 5, 8 and
12.5 Earth radii, each with deterministic 0.9–1.1 jitter, periods of 0.65–15 days
and impact parameters of 0–0.85. Circular orbits use the catalogue-constrained
stellar density, quadratic limb darkening and seven exposure subsamples. Multiply
real corrected/raw flux before local detrending; retain its formal uncertainties.
Apparent depth alone is insufficient to define a planet injection on giant
stars. The initial fixed-depth development probe is retained separately and is
not the version 2 planet population.

Use frozen TIC metadata when available. The benchmark can recover finite stellar
catalogue values from the exact SPOC FITS header. When only logg and radius are
available, it explicitly records the derived mass `M=gR²/G` and supplies no
invented uncertainty. This is not an independent mass measurement. Missing
properties remain missing; failed injection construction is reported separately
from a failed search of a valid injected signal.

Detection requires the existing frozen scorer's 0.1% period agreement and epoch
agreement within one true duration. Half/double aliases are separate endpoints.
Eligibility uses unaltered archive-quality timestamps and two events containing
at least two cadences each. Search failures remain in that denominator. Report
retained-for-review and complete clear flux checks separately: incomplete vetting
is not a complete pass. Evaluate labelled catalogue signals at their published
ephemerides; other peaks on those stars remain unlabelled.

Unmodified curves have unknown labels. Inverted/permuted curves measure
structured-control triggers and review burden, not the survey's field
false-positive probability. Source attribution, extraction losses, TTVs,
catalogue ephemeris errors and planet validation need separate experiments.
Report weak/small, long-period and two-event performance explicitly; aggregate
recovery depends strongly on the chosen planet/noise population.

## Running a new experiment

Use the pinned worker Python environment. Prepare inputs before changing an
algorithm, then export committed baseline source to an isolated directory.

```sh
python scripts/benchmark-discovery-quality.py prepare \
  --output /tmp/discovery-quality/corpus --hosts 60 --injections 8

python scripts/benchmark-discovery-quality.py prepare-catalog \
  --corpus /tmp/discovery-quality/corpus \
  --output /tmp/discovery-quality/catalog \
  --toi-catalog /path/to/frozen-toi-roster.json \
  --eb-catalog /path/to/frozen-tess-ebs-cat.csv \
  --positives 160 --false-positives 80 --ebs 80

python scripts/benchmark-discovery-quality.py run \
  --manifest /tmp/discovery-quality/corpus/manifest.json \
  --source /path/to/frozen-baseline --output /tmp/discovery-quality/baseline \
  --partition development --workers 3

python scripts/benchmark-discovery-quality.py run \
  --manifest /tmp/discovery-quality/corpus/manifest.json \
  --source /path/to/frozen-candidate --output /tmp/discovery-quality/candidate \
  --partition development --workers 3

python scripts/benchmark-discovery-quality.py compare \
  --baseline /tmp/discovery-quality/baseline \
  --experiment /tmp/discovery-quality/candidate \
  --output /tmp/discovery-quality/comparison.json
```

Obtain the TOI roster from the NASA Exoplanet Archive TAP `toi` table, retaining
`tid,toi,pl_orbper,pl_tranmid,pl_trandurh,tfopwg_disp`. Obtain the published
[TESS-EB catalogue](https://archive.stsci.edu/hlsps/tess-ebs/hlsp_tess-ebs_tess_lcf-ffi_s0001-s0026_tess_v1.0_cat.csv).
The latter's `bjd0` is BJD minus 2457000 and `prim_width_pf` is a phase width,
as defined in [Prša et al., Table 1](https://arxiv.org/html/2110.13382#S6.T1).
The manifests preserve catalogue/input hashes. Acquisition failures remain
explicit; `prepare --resume` retains the identical selection after an interrupted
acquisition and refuses an already completed manifest.

Freeze algorithm, routing and threshold choices before opening held-out results.
Use the same frozen harness for both arms. Compare all detections, candidate
measurements, native metrics and decisions; the numerical comparator ignores
only the execution-method receipt. Host-cluster bootstrap intervals keep related
injections together. Processing metrics include separate case CPU, process CPU,
elapsed and stage times. Concurrent live-worker load can confound elapsed time;
these are offline cached-input search/vetting timings, not live survey throughput.

## Native window execution

The candidate native SES/MES executor preserves LEO's mathematical definitions,
window boundaries, chronological reduction order and thresholds. It is enabled
only for the pinned NumPy 1.26.4 runtime after checking the actual wheel's
reductions and all seven window outputs. Unsupported platforms, absent compilers,
failed qualification and oversized reduction windows use the existing NumPy
implementation. Shared compiled code is cached under the runtime work root by
source/compiler-option identity, with no new dependency installation.

## Blind timing refinement

A strong, incomplete or flagged search candidate can supply an additional
hypothesis from its already measured native transit fit. The proposal uses no
catalogue timing, retains the existing search bounds and significance limits,
and must satisfy the existing `same_signal` event-overlap rule. It uses the
original filtered photons and companion masks and receives a separate complete
native assessment. Original detections and their metrics remain in the result.

Review and automatic follow-up choose one whole assessment per physical signal;
they do not mix passing checks from different hypotheses. Saved human reviews
carry across the group. An alternative ephemeris never becomes an additional
companion that masks the target itself. Missing independent checks remain explicit.
Benchmark detection counts include all retained hypotheses; review/complete-flux
counts use the same selected assessment as the site. This avoids counting a
retained but superseded timing as an operationally alerted catalogue match.

## Covariance research

The [independent covariance study](discovery-covariance-study.md) records a further
648-host validation, exact fast interval scoring, policy failures and measured
costs. `scripts/benchmark-discovery-covariance.py` is an optional offline tool;
neither experimental review policy changes the production search.

## Development miss attribution (27 October 2026)

The [saved stage audit](discovery-development-stage-audit.json) reuses the archived
joint-model development pool and out-of-fold predictions. It performs no search,
fit, or threshold tuning, and reproduces the archived threshold-1.5 totals:

| Eligible signals | Retained | Matching hypothesis rejected in review | No matching saved hypothesis |
|---|---:|---:|---:|
| Known planets (109) | 73 | 16 | 20 |
| Physical injections (180) | 61 | 24 | 95 |

Three of 87 labelled negative signals were retained, including half/double-period
aliases. These are development results, not independent accuracy or field alert
precision. The pool includes fitted hypotheses, so its matches are not an
initial-search recall measurement. All 80 unavailable constructions remain
explicit in the audit's state counts. Absence from the saved pool does not prove
that no transit is present in the original photons.

Run `scripts/audit-discovery-development.py --pool POOL --predictions PREDICTIONS
--output REPORT` using `joint-gls-v4-development/pool.json` and `predictions.json`
under `discovery-gls-research-20261025/` in the canonical covariance evidence
archive documented in [the covariance study](discovery-covariance-study.md).
The output records both input hashes and the auditor hash. The auditor rejects
non-development partitions, mismatched prediction identities and nonfinite scores.
It rematches ephemerides: inherited `matched_ranks` in the pool refer to an older
candidate collection and cannot be used to attribute the joint-model misses.
`python3 scripts/test-discovery-development-audit.py` checks these safeguards.

This breakdown directs the next bounded experiment toward candidate generation:
changing a review threshold alone cannot recover the 95 injected signals absent
from the saved pool. Any modification still needs separate held-out validation;
the already inspected validation hosts cannot provide that evidence again.

### Deep missed injections: two-host diagnostic

All seven development injections deeper than 5,000 ppm with no matching saved
hypothesis occur on TIC 255631110 (sector 61) and TIC 294099075 (sector 98).
The original public FITS files were restored and their frozen hashes verified;
regenerated injection periods matched the archived truths. The
[diagnostic receipt](discovery-deep-injection-diagnostic.json) preserves the inputs,
truths, cadence counts and calculations for these cases plus two deeper controls.

Their normalized FITS uncertainties are approximately 9.05% and 9.04% per cadence;
measured successive-difference scatter is 8.31% and 8.74%. Thus the uncertainties
are present in the source products, not introduced by our error-floor fallback.
The seven missed templates have diagonal-error expected SNRs of 1.41–5.65,
even using their known injected timing. Their percentage depths alone do not
establish easy detectability. The two deeper comparison injections yield 45.49
and 14.77 by the same calculation.

This is a development diagnostic, not detection credit, a calibrated significance,
or proof that improved extraction cannot help. It does not remove these misses
from the denominator or establish the cause of every other missed signal. It
argues against spending a larger candidate-fit budget merely because these seven
injections have large nominal depths. No production thresholds or search behavior
were changed by this diagnostic.

### Published timing sensitivity (27 October 2026)

The development-only [ephemeris audit](discovery-development-ephemeris-audit.json)
compares frozen TOI ephemerides against [NASA PS default solutions](discovery-development-published-ephemerides.json),
retrieved via the NASA Exoplanet Archive TAP endpoint. Selection uses the same TIC
and a unique published period within 1%, independently of search outputs. Period
and epoch come from one default solution; original durations and eligibility stay
fixed. This is a sensitivity analysis, not replacement benchmark ground truth.
Of 109 eligible positive signals, 93 have usable comparisons, 12 lack a default
published epoch, and four lack a uniquely matching published identity. Unresolved
references remain unchanged and explicit.

Matching hypotheses remain 89/109 overall, with three gains and three losses;
retained positives change from 73/109 to 74/109. Injection and negative-control
counts are unchanged. TOI-4201 b illustrates stale TOI timing: its retained native
hypothesis differs from the frozen TOI prediction by 16 hours, but by less than
seven minutes from each of four published solutions retrieved from NASA PS.
Other timing changes remove matches, so selecting whichever reference improves a
score would be invalid. None of these changes is a detection improvement or an
independent accuracy result. Original frozen scores remain the reported baseline.

Reproduce with `python3 scripts/audit-discovery-ephemerides.py --pool POOL
--predictions PREDICTIONS --published docs/discovery-development-published-ephemerides.json
--output REPORT`. Inputs POOL and PREDICTIONS are the same archived development
files used above. `python3 scripts/test-discovery-ephemeris-audit.py` verifies
immutability, unresolved references, default-solution selection, duplicate rejection
and rejection of holdout data. No production behavior changed.
