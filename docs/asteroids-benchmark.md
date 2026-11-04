# Asteroids: image search and accuracy evidence

## Independent image search, 28 October 2026

The Asteroids tab offers **Search images**. Previously detected catalog objects
are excluded from review; one real known-object animation is available as a guide.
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

Reproduce the pilot and real-image injection experiment (use the frozen revision
`a0c610d` for the exact v2 source hashes; later lossless storage adapters change
file hashes without changing scientific thresholds):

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


## Review, storage and future reporting, 28 October 2026

The review queue contains image-search tracks whose known-object checks finished
with `unmatched` status. Known, ambiguous and unchecked tracks remain in private
scientific exports, but cannot be mistaken for unmatched review candidates.
Legacy DAD jobs are hidden from the search selector; their evidence is retained.
A single five-exposure teaching animation uses known asteroid (134710), packed
ID D4710, observed by DECam on 2016-05-04. Its public provenance is in
`public/asteroids/guide-source.json`; its circle is a position annotation.

Keep, Artifact and Unsure advance only after a successful save. Previous returns
to the same stable sequence, allowing a different decision or Undo. Each new
saved decision records the authenticated account ID, its AAVSO observer code,
and UTC timestamp. Identity is supplied by the server session; client-supplied
identity cannot override it. Revisions preserve previous decisions in the
private export, including the original timestamp and code. Historical labels
without recorded codes stay unattributed. Duplicate retries do not duplicate
an identical decision. No decision submits to AAVSO or MPC.

The two production searches originally used 98,150,665 bytes: 94,913,280 bytes
of uncompressed calibrated FITS science/mask data, 1,918,420 bytes of rendered
PNGs, and 1,318,965 bytes of metadata/results. Those are small field cutouts,
not full DECam exposures. The ten FITS files in the pixel search occupy
75,277,440 bytes; lossless gzip stores the exact original bytes in 30,473,789
bytes, a 59.5% reduction. Scientific pixels, masks, headers and original SHA-256
receipts are unchanged. New downloads use this representation immediately;
existing searches compact one file per idle tick, giving observing work
priority. Every compressed file is read back and verified before its identical
loose copy is removed. Existing results, image previews and reviews are retained.
Identical saved search requests already reuse the existing job. Compression
does not imply that all searches have the same storage size or candidate yield.

### SSP material and Gauss assessment

The open SSP Astro GCSU course's MPC template uses MPC1992 80-column observation
records and `COD`, `CON`, `OBS`, `MEA`, `TEL`, `NET`, `BND`, `NUM` and `ACK` headers.
Its observatory code 719 is specific to that teaching setup; it must not replace
DECam's W84. The course cookbook and publication notes were also read: their fixed-width
MPC1992 examples are useful, but their 2020 submission instructions should not
replace current MPC requirements. The notes distinguish publication of vetted
observations in MPC/MPS from a refereed journal manuscript. No course contact
details or student files are copied into this repository.

The local `SSP-Gauss-Pipeline/code/odlib_vaid_final.py` was inspected and its final
Gauss functions evaluated on the two supplied reference cases, without changing
the originals. Importing the whole file directly executes earlier exercise I/O;
the assessment isolated the final function block and its constants/imports.
Both cases converged, but their position discrepancies against the supplied
JPL-labelled reference vectors were 0.01781 AU (2002 QF15, 16-day arc) and
0.008384 AU (2003 UD8, 20-day arc). These are developer fixtures, not a new
independent ephemeris validation. The final function rotates position into the
ecliptic frame but leaves velocity equatorial. Rotating velocity consistently
reduces the discrepancies from 0.002017/0.003455 to 0.0001701/0.00004715 AU/day,
but does not establish orbit accuracy. The final function does not apply
light-time correction despite defining the speed of light, and reaching its
iteration cap does not report failure. The group `odlib/odlib.py` version rotates
both state vectors, but its iterative loop is unbounded and also needs auditing.
The group OD5 driver initially failed at a hard-coded `os.chdir("...")`.
An isolated test override of file loading (no algorithm changes) let the supplied
11-day 2009 KD5 example run: semimajor-axis error 0.0166%, eccentricity error
0.0907%, inclination error 0.1076% against its supplied references. These are
training-fixture comparisons, not withheld-night predictions. The group version
is the more promising starting point. The 100,000-run Monte Carlo driver was
not executed or installed in production.

