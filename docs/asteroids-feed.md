# Asteroid discovery feed

The tab uses one shared platform queue, selected from
ordinary public DECam exposure metadata in NOIRLab's archive. This replaces the
old default of one manually chosen six-arcminute field. These are archival images,
not necessarily recently taken or previously unexamined. Only a moving track with
complete, unmatched SkyBoT checks at every measured epoch enters review. Known,
ambiguous and unchecked tracks remain in evidence and human findings, outside the
unmatched-candidate queue.
Nothing is submitted automatically to MPC or AAVSO.

## Shared allocation and review

`shared.py` reserves each field for one account workspace for twenty minutes;
an open workspace renews the reservation every minute. An expired reservation
can be reassigned, and its old token cannot publish a result. The registry uses
an OS file lock and atomic records, including across separate API processes and
restarts. Existing completed evidence and attributed reviews are indexed without
deleting or rewriting the original account records. Scientific code changes
produce a new field identity, so obsolete computations are not silently reused.

Auto search first offers saved candidates needing review, then an available field
from the shared plan. Completed fields are not recomputed for another account.
Visual review can reopen these fields using cached display images. A
skipped preview is available to another account and is never a negative result.
Unavailable fields have a one-hour retry delay. Unattempted fields retain the
planner's scientific ordering; interrupted fields return behind fresh work.

Candidates with at least two common exposures and positions agreeing within one
arcsecond share one registry identity. This deduplicates overlapping cutouts;
it does not assert identity across separate nights without an orbit association.
Each candidate has two independent review slots. The second reviewer receives
the saved PNG frames and measurements, with no FITS download or detector run.
Saving a vote refills up to three saved candidates for automatic Next, without
starting another archive download or pixel analysis.
Previous decisions remain hidden until that reviewer votes. Each vote retains
its authenticated account, AAVSO observer code and revision history; the same
observer code cannot count twice. Agreement, disagreement and unsure outcomes
remain unconfirmed, are included in Export after review, and never trigger MPC
submission. Conflicts stop automatic review allocation pending further review.

Additional-night searches also have one renewable device reservation. Another
accepted reviewer reuses saved progress and results instead of starting a second
search. Local orbit fitting remains local. Shared source bytes are checksum
verified and hard-linked where possible, and thumbnails are retained separately
so removal of a personal workspace does not destroy shared scientific evidence.
The registry shares scientific contributions, not account credentials or other
private workspaces. Historical custom-field experiments remain separate from the
default platform survey.

## Selection and operation

`survey.py` inventories ordinary and broad-visible (VR) exposures independently,
requires at least four same-filter visits within two hours, and ranks repeated
pointings by opposition geometry and ecliptic latitude. It selects detector centers
from science-image footprints. No asteroid detection list supplies targets.
Independent inventory cursors prevent an older VR observation from skipping years
of ordinary exposures. A plan contains up to 72 fields.

**Load images** defaults to visual review. The allocator prefers retained public
fields that this observer has not viewed, then unprocessed archive fields. A
completed computer search is eligible for human inspection: its rejection gates
must not hide a possible human finding. Concurrent field reservations and Skip's
per-observer exclusions still apply. Cached metadata and checksum-verified public
source files are reused across accounts without sharing account data.

The viewer requests WCS-aligned 768-pixel grayscale thumbnails, three at a time.
The server renders and caches these presentation images from retained calibrated
pixels. No browser Python runtime, quality masks, source detector or catalog query
is needed to see and blink them. Cold external archive downloads can still delay
a field; cached-field latency is not a cold-download guarantee. Both field and
candidate viewers have **Fast** (180 ms) and **Slow** (650 ms) modes, pause, keyboard
stepping and inversion. Retained measured positions are shown even when catalog
identification is ambiguous, with that uncertainty explicitly labeled.

**Yes** or **Unsure** pauses the field and asks the observer to mark the object in
two frames. **Send for analysis** persists those marks, the decision and the
session's observer code before doing any computation. **My findings** links each
flag to its images and outcome, survives reloads, and preserves Undo history.
Historical fields remain flaggable after their allocation lease expires. A flag
with one matching retained track reuses its astrometry where possible; catalog
ambiguity remains ambiguity, never evidence of novelty. New human-guided
measurements run locally in a separate browser queue, while image browsing remains
available. The clicks seed measurements; they are not themselves astrometry.

