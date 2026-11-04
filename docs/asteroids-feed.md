# Asteroid discovery feed

The tab uses one shared platform queue, selected from
ordinary public DECam exposure metadata in NOIRLab's archive. This replaces the
old default of one manually chosen six-arcminute field. These are archival images,
not necessarily recently taken or previously unexamined. Only a moving track with
complete, unmatched SkyBoT checks at every measured epoch enters review. SkyBoT can
quote orbit uncertainties far larger than current orbits support, so a human-flagged
or automatic track it leaves ambiguous only through uncertain orbits is rechecked in the background
against JPL: Horizons gives each named orbit's current position and 3-sigma uncertainty
at the first and last exposures, and SB Identification lists known objects within 72″.
SkyBoT's cone can also omit an object JPL lists: any object listed within 30″ gets
its own Horizons check, and a current orbit on the track identifies it. When every
named orbit is ruled out or lost (3-sigma over 1°) and none lies within 30″, the
track is unmatched and enters review. Known, ambiguous and unchecked tracks remain
in evidence and human findings, outside the unmatched-candidate queue.
Nothing is submitted automatically to MPC or AAVSO.

## Shared allocation and review

`shared.py` reserves each field for one account workspace for twenty minutes;
an open workspace renews the reservation every minute. An expired reservation
can be reassigned, and its old token cannot publish a result. The registry uses
an OS file lock and atomic records, including across separate API processes and
restarts. Existing completed evidence and attributed reviews are indexed without
deleting or rewriting the original account records. Scientific code changes
produce a new field identity, so obsolete computations are not silently reused.

Loading fields, starting Rubin or ZTF runs and saving flags or ZTF measurements all
require the account's saved measurer name (initials and surname, e.g. A. B. Smith, with consent, as in
Reports); the Search view asks for it first, and the worker refuses without it.

Load images offers an available field from the shared plan. Visual review can
reopen previously processed fields using cached display images. A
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
must not hide a possible human finding. Concurrent field reservations and Next field's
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

**Mark an object** (**Mark another object** once a suggestion or flag exists) pauses
the field and asks the observer to mark the object in two frames. It saves as Yes;
Results can remove it. **Send for analysis** persists those marks, the decision and the
session's observer code before doing any computation. **Objects** lists every flagged asteroid across runs and reviewers, merging
known asteroids by catalog identity, and links each measurement to its run. An object's page
blinks the frames of its run with a circle at the measured position, or at the reviewer's
marks interpolated in time, before its measurement table.
Flags survive reloads and preserve Undo history.
Historical fields remain flaggable after their allocation lease expires. Each new flag receives fresh measurements; catalog ambiguity remains ambiguity,
never evidence of novelty. New human-guided
measurements run locally in a separate browser queue, while image browsing remains
available. The clicks seed measurements; they are not themselves astrometry.

The human-guided path uses the existing masks, registration and motion-consistency
gates. Each frame is recentred on the brightest source within one FWHM of the
interpolated track, because preview clicks are only good to about an arcsecond,
then measured with the aperture centroid. It requires four measured exposures and
a per-frame signal-to-noise of at least five (blind detection keeps seven; a
straight track across four or more frames is the stronger test), and records
which check each failed exposure did not pass. Its aperture centroid and the existing 0.3-arcsecond
uncertainty floor need broader empirical calibration; a successful example is not
an accuracy/completeness benchmark. Inadequate signal or inconsistent motion leaves
a saved **Needs further review** flag, never a negative classification. The server
repeats catalog comparison and validates source, timestamps, bounds and images.
Unmatched accepted measurements can enter independent review and the local orbit
workflow; known, ambiguous and unchecked results stay explicitly distinct. A flag
does not complete the entire field, and nothing is automatically submitted to MPC.

**Next field** records a viewed field and returns it to the site-wide pool for another
account. It does not assert that the field contains no asteroid. The skipping
account will not receive that field again through allocation, but can reopen it
through Previous runs. All saved flags remain available.

