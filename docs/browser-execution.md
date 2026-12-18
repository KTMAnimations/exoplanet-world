# Run EXOTIC in the browser

**Local** is the default on New reduction for comparison-star analysis
and EXOTIC. Sign in and choose a ZIP or existing EXOTIC report; the website saves
the original file in browser storage and opens the review at the same
`/observations/<id>` link. Python,
Node and the desktop helper are not required.

The **Local / Server** choice stays visible throughout the observation.
Switch between steps whenever no transfer, solve, analysis, save, submission or
reduction is running. The choice applies to the next computation at the same
`/observations/<id>` link. Frame exclusions, the active frame/list, reference
frame, target, comparison stars, settings and completed plate solutions follow
the observation. A completed result remains available when changing the choice.
Background frame preparation does not lock the choice.

Choosing **Server** for a browser-only upload explicitly transfers the original
file, verifies its size and SHA-256, and inspects it under the existing ID before
restoring exclusions and solved WCS. Existing server inputs are reused. Moving
back to **Local** restores its saved checkpoint and updates it from the
server review. WCS transfers validate every frame identity, dimensions and sky
projection; catalog identifications are regenerated from that transform. No new
plate solve is needed. File size never automatically changes execution. A fresh
New reduction defaults to the browser again; running jobs keep their location.

An existing local copy can reclaim its recorded, owner-bound original identity
without downloading server inputs again, including when that copy expired on the
server. Moving an expired archive observation to Server queues input restoration
and applies the latest browser workspace after verifying the restored pixels.
Returning local reuses healthy originals and refills missing frames. A metadata
refresh requires identical ordered FITS hashes before rebinding the source;
changed original images are rejected. Obtaining a review for transfer does not
start server frame preparation.

Public archive imports download/inspect on the server. Once ready, choose
**Local** to download the original inputs and perform star review,
comparison analysis and EXOTIC locally. Account synchronization retains the same
observation ID. Transfers are owner-scoped, checksum-bound and cannot claim
running, submitted or deleted observations. Browser storage capacity is checked
before saving inputs. A failed transfer or browser reduction shows an error and preserves its inputs.
It does not automatically start a server reduction.

FITS inspection, image previews, frame exclusion, star measurements, comparison
suggestions, field tracking, comparison diagnostics, CCDProc calibration, EXOTIC
photometry, limb darkening, transit fitting and report/plot generation execute in
a dedicated Web Worker using WebAssembly. EXOTIC 4.3.1 uses UltraNest 3.6.5,
the same sampler as server and native helper execution. Original FITS stay in
browser site storage; job metadata and validated finished results sync to
the account. Explicit plate solving sends one reference image as described below.
AAVSO submission remains on the website.

Opening or resuming a browser review reads the inputs and then prepares optional
calibrated frame checks one frame at a time. Foreground actions take priority;
the checks use the same calibration and sequence-screening code as the server.
**Stop** routes to the active executor, including a workspace held in another
open tab through an account-scoped acknowledged control channel. It terminates loading, comparison checks or EXOTIC without restarting
inspection. The original input, saved exclusions, stars and completed WCS remain
available; **Resume review** explicitly restores them. Input downloads and pending
plate-solve requests are cancellable too.

Browser and server reductions share the running screen, phase counters, live log
and quick-look curve. Image scale means arcseconds of sky per pixel. Both paths
read valid FITS scale keywords or celestial WCS. The browser also reads a restored
plate solution and rechecks the selected reference before EXOTIC starts. A
manually entered value remains explicit; no default angular scale is invented.

Review the frames and select the target/comparison stars in the usual interface.
Confirm the image scale in arcseconds per pixel; a FITS scale or celestial WCS is
used to prefill it when available. Without celestial WCS, image-based suggestions
and comparison diagnostics still work. When WCS is present, public Gaia/AAVSO/VSX
catalogues add color, magnitude and variability information. FITS WCS guides use
the supplied header and must be checked visually.