The human-guided path uses the existing masks, registration and motion-consistency
gates, requires four measured exposures and signal-to-noise of at least seven,
and records failed exposures. Its aperture centroid and the existing 0.3-arcsecond
uncertainty floor need broader empirical calibration; a successful example is not
an accuracy/completeness benchmark. Inadequate signal or inconsistent motion leaves
a saved **Needs further review** flag, never a negative classification. The server
repeats catalog comparison and validates source, timestamps, bounds and images.
Unmatched accepted measurements can enter independent review and the local orbit
workflow; known, ambiguous and unchecked results stay explicitly distinct. A flag
does not complete the entire field, and nothing is automatically submitted to MPC.

**Skip** records a viewed field and returns it to the site-wide pool for another
account. It does not assert that the field contains no asteroid. The skipping
account will not receive that field again through allocation, but can reopen it
through History. All saved flags remain available.

**Auto search** is an explicit, initially disabled option for AFK contribution.
It retains the continuous local pipeline: empty results and new candidates both
advance, candidates remain saved, and review does not block subsequent fields.
This mode allocates unprocessed science fields rather than repeatedly inspecting
cached ones. Up to three independent reviews can be supplied alongside compute.
Stop, locking or closing the workspace ends the run. A visible running tab requests
a supported screen wake lock, but the device still must remain awake. Foreground
observations take priority. Actual errors and storage limits retain evidence and
stop with their real message. Failed catalog checks are never interpreted as blank
sky. Saved candidates remain visible after lease expiry; late shared reviews still
must claim an available independent-review slot.

The source loader pairs each standard numbered reduction with its exact detector
mask, supports CP's two-component version names (including V4.10), and keeps code-8
satellite pixels masked. Full-cutout metadata bounds prevent avoidable edge downloads;
exact WCS and mask coverage checks remain mandatory. The selected two-hour window
is saved with each field. Source URLs, original-byte checksums, selection receipts,
calibration exclusions, failed exposures and algorithm hashes remain exportable.

The server prepares archive metadata, compressed source bytes and cached display thumbnails, proxies public
catalog queries, validates result shape/source versions/times/bounds, and saves
evidence and reviews. It independently repeats the inexpensive catalog comparison;
it does not repeat source detection, scientific registration checks, motion linking or orbit fits. Display-only WCS resampling is separate from those checks.
Lazy source files retain individual checksummed receipts alongside the immutable
metadata packet. Older open tabs retain the complete-packet protocol.
Client measurements are explicitly marked as device-computed and not independently
replicated. They are not automatically eligible for scientific submission.

Only completed scientific analyses publish classification candidates. Field
previews appear earlier and never enter the candidate queue by themselves.
Their real image frames exist before candidates appear. For classification, the
browser preloads every candidate frame before autoplay and enables decisions, then
advances after a successful attributed save. Back and Undo preserve review history.
The page opens directly to image controls and selects the default survey queue.
A compact History control lists previous fields and attributed classifications.
Saved field images reopen without advancing the queue or running detection.
Missing display thumbnails can be rendered from retained or retrieved public sources. Classification history reopens the actual candidate
with its position circle enabled and supports revision and Undo. Circles mark
measured candidates; unanalysed field previews do not invent target positions.
The contention/history browser regression is
`scripts/test-asteroid-preview-busy-browser.py`, with isolated cached DECam data
prepared by `scripts/prepare-asteroid-preview-fixture.py` and the loopback fixture
worker. It holds both the observation busy signal and heavy-science lock while
checking first images, autoplay, read-only field replay, circles, attributed
classification revisions and Undo. Its classification control uses a known
object solely for UI testing; it is never added to the live discovery queue.
Saved search and coordinate controls are omitted from the main interface. Empty
searches have an action, not a 0/0 viewer.