After all images paint, a preliminary motion check runs on the device. It uses the
existing masks, registration checks and motion linker, without catalog requests.
Suggestions are dashed circles, not saved classifications or discoveries. Selecting
one prefills two marked positions for human inspection; the observer still explicitly
sends the object for analysis. An empty or failed check leaves the current field open.
When blinking by hand, only an explicit **Next field** action advances; no result or error starts another field automatically.
Preliminary outputs have a separate packet/version-checked store and do not mark
survey work complete, populate discovery candidates, cast votes or start orbit fits.
Manual workspaces still cannot submit whole-field results; only automatic search (below) can.

A field can contain several moving objects. Each Yes/Unsure report has its own
two marked positions, persistent ID, attribution and measurement result. Saving
one keeps the field open. Mark the next object and repeat, then choose **Next
field** when finished. This releases the field for another observer without
claiming that all objects were found. Saved marks remain visible on replay.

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
**Previous runs** is a searchable table with My runs / All runs and sortable
observation date, update time and moving-object count (objects any reviewer marked
Yes, each counted once). Only fields with an
active, explicit Yes / No / Unsure decision appear. Loading, visiting, skipping
or automatically checking a field does not add it to history. Undoing the last
decision removes it from history without deleting its retained images or evidence.
My runs means classified by this observer, not merely visited. Each sequence has a stable
`/asteroids/runs/<run-id>` URL derived from its public image identity, independent
of scientific-code revisions or account IDs. Reload, bookmarks and browser Back
reopen the same sequence. **View results** links directly to the selected object's
analysis using `?view=results&object=<finding-id>`; reload preserves both selections.
Opening results selects the exact personal packet carrying that finding, even if
the same public field was loaded in several workspaces. Remove result
preserves authenticated attribution and revision history.

All runs retains checksum-verified public DECam sources separately from account
workspaces, using hard links where possible. Opening another observer's run creates
an idempotent private replay packet without consuming a survey allocation or copying
their votes, flags or observer identity. Shared images survive removal of the original
personal workspace. The run list contains no other observer's account identifiers,
private job IDs or classifications. Existing independent-review rules still apply to
accepted unmatched measured candidates.
Saved search and coordinate controls are omitted from the main interface. Empty
searches have an action, not a 0/0 viewer.

FITS cutouts remain losslessly compressed and checksum verified. The field viewer
is the exoplanet frame viewer itself: size and cursor readout, the Auto, Full range,
Manual, Scale, Invert and zoom bar, the frame, playback and the histogram, with the
asteroid markers drawn over the image. Space plays or pauses the blink and the
arrow keys browse frames; frames are excluded from the list, not by keyboard. Each frame arrives as gzipped 16-bit steps
over its finite range (0.4 counts per step on the reported field, well below sky
noise). Auto uses each frame's own 5th–99.7th percentiles; Full range and the
histogram span the whole field so they hold still while frames blink; Manual
applies one setting to every frame. Restart checkpoints avoid downloading or counting a completed field twice.
The browser reuses the pinned NumPy/SciPy/Astropy runtime already shipped for
photometry. The Photutils-containing bundle is deferred until scientific analysis is requested and the device is available. Public source images use a checksum-verified device cache capped at 32 files /
160 MiB, so retries can reuse downloaded FITS. Input transfer is capped at 160 MiB per field;
a single computation runs at a time and yields to foreground observation work.
Image browsing requests server-cached thumbnails without a browser compute slot.
Human-guided measurement and explicit follow-up use the heavy-science slot and
yield to foreground observations. The preliminary check starts after image display; guided measurements start only
after a saved human flag.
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


Human-review regression: `scripts/prepare-asteroid-human-fixture.py` and
`scripts/test-asteroid-human-browser.py` exercise the reported 2020-10-21 field
using an isolated copy of public DECam evidence. They check image-only startup,
blink speeds, marking an expired field, observer attribution, saved-astrometry
fresh measurements, multiple objects in one field, reload/Undo, and real browser-guided astrometry while images remain usable.
All account APIs are intercepted even when validating the production frontend.
The production user's classifications are never changed by these tests.


The run page separates Review, Frames, Results and Sources. Loading, searching
and analysis progress use the same progress card as reductions: the full card
while nothing else is on the page, a compact one beside other content. Asteroid
work never registers a picture-in-picture activity. Frame counts reflect decoded previews. Measurement progress counts only
completed exposures; unknown-duration stages remain indeterminate.

