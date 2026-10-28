# Asteroids: first release and accuracy contract

The first release is a private archival moving-object review workspace: load a
DECam sequence, associate its measured detections without catalog identities,
blink the original image cutouts, save a review, and export the evidence.
It deliberately makes no automatic discovery or orbit claims. A short linear
track on the sky is not an orbit. Gauss, multi-night linkage and precovery need
their own validation before becoming research outputs.

## Measured result, 28 October 2026

The frozen test recovered **954 of 954 eligible known-object tracks**, from
**920 distinct catalog identities**, with **zero wrong labeled associations**.
Thirty-four identities appear in two test fields; the counting unit is an
object within a field, not an independent asteroid. The nominal 95% Wilson
interval for both labeled precision and known-track recall is 99.60–100%.
Repeated identities and shared fields violate its independence assumption.
No known identities overlap
the development and test splits. The 95th-percentile last-sighting prediction
error was 0.262 arcseconds.

There are **1,521 unresolved associations** without sufficient catalog labels.
They do not support a true-positive claim. Counting them all as failures gives
38.55% conservative precision across all 2,475 returned tracks. This is why the
interface says “No catalog ID,” never “discovery.” The resolved
sample meets the initial point-estimate targets, but overall research accuracy
is not established by this benchmark.

The 18 held-out fields include one sequence outside the declared two-hour
window, recorded as unsupported rather than replaced. It contains no eligible
known-object labels. The remaining 17 field controls produced zero accepted
false tracks. Controls do not reproduce the sky's artifact distribution.
Field correlations and the archive's prior selection make the nominal binomial
intervals optimistic for broader use.

The complete selection, input hashes, frozen implementation hash, per-field
counts and failures are in [the benchmark receipt](asteroids-benchmark-v1.json).
The runtime summary is `services/worker/app/asteroids/data/benchmark.json`.

Reproduce in an isolated directory with the worker's scientific environment:

```sh
python scripts/benchmark-asteroids.py prepare --directory runtime/asteroids-reproduction
python scripts/benchmark-asteroids.py dev --directory runtime/asteroids-reproduction
python scripts/benchmark-asteroids.py freeze --directory runtime/asteroids-reproduction
python scripts/benchmark-asteroids.py test --directory runtime/asteroids-reproduction
python -m pytest services/worker/tests/test_asteroids.py -q
node --test scripts/test-asteroids.mjs
```

Compare the queried values and hashes with the receipt; the provider can change
its live tables. The original CSV snapshots remain in the operator's ignored
`runtime/asteroids-benchmark-v1` directory. Do not retune against these test
results. A revised algorithm needs a newly declared untouched split.

The image viewer verifies each individual exposure's UTC date, exposure length
and coverage, then resamples to one fixed north-up sky grid. Raw FITS checksums
and URLs are preserved. Images from stacks, other nights or unverified
timestamps cannot fill missing frames. The standalone `/asteroids` tab plays
complete image sequences automatically, respecting reduced-motion preferences.
Missing images show an unavailable state, without a substitute plot or review
buttons. The former `/discover?source=asteroids` address redirects to this tab. IASC's practice
images were inspected as a design reference; they are not redistributed.

Validation also checked the reference object's five timestamps against DAD's
MPC-format records: the largest midpoint discrepancy was 0.361 seconds, within
the records' 0.864-second time quantization. The original FITS headers declare
UTC. The default review opens this already-cataloged reference (`D4710`); this
presentation choice does not affect blind association or benchmark scoring.

Release checks: the full web lint/test/build check, nine focused worker tests,
private API proxy tests, and a real Chromium desktop/mobile workflow covering
original images, playback, inversion, persistent decisions and evidence export.
The browser fixture is isolated from production accounts. It is runnable with
`scripts/fixtures/asteroids-api.py` and `scripts/test-asteroids-browser.py`.

## Frozen first benchmark

