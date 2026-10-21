# Run EXOTIC in the browser

**In this browser** is the default on New reduction for comparison-star analysis
and EXOTIC. Sign in and choose a ZIP or existing EXOTIC report; the website saves
the original file in browser storage and opens its browser workspace. Python,
Node, Docker and the desktop helper are not required.

Select **On the server** before choosing data or reviewing an imported observation
to use server analysis instead. The browser workspace also offers **Run on the
server** to open a new server reduction. A fresh New reduction defaults to the
browser again. Existing running jobs keep their execution location.

Public archive imports download/inspect on the server. Once ready, choose
**Open observation in this browser** to download the original inputs and perform
star review, comparison analysis and EXOTIC locally. Account synchronization
retains the same observation ID. Transfers are owner-scoped, checksum-bound and
cannot claim running, submitted or deleted observations. Browser limits never
trigger a silent fallback to server computation; choose On the server explicitly
for larger observations.

FITS inspection, image previews, frame exclusion, star measurements, comparison
suggestions, field tracking, comparison diagnostics, CCDProc calibration, EXOTIC
photometry, limb darkening, transit fitting and report/plot generation execute in
a dedicated Web Worker using WebAssembly. EXOTIC 4.3.1 uses its Dynesty 1.2.3
backend, also used by the native Windows installation. Original FITS stay in
browser site storage; job metadata and validated finished results sync to
the account. Explicit plate solving sends one reference image as described below.
AAVSO submission remains on the website.

Review the frames and select the target/comparison stars in the usual interface.
Confirm the image scale in arcseconds per pixel; a FITS scale or celestial WCS is
used to prefill it when available. Without celestial WCS, image-based suggestions
and comparison diagnostics still work. When WCS is present, public Gaia/AAVSO/VSX
catalogues add color, magnitude and variability information. FITS WCS guides use
the supplied header and must be checked visually.

For an unsolved frame, click **Plate solve on server**. This explicitly sends one
reference frame (up to 16 megapixels), with its original headers removed, to the
server's installed ASTAP/Astrometry.net solver. It does not upload the observation
ZIP or run a reduction. The image is used in a disposable solver directory; only
the WCS and status are retained. No image is sent to Astrometry.net's online
service. Solves have a time limit, can be stopped, and are not started
automatically in browser mode. The browser checks the returned transform against
the selected frame, dimensions, calibration and review revision, saves it for
reloads, then uses it for target guides and catalog-based comparison scoring.
Those catalog calculations, diagnostics and EXOTIC still run in the browser.

First use automatically downloads the science runtime from this website. Its
interpreter and scientific wheels are hash-pinned and precompressed in CI.
The workspace, worker and runtime manifest use content-versioned filenames, and
the Python download is keyed by its digest. Stable entry/compatibility URLs are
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
The original selected file and review/results snapshots are saved in IndexedDB.
Browser storage can be evicted or cleared, and separate browser profiles do not
share sessions. Download important results and preserve the original observation
outside the browser. Deleting browser files preserves already synced website
results; deleting a website run prevents that browser run from recreating it.

The workspace accepts ZIP/reports up to 256 MiB, with up to 768 MiB of expanded
observation files and 16.8 million pixels per image. One browser calculation runs
at a time. Available memory may impose a smaller practical limit. Unsupported or
interrupted work reports an error and retains saved input; it never silently runs
on the server. For larger nights, the existing server and native helper modes
remain available.

## Implementation and validation

The browser runs the upstream EXOTIC CLI and scientific functions. Photutils
2.0.2 and SEP 1.4.1 are compiled to WebAssembly. Pyodide 0.26.4 supplies Python
3.12.1, NumPy 1.26.4 and its scientific wheels. LDTk's NumPy bodies run without
Numba acceleration. PHOENIX FTP transport uses the observatory's HTTPS mirror.
Native thread/process accelerators are disabled; the worker owns a private serial
filesystem. Immutable calibration masters use private symbolic cache aliases in
place of native hard links. Unused pylightcurve catalogue initialization and Gaia startup notices
are suppressed. The analytic transit model is preserved. Browser and native
sampler/library versions can produce different Monte Carlo uncertainties.

`npm run build:browser` produces `public/browser`. Normal application builds and
CI-gated native releases include it. The Python bundle contains explicitly
selected application source and hash-pinned public dependencies, including their
licenses. Dependency test fixtures, example notebooks and documentation are
omitted; scientific reference data is retained. Runtime observations and private
settings are never packaged.
`services/browser_runner/wheels/manifest.json` records compiled-wheel hashes and
upstream source hashes; `scripts/build-browser-wheels.py` documents their rebuild.

`python scripts/test-browser-runtime.py` runs real Chromium/WASM tests for native
Photutils agreement, CCDProc correction, synthetic Dynesty transit recovery,
comparison-star tracking, browser storage, cancellation and restoration. Add
`--live` to run the complete EXOTIC CLI with live NASA/PHOENIX reference downloads
and validate its result bundle through the native importer. Test dependencies
are pinned in `services/browser_runner/requirements-test.txt`; live validation
also needs the normal worker dependencies and `PYTHONPATH=services/worker`.

Browser account sync reuses the reviewed additive local-execution schema and
`EXORELAY_LOCAL_EXECUTION_ENABLED=true`. No further migration, server scientific
dependency installation or privileged receiver change is required. Browser
sessions authenticate through the website's HttpOnly login cookie and same-origin
checks, with account/device/attempt-bound result validation. No pairing code or
helper bearer token is needed. Native deployments continue to follow
`docs/automatic-deployment.md`.