Results show the selected object's full measured positions, residual, motion rate,
span, catalog evidence and CSV/JSON downloads. Sending a marked object keeps Review
open for the next one; its object tab shows pending until analysis finishes. Unfinished measurements offer Analyze on this device;
Objects links straight to each measurement's run. Opening Results or Sources does
not start a preliminary motion scan. Every measured position is projected through
the same north-up TAN WCS as the full-field previews. Seed clicks remain
separate from measured positions; a partial measurement never invents extra circles.
Sources lists each original public archive image and mask with exposure time and
filter; the current image also links directly to its source FITS.

Frame selection uses the same include/exclude list as reductions, with at least four
included exposures. Exclusions belong to an individual observer's object analysis.
Applying a changed selection archives the previous result, revokes that observer's
old vote, removes the superseded track from their active aggregate and computes
fresh measurements in the browser. An analysis revision rejects late submissions
from older selections. Excluded frames cannot occur in accepted astrometry. Other
reviewers and source images are unchanged. Restoring frames and reanalyzing is
supported. Reductions and asteroid viewers both use Normal / Fast speed buttons; asteroid
blinking defaults to Normal (180 ms per frame); Fast is 80 ms.

## Automatic search

**Search automatically** (Search tab) and **Start asteroid search** (helper,
Asteroids section) search public DECam fields with no clicks per field. Each
contributor — one per browser profile, one per helper worker slot — repeats:

1. Lease the next field from the same site-wide plan human blinking uses. The
   server checks the exposures and builds the packet; the lease lasts 20 minutes
   and is renewed every minute while the field is being worked on.
2. Download every image and quality mask through the server, verifying each
   against its archive receipt.
3. Run the unchanged pixel pipeline on the device (`browser_pixels` → `pixels.run`,
   Pyodide in the browser, an isolated child process in the helper).
4. Fetch SkyBoT known-object checks only if moving tracklets were found.
5. Upload measurements, frames and timing. The server repeats source, timestamp,
   bounds, image and catalog validation exactly as for device follow-up, then
   records the field complete.

Unmatched tracks enter **Confirm a candidate** with both review slots open: an
automatic search is never counted as a human review, and nothing is submitted to
MPC. Known, ambiguous and unchecked tracks stay distinct. A track SkyBoT leaves
ambiguous gets the same background JPL recheck as a manual flag. If JPL clears
it, it enters review; if JPL identifies it, the field's counts and stored inputs
follow the new label. SkyBoT sometimes lists one asteroid under its number at
some exposures and under its designation at others. Those rows count as one
object.

A field whose pixels fail a pipeline check (registration, masks, unreadable FITS)
is offered to someone else after 24 hours, and retired once two separate
contributors reproduce it. Download, memory, upload and other transient failures
retry after one hour and never retire a field. **Stop** returns the current field
immediately without penalty. Observation reductions take priority: the browser
returns its field; the helper suspends its child for up to 15 minutes, keeping
the lease, then returns it. A science update stops outdated contributors until
the page is reloaded or the helper is replaced.

Automatic workspaces are internal and do not appear in Runs. Their measurements,
receipts and logs are kept. Source FITS bytes are kept only for fields with a
track that is not a secure catalog match; for known-only or empty fields, inputs
are released after the result is saved, while receipts let anyone re-fetch the
public originals. Each contributor's workspace rotates at 1.5 GiB. Automatic
search pauses when its data reaches `EXOPLANET_WORLD_ASTEROID_AUTONOMOUS_BYTES`
(default 20 GiB) or the disk has less than 4 GiB free.

See [asteroid-autonomy-benchmark.md](asteroid-autonomy-benchmark.md) for native
versus browser timing on the same fields.

## Reports and MPC readiness

The **Reports** view derives, for every measured object, what a Minor Planet
Center submission would still need: two independent Yes measurements, the
reference catalogs and magnitude from the image headers, an MPC lookup showing
that W84 has not already reported the same exposures (`data.minorplanetcenter.net/api/get-obs`,
matched within 90 s), the measurer's name with recorded consent, and an
administrator's approval. Administrators are the account ids listed in
`EXOPLANET_WORLD_ASTEROID_ADMINS` (comma-separated) in the worker environment;
without it the view is read-only. An administrator groups ready objects into a
batch, names the original observers, downloads ADES XML (`ades.py`: W84, CCD,
Gaia2, PS1_DR1, VR) and submits it outside the site, then records the MPC
Submission-ID and outcome. Nothing is submitted automatically, and archival
DECam measurements go through the MPC's archival-observation committee first.

