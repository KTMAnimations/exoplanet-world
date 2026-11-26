# Discovery branch comparison and independent accuracy research

The complete nine-profile research pipeline recovers more labelled signals, but
costs **12.45 times as much CPU** and passes more labelled false positives than
our current search. A new, inexpensive review model improves recall on a separate
400-host cohort; its false-positive improvement is still uncertain. The model
remains an experiment and does not change production decisions.

## Versions and a fair comparison

- Current implementation: `97b158f10a34d9ecb05b496b629dc60cb36ab786`.
- Other developer's `discovery/final-integration`:
  `62889fb4d5e8a19c884b00081d3008d28636f00f`, fetched before execution.
- Both versions saw exactly the same public SPOC FITS bytes, decoded cadences,
  stellar metadata and blind period range, 0.5–15 days. All **186/186** input and
  cadence hashes match. Catalogue ephemerides and labels entered scoring only
  after search and vetting.
- These 186 hosts are the development partition of our independently selected
  corpus. They are useful for comparing fixed implementations and developing
  hypotheses; they are not independent validation of choices made from them.
- The branch comparison runs its actual `pipeline.iter_search` entry point:
  reference plus all nine default preservation profiles, blind timing refinement,
  independent original/fitted native flux checks, and its qualified weak-check
  execution shortcut. Calling only its shared `science.search` would omit most
  of its scientific work and cost.
- RAVEN, optional TLS and the separately requested additional views are excluded
  from this native-flux endpoint. The branch's own native review policy is also
  reported separately, with RAVEN explicitly unsupported. Its clear-flux-or-model
  policy means adding RAVEN cannot remove these native clear-flux alerts.

All 186 targets completed. Of 1,860 planned branch methods, 1,853 completed, four
were not applicable and three failed on one host. Successful methods remain
available, but that host has partial method coverage; the failures are retained.

| Same-photon endpoint | Current implementation | Full remote pipeline |
|---|---:|---:|
| Known planet signals detected | 85/109 | 93/109 |
| Known planet signals with complete native flux passes | 64/109 | 76/109 |
| Labelled negative signals with complete native flux passes | 5/87 | 17/87 |
| Known planet signals retained by the common review surrogate | 68/109 | 84/109 |
| Labelled negative signals retained by that surrogate, including aliases | 9/87 | 35/87 |
| CPU seconds, cached-input search and vetting | 837.09 | 10,420.38 |

The common surrogate retains non-concern assessments, including incomplete ones;
it is not a planet verdict. The remote branch's stricter own native policy retains
**82/109 positives and 18/87 negatives**. These two review definitions must not be
mixed. Complete flux passes are a separate, directly comparable endpoint.

The paired host-bootstrap 95% interval for the CPU ratio is **11.88–13.07**.
Timing includes the full branch runner and its persistence overhead; only 29.53
of its CPU seconds were outside that runner. Inputs were already downloaded.
Elapsed time was affected by concurrent local discovery and benchmark workers;
these CPU measurements do not establish live survey targets per hour. Process
startup and child compilation are separate costs.

Detection requires period error at most 0.1%, epoch within one true duration, and
at least two events with two observed cadences each, determined before filtering.
Half/double-period aliases also count against negatives. Other unmatched peaks
remain unlabelled. These are matched labelled-signal alert rates, not field
planet probabilities or precision at the survey's natural prevalence.

## Independent accuracy experiment

A regularized logistic model combines the existing whole LEO assessments rather
than requiring every separate cut to pass. It uses measured event consistency,
fit, shape, secondary, odd/even and physical diagnostics and missing-value
indicators. It never combines passing checks from different timing hypotheses.
Its logit is an uncalibrated review score, not a planet probability.

A catalogue-only prototype looked promising on 76 previously unexecuted hosts
(25→26 positive reviews, 9→4 negative reviews), but promoted an extra signal in a
scrambled control. It failed the rollout gate and remains disabled.

The second model used only development hosts: 186 catalogue hosts plus 33 random
hosts with physical injections and structured controls. Training excluded
unmatched native peaks. Artificial controls are recorded as such, not labelled
field stars. Eligible examples require the full native check schema, finite MES
and post-filter MES above the unchanged LEO threshold, and at least two retained
events. Unsupported cases retain their original decision. Five folds separated
TIC IDs and all their realizations. The regularization, threshold **0.7**, training
hashes and validation plan were frozen before opening the next results.

Validation selected **400 new hosts**, excluding every previous host, from full
public SPOC inventories in sectors **25, 46, 72, 85 and 103**. Host hashes determined
selection before flux inspection: 200 positive, 100 FP/FA and 100 eclipsing-binary
hosts. All 400 downloads and searches completed. Multiple catalogue signals and
pre-filter coverage produce these eligible signal counts:

| Review endpoint on unseen hosts | Original native decision | Frozen joint model |
|---|---:|---:|
| Known planet signals retained | 111/214 (51.9%) | 124/214 (57.9%) |
| Labelled negative signals retained, including aliases | 29/192 (15.1%) | 26/192 (13.5%) |

The model retains **18 additional positive signals and loses five**, a net gain
of 13 and a 12.6% reduction in review-stage false negatives. The host-bootstrap
95% interval for the positive rate change is **+1.78 to +10.58 percentage points**.
It removes ten negative alerts and adds seven. The negative-rate interval is
**−5.85 to +2.67 points**, so a substantial false-positive improvement has not
been established. These are review decisions; candidate-generation recall did
not change. Scoring all 400 cases took **0.024 CPU seconds**, excluding imports,
loading and search.