Plate solving uses the same **Plate solve** control and automatic start rules on
both hosts. Local execution first tries a catalog-guided pattern match in the
browser, using detected stars, pointing/scale hints and public Gaia positions.
Pointing alone is never accepted as a solution: at least 12 distinct stars,
wide field coverage and independent held-out astrometric residuals are required.
Both image orientations are tested; the original pixels are unchanged. The
server attempts this same matcher before its installed engines. If a browser
cannot establish a verified solution, it sends one reference frame (up to 16
megapixels), with original headers removed, to the server's installed
ASTAP/Astrometry.net solver. This is the approved fallback, not a server
reduction or upload of the full observation. The execution toggle reflects
**Server** while that assistance is active and returns to **Local** afterward.
All solves can be stopped. Saved transforms are checked against the selected
frame, dimensions, calibration and revision before target/catalog projection.

First use automatically downloads the science runtime from this website. Its
interpreter and scientific wheels are hash-pinned and precompressed in CI.
The workspace, worker and runtime manifest use content-versioned filenames, and
the Python download is keyed by its digest. The inline page resolves the
versioned worker through an uncached bootstrap manifest. Stable entry/compatibility URLs are
not cached. This prevents an older cached worker from being paired with a newer
interface after deployment; an outdated export is rejected before any upload.
Public catalogue data,
PHOENIX spectra and Earth ephemerides are downloaded as needed through a bounded,
authenticated relay; the relay only transfers public bytes. Photometry, model
interpolation and fitting remain in the browser. No raw images are accepted by
that relay. Internet is needed for uncached reference data and account sync.

Keep the tab open and the computer awake until the reduction finishes. A screen
wake lock is requested where supported. Closing/reloading the tab, browser memory
pressure or a browser crash interrupts computation. Reopen the workspace and
restore the observation to retry; completed fits do not support checkpoint/resume.
Original files stream into the origin-private filesystem (OPFS). IndexedDB keeps
small original-file references and review/results snapshots. Older IndexedDB
File records remain readable without copying or deleting their source data.
**Restore observation and edit** starts a fresh science worker and restores the
last saved review, exclusions and plate solutions. Browser file-read errors are
reported without poisoning Pyodide; the original error is retained in the log.
If the saved File/Blob is no longer readable, use **Reconnect original file**.
When a source checksum is available, the replacement must match it before the
saved source is replaced. The observation ID, attempt and saved choices stay intact.
Status and review updates are stored separately from the original File record;
old workspace records are loaded without copying or deleting their source data.
Browser storage can be evicted or cleared, and separate browser profiles do not
share sessions. Download important results and preserve the original observation
outside the browser. Deleting browser files preserves already synced website
results; deleting a website run prevents that browser run from recreating it.

Disk-backed workspaces have no aggregate 768 MiB cutoff. ZIPs, including ZIP64,
are inspected from file slices and extracted to local disk. The original archive
is mounted read-only, without copying it into the Python heap. A wide-offset
reader bypasses the pinned WASM32 Python FileIO seek limit for large ZIPs while
retaining Python zipfile's decompression and CRC checks. Up to 10,000 ZIP entries
and images up to 16.8 million pixels are supported. Working arrays, calibration
masters, fitting data and individual memory mappings still need available RAM;
this does not make an individual image or the fit itself streamable.

The filesystem uses pinned SQLite WASM 3.54.1 through its official OPFS
SyncAccessHandle pool. It stores filenames and exact 64 KiB binary blocks, with
an 8 MiB page-cache budget. It performs no scientific calculations. Extraction,
calibrated files and other intermediates use this filesystem rather than
Pyodide's RAM-backed MEMFS. Each science command commits its writes before
returning a successful response. SQLite recovers an interrupted command to the
last committed state. Initialization failures preserve existing storage.
Committed local disk state takes precedence over older IndexedDB snapshots;
snapshots hydrate a new or missing local filesystem and migrate older workspaces.
Storage errors become Python I/O errors and stop the worker; missing data is
never replaced with synthetic pixels. No cross-origin isolation headers,
SharedArrayBuffer or replacement scientific interpreter are required.