## Rubin tiles (private)

Accounts listed in `EXOPLANET_WORLD_RUBIN_ACCOUNTS`, when the worker has an
`RSP_TOKEN`, see a **Rubin tile** task. `rubin_search.py` reads Data Preview
visits through the Rubin Science Platform TAP service, keeps pointings revisited
at least four times within two hours within 15° of the ecliptic, and splits each
into 0.3°-radius tiles. A tile job pulls `DiaSource` rows for those visits,
drops everything Rubin already linked to a known object (`ssObjectId`) or rated
below reliability 0.5 or S/N 5, converts TAI to UTC, links the rest with the
same linker as DECam, and checks SkyBoT from station X05. Candidate images are
visit-image cutouts through datalink, which need a token with `read:image`;
with `read:tap` alone the search runs but images report as unavailable. Rubin
jobs stay in the account that created them and never enter the shared queue.

### Where tile decisions go

A Yes, No or Unsure on a tile track is saved in that tile job's reviews under
the account that made it. Since 3 November 2026 those decisions also appear
under Objects (source Rubin, station X05) and in the Reports readiness table,
and an Objects measurement links back to the tile's review. Rubin tracks are
not run through the DECam adjacent-night search or the local orbit fit: the
positions are Rubin catalog values from a different site, and the fit only
carries the W84 observer position.

Tile frames, like DECam candidate frames, are kept as 16-bit display steps
beside the PNGs and drawn in the browser through the same frame viewer as a
blinked field. Each frame's own sky level (a median after clipping stars) is
subtracted first, so twilight, moonlight or a filter change does not wash out
early frames and black out later ones; the stretch itself stays common to the
sequence, so noise is never scaled up to look like a detection. A sequence
rendered before this is rendered again once; if that fails, the earlier
render stays.

Readiness lists Rubin entries as "Rubin reports X05 itself" and keeps them out
of batches. The Rubin data policy (RDO-013) treats the observatory's own
Solar System astrometry as reported to the MPC and public, and small derived
products such as the positions of one object as shareable, so the policy is
not the obstacle. The reasons are practical: the positions are Rubin's own
pipeline measurements under Rubin's station code, and Rubin has said it will
submit unlinked tracklets of three or more detections itself. Coordinate with
the Rubin Solar System team before sending any X05 positions.

## Known asteroids predicted in a field

`targets.py` re-reads the SkyBoT response the catalog check cached at the
field's middle exposure and lists every known asteroid predicted inside the
6′ field with its magnitude, quoted position uncertainty and motion, carrying
each prediction linearly across the exposures. Review draws these as dashed
circles sized by the uncertainty and lists them with a **Mark** button; the
ones whose orbit is poorly known (5″–600″) come first as worth measuring. A
flag made from a prediction records `target`, and identification then accepts
the targeted object inside its own uncertainty when nothing closer competes,
labelled provisional until the MPC fits the orbit. Independently, a prediction
within 0.5″ at every exposure is accepted whatever uncertainty SkyBoT quotes,
since only an orbit built from those observations can agree that closely.

## ZTF precovery (Check a known asteroid)

`ztf.py` asks JPL Horizons for a daily ephemeris from Palomar (I41) since ZTF
began, keeps the nights when the object was brighter than magnitude 21, searches
IRSA's public ZTF science images over each bright stretch, and keeps the images
whose quadrant footprint holds the exact Horizons prediction at the exposure
time (at most 40). Science and mask cutouts around the prediction are cached
with receipts and shown north-up with a circle of the 3-sigma uncertainty. A
reviewer clicks the object in each image; `ztf_review.py` measures it on the
server with the same centroid code as DECam flags, carrying ZTF's zero point.
Two or more measurements become a finding identified through SkyBoT at Palomar
with the typed designation as the target, listed under Objects and Reports
with station I41; ADES files carry one obsBlock per station. ZTF's public
survey rarely revisits a field four times in a night, which is why it serves
precovery rather than blind blinking.