Version `asteroids-v1` uses public NOIRLab DAD DR2 measured astrometry. Freeze
the input tables and SHA-256 hashes before scoring. Order nights by
`sha256("asteroids-v1:" + night)`; take the first 24 eligible nights. Select one field
per night by smallest `sha256(dataset)` among fields with at least four
exposures and 1–800 catalog tracklets. A night is eligible if it contains such
a field. First six nights are development;
remaining eighteen are test. Missing or ineligible fields are recorded, never
silently replaced after looking at recovery. Entire nights are separated.
Report any known object identities repeated across the splits: this is a
fixed, non-learning algorithm, not a claim of object-independent training.

The linker receives only opaque detection ID, exposure ID, measured RA/Dec and
exposure midpoint in UTC. Existing group IDs, designations, reported rates and
image locations cannot influence association. Labels are attached afterwards
for evaluation and for review. Freeze the implementation hash before opening
test results. Test failures stay in the report; changing parameters requires
a new benchmark version and a fresh untouched test split.

Initial bounds, fixed before scoring: at least four distinct exposures spanning
5–120 minutes, 2–300 arcseconds/hour, at least 3 arcseconds total displacement,
2 arcsecond association radius, maximum fit residual 1 arcsecond, last-sighting
prediction error at most 1.5 arcseconds using only earlier sightings. Refuse
multiple plausible associations and tracks sharing detections. Count these
withheld tracks rather than hiding their effect on recall.

Report true associations, wrong associations, unresolved labels, missed known
objects, recall, precision and 95% Wilson intervals. A known-object recovery
requires at least four detections with the same catalog identity. Mixed known
identities are false associations. Missing identities are unresolved, not
false positives or new discoveries. Report a conservative precision lower
bound treating unresolved associations as failures, separately from precision
on resolvable labels. Recall's denominator includes every known object with
four distinct exposures in the declared field, including rejected tracks.
Count unsupported field durations separately and include their known objects
as misses in the overall recovery rate. Summarize per field as well as pooled
results; detections from one object or field are not independent trials.

Goals: at least 99% point-estimate precision and 90% recall on this declared
sample, with intervals and sample sizes visible. A small sample cannot
establish a 99% population precision guarantee. Do not claim survey-wide
precision from this curated sample. Also run fixed-seed controls that shuffle
positions independently between exposures and add stationary sources and
single-frame distractors. Controls are stress tests, not the real sky's
false-positive prevalence. Report every accepted false control track.

This tests **association of pre-detected, preselected archival sources**. It
does not measure pixel detection completeness, image artifact rejection,
multi-night linkage, orbit accuracy, or discovery yield. Those gates remain
unvalidated. A later pixel benchmark must use independent real-object labels
and synthetic-source injection into real images, split by field/night, with
SNR, rate, crowding and trailing strata. A later orbit benchmark must withhold
whole nights, propagate to their actual topocentric observation times, compare
predictions and uncertainty coverage, and use a trusted independent solver.

## Sources and scientific scope

- [IASC](https://iasc.cosmosearch.org/) and its
  [image review workflow](https://www.zooniverse.org/projects/iascsearch/iascs-asteroid-search/classify):
  blink a small sequence; inspect consistent motion; make a short decision.
- [DAD DR2](https://datalab.noirlab.edu/data/decam-asteroid-database):
  already-detected archival tracklets, measured positions, exposure metadata
  and MPC identifications. An unidentified DAD tracklet is not a new discovery.
- [NOIRLab SIA](https://datalab.noirlab.edu/docs/manual/UsingAstroDataLab/DataAccessInterfaces/SimpleImageAccessSIA/SimpleImageAccessSIA.html):
  calibrated individual-exposure cutouts. Stacked images are not substituted.
- [MPC observations](https://docs.minorplanetcenter.net/mpc-ops-docs/apis/get-obs/):
  potential independent validation and later orbit/precovery work.
- [Rubin DP2](https://dp2.lsst.io/): token authentication and release availability
  are separate checks. Credentials and restricted data remain private; a
  working catalog token does not establish access to every exposure image.

The product fits Exoplanet World's broader purpose of helping people inspect
astronomical evidence and contribute verifiable observations. The strongest
potential paper is a rigorously measured improvement in precovery or ambiguous
linkage, including calibrated uncertainties and reproducible controls. A new
tab, catalog rediscovery, or scaling the classical Gauss method alone is not
novel research. The first release builds the review and evidence infrastructure
needed to test that hypothesis.
