# Reproducible discovery comparisons

## Fixed joint review experiment

`app.discovery.screening_policy.decide` combines complete native flux checks
with a verified native RAVEN assessment. A complete flux pass or a model score
at least 0.5 preserves a review alert; agreement raises its priority. Version 2
also retains a review alert for exactly two measured, retained transits with
adequate native post-filter significance, the verified event-count-only
`needs_data` condition, and every other native flux check clear. This remains
incomplete evidence needing more observations; it never becomes a full flux
pass or a high-priority agreement. Missing checks and any other concerns cannot
use this rule. The [TESS catalog paper, section 5.1.1](https://oro.open.ac.uk/77923/1/Guerrero_2021_ApJS_254_39.pdf)
documents the two-event TESS search criterion; this application rule is not a
reproduction of the full SPOC pipeline. On the 41-positive/77-negative tuning
subset, it adds two positive reviews and no known-negative reviews beyond the
34-positive/29-negative complete-flux passes. This is a tuning result, not an
independent accuracy estimate. Existing frozen version-1 outcomes remain fixed.
Warnings,
unavailable inputs and unsupported model domains stay explicit. A lower priority
never deletes a detection or asserts that the star has no planet. This module
is an experiment, not an enabled production classifier. It must be evaluated
on the frozen host holdout before application integration.

The native RAVEN combined-score convention is preserved, including excluding
NSFP from the limiting minimum when NSFP is at least 0.9. This follows the
[released model's definition](https://arxiv.org/html/2509.17645v1#S2.SS8.SSS3),
not a newly calibrated probability. All scenario outputs must be finite.

`run-discovery-pipeline.py --execution-order coverage-first` moves recent
combined campaigns and observing seasons before individual-sector supplements.
Reference search stays first. Every group, profile, photon and scientific check
remains in the plan; the default order and previously frozen runs are unchanged.
Timed-out work remains incomplete, regardless of how much evidence it produced.

`--execution-order round-robin` searches one unchanged profile across every
campaign before advancing to the next profile. Campaigns with fewer sectors
and cadences come first within each round. The reference stays first, every
profile stays in the plan, and each campaign keeps its own dependent SHO seed.
This prevents one large campaign's nine variants from consuming a bounded run
before other source products are reached. It changes when evidence arrives;
it does not reduce the total planned work or make a partial search complete.
Execution order is frozen in each run's settings and cannot change on resume.

The optional weak-check shortcut now carries its successfully prepared light
curve into the complete checks. LEO reuses that object's SES/MES time series
instead of calculating it twice. Each original or fitted hypothesis still
gets its own object, ephemeris and companion masks. A failed or unsupported
precheck uses the ordinary complete path. No metrics or thresholds change.
A comparison on ten real methods (45 original and 39 fitted assessments)
produced exactly equal results and reduced actual SES/MES computations from
100 to 83. That particular vetting/replay run took 12.57 rather than 14.33
seconds; this is not a whole-survey speed claim. Existing frozen evaluations
keep their original source and outcomes.

The identical NumPy reductions in the SES/MES cadence loop now call array
methods directly, avoiding generic dispatch for every window. Boundary/tie,
duplicate-time, noise-series and threshold checks remain bit-for-bit equal to
the pinned upstream implementation. Two real before/after pairs in alternating
order preserved all original/fitted assessments across ten saved methods;
mean vetting/replay time fell from 12.52 to 10.11 seconds on the development
machine. This is a stage-specific measurement under shared host load, not an
end-to-end survey speed estimate. Frozen experiments are not rewritten.

`score-discovery-joint-holdout.py --root /path/to/frozen-study --output report.json`
audits that experiment against its frozen implementation, native model receipts,
completed or terminal partial search records and exact observation identities.
Only terminal model outcomes supply scores. Each original or fitted flux
assessment must belong to the exact hypothesis sent to the model. References
join after decisions; exact recovery and half/double-period aliases stay
separate. All declared hosts, missing coverage and unassessable measurements
remain visible. Background stars and unconfirmed candidates do not acquire
invented negative labels, and hypothesis counts are not distinct-planet counts.
The existing two-intact-transit `needs_data` check is incomplete evidence. When
scoring the original frozen rule, the scorer validates that monitoring condition
and maps its spelling to `not_evaluated`; it records the mapping and preserves
the original artifact. This never awards a full flux pass or changes a threshold.
Expanded tuning reports also bind each flux pass to its own measured ephemeris.
A fitted timing match cannot inherit an original measurement's passing checks;
valid fits without completed checks remain detections with unresolved vetting.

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

To restore the exact public inputs on another computer, use the saved manifest:

```sh
python scripts/benchmark-discovery-paired.py fetch \
  --manifest /path/to/frozen-manifest.json --output /tmp/restored-corpus
```

Every download must match the pinned SHA-256. A reprocessed or unavailable archive product is an error rather than an automatic replacement. A custom manifest may include QLP or TESS-SPOC products supported by `science.load_curve`; report those cohorts separately and include real files rather than describing a SPOC-only test as mixed-pipeline validation.

## Reading a comparison

For a frozen expanded-observation cohort generated with `run-discovery-pipeline.py`,
use the separate paired report:

```sh
python scripts/score-discovery-expanded-evaluation.py \
  --cohort /path/to/original-screening-cohort \
  --previous-fitted /path/to/original-fitted-checks \
  --evaluation /path/to/expanded-screening-cohort \
  --output /tmp/expanded-comparison.json
```

The expanded protocol must reference the original protocol hash and preserve its
host membership. Completed native runs and explicitly adopted batches of complete
original/fitted checks are supported. The reporter validates input, result and
recheck hashes, requires every adopted method exactly once, and preserves the
declared method order when clustering alerts. Whole original or fitted assessments
can pass; individual checks from different configurations cannot be combined.

The original eligible denominator stays fixed, including pending hosts. Rates
are measured only on completed hosts until the whole cohort finishes. Newly
covered references are reported separately, so more observations cannot silently
change the original denominator. Coverage requires distinct cadences within one
extraction; alternate reductions cannot supply duplicate measurements. Unknown
alerts remain unknown and produce bounds on the false-alert fraction. These are
tuning measurements of flux screening, not independently calibrated planet
probabilities. Omit `--previous-fitted` only to compare against original-hypothesis
checks alone; the report states which baseline was used.

`observed_fixed_cohort` also reports verified detections and complete flux passes
already published before a native run timed out or failed. It holds the run's
writer lock and checks the terminal receipt, method hashes and input identities.
This endpoint uses the original fixed denominator and separates unresolved
signals from completed searches without a match. Per-signal `observed_evidence`
uses `null` when an unfinished search has not established a detection or pass.
The original completed-host rates and false-alert bounds are unchanged. Live
writers, missing artifacts and incomplete adopted batches remain unavailable;
partial evidence never makes a host complete or supplies a final accuracy rate.

For an adopted search whose published methods were vetted separately, pass
`--partial-vetting-protocol /path/to/rechecks/protocol.json` (repeat per target).
The supplement must cover every published method exactly once in completed
batches. The reporter verifies source, photon, method, terminal-receipt and
vetting-module identities before joining whole decisions. It rejects missing,
duplicate or unfinished batches. This adds observed evidence only; the original
`incomplete_adopted` state and completed-host denominators stay unchanged.

When the expanded pipeline preserves the original reference, add
`--include-preserved-reference` to carry those existing measurements into the
observed counts. This requires the frozen expanded source and its protocol-bound
`source-identity.json`. The reporter checks every host's reference photon hash,
stellar inputs, search options, profiles, sectors and original source files
before using its whole reference decisions. It does not rerun the search or
pretend the additional campaigns finished. The expanded-host comparison and
its alert counts remain separate from this cumulative evidence endpoint.

The numerical runner can also avoid recomputing a completed reference when adding
observations. Pass `--reuse-reference-manifest`, `--reuse-reference-results` and,
when fitted checks were produced separately, `--reuse-reference-fitted` to
`run-discovery-pipeline.py`, together with `--flux-vetting --fitted-flux-vetting`.
Reuse requires identical reference photons and metadata, stellar inputs, search
settings, scientific modules, numerical dependencies and runtime. The completed
source and fitted checks must have valid receipts and no live writer. Changed
science requires a fresh run; failed methods run again. This option currently
covers the BLS reference pipeline, without optional transit-template searches.

Reused methods enter at their normal position in the search order, so caching
does not change alert grouping or skip other campaigns. Each reused method keeps
its original and fitted diagnostics plus source hashes. Full earlier diagnostics
remain full when the new run permits weak-check short-circuiting. The run records
the number of reused methods and verifies its source evidence again at completion.
This saves repeated work; it does not supply new detections or improve accuracy.

For native RAVEN assessment, `--vizier-server vizier.cfa.harvard.edu` selects
the official Harvard mirror when the primary VizieR service is unavailable.
The endpoint is recorded in the run identity, so a different transport cannot
silently resume an old result. The native Gaia DR3 catalogue, cone, columns and
row processing stay unchanged, and the client configuration is restored after
execution. Missing or incomplete catalogue measurements still prevent an
assessment; a network failure never becomes a negative planet prediction.
See the [VizieR mirror list](https://vizier.cds.unistra.fr/vizier/mirrors.gml)
and [Astroquery configuration](https://astroquery.readthedocs.io/en/stable/api/astroquery.vizier.Conf.html).

The experimental RAVEN input selector in `scripts/discovery_raven_selection.py`
uses observed span, sector count and measured search SNR, then prefers an original
BLS measurement over an optional timing fit when those criteria tie. Stable IDs
break remaining ties. It recomputes direct overlap against each selected anchor
and retains all original and fitted hypotheses. Model scores and reference labels
never enter this selection. This avoids accidentally preferring a fit merely
because its ID sorts before the original measurement.

In the inspected tuning panel, this priority preserved the four previously
retained known-positive signals and left one of five supported known-negative
signals above 0.5; unadjudicated alert groups changed from 18 to 15. A separate
TOI-5398.02 diagnostic changed the native score from 0.412 for the optional fit
to 0.584 for its original BLS proposal. These are development findings, not an
independent accuracy estimate or a calibrated production threshold. Input and
model-domain gaps still require explicit unresolved states.

`score-discovery-raven-policy.py --input report.json --input other-report.json
--output summary.json` combines verified diagnostic reports at the declared
`--threshold` (default 0.5). It counts strictly matching selected anchors, not
references matched only by another group member. A signal is below cutoff only
when every matching anchor has a finite assessment; missing, unsupported or
unfinished evidence remains unresolved. Repeated alerts for one known signal
do not inflate its recovery count. Unknown alert groups remain unadjudicated,
so this diagnostic does not report an independent accuracy or precision rate.

Across multiple observing seasons, slightly different measured periods can fail
the frozen event-overlap grouping while matching the same catalogue signal.
`alert_multiplicity` reports these repeated reference matches per host and in
aggregate. Labels are used only to audit the counts, never to merge hypotheses.
The original alert counts and bounds stay unchanged; they describe review
hypotheses, not necessarily distinct physical signals. Resolve this duplication
before interpreting their false-alert fraction as distinct-signal precision.

`recheck-discovery-fitted-vetting.py --reuse-photometry` reconstructs the saved
final photometry without repeating BLS. It verifies the original source,
dependencies, input arrays, method records and exact final cadence hash before
reusing any measurement. This supports completed blind baseline and preservation
profiles, including their duplicate-event masks and original SHO seed. A changed
array is rejected; scientific checks and thresholds remain unchanged. The
default recheck still reruns the search. Local real-data checks reproduced 50
saved cadence arrays exactly across ten profiles and single/multiple sectors;
two complete original-plus-fitted rechecks also matched every scientific field.
Observed 1.2× and 2.8× wall-time ratios apply to those two rechecks, not the survey.

`recheck-discovery-fitted-vetting.py --partial-outcome /path/to/terminal-outcome.json`
can diagnose methods saved before a recorded timeout or failure. It requires a
quiescent source, holds a shared lock against another writer, and binds the
terminal receipt, source settings, available method index and photon hashes.
`--method-ids` may select an explicit saved subset. No unfinished search is
resumed, and completion of those checks leaves `previous_state: partial` in the
output. This diagnostic evidence cannot be substituted for a completed host in
the paired benchmark. A terminal failure remains part of its original outcome.

Check completion, identical input and coverage hashes, identical eligibility, and identical scorer hashes first. Source files are hashed before and after each run; changing the implementation while it runs invalidates the result. Reports list every gained and lost injection and stratify recovery by host split, period, duration, nominal depth and sector. Confidence intervals resample hosts, keeping their dependent injections together. Search-measurement and numerical-vetting equality are also checked for the retained baseline ranks.

A release comparison must adjudicate every lost known reference and every baseline recovery loss. A higher aggregate count cannot hide a loss in shallow, long-period, short-duration or two-event cases. Keep a loss-producing search out of the primary lane; the reference guard preserves the original detections while additional searches contribute evidence. Source/novelty decisions need their own calibrated controls and must not be credited to the recovery score.

The 2026-10-22 comparison uses an explicit zero-loss regression criterion: preserve every strict baseline recovery, every retained named reference and the baseline candidate measurements/numerical metrics/statuses. No noninferiority margin is fitted after seeing outcomes. Sealed-test recovery and host-cluster intervals must be reported separately from development and tuning. Control trigger rates and candidate counts measure workload; the search-only corpus does not support an acceptance guarantee for post-vetting false survivors. Additional source/validation calibration remains a separate task.

## Optional RAVEN execution audit

RAVEN remains a separate research runtime. Its official GitHub revision
`b9c215d97bfe502c2d95ffa0946cae44c3e4b830` and Hugging Face revision
`3c338157e0c3168aa8af861b45b88a042203ecac` share a classifier dispatch bug:
the runner requests `XGB`, but the dispatch branch recognizes `xgb`. After a GP
evaluation, this silently reuses the GP prediction for the output named XGB.
The released model filenames use uppercase `XGB`.

`scripts/discovery_raven_compat.py` guards the exact upstream source hash and
patches that dispatch, passes the named feature matrix to XGB, and rejects
unknown classifier names. It does not change features, weights, occurrence rates,
thresholds or posterior formulas. Applying it requires an explicit call to
`install(ML_Classification)` in the separate runtime; production does not import
or enable it.

With the pinned upstream source and released model assets available, run:

```sh
python scripts/test-discovery-raven-compat.py \
  --upstream-source /path/to/pinned-raven-source \
  --output /tmp/raven-dispatch-checks.json
```

An additional explicit `install_prior_integral(priorutils)` call replaces the
released adaptive quadrature of a piecewise constant table with its exact
logarithmic cell-overlap sum. The source and occurrence-table hashes are guarded.
For the standard period/radius domain, the exact integral is `0.30272`; the
native quadrature returned `0.3027138987` with subdivision warnings. This is a
numerical correction to the same prior model, not a newly fitted prior.

The tests compare all 130 individual cells with the native integral, check the
whole table and a non-bin-aligned split, and reject unsupported ranges.
The synthetic feature fixtures exercise both real model families in all eight
scenarios, verify named feature ordering and standalone XGB inference, and check
the unchanged mean calculation. They establish execution compatibility, not
astronomical accuracy. Real probes additionally need the released prior tables,
PRFs, TESS-SPOC FFI light curves, and complete TIC/Gaia source data. Preserve
missing-input failures and upstream numerical warnings. Do not infer successful
validation from an empty output or substitute published catalog probabilities
for inference on the supplied observations.

`scripts/run-discovery-raven.py` is a separate native runner for supplied proposals.
Its schema-1 JSON manifest names one `tic`, a `proposal_origin` (`blind_search` or
`catalogue_ephemeris`), `lightcurves` with absolute `path` and `sha256`, and
`candidates` with a unique string `id`, `period_days`, `epoch_bjd_tdb`,
`duration_days` and `depth_ppm`. Supply actual TESS-SPOC FFI products from sectors
1–55, including centroids and apertures. No catalog labels enter inference.
Blind proposals use native RAVEN recovery mode: other blind peaks are not assumed
to be companion planets and masked. Catalogue mode preserves native multi masking.

```sh
python scripts/run-discovery-raven.py \
  --source /path/to/pinned-raven-source \
  --release-receipt /path/to/source-and-model-receipt.json \
  --release-receipt /path/to/prior-and-sector-receipt.json \
  --release-receipt /path/to/prf-receipt.json \
  --manifest /path/to/proposals.json --output /tmp/raven-assessment
```

Receipts have the pinned Hugging Face `revision` and a `files` list of relative
`path`/`sha256` pairs. All imported release Python sources, model assets, prior
tables, the official sector index and the required PRF grids must be available.
The runner verifies receipts before importing upstream code and records package,
runner, input and output hashes. A completed run is reused only after its evidence
hashes pass; interrupted/failed attempts remain separately recorded. Candidate
periods/depths outside the release domain remain explicitly `unsupported`.
After native feature extraction, the fitted `prad` must also lie within the
released simulated planet training range of 1–16 Earth radii. This range and
the loss of reliability outside it are documented in Table 1 and
[section 4.4 of the RAVEN paper](https://arxiv.org/html/2509.17645v1#S4.SS4).
The runner records the measured radius and domain policy. Outside-range
hypotheses remain `unsupported`; a missing/nonfinite radius is `incomplete`.
They keep their detection and flux evidence, receive no model verdict, and
stay in benchmark denominators. Catalogue-mode companion processing is
unchanged for the remaining supported candidates. Existing frozen runs keep
their original implementation and results.
Missing TIC/Gaia inputs or omitted native outputs make the assessment incomplete,
not a negative classification. No score threshold or production policy is set.

The TIC transport uses an exact ID query followed by MAST's coordinate cone query,
avoiding the failing name-resolver host while preserving the full native table.
It rejects missing/ambiguous IDs, truncated queries and changed cached tables.
Run `scripts/test-discovery-raven-inputs.py` inside the isolated RAVEN environment.
Engineering parity checks and model execution tests do not establish independent
classification accuracy, particularly where training-set overlap is unknown.

Blind-search manifests use independent native `recovery` instances for each
proposal, with companion masking disabled. Other periodogram peaks are
alternative hypotheses, not established companion planets. Native detrending
protects all supplied event windows even with `mask_multi=False`; batching
alternatives would therefore let unrelated peaks alter each candidate's flux
and features. Independent instances retain the release's one-candidate behavior.
Their artifacts are saved under `attempts/NNNN/candidates/<native_candidate>/`.
The release also leaves the companion table empty in recovery mode, so enabling
`mask_multi` fails during feature generation. Catalogue-ephemeris manifests
retain joint processing and companion masking. These settings are recorded in
`settings.json` and therefore cannot reuse a different-mode result.
If a candidate has missing/nonfinite posterior scenarios, the runner records that
candidate as incomplete and still saves other candidates' valid assessments.
The overall run fails without a completion receipt. A finite native aggregate
does not conceal missing scenarios or turn an unassessed proposal into a negative.

To export a completed blind search without selecting peaks using labels or flux
vetting verdicts, run the adapter in the isolated RAVEN environment:

```sh
python scripts/export-discovery-raven.py \
  --search /path/to/completed-search/results \
  --manifest /path/to/search-manifest.json \
  --fits-dir /path/to/original-public-fits \
  --output /tmp/raven-export
```

The adapter verifies the search receipt, method records, prepared arrays and
metadata hashes. Each generated manifest preserves one exact extraction and
observing campaign. All measured original and fitted BLS/TLS proposals remain;
fitted depths are used when available, and missing measurements or failed fits
remain explicitly unassessable. Failed methods and partial TLS searches stay in
the ledger. It never substitutes catalogue ephemerides or selects a favourable
variant using a known label.

For a stopped search, add `--terminal-outcome /path/to/search/outcome.json`,
where `--search` names that same directory's `results` subdirectory. The receipt
must identify the same target and a terminal timeout or failure. The adapter
holds the search lock and verifies every published method and input hash before
and after building the export. It records partial coverage and the receipt hash
without creating a search completion receipt. Unfinished methods remain unknown;
they cannot supply negative evidence. A running search cannot use this path.

`plan.json` and `manifests/` are immutable. `readiness.json` records missing FITS,
unsupported products and groups ready for native assessment. Restoring the exact
public FITS bytes listed by URI and SHA-256 in each manifest can make a group
ready without changing its plan. The adapter does not download files or replace
missing photons with prepared arrays; native RAVEN also needs the original
centroids and apertures. Changed source files require a new export directory.
Run `scripts/test-discovery-raven-export.py` for identity, completeness and
missing-input checks. A ready manifest is an input handoff, not a classification
result; pass it to the native runner above.

For serial native inference, `--cache-models` keeps the sixteen GP/XGB model
objects loaded across proposals. The audited loader and each requested model's
SHA-256 must match the release receipts, including on cache hits. Candidate
preprocessing stays independent; prediction batch size, precision, features,
weights and posterior formulas stay unchanged. The option and adapter hash are
part of the run identity. Fresh loading remains the default.

`scripts/test-discovery-raven-models.py` accepts the native runner's `--source`
and `--release-receipt` arguments, repeated `--candidate-directory` paths to saved
native outputs, and an `--output` report path. It compares freshly loaded and
reused models on real saved features in forward and reverse input order. Every
GP score, XGB score, ensemble mean and native scenario posterior must be exactly
equal, including missing values. It also checks receipt mismatch rejection and
loader restoration. These are execution-equivalence checks, not accuracy tests.

The native source lookup can select a unique DR3 neighbour whose identifier
differs from the TIC's DR2 identifier. The runner verifies this case against
Gaia's official `gaiadr3.dr2_neighbourhood` table in both directions. It accepts
only one unambiguous correspondence to the exact native neighbour, retains the
native measurements and flag, and saves the cross-match table with its hash.
Other missing or ambiguous identities remain incomplete. This handles release
identifier changes without choosing a replacement star or guessing its inputs.
Run `scripts/test-discovery-gaia-crossmatch.py` for identity, changed-measurement
and cached-receipt checks. Gaia documents why identifiers alone cannot establish
cross-release identity in its [DR2 neighbourhood description](https://gea.esac.esa.int/archive/documentation/GEDR3/Gaia_archive/chap_datamodel/sec_dm_auxiliary_tables/ssec_dm_dr2_neighbourhood.html).

## Repeated campaign hypotheses

`study-discovery-hypothesis-groups.py` evaluates an experimental organization
policy separately from the frozen benchmark's alerts and classification results:

```sh
python scripts/study-discovery-hypothesis-groups.py \
  --cohort /path/to/current-screening-evaluation \
  --evaluation /path/to/expanded-screening-evaluation \
  --output /tmp/shared-campaign-study.json
```

The policy groups ephemerides by agreement on their shared observed campaigns,
without extrapolating short-season periods over unrelated years. Both original
cadence grids must support at least two transits and agree on transit windows.
Every member must match the group's anchor directly; chains of pairwise matches
cannot merge groups. Each hypothesis and its entire original or fitted assessment
remains available. Labels enter only the subsequent reference-retention audit.

Groups organize related hypotheses; they do not establish a unique physical
planet or change any vetting threshold. Fewer groups are not an improvement in
classification accuracy. Incomplete searches remain incomplete. Validate with
`scripts/test-discovery-hypothesis-groups.py` before applying the policy elsewhere.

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