This is useful starting material for a bounded, tested multi-night initial
orbit solver. Our current same-night sequence does not provide the multi-night
geometry used by those fixtures. Before integration: normalize coordinate and
time conventions and observer positions, implement explicit failure and root
selection handling, fit all validated measurements with uncertainty weighting,
and predict completely withheld nights against an independent trusted solver.
Gauss convergence alone must never certify a discovery.

### MPC pathway and credit

[MPC reporting guidance](https://docs.minorplanetcenter.net/mpc-ops-docs/astrometry/reporting-observations/)
prefers ADES, accepts legacy MPC1992, and requires final astrometry rather than
preliminary positions. A later submission stage must validate timing, absolute
astrometry, uncertainties and duplicate observations; recheck known objects;
verify archival reporting/program arrangements; and assemble a reviewed batch.
Keeping known objects in the backend is useful for astrometric quality controls.
No orbit estimate from this application is required to format measured positions.

[Observational details](https://docs.minorplanetcenter.net/mpc-ops-docs/observations/observational-details/)
separate telescope observers, astrometric measurers and submitter/contact details.
A reviewer's AAVSO code is an internal attribution key, not an MPC observatory
or program code. Before external reporting, map verified contributors to their
names and actual roles with their consent. A visual vote alone does not establish
that person as the telescope observer or guarantee MPC discovery credit. Review
provenance supports acknowledgements and, where appropriate, measurer credit;
publication authorship must reflect the actual scientific contribution.

## Automatic archive feed revision

The `decam-pixels-v2` detector, archive compatibility fixes and bounded multi-field
feed are described in [asteroids-feed.md](asteroids-feed.md). The separate
[48-injection sensitivity receipt](asteroids-feed-sensitivity.json) records its
misses and limited controls; historical benchmark receipts from earlier versions
are not retroactively relabelled as validation of this release.

## Detector v3: slow movers and a lower peak threshold, 3 November 2026

`decam-pixels-v3` changes two things in `pixels.py`. The stationary-source
filter now treats a detection as a star only when sources sit within 0.8″ of it
in at least three exposures that together span at least 75% of the night's
sequence. The previous rule counted epochs alone, so an asteroid moving less
than about 19″/hour matched itself in neighbouring 2.5-minute frames and was
deleted as stationary, leaving at most its first and last detections. On a real
field (2020-10-21, 353.36°, −3.27°) 2012 CH26 at V 21.0 was detected in all
eight frames at S/N 42–54 and still produced no track for this reason; with v3
it links. The DAOStarFinder peak threshold drops from 5 to 4 sky sigma; the
aperture S/N floor of 7 is unchanged.

`scripts/benchmark-asteroid-pixel-injections.py --version 3` freezes the v3
code (`docs/asteroids-pixel-pilot-v3-plan.json`) and extends the October plan
with 15 and 20″/hour and a 4-sigma peak: 96 injections into the same real
DECam exposures, four positions each (`docs/asteroids-pixel-real-injections-v3.json`).
Results, recovered of injected:

| peak σ | 10″/h | 15″/h | 20″/h | 35″/h | 80″/h | 140″/h |
|---|---|---|---|---|---|---|
| 4 | 1/4 | 3/4 | 1/4 | 2/4 | 2/4 | 0/4 |
| 5 | 2/4 | 4/4 | 3/4 | 1/4 | 3/4 | 0/4 |
| 10 | 4/4 | 4/4 | 4/4 | 4/4 | 3/4 | 3/4 |
| 20 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |

On the October grid (5, 10, 20 σ at 10, 35, 80, 140″/hour) recovery rises from
25/48 to 36/48; the 5-sigma row goes from 0/16 to 6/16 and 10″/hour at 20 sigma
from 1/4 to 4/4. Purity is unchanged: no extra tracks in any case and no false
tracks in either shuffled-timestamp control. Astrometric p95 error grows from
0.13″ to 0.27″ because fainter detections now enter tracks; it stays under the
0.3″ uncertainty floor. Objects detected in fewer than four frames still do not
link: 2006 DH137 at V 22.7 reaches S/N 8–9.5 in three of eight frames and
remains a case for the predicted-position **Mark** flow.

Because `pixels.py` is hash-versioned, this release re-keys every DECam field
identity: earlier completed analyses are not reused, saved motion suggestions
are recomputed, and open review tabs must reload before loading a field.

## Detector v4: fixed sources, split peaks and dominant tracks, 4 November 2026

`scripts/audit-asteroid-recovery.py` runs the automatic-search pipeline on real
fields from the shared plan. It checks every SkyBoT object predicted on the
image: recovered, too faint (fewer than four clean exposures at the 7σ floor),
blended with a star, off the usable image, or missed, with the stage that lost
it. It also rechecks every other track with JPL. The audit covers 36 fields:
24 from the newest plan page (2020-10-21/22) and 12 spread across an older page
(2020-10-17/18). Results are in
[asteroid-recovery-audit.json](asteroid-recovery-audit.json). This is
development evidence from two nights in one sky region, not survey-wide
completeness.

On v3 it found three defects, all fixed in `decam-pixels-v4`:

- **Close pairs of fixed sources became tracks.** A star pair 2.6″ apart was
  detected one component at a time, so neither passed the stationary filter, and
  the linker joined them at 14.6″/hour. Each track point is now measured in every
  exposure where the track is at least 2 FWHM away. If the median flux there is at
  least 0.8× the point's own at S/N ≥ 5, the point is a fixed source: it is dropped
  and the field relinked once. The median matters: another object crossing the
  position in some exposures is not fixed.
- **One source detected twice broke its track.** DAOStarFinder split 2013 AK142
  into two peaks 0.26″ apart in one exposure. The linker abandons a track at a
  blended next sighting, so only conflicting six-point subsets remained, and all
  were withheld. Detections within 0.5 FWHM in one exposure now merge, keeping the
  higher S/N.
- **A short chance alignment hid a bright asteroid.** (16765) Patrickmartin
  (V 17.7, S/N ~500) formed a clean eight-point track (RMS 0.012″). Three of its
  points also fit a 0.49″-RMS four-point line, and the conflict rule withheld
  both. A track with at least two more sightings than every rival and a fit no
  worse (within 0.05″) now keeps its sightings. Rivals closer in length still
  withhold each other.

| Same 36 fields | v3 | v4 |
|---|---|---|
| Known objects recovered / detectable | 36 / 40 | **41 / 42** |
| Missed in linking | 2 | 0 |
| Missed in detection | 2 | 1 |
| Too faint / blended with a star / off image | 2 / 3 / 3 | 2 / 3 / 2 |
| 95th-percentile offset from SkyBoT, recovered | 0.26″ | 0.27″ |
| Tracks matching no SkyBoT object | 8 | 8 |
| — fixed-source artifact | 1 | 0 |

The remaining miss, 2013 GG76 (V 22.3), peaks at 2.6–4.7σ in the frames where it
was not detected. That is the threshold, not a logic failure.

v4 leaves 8 tracks unexplained by SkyBoT. JPL clears 6 as unmatched: each shows
a point source at every marked position, with 5–6 sightings at S/N 9–14 and fit
RMS ≤ 0.1″. These are review candidates, not confirmed discoveries. The other 2
stay ambiguous because short-arc orbits (2022 GM2, 2025 NW135) still reach them
within JPL's current 3σ uncertainty. One more v3 track is 2020 RT111, which
SkyBoT omitted. JPL listed it 0.43″ away, but its orbit was never tested, so the
track stayed ambiguous. The recheck now tests every object JPL lists within 30″:
2020 RT111 matches within 0.63″. SkyBoT also lists 2006 BJ199 under its number at
some exposures and its designation at others. Those rows now count as one object
rather than two close rivals.

The v4 injection plan
(`--version 4`, [plan](asteroids-pixel-pilot-v4-plan.json),
[receipt](asteroids-pixel-real-injections-v4.json)) repeats the v3 grid:
**68/96 recovered, the same as v3**, with no extra tracks, no false tracks in
either timestamp control, and the same 0.27″ worst p95 error. During
development, a single-exposure version of the fixed-source test lost one 4σ
injection. Another object crossed its position in two exposures. The median over
all far exposures fixed that.

`pixels.py` and `linker.py` are hash-versioned, so this release re-keys DECam
field identities as v3 did. Completed v3 fields are searched again, and
existing review candidates are unaffected.
