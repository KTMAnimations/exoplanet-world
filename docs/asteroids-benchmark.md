# Asteroids: image search and accuracy evidence

## Independent image search, 28 October 2026

The Asteroids tab now has **Search images** and **Previously detected objects**.
Search images takes a UTC date and ICRS coordinates, requests a six-arcminute
field from public NOIRLab DECam calibrated single exposures, and measures its
own sources. It never uses DAD detections, object names or tracklet positions as
detector inputs. A public archival image is neither guaranteed unexamined nor
guaranteed to contain an undiscovered object. Rubin ingestion is not enabled by
this change.

The worker selects at most eight same-filter exposures within two hours. It
checks native FITS UTC timestamps, exposure lengths, instrument, WCS, detector
coverage, pipeline versions and quality masks. CP difference-detection flags
are retained because they can flag real moving sources; bad pixels, cosmic
rays, saturation and bleed flags remain excluded. Older mask cutouts can have
one extra pixel: cropping is allowed only after checking identical native
pixel grids, without interpolating flag values. Incomplete field coverage is
rejected and recorded, rather than reported as an empty sky.

Photutils detects PSF-like sources in locally estimated background noise.
The initial threshold is seven sky-noise sigma with aperture SNR at least ten.
Static-star registration must pass before stationary-source rejection and
blind association. Candidates need four measurements, 5–120 minutes, at least
3 arcseconds displacement, 2–150 arcseconds/hour, residuals below 0.8 arcseconds
and a withheld-last-position error below 1.2 arcseconds. Ambiguous associations
are withheld. This prioritizes purity at the cost of faint, trailed and blended
source recovery. It is not an orbit fit.

After association, SkyBoT checks every measured epoch from observatory W84,
including objects with large positional uncertainties. Outcomes distinguish
consistent known matches, possible known objects, completed checks with no
match, and incomplete checks. **No match is not proof of discovery.** Catalog
coverage, large uncertainties and later identifications still require review.
New candidates already have locally rendered image sequences before becoming
ready, so moving to the next result does not require another archive request.

Export includes native-pixel centroids, ICRS coordinates, UTC midpoints, SNR,
the assumed 0.3-arcsecond astrometric floor, original image/mask URLs and hashes,
selection and failure accounting, code/dependency versions, and known-object
query receipts. The uncertainty floor has not been empirically calibrated.
The measurements can feed subsequent orbit work; no Gauss solution, multi-night
linkage, discovery designation or MPC submission is produced here.

### Pixel pilot results and limits

The development reference recovered a real asteroid in five independently
measured images, with a 0.028-arcsecond motion-fit RMS. This is a development
check, not held-out accuracy.

The first frozen pilot rejected both selected fields at the strict mask-size
check: **0/3 known-object recoveries**. That result and its exact source code are
preserved in [the v1 receipt](asteroids-pixel-pilot-v1.json),
[plan](asteroids-pixel-pilot-plan.json), and
[implementation snapshot](asteroids-pixel-pilot-v1-code.json). Correcting the
native-grid mask extent handling did not relax detection or association gates.

The second pilot used two different nights: **1/2 known objects recovered**,
one accepted track, no unresolved extra tracks. One entire field crossed a
detector edge and was rejected; its known object remains a miss in the total.
The recovered object's 95th-percentile positional residual against DAD was
0.062 arcseconds. These are targeted recovery fields selected using catalog
labels for evaluation, not a random sky sample. See the
[v2 plan](asteroids-pixel-pilot-v2-plan.json) and
[full receipt](asteroids-pixel-pilot-v2.json).

Six of sixteen synthetic brightness/speed scenarios recovered their planted
source; nine static/noise, cosmic-ray and masked-source controls returned zero
false tracks. A separate injection experiment adds trailed PSFs with photon
noise to real native exposures. Its original single position was blended with
a real star, and all twelve planted paths were withheld; those misses remain
in [the first real-image receipt](asteroids-pixel-real-injections-v1.json), with
[its implementation](asteroids-pixel-real-injections-v1-code.json). The follow-up
uses a fixed four-position grid with unchanged detector/linker thresholds;
every scenario and failure is in [the grid receipt](asteroids-pixel-real-injections-v2.json).
The grid recovered **25/48** injections: 0/16 at peak 5σ, 12/16 at 10σ and
13/16 at 20σ. There were zero unexplained extra tracks and zero false tracks
in two timestamp-permutation controls. The largest per-scenario 95th-percentile
centroid residual among recovered injections was 0.126 arcseconds. Misses at
the brighter levels show that blending, cadence and the conservative stationary
and ambiguity gates still reduce recall; they are not removed from the totals.
These sensitivity experiments are development evidence, not independent trials
or population precision estimates. The earlier 99% precision/90% recall targets
have **not** been established for pixel discovery.

Reproduce the current frozen pilot and real-image injection experiment:

```sh
python scripts/benchmark-asteroid-pixels.py --plan docs/asteroids-pixel-pilot-v2-plan.json --work runtime/asteroids-pixel-pilot-v2 --output runtime/pixel-pilot-replay.json
python scripts/benchmark-asteroid-pixel-injections.py --output runtime/pixel-injections-replay.json
python -m pytest services/worker/tests/test_asteroids.py services/worker/tests/test_asteroid_images.py services/worker/tests/test_asteroid_pixels.py -q
```

The loading regression was a SIA lookup that omitted available detectors and
cached the miss. Image review now uses exposure IDs plus detector footprints,
invalidates those old failures, and preloads the next object. The provider also
requires literal commas in its cutout coordinates. A byte cap replaces the old
20-object limit; saved evidence is retained. Browser tests advance through three
real archive objects and create an independent pixel search, including mobile,
autoplay, complete-frame loading, persisted search/review state and exports.

Primary references: [NOIRLab single-exposure access](https://datalab.noirlab.edu/docs/manual/UsingAstroDataLab/DataAccessInterfaces/SimpleImageAccessSIA/SimpleImageAccessSIA.html),
[CP mask definitions from the pipeline team](https://www.rubin.community/t/decam-data-quality-masks/133),
[Photutils detection](https://photutils.readthedocs.io/en/stable/user_guide/detection.html),
and [SkyBoT's epoch and observer API](https://ssp.imcce.fr/webservices/skybot/api/conesearch/).

## Historical catalog-association release

The first release is a private archival moving-object review workspace: load a
DECam sequence, associate its measured detections without catalog identities,
blink the original image cutouts, save a review, and export the evidence.
It deliberately makes no automatic discovery or orbit claims. A short linear
track on the sky is not an orbit. Gauss, multi-night linkage and precovery need
their own validation before becoming research outputs.

### Catalog-association result, 28 October 2026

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