Native LCO imports can transfer their existing original files individually,
without constructing a second large ZIP on the server. Original manifest bytes,
membership, sizes and per-frame SHA-256 hashes are retained and checked. Each
verified download is recorded so an interrupted transfer can resume. Original
FITS and BPM extensions remain unchanged. MObs and custom ZIP uploads use the
same general disk filesystem and numerical engine.

Available site storage is checked before saving inputs. Storage estimates are
advisory: Chromium can report an artificial `usage + 10 GiB` in normal and
private sessions, so that value is not treated as a hard allocation limit.
Actual quota exhaustion is handled as a failed write, preserving the last saved
checkpoint and completed source transfers. A normal persistent browser profile
is appropriate for large sequences; private sessions may enforce much smaller
limits. Site data can still be cleared or evicted.

Each observation owns its worker and an
exclusive observation lock. Different observations can compute concurrently in
separate tabs or remain active while navigating to another observation. Opening
the same observation in two tabs is blocked so they cannot overwrite its saved
state. Account status updates and Stop messages are scoped to their observation.
Older tabs that still hold the previous account-wide lock must finish their run
and close or reload before using concurrent workspaces; the new runtime never
steals that lock from an active run.
Unsupported or interrupted work reports an error and retains saved input without
starting a server reduction.

Optional comparison analysis is checkpointed before it starts. An explicit plate
solve, catalog retry or EXOTIC run stops that analysis and restores the saved
workspace for the requested action. Late analysis replies cannot replace the
foreground operation. Bulk frame preview preparation appears only in frame
review and does not gate EXOTIC; known invalid frames and unreviewed warnings
still require review. The reduction validates and calibrates its retained inputs
independently of this preview cache.

Browser frame review prepares independent frames in two interpreters when the
observation can count on at least four logical cores (the device's cores, divided
among the observations auto mode is running at once) and the device reports four
GiB of memory (or no memory estimate), at least twelve remaining frames contain at
least 16 megapixels in total, and its
calibration inputs fit within 128 MiB. One extra worker receives read-only
calibration inputs and one original frame at a time. The owning worker alone
commits results and screens the complete sequence in its original order. Failed
extra workers fall back to the owner; short sequences never wait for unused
worker startup. Foreground science and Stop cancel optional preparation.
Calibrated-image checks, background measurements and previews reuse the same
decoded pixels and analysis. The extra monochrome worker loads calibration
dependencies without starting EXOTIC fitting or plotting libraries; Bayer images
retain the full dependency set used by their green-channel conversion.

The frame timeline preloads every retained, readable preview before advancing
playback. A bounded memory cache is backed by session-scoped, losslessly
compressed IndexedDB records, so long sequences do not repeatedly recalibrate
or download evicted frames. Closing review clears that session's display cache;
abandoned records expire after a day. Original images, saved results, full-pixel
inspection and scientific reduction inputs remain separate.

## Implementation and validation

The browser runs the upstream EXOTIC CLI and scientific functions. Photutils
2.0.2, SEP 1.4.1 and UltraNest 3.6.5 are compiled to WebAssembly. Pyodide 0.26.4 supplies Python
3.12.1, NumPy 1.26.4 and its scientific wheels. LDTk's NumPy bodies run without
Numba acceleration. PHOENIX FTP transport uses the observatory's HTTPS mirror.
Native thread/process accelerators are disabled; each interpreter owns a private
serial filesystem. Immutable calibration masters use private symbolic cache aliases in
place of native hard links. Unused pylightcurve catalogue initialization and Gaia startup notices
are suppressed. The analytic transit model is preserved. Both runtimes use the same
pinned UltraNest 3.6.5 sampler, EXOTIC 4.3.1 fitting code, 200,000-call budget and
upstream convergence defaults. Each nested fit continues EXOTIC's own seeded
random stream (its "Random Seed" setting, or one derived from the planet name and
mid-transit time), exactly as upstream EXOTIC does. Missing or mismatched UltraNest extensions are an
explicit setup error; Dynesty is not bundled or accepted as a fallback. LDTk
1.8.6, LMFit 1.3.4 and Uncertainties 3.2.3 also match the native environment.
The transit model, priors, retained frames, calibration and
photometric aperture search are shared. Browser mode does not lower candidate
counts, downsample the observations or replace the transit fit with an estimate.

