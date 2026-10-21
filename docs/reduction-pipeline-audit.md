# Reduction pipeline audit

Reviewed 2026-10-20 with pinned EXOTIC 4.3.1. This audit follows a full FITS
reduction from import through validated, packaged output. Provider and AAVSO
details are also covered in [the LCO audit](lco-pipeline-audit.md) and
[submission audit](submission-audit.md).

## Failure and replay

The reported HAT-P-32 b run stopped during aperture optimization with
`ValueError: cannot convert float NaN to integer`. A comparison/aperture mask
could retain fewer than two timestamps. Native EXOTIC calculated cadence before
rejecting that trial, discarding earlier usable fits.

The complete 120-frame sequence, saved reference, star selection, exclusions and
planet parameters were replayed in an isolated local workspace. Original
compressed FITS files and their provenance hashes were retained. Only workspace
paths in the copied initialization were changed. No previous output was copied.

The replay completed photometry, aperture optimization, the posterior fit,
native output generation and local package validation. It produced 70 ordered,
finite measurements, a readable final PNG, and a ZIP containing the native
report, light curve and field-of-view image. It skipped 323 trials with fewer
than two timestamps and 19 with fewer than six usable measurements after native
filtering. The fitted depth was 2.10 ± 0.32%, with 0.38% residual scatter.
These are replay results, not a new external submission or a scientific quality
certification. The sequence covers a partial transit; midpoint coverage is not
used as a rejection rule.

## Stage review

| Stage | Behavior checked or repaired | Evidence |
| --- | --- | --- |
| Import | Bounded retries, HTTP status checks, complete manifests, original hashes, FITS/header checks and atomic publication. No partial night is presented as complete. | LCO transport/integrity tests; added MicroObservatory late-503 recovery after an earlier science file has downloaded. |
| Queue admission | Executor rejection restores an existing observation's previous state, or marks a new import retryable with HTTP 503. It cannot remain queued without an execution. | New READY, SUCCEEDED and new-import rejection tests; source bytes retained. |
| Inspection and calibration | Source/review revisions, equipment metadata and calibration provenance remain checked. BANZAI inputs are not calibrated a second time. | Inspector, LCO input, exposure timing, observing setup, frame preparation and selection tests. |
| Identity and image aids | Catalog identity, solver result and reference revision stay separate. Existing bounded provider fallbacks and verified saved parameters remain in use. | Catalog/cache, reference API, local solver and star-reference suites. |
| Photometry | Unusable leading target images and masked wings use the existing documented centroid policy. Invalid cores remain missing measurements. | Original sequence replay plus centroid, alignment, photometry and comparison-screening tests. |
| Candidate fitting | Undefined cadence and local numerical failures reject one candidate. Shared invalid priors/bounds stop with a specific review action. An absent candidate is checked before its score. | Pinned native fitting and ranking tests, numerical boundary tests, complete replay. |
| Row identity | Native sorting, sigma clipping and NaN masks retain exact original frame indices. Selected flux and centroid arrays use those same retained rows, including aperture masks. Previously, centroid arrays could still contain the full sequence. | Native filtering body with unsorted and duplicate timestamps, clipping and a negative flux; explicit row/flux/centroid assertions. |
| Final fit | Matching finite measurements, positive uncertainties, time coverage, sufficient degrees of freedom, finite fitted parameters and nonzero residual scatter are checked before downstream use. Valid native arguments, fitted values and ranking remain unchanged. | Boundary tests, native valid-fit equivalence tests, complete replay. |
| Diagnostic plots | FOV, centroid, flux and observation-statistics rendering failures log a warning without discarding valid photometry. Figures are closed. Storage errors and required final-curve rendering errors still propagate. | Injected rendering/storage failures; original function restoration tests. |
| Output | A successful process exit must also produce a readable PNG and a structured report with finite, positive, ordered BJD_TDB measurements. Optional nonfinite summary metrics cannot break JSON serialization. | Corrupt/truncated PNG, empty/NaN/zero-error/duplicate-time report tests; optional summary overflow test; actual output validation. |
| Package and retries | Packages publish atomically. Old output is archived before retry, so it cannot make a failed new attempt appear successful. Target output cannot be replaced by a comparison-star diagnostic. | Existing package write-failure, stale-output and target/comparison tests; actual replay ZIP inspection. |
| Cancellation and capacity | Child processes and descendants stop on cancellation/timeout; disk limits remain enforced. Originals and saved results are not deleted to admit work. | Existing process lifecycle, execution, resource and storage suites. |
| Submission | Upload consent, complete duplicate checks, exact report-byte receipt matching and ambiguous-outcome reconciliation remain separate from reduction success. Upload POSTs do not automatically repeat. | Existing submission regression suite and documented submission audit. |

The row and selection adapters match explicit structures in the pinned native
source and reject an unrecognized EXOTIC version. They do not patch installed
dependency files, synthesize measurements, replace the fitter, guess parameters,
or alter the accepted fit's numerical values. Skipped candidate reasons remain
private in `fit-trials.json`.

## Verification and scope

The worker suite passed all 533 tests. Web lint, tests and the production build
passed. Browser fixtures checked both reduction and submission errors at 320,
390, 768 and 1440 pixels: the support icon and label have matching vertical
centers and a six-pixel gap, with no page overflow.

The reported observation and live runtime data were read only during this audit.
The isolated replay does not update its saved live status. A normal retry is
needed to replace that failed attempt after deployment.

These checks address avoidable software failures and preserve clear recovery
paths. Unusable observations, unavailable external services, exhausted storage,
or an unconverged scientific fit can still require intervention. Such conditions
must retain the data and explain the next action instead of producing a false
successful reduction.