FITS cutouts remain losslessly compressed and checksum verified; small PNGs serve
the UI. Restart checkpoints avoid downloading or counting a completed field twice.
The browser reuses the pinned NumPy/SciPy/Astropy runtime already shipped for
photometry. The Photutils-containing bundle is deferred until scientific analysis is requested and the device is available. Public source images use a checksum-verified device cache capped at 32 files /
160 MiB, so retries can reuse downloaded FITS. Input transfer is capped at 160 MiB per field;
a single computation runs at a time and yields to foreground observation work.
Manual and historical browsing request server-cached thumbnails without any
browser compute slot. Auto search retains a separate browser preview slot; its
full-resolution source pixels remain in that worker for detection. Automatic
detection waits for the heavy-science slot and yields to foreground observations.
Continuous processing does not wait for animation frames or visible image callbacks,
so viewing candidates or leaving the tab in the background does not gate the queue.
Closing the workspace releases those pixels.
Skip remains available while detection is queued or running, and is briefly disabled
while a completed result is being saved. History replay never starts detection.
The per-search 2 GiB server evidence limit and free-disk guard remain in force. Reaching
that limit stops ingestion without deleting evidence. This is a bounded archive
search, not an unlimited real-time survey. Rubin ingestion is not added by this
change.

## Yes and orbit estimates

An accepted unmatched measured track saves the authenticated account's AAVSO observer
code and requests adjacent-night pixel searches on that device. A human Yes flag
first needs usable astrometry and complete catalog checks. Archive retrieval remains on the server; each night's
image analysis runs locally. Missing coverage is recorded, never scored as a blank
negative field. Separate tracklet hypotheses are evaluated on the device using the
corrected Gauss solver. Four night groups, a unique successful association and a
withheld-night prediction check are required before displaying elements. See
[local orbit estimates](asteroids-orbits.md) for uncertainty, coverage and model
limits. AAVSO identification attributes the classification; it is not an MPC
observatory code or an automatic discovery credit.

## Validation

The release is checked with native archive/queue/science tests, JavaScript state
checks, actual browser-WASM parity against 16 frozen numerical controls, and
isolated browser tests for preview-before-analysis, deferred masks/catalogs,
Next accounting, cache reuse, real-pixel analysis, persistence, loading errors,
autoplay, Next, revisions, account attribution and narrow screens. UI fixtures are
explicit controls and are never uploaded as discoveries. The actual browser pixel
worker was replayed on five real DECam exposures: it matched the independent native
entry point's 53 moving-source detections and two tracklets, with a maximum
native/browser position difference below 0.001 arcseconds (the measured difference
was approximately 1.6e-12 arcseconds). These tracklets have ambiguous catalog
matches and remain excluded. The integration test disables the server detector
and verifies successful browser computation and result saving. This parity test
is numerical reproducibility, not an independent astrometric calibration.

The detector now uses a 5-sigma source threshold and minimum S/N 7, retaining the
same masking, registration, four-exposure, motion and catalog gates. The frozen
48-injection development experiment in [the sensitivity receipt](asteroids-feed-sensitivity.json)
uses real 2024 pixels, PSFs, photon noise, trailing, masked epochs and field exits.
It recovers **10/48** injections; no extra tracks appeared in those cases, and eight
timestamp-permutation controls produced zero tracks. This small experiment does
**not** establish survey-wide precision or completeness. Faint and fast objects
remain a substantial sensitivity limitation. Every miss is retained in the receipt;
no claimed 90% recall or 99% precision is warranted.

Primary mask reference: [Legacy Survey's DECam mask implementation](https://github.com/legacysurvey/legacypipe/blob/main/py/legacypipe/decam.py).
Archive context: [NOIRLab DECam Asteroid Database](https://datalab.noirlab.edu/data/decam-asteroid-database).
The latter's preselected detections were reported to MPC and are not the blind-feed
input. An unmatched archive track is an unconfirmed candidate, not proof of a new
object or a publishable discovery.


Continuous browser regression: `scripts/test-asteroid-continuous-browser.py`
processes two cached real DECam fields without Next, keeps a clearly marked
private candidate control open while the second field runs, and verifies zero
automatic votes, persisted results and Stop/wake-lock release. It uses the same
isolated fixture preparation as the contention/history regression. No test
classifications or candidate controls enter production data.

Human-review regression: `scripts/prepare-asteroid-human-fixture.py` and
`scripts/test-asteroid-human-browser.py` exercise the reported 2020-10-21 field
using an isolated copy of public DECam evidence. They check image-only startup,
blink speeds, marking an expired field, observer attribution, saved-astrometry
reuse, reload/Undo, and real browser-guided astrometry while images remain usable.
All account APIs are intercepted even when validating the production frontend.
The production user's classifications are never changed by these tests.