`sampling-protocol.json` accompanies each new reduction and records the sampler,
budget, scientific library versions, parameter order and SHA-256 of each fit's
actual input measurements/priors/bounds and starting random state. It syncs with browser results.
Existing completed results are preserved. Final nested fitting uses the identical
Pyodide runtime, compiled libraries and UltraNest wheel on every host. The browser
runs it in its worker; server and desktop Python invoke the same bundle in a
local Node process. Native inspection retains the shared Python implementation.
Numerical calibration, registration, photometry and fitting use the full pinned
WASM runtime on both hosts, as detailed in `scientific-runtime-parity.md`. Its versions are
recorded separately from the host's libraries. The real-runtime regression
compares identical two-parameter and four-parameter inputs between server-hosted
Node/WASM and Chromium/WASM and requires exactly matching fit values,
uncertainties and posterior sample arrays. This is an input-controlled regression;
it does not claim every upstream floating-point measurement is identical on all
CPUs. No sampler, budget or convergence setting changes with execution location.

`npm run build:browser` produces `public/browser`. Normal application builds and
native releases include it. The Python bundle contains explicitly
selected application source and hash-pinned public dependencies, including their
licenses. Dependency test fixtures, example notebooks and documentation are
omitted; scientific reference data is retained. Runtime observations and private
settings are never packaged.
`services/browser_runner/wheels/manifest.json` records compiled-wheel hashes and
upstream source hashes; `scripts/build-browser-wheels.py` documents their rebuild.

`python scripts/test-browser-runtime.py` runs real Chromium/WASM tests for native
Photutils agreement, CCDProc correction, native/browser UltraNest agreement and repeatability,
comparison-star tracking, browser storage, cancellation and restoration. Use
`--browser webkit` to exercise the Safari engine in an isolated persistent profile. Add
`--live` to run the complete EXOTIC CLI with live NASA/PHOENIX reference downloads
and validate its result bundle through the native importer. Test dependencies
are pinned in `services/browser_runner/requirements-test.txt`; live validation
also needs the normal worker dependencies and `PYTHONPATH=services/worker`.

`python scripts/test-browser-workspace-locks.py` tests real Chromium Web Locks,
IndexedDB, worker isolation, cross-tab Stop, duplicate-open protection, recovery
and compatibility with an older active tab. Its science responses are stubbed.
`python scripts/test-observation-workbench.py --parallel --fixture <fixture-dir>`
also clicks through the actual review and Start/Stop controls with two real WASM
workers, using synthetic accounts and observations.

`python scripts/test-auto-queue-browser.py --origin http://localhost:<port> --fixture <fixture-dir>`
runs auto mode in real Chromium against `next dev`: it unlocks the Settings switch,
queues two ZIPs from the upload page and waits for each to pass frame checks, plate
solving, star selection and a complete EXOTIC fit, one at a time, with nothing
submitted. `--lanes 4 --nights 4` uploads four and checks that four run at once and
never more; `--lanes 0` leaves the number to the computer. It prints the time from
upload to the last result. `--filter ''` keeps the fixture's unlisted filter name, so both stop as
"Needs review" and the test checks that the page opens with the chosen stars kept.
`--account` starts instead from an archive import the account is still downloading
and checks that the queue leaves it alone until it is ready, then takes it.

