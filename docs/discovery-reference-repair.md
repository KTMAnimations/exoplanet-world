# Reference review and investigation repair

The October 26, 2026 audit found that supplemental-sector downloads disabled the
already enabled single-sector covariance review. Of 3,560 recent shared survey
results carrying covariance metadata, 3,404 (95.6%) were marked outside its input
domain; all had multiple downloaded products. The preserved reference sector
was still a valid input. This is a coverage defect, not evidence that those
stars lack planets.

`whole-native-GLS-review-v4-reference-scope-20261026` uses only that original SPOC
reference exposure and its native assessments. Supplemental assessments cannot
supply features to the frozen model. The model bytes, threshold, numerical
search, noise likelihood and review features are unchanged. A missing model
score is explicitly a native fallback, never a model pass. The previous study's
failed qualification gates and limitations still apply; see
[the covariance study](discovery-covariance-study.md).

## Automatic repairs

Saved searches marked outside the domain get bounded, versioned rechecks through
the existing fair scheduler. Each repair creates an immutable child. It reuses
reference cadences or restores one original public FITS whose SHA-256 must match
the saved product. It does not rerun every supplemental BLS search. External
restore failures back off and retain their attempt history. New hypotheses can
advance through follow-up and investigation without opening the original detail
view or rebuilding unrelated expired inputs.

Each covariance timing hypothesis receives its own complete LEO assessment,
with its transit windows protected during detrending. The exact derived table
and hash are retained. Scores and original assessments remain unchanged. Repeated
fits of the same observed event sequence share a work unit; harmonics and
different phases remain separate. Selection uses one entire assessment rather
than combining favorable individual tests. Manual investigations have priority;
every fourth automatic admission serves the oldest pending case.
An expired detail dependency yields to cases whose photons are already retained;
bounded admission batches prevent a full details queue from blocking them all.
The survey also admits bounded review/follow-up work before applying its smaller
fresh-search backlog limit. Eight local-only detail rebuilds cannot block all
server rechecks while a helper is unavailable. The hard queue, storage and
observation-priority limits remain in force.

Competing covariance proposals cannot act as established companions during full
flux checks. A half-period proposal had masked the secondary events in the
reported-candidate control TIC 230982415. The corrected assessment retains those
events and reports a secondary-eclipse concern. Only clear native companions
measured on the same photons can be excluded; periods within 1% of an integer
ratio and different phases at the same period stay visible. This conservative
masking rule preserves competing explanations rather than manufacturing a clean
collection of checks.

Follow-up tracks the actual training sectors of each hypothesis. Reference-only
fits can use supplemental exposures for recurrence measurements. Previous
exploratory use is recorded, so those exposures are not presented as a sealed
blind validation sample. Source imaging starts with sectors where the selected
timing has a measured positive deficit, including later follow-up sectors.
Uninformative coverage remains unresolved. Source reuse requires the current
method and an identical timing, position, sector plan and product fingerprint.

Joint timing retains the original and half/double-period hypotheses as well as
the box-search proposals. A sector with no observed transit leaves its own depth
uncertainty missing. SVD identifiability checks preserve uncertainties for other
estimable parameters; a regularized LSMR optimization step handles initially
unsupported sector depths. These remain conditional trapezoid fits with
independent flux errors, not population-calibrated forecasts or planet validation.

## Measured comparison

A frozen 64-host operational cohort and a separately frozen 512-host expansion
excluded the 1,460 previously inspected development hosts. Selection was a hash
ordering of structurally eligible hosts, without flux, label or score selection;
failed inputs were not replaced. All 576 reviews completed. The original runs
used 1,192.6 CPU seconds and 1,967.4 wall seconds, including public restoration.

Fourteen additional raw covariance alerts belonged to six hosts. They included
known candidates and a confirmed planet. None was a new event sequence relative
to the original native candidates. Full post-selection flux checks flagged the
unassociated 9.61-day interpretation of TIC 142852153 as weak and non-unique.
These results measure restored coverage and investigation work, not field
precision or a discovery rate. No new planet is established.

The timing fitter also recovered conditional timing intervals in all 24
predefined synthetic tests with an unobserved sector depth; the earlier fitter
failed to converge in all 24. All 24 true periods fell within three reported
standard errors in this small, exactly specified Gaussian/trapezoid test. This
does not establish uncertainty coverage for real correlated stellar data.

Replacement review models lost known-planet retention at the same labeled
negative/control burden in development tests and were not enabled. A Rubin
common-mode experiment recovered 3/48 injections but triggered on 23/24
structured controls; it was not enabled. The circumbinary experiment remains
unqualified. More search variants are not assumed to improve discovery.

## Reproduction

The private local evidence directory is
`runtime/discovery-science-optimization-2026-10-26/`. Captured plans list every
host, input size and SHA-256. The campaigns preserve failures, unchanged native
assessments, all new hypotheses, catalog snapshots, numerical costs and derived
flux evidence. The report distinguishes known objects, previously detected
signals and unresolved interpretations.

Replay a captured plan without accessing a production work root:

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 \
  .venv/bin/python scripts/benchmark-reference-review.py \
  --inputs /path/to/captured-cohort --output /path/to/new-isolated-replay \
  --cache /path/to/existing-public-fits-cache
```

The runner verifies captured input hashes, records source/model/software hashes,
preserves every attempted and unattempted case, and only resumes under identical
source and software. Restored FITS bytes must match the original exposure.
Original photons and native evidence are never relabeled as new observations.