A second fresh selection of **32 random hosts** from those sectors excluded all
780 previous hosts before downloading photons. All 352 planned realizations were
retained: eight planet injections plus native, inverted and block-permuted views
per host. The unchanged physical generator injects before local detrending, uses
measured stellar density, limb darkening, planetary radii and exposure integration.
There were 64 unavailable constructions due to missing stellar inputs and one
explicitly invalid intersecting orbit. None was silently counted as a search
miss. Of 191 constructed injections, 187 had sufficient pre-filter event coverage.

| Fresh random-host endpoint | Original | Joint model |
|---|---:|---:|
| Eligible injected planets retained | 61/187 | 61/187 |
| Inversion controls triggering review | 1/32 | 0/32 |
| Block-permutation controls triggering review | 1/32 | 1/32 |

Four injected recoveries were lost and four gained. The host-bootstrap interval
for the recovery-rate change is −3.68 to +3.74 points. Native unlabelled trigger
counts changed from three to two; those stars are not labelled negatives.
Control trigger rates do not establish a field false-alarm probability.

**Decision:** retain the joint model as a reproducible experiment. Its recall
improvement is supported and its cost is negligible, but its false-positive gain
needs stronger evidence before replacing the production review policy. Preserve
all original hypotheses and diagnostics. The full remote sweep is not a suitable
default for a speed-focused survey at the measured cost and false-alert burden.

## What the literature and prototypes add

- [Robnik et al. 2026](https://arxiv.org/html/2601.07465v2) combines correlated-noise
  matched filtering with local-defect and individual-event tests. This is a
  promising way to increase sensitivity without accepting every extra search
  peak. Its public [MIT implementation](https://github.com/JakobRobnik/exo-probability),
  pinned at `39cdfba6dcba2ea3fd7e5a16ac985012761e5671`, explicitly lacks the full
  released local-defect and astrophysical-vetting components. We have not
  reproduced the complete paper, and Kepler results do not automatically transfer
  to short TESS sectors.
- [Ivashtenko & Zackay 2025](https://arxiv.org/html/2501.03019v2) treats correlated
  and non-Gaussian backgrounds explicitly. Both the data and transit templates
  must undergo the same whitening operation. Its long-period Kepler regime is
  different from this survey's period range; its thresholds cannot simply be
  imported.
- [nuance](https://arxiv.org/abs/2402.06835) fits noise and transit templates jointly.
  A pinned `nuance 0.8.1 / JAX 0.4.38 / tinygp 0.3.0` diagnostic on one difficult
  development case consumed at least **764 CPU seconds** before its single-event
  search finished. It was stopped and retained as an incomplete cost diagnostic,
  not scored as a detection failure. A conditional-GP-residual BLS probe found a
  near-correct period but attenuated its strength severely. This is evidence to
  optimize joint solves, not proof that all GP searches are slow or ineffective.
- A cheap coherent-sinusoid nuisance prototype failed to recover four selected
  strong development misses. That targeted diagnostic does not justify adding
  it as a default filter or establish a population recovery rate.
- [Null signal templates](https://pubmed.ncbi.nlm.nih.gov/41055991/) offer a more
  defensible route to star-specific false-alarm calibration than treating
  inversion/permutation rates as probabilities. Their equivalence must be tested
  for our short-baseline, few-event TESS regime before adopting a probability.
- [fBLS](https://arxiv.org/abs/2204.02398) offers fast folding for a dense period
  grid. Its domain, trial coverage and template behavior need benchmarking; no
  algorithm replacement or claim of exact Astropy parity follows from its speed.
- [Transit-APP](https://ntrs.nasa.gov/citations/20250003461) uses observed and
  simulated difference images to distinguish target and contaminating sources.
  Flux-only classifiers cannot reliably distinguish every diluted eclipse from a
  planet transit. Source-attribution accuracy remains a separate endpoint here.

Next research should target fast covariance-aware template evaluation, local
artifact evidence and selective supplemental searches, then use another unseen
cohort. Increasing the number of views while taking their union increases the
false-alert opportunity and must be calibrated as a whole pipeline.

The subsequent [covariance study](discovery-covariance-study.md) implements and
qualifies a fast exact scoring kernel, then tests frozen full/selective policies
on 648 new hosts. False-alert and injection-recovery gains do not pass all
known-planet/control rollout gates, so both policies remain disabled.

## Reproduction and storage

Use `scripts/benchmark-discovery-quality.py` for the current search. The full
remote pipeline was compared with `scripts/benchmark-discovery-branch.py`, now
removed with the modules it loaded (see git history), against an archived remote
source tree and its declared dependencies. It pinned source,
runner, scorer and adapter hashes, validated frozen FITS bytes and decoded
cadence identities, and kept each original/fitted assessment separate. Its
`plan.json`, per-case results, method outcomes and logs are reviewable evidence.

The raw research, frozen models, cross-validation predictions, inputs and
receipts belong in the private server archive:
`/opt/exoplanet-world/runtime/work/local-helper-archives/discovery-accuracy-research-2026-10-25/`.
The previous corpus is referenced by its already verified archive SHA-256
`26c64f4990b1f4f7ad9eaf022f0c4ba0d14a8b533bba2772255c73158f8cd067`;
it need not be duplicated. Temporary local bulk data can be removed only after
upload and independent server readback verification. No production observations
or results are part of that cleanup.