## Auto mode

Auto mode is a preview feature, off by default. Settings shows an "Admin token" field;
the token (`admintoken`, or `EXOPLANET_WORLD_ADMIN_TOKEN` when set for the web service)
unlocks the switch in that browser. It hides an unfinished feature and grants nothing
an account cannot already do by hand.

With the switch on, every observation that has its data and has not been run joins a
queue (`src/lib/auto-queue.ts`), and so does each ZIP added, which stays on the import
page instead of opening. The queue has no list of its own: each observation's row in
Observations shows its place, its live progress, or why auto mode stopped, under one
summary line. Downloaded observations are taken before ones the account is still
downloading.

The dashboard works on several observations at once (`AutoQueueRunner` and one
`AutoLane` each in `src/components/auto-queue.tsx`). Every observation already owns
its worker, so each one uses a processor core of its own and the review and EXOTIC
run of one do not wait for another. `autoCapacity` sets how many: the device's
logical cores less two, at most six, and one on a device with three cores or fewer.
They must also fit in memory together. `autoWeight` estimates each observation's
peak from its bytes per frame (0.6 for frames up to about 1.5 megapixels, 1.2 up to
6, 2.5 above). The account records an archive import's size only when a browser
registers its copy, so a night the queue has not opened yet is judged by its archive:
0.6 for MicroObservatory, 2.5 for LCO, and 1.2 for Liverpool or any other unknown
size. `currentAutoItems` takes them oldest
first while the sum stays within 4 on a device reporting 8 GiB or more, 2 on one
reporting 4 GiB or nothing, and 0.75 below that. The first is always taken. One that
does not fit yet holds back the ones behind it, so a large observation is not passed
over indefinitely by small ones. What has been started is never set aside for room:
its worker holds its memory either way, so an upload that turns out larger than it
looked only keeps new ones from starting. The first try after a failure keeps its
place, since one outage fails every run in hand at once. The last try of a browser
run, and a run interrupted for the second time, has nothing beside it (`autoAlone`):
it waits for the others to finish, nothing new is begun meanwhile, and the stall
watch (`AutoWatchdog`) does not count that wait. One server run at a time is sent
and it takes none of the browser's places. Settings shows the
number for this computer. `localStorage["exoplanet-world:auto-lanes"]` set to a
digit overrides it in that browser, to leave more of the computer free or for tests.

While several run, each counts on its share of the cores (`coresPerObservation` in
`src/lib/local-compute-budget.ts`): the second frame-check interpreter, the separate
plate-match worker and the two-worker local solve start only when that share is
large enough, as they would on a device with that many cores.

Auto mode takes the ordinary review's steps through its `auto` prop: flagged frames are
excluded, the plate solution is awaited, the located target and suggested comparison
stars are kept, each confirmation is ticked and EXOTIC starts. While the observation's
page is open, the page itself takes them, in view, with a "Review it myself" button;
otherwise the queue mounts the same review hidden (`headless`). Only one copy takes
steps: the page announces itself (`AutoHost`), the hidden copy unmounts, and the page
starts once the queue's stage says the hidden copy has let go. Opening an observation
the queue will run locally opens it in this browser without the Local/Server choice.
Where the review needs a person, such as an unlisted filter or no plate solution, the
row says "Needs review" and the queue moves on; switching auto mode on again retries
those. The queue never submits.

A hidden tab holds page timers back to the next whole second, so the review's short
waits (before the planet lookup, the other-planet check, the automatic plate solve and
the target check) are paced by `backgroundTimeout`, as its frame-check polling is.
The hidden review asks for frame checks without playback images (`x-frame-playback:
none` on its preparation request, `playback: false` to the interpreter): the checks,
warnings and background measurements are the same, and a frame's playback image is
made when a viewer first asks for it.

"Add to queue" in an archive list sends nothing to the server. The dataset joins a list
of picks in the browser (`AutoImport`, up to 2,000), and the queue imports them one
request at a time, keeping at most three unrun observations ahead of the one it is
running. The server accepts only a few waiting imports (five on the worker across all
accounts, ten unopened per account); a refusal for lack of room leaves the pick in
place and is tried again after 30 seconds. The queue is the observations waiting to
run, so a pick is a row in Observations from the moment it is added: "queued", with a
remove button, until its import turns it into an observation. A pick the server will
not import stays as a "not imported" row with the reason. In the archive list a
dataset whose observation is waiting or running reads "In the queue" and cannot be
added again; one already in the workspace reads "Import again" and asks first.

An observation or pick that stays failed is not run again unprompted. "Try failed
again" on the queue line in Observations puts every failed observation and every pick
that was not imported back in the queue with a fresh count of tries. Bad data and
observations that need review are left as they are.
A failed observation that is back in the queue reads "ready" in its row, not
"failed", from the moment it is queued. In the archive lists a dataset whose import
failed is still marked "In your workspace": the LCO and MicroObservatory history
checks add observations known only by their import record to the ones matched by
frame name.

The pop-out progress window shows one "Auto queue" entry for as long as the queue has
work, beside the running observation's own entry, so it stays open from the first
observation to the last. Browsers open it only after a click: adding to the queue
counts, and the summary line has a "Pop out" button.

A failed run is sorted by its error (`autoFailure`). One that failed because of its
data (target not measurable or saturated, no transit in the frames, too few frames or
usable measurements, unusable frame times) is not run again: its row is labelled "bad
data" with the reason, for any failed observation, queued or not. One that needs a
person, such as missing fit parameters, becomes "Needs review". Any other failure,
of an import, a server run or a run in the browser, is run again up to two more times,
a failed import after a one-minute pause; failed observations of that kind already in
the list join the queue when auto mode is on. A page holding program files a release
replaced holds the queue with "Reload this page to continue".

The queue, the picks and each observation's saved copy outlive the page. After a
reload the observation that was being worked on is opened again, and a run cut off
mid-EXOTIC is restored and started over, each time it happens (up to eight). The
queue does not act until the list of copies saved in the browser has been read, and
an entry it stopped on is not dropped because the account's record still says
"running". `scripts/test-auto-queue-browser.py --reload` checks this in a browser.

An archive import's files reach the browser only after the account has downloaded and
inspected them. The queue waits for the account's record to say "ready" before asking;
asking earlier is refused with "Only an observation waiting for review can move to
this browser."

`node --test scripts/test-browser-disk-store.mjs scripts/test-browser-disk-filesystem.mjs`
checks exact binary I/O, sparse offsets beyond 15 GiB, truncation, ZIP extraction,
Python mmap, open-file replacement/unlink, and recovery from an injected
disk-write failure. `python scripts/test-browser-disk.py --browser chromium`
(or `webkit`) checks real OPFS writes/reads and abrupt worker recovery over 1 GiB
with bounded interpreter/storage heaps. Full scientific comparisons use
`scripts/test-science-parity.py --disk`.

For a private, read-only native archive copy, run
`python scripts/test-browser-large-input.py --input PATH --output PATH` to check
the actual client download/resume, complete original-file verification,
inspection, sampled pixels/masks/midpoint timing against the server WASM host,
and reopening without downloading originals again. Add `--selection PATH` for
selected-star centroid and aperture/background comparisons, and `--handoff` for
server/local transfers, missing-file refill, metadata refresh and rejection of
changed originals. Keep private inputs outside Git.

Browser account sync reuses the reviewed additive local-execution schema and
`EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED=true`. No further migration, server scientific
dependency installation or privileged receiver change is required. Browser
sessions authenticate through the website's HttpOnly login cookie and same-origin
checks, with account/device/attempt-bound result validation. No pairing code or
helper bearer token is needed. Native deployments continue to follow
`docs/automatic-deployment.md`.
