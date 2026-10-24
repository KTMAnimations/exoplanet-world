# LCO public imports

See the [full import/display/package audit](lco-full-audit-2026-10-21.md) for
verified formats, download contents, regression commands and remaining limits.

Open **New reduction → Access public archive directly → Las Cumbres Observatory**.
Search by planet/host-star name and optionally by the first/last observing night.
Only anonymous, publicly released BANZAI level-91 imaging data are offered. LCO
accounts, proprietary observations, telescope booking, spectra and raw calibration
reduction are outside this importer.

Metadata comes from the [LCO archive API](https://archive-api.lco.global/frames/).
The worker searches bounded pages, matches the exact normalized target, and groups
frames by observing night, site, telescope, camera, filter, request and nominal
exposure. Measured shutter-time jitter is kept together; original per-frame exposure
values remain unchanged. Date filters use LCO's DAY_OBS, with a wider UTC API window
so a night is not cut at UTC midnight. Estimated API counts are not trusted for
pagination. An incomplete oldest night is not importable. **Load full sequence**
on an incomplete result searches its observing night, LCO request, camera, filter,
site and telescope directly. Multi-camera requests are loaded one camera at a time.
Import becomes available once all matching frames are listed. This loads metadata;
FITS downloads still begin only after Import. Scoped searches stay pinned through
personal flags, duplicate confirmation and the import's completeness check.
The browser shows one metadata page at a time, with **Older observations** and
**Newer observations** navigation, instead of waiting for a multi-page archive
scan. A night crossing either page boundary requires **Load full sequence**.
Workspace and fresh AAVSO history checks run after results appear; importing still
performs the authoritative checks and duplicate confirmation before creating a job.
Listings are cached for five minutes with a bounded cache of twelve searches.

Duplicate checks resolve canonical, compact and separator variants of planet names
against NASA's verified identities. Known names are sent to NASA in their catalog
spelling; alternate aliases still require verification. The dated catalog supports
outages for up to 30 days. Host-only searches retain every planet in a system;
stellar component `B`, planet `b`, decimal designations and coordinate signs remain
distinct. Regression tests exercise all 6,451 confirmed planets in the October 20,
2026 snapshot with canonical, compact, underscore and hyphen spellings, both with
live-response fixtures and a simulated outage. This verifies name handling, not
the availability or reducibility of every possible LCO dataset. If an identity or
AAVSO lookup cannot be completed, import remains available after confirmation and
the dialog identifies which check failed.

An import refreshes the request's public metadata in pages, verifies the complete
selected frame set, and downloads only server-selected LCO S3 URLs without redirects.
Each paginated lookup reuses one HTTP connection pool, including the fresh check
before import. The pool closes after that lookup and is never shared across
threads. Every page still fetches current archive metadata with current
credentials; response cookies are discarded between requests.
FITS headers must agree with the requested target, site, telescope, instrument,
filter, timestamp and exposure. Missing bias/flat provenance is rejected. No frames
are silently skipped. Temporary transport failures, HTTP 408/429 and server errors
retry the current file up to three times with cancellable waits; previously
downloaded files are retained during these attempts. Persistent failure leaves no
partially published observation. The original compressed multi-extension files, including
science, mask, uncertainties and source tables, are stored once in the private
dataset directory; a provenance manifest records frame/request/proposal identifiers and checksums without
expiring signed download URLs. The directory is published atomically only when
the complete sequence is verified.
Cancellation/failure removes only that import’s unpublished temporary files.
Existing ZIP imports remain readable and are never migrated or deleted automatically.

Shared FITS inspection now includes .fits.fz. The image limit is 4096² pixels
(16.8 million), allowing full-frame Sinistro images; larger camera modes must be
prepared externally. BANZAI's L1IDBIAS/L1IDDARK/L1IDFLAT records are reported as
existing calibration. CCDProc does not repeat those corrections. Nonzero BPM pixels
become NaN only in derived review/reduction images; all other science values and
the original file remain intact. Time, WCS, binning and site coordinates come from
the science header. Documented LCO Sloan/PanSTARRS filter codes are mapped to EXOTIC
band names; unknown filters still require a reviewed standard band or measured
wavelength bounds.
The [filter audit](lco-filter-audit.md) lists each supported passband, its source,
instrument restrictions and remaining review cases. The shared catalog fills
standard B/V/R/I, Sloan, Pan-STARRS and Astrodon defaults plus LCO U, identified
QHY narrowbands and the four MuSCAT narrowbands. Cached reviews and empty alias
drafts refresh on reopening; explicit custom ranges remain intact. Custom
initializations preserve those ranges through EXOTIC's alias matcher. Historical
MuSCAT diffuser identifiers retain the original archive identity and documented
broadband passband. Ambiguous legacy identifiers and non-photometric elements
have no inferred bounds.

LCO imports have no 599-frame cap and do not inherit uploaded ZIP byte limits.
The worker serializes LCO imports so overlapping downloads do not spend the same
free-space allowance. It checks the first image before prefetching up to four
originals concurrently, with one independent HTTP session per download slot.
Each buffered original reserves 1 GiB of available memory for worst-case buffers
and scratch; hosts with unknown or low memory use serial downloads. When an
extra buffer fits that budget, a completed download's connection starts its next
file while the caller validates and writes the completed file. Network callers
remain capped at four, with at most five originals buffered; smaller budgets
keep the original window of up to four. The window never grows further while
validation or disk writes are busy. Validation and provenance remain
in the original sequence order, and any failure cancels outstanding downloads
before returning. The importer checks dimensions and
calibration,
and estimates the full sequence's storage from measured download sizes. The
estimate covers the compressed originals once, per-frame metadata and reduction
placeholders, plus 512 MiB of output scratch space and two image-sized buffers
for solver scratch files. Review does not retain full-size calibrated LCO images.
The estimate is updated on every file and preserves the configured
free-space reserve (1 GiB by default). Admission also checks current available RAM,
including cgroup limits, against image working arrays and EXOTIC's photometry grids.
Memory is checked again before preparing a reduction. All retained frames still
enter one EXOTIC initialization and one fit.

Resumed imports hash every saved original during its read and check that the
open file did not change. Those immutable bytes carry their verified digest
through validation into provenance, avoiding a second hash of the same bytes.
The saved checksum sidecar alone never authorizes reuse. Changed bytes, invalid
sidecars and changed file identities still require a fresh download; every
retry also repeats the complete public-sequence and FITS-header checks.

LCO review, background screening, comparison suggestions and plate solving read
BANZAI SCI pixels with the same nonzero BPM mask applied in memory. Calibration
reports and compressed display overviews are cached; review never builds an
uncompressed night on disk. Native background checks build the overview from
the pixels they already decoded. Existing reviews build it on first use. Both
use the same full-image display limits and statistics. The overview cache shares
the existing preview retention budget and low-space reserve; cache failures do
not fail screening. Full-detail requests always read the original pixels and
reuse the full-image display statistics when the source identity is unchanged.
For sparse fields, the advisory morphology check compares neighbors only for
pixels already above its original detection threshold. It retains the same
strict local maxima, row order, brightness ranking and warning rules. Small or
dense images, signalling NaNs, large NaN masks and optional allocation failures
use the original dense comparisons. This changes no frame flag or source pixel.
New viewers request lossless compact transport: float32 is sent only if decoding
back to float64 reproduces every original bit, including signed zeros and NaN
payloads. Higher-precision data retains float64 transport. Existing open web tabs
keep their float64 API default. This changes neither reduction pixels nor trials.
Viewers use native Base64-to-byte decoding when available, with the original
decoder retained for older browsers. Both paths validate the byte count and use
the same little-endian float64 conversion and pixel coordinates.
Initial inspection verifies original checksums and reads headers, with visible
per-frame progress. Native inputs are already restricted to BANZAI science images,
so inspection and each preview do not rescan every header for calibration stacks.
Bayer metadata is retained from that same header pass. Full pixel-quality and
background checks run in the existing background review, with completed counts;
all checks must still finish before star selection and EXOTIC. Any native LCO
frame can be previewed with its exact BPM mask while those checks are pending,
without waiting for earlier frames in the background sequence. Ordinary uploads
retain their preparation guard.
Frame navigation checks only the selected frame's preparation cache; full review
status and reduction admission still check every frame. Each frame request reuses
its validated review snapshot instead of parsing and hashing the night twice.
Comparison diagnostics
detect the fixed reference field once per sequence with the pinned Astroalign
settings, then reuse those exact coordinates. Target detection, matching,
random draws, screening and failure handling are unchanged. Unsupported versions
or reference detections that warn or fail retain the original image path.
The EXOTIC child adapts its FITS reads only for the private `science-input` mapping:
it exposes a single PrimaryHDU of masked float64 pixels with the same normalized
midpoint header as the previous staged FITS. Header-only calls read the saved
header without decompressing science pixels. Images are decoded one at a time,
source hashes are checked on first use, and arrays are not cached across reads.
Tiny empty FITS placeholders fail closed if the adapter is absent. Ordinary
uploads, catalog data and other FITS reads retain their usual behavior.

EXOTIC's fallback alignment still uses the same 5-by-5 median windows. For native
float64 images, the browser and Node hosts use the same digest-verified WebAssembly
rank-selection kernel. It returns the identical middle sample without expanding
all overlapping windows, using fixed SIMD comparisons and independent input/output
buffers. Unsupported SIMD or optional host failures retain the SciPy selector.
Windows containing canonical quiet NaNs retain
those NaNs, and signed zeros follow NumPy 1.26.4's one-sample mean convention.
Infinities, other NaN payloads, other representations and optional allocation
failures retain bounded NumPy processing. Reference-image reuse remains keyed by
the complete pixel bytes. Detector pixels, bad-pixel masks, alignment settings,
star measurements and random draws are unchanged.

The kernel's generated C source and compiled bytes are checked by every browser
build. `python3 scripts/generate-alignment-median.py --check` verifies their binding
and 10,000 rank cases. To reproduce the compiled artifact, use `--build --clang`
with an LLVM clang that supports WebAssembly, and `--linker` with `wasm-ld`; the
committed artifact was built with LLVM 21.1.8 without fast-math. Rebuilding the
kernel requires its numerical, browser/server and complete-reduction checks.

The default EXOTIC time budget scales for large nights: 30 seconds per frame
plus 30 minutes for setup and fitting, with a two-hour minimum. The estimate is
bounded at the supported 10,000-frame input limit; it no longer truncates a
healthy large night at six hours. An explicit `EXOPLANET_WORLD_JOB_TIMEOUT` still takes precedence; report
refits retain the two-hour default. Cancellation and free-space monitoring remain
active during the entire run.

Large-frame aperture trials can use two Node worker threads, each running the
same verified WebAssembly interpreter, scientific libraries and source bundle as
the parent and browser. Workers receive exact pixel, centroid and grid bytes,
including the FITS byte order. The parent retains frame/star order and all
20-by-19 aperture trials. A batch that warns or fails is evaluated serially so
upstream diagnostics occur in their original order. Small images, low available
memory and unavailable workers retain the serial kernel and exact caches.
No image is binned and no candidate is removed for speed. Buffers and workers
belong to the reduction process and disappear on cancellation; no per-frame disk
copies or named shared-memory files are created. `SCIENCE_PHOTOMETRY` log records
report attempted/parallel frames and elapsed batch time. Their private interpreters
initialize only NumPy, SciPy and Astropy for photometry; the parent still loads
the complete reduction environment. Every asset and the shared source archive
remain checksum-verified, including libraries not initialized in these workers.
Fresh server interpreters can reuse compiled Python code authenticated by a
release-built digest index. The index binds the exact source archive, library
assets, compiler version, optimization level and original source filenames.
Every restored file must match both its source bytes and its complete compiled
body; a valid source-hash header alone never permits reuse. The original Python
sources remain available for inspection, source guards and tracebacks. Normal
imports populate missing entries without a separate compilation pass; code that
does not match the build receipt continues to use source. A missing current entry
can reuse a matching body from the most recent retained generation, authenticated
against the current release's index and source. The normal save checkpoint copies
that verified body into the current generation, so unrelated releases do not
recompile unchanged modules. Interpreter state,
random state and fitted results are never cached. Photometry workers restore only
their smaller dependency profile. Missing, corrupt, incompatible or inaccessible
caches fall back to source without stopping a reduction. Each derived generation
is limited to 64 MiB, and retention keeps two generations under
`science-runtime/bytecode-v1`; observations and results are outside that cache.
`SCIENCE_BYTECODE` and `SCIENCE_BYTECODE_WORKER` diagnostics report reuse and
fallback counts. Cache storage failures remain optional.
The host also configures `LDTK_ROOT` before importing LDTk: that library captures
its cache path at import time. Its original model inventory and PHOENIX FITS now
survive interpreter restarts in the configured native cache, where corrupt-model
recovery already looks. Repeated runs reuse those upstream bytes and perform the
same coefficient calculation; no fitted coefficients are reused. Tests cover
fresh interpreters, zero requests on reuse, identical coefficient/error bits and
unchanged random state with real stellar models.
The pinned aperture function discards its background-scatter return value. Its
private trial kernel omits that unused statistic only after checking both pinned
function bodies, immutable float64 image bounds and the current numerical policy.
Empty/all-NaN subsets, infinities, extreme values, strided arrays, other callers
and changed source retain the original calculation and warning behavior. The
bounds scan uses fixed-size chunks. Flux, background, trial selection,
uncertainties and final fitting are unchanged.
The same pinned loop reuses sorted pixels across a star's overlapping rectangular
background boxes. Restricting that ordered copy to the exact rectangle gives the
same unique values/counts without sorting again. Copies are scoped to the current
immutable frame, limited to 16 boxes and 16 MiB; unsupported shapes/types retain
the previous path. Signed zeros, empty sets and clipping keep their original mode
handling. Native and WebAssembly tests compare every value and warning.
For finite float64 boxes bounded by 2**30, a conservative rank check can also
prove that the original 99th-percentile clipping retains the full-box mode. In
that case the private kernel retains the full box: its mode is identical, and
the pinned caller discards the scatter. The proof includes a margin exceeding
NumPy 1.26.4 interpolation rounding. The internal cutoff may differ, while
the returned background and flux remain exact. Empty/nonfinite boxes, zeros,
different numerical policies or NumPy versions and inconclusive ranks keep the
original percentile.
Real-frame tests compare all trial outputs, warnings and random state; complete
reduction tests compare calibrated pixels, selected photometry and final fits.
After separately checking the exact upstream grid function, the private kernel
also reuses pixel coordinates and radial distances for overlapping boxes. The
distances use the original arithmetic and exact subpixel coordinates; smaller
boxes are views of those same values. Geometry is limited to 16 entries and
32 MiB, cleared between frames, and never stores detector pixels. When the rank
proof succeeds, the kernel returns the identical background mode and annulus
count directly, avoiding construction of the discarded clipped pixel copy.
Every aperture trial and its original flux arithmetic still run. Unsupported
coordinates, radii, image shapes, source bodies and numerical policies retain
the previous kernel.
The cached full-box histogram also supplies a conservative bound on the number
of annulus pixels below the mode-retention threshold. When that bound proves
retention, the annulus pixels need no copy or recount. An inconclusive bound
still checks the original annulus values; no trial or pixel is omitted from
the scientific calculation.
For boxes containing at least 4,096 pixels, an exact integer histogram can reuse
counts across nested rounded boxes instead of sorting each box separately. It
preserves the smallest-value tie rule and the same mode-retention proof. Only
per-radius statistics remain cached: at most 16 entries and 64 KiB, cleared with
each frame. Exceptional values anywhere in the expanded box, or a failed optional
allocation, keep the existing individual-box calculation. Both float64 byte
orders retain their original pixels, warnings and aperture arithmetic.

For WASP-39 / 2024-06-06 / ep04 (662 frames, 2048² pixels), the first real original
measured 8.98 MiB. Including the 20% allowance for remaining downloads and the
1 GiB reserve, initial required free space falls from 56.35 GiB to 8.57 GiB.
This is an admission estimate, not a measurement of all 662 files; later files can
increase it. Disk and RAM guards remain enforced. Older workers do not understand
the new directory/input format; retain this revision or a newer compatible worker
when rolling back the web service after new native imports have been created.

Native directory membership, byte sizes and SHA256 hashes must match the selected
sequence and provenance before inspection or reduction. Only server-created legacy
LCO archives receive the larger extraction allowance; their exact stored ZIP sizes
and hashes are still verified. Existing originals are reused. User-uploaded ZIP
guards remain unchanged. Fully scoped metadata searches can page beyond 1,000
frames, with bounded scan time/pages; incomplete scans cannot be imported. Frame
review/exclusion payloads support up to 10,000 entries. Large sequences can still
require additional server storage or memory; original observations and results
are never removed to make space.

The normal manual review and explicit **Start EXOTIC** action remain required.
Personal red-flag toggles, undo, deletion-time flagging and live AAVSO duplicate
confirmation work for these imports. Flag identities include the LCO request scope
and are independent of other accounts and MicroObservatory identities.

LCO results use the normal connected-account AAVSO submission dialog, duplicate
checks, equipment registration, upload and exact-report receipt verification.
Before dispatch, the worker exports the original first retained FITS header into
private observing metadata, including for already completed reductions. This
reads one header without changing reduction state, original pixels or results.
The submission service recognizes documented MuSCAT3/4 camera/site combinations,
LCO's documented `faXX` Sinistro family on `1m0` telescopes and `sqXX` QHY600/DeltaRho 350 family on
`0m4` telescopes, including new/replacement cameras such as CPT `sq45`, relocated
cameras, the 2022 Haleakala prototype and cropped QHY modes. Recognition uses the
original FITS identity and [LCO's archive convention](https://lco.global/documentation/archive-documentation/),
without a fixed camera-to-site list or an extra network lookup at submission.
Sensor dimensions, pixel scale, binning, gain and read noise are still validated.
Unknown camera families stop with a setup message;
they are never assigned NASA equipment or guessed detector specifications.
Equipment support is checked during inspection and on reopening reviews, before
EXOTIC starts. Review, package export and submission share the same profiles.

LCO download packages include equipment/site specifications, source provenance,
selection/timing metadata and a member checksum manifest alongside the report and
plots. Retained native fit parameters, final-curve CSV/PDF and triangle PNG are
included. Missing legacy/optional assets are recorded. Raw FITS, initialization
files and private settings are excluded. Existing completed packages refresh on
download without rerunning EXOTIC, including after submitted FITS have expired.

Sites use the reviewed observation coordinates/elevation. Equipment distinguishes
the site, telescope, camera, filter, binning and readout mode. Camera models,
physical detector geometry and pixel pitch come from instrument documents; gain
and read noise come from the processed-image FITS header. Effective focal length
is derived from documented pixel pitch and the original nominal pixel scale,
with binning accounted for and the scale checked against the instrument profile.
MuSCAT's invalid CCDXPIXE/CCDYPIXE fields are not used. Saturation is not substituted
for detector linearity. Source URLs and derivations are retained in the AAVSO
equipment description. Existing matching records are reused without rewriting
another telescope's equipment. Package download remains available.

Site names include the telescope; reuse still checks actual coordinates and
elevation, including older generic site names. Portal altitude is rounded to whole
metres while original metadata retains its precision. Camera and equipment labels
fit AAVSO's 45-character limits; long equipment identities have a stable hash suffix
and remain complete in notes. Cropped QHY image sizes do not replace the documented
physical detector geometry. Historical QHY requests below 0.1 seconds, before
2024-07-19, are rejected because LCO documents exposure/timing bugs; longer exposures
are unaffected. See the [pipeline audit](lco-pipeline-audit.md) for timing limitations.

Receipt checks search the observation's dates with a full-day margin and require
the downloaded original report to match, including all measurements. Transient
search/download errors retry read requests only. Incomplete pagination, unreadable
attachments and maintenance pages cannot be treated as an absent submission.
An uncertain upload is checked before any retry; upload POSTs are never replayed
automatically. Failure and uncertain-submission screens link to support with the
observation URL already included, without attaching account credentials or logs.

The documented MuSCAT narrow-band center/width values now autofill wavelength
bounds only when site, telescope, camera channel and filter agree, with the source
shown for review. The Na_D bounds are 586.0–592.2 nm (589.1 +/- 3.1 nm), rather
than the Na doublet line separation. Before uploading a known MuSCAT narrow band,
the submitted report's fitted wavelength bounds must agree with the documented
filter; a conflicting old result requires filter review and refitting. Its report
is never relabelled after fitting. Manual submissions are checked through current
AAVSO records on subsequent archive searches.

Completed, unsubmitted MuSCAT runs with conflicting bounds offer **Refit with
correct filter**. This runs EXOTIC `-pre -ov` on the original report's saved
time/flux/error/airmass measurements, with the documented passband and the exact
original NASA selection converted by the pinned EXOTIC helper. It recomputes limb
darkening and the posterior fit without reopening or measuring science pixels.
The original report's fitted detrend column is not used as input, so detrending
is fitted once from the saved differential flux. No live NASA lookup is needed.

The report revision and observer code must match, and submitted, pending or
unconfirmed AAVSO results cannot be changed through this action. The fit is staged
privately under `filter-refits`; original report/hash, old/new bounds, source and
initialization are retained. A complete new report, plot, package and the fitted
passband are validated before promotion. Original output, package and settings
are archived under `previous-attempts`, with rollback if publication of local
results fails. Failed fits keep the completed original result. The original FOV
image and frame count are retained; fitted values and plots come from the new fit.
This action never submits to AAVSO by itself.

References: [archive and public-access policy](https://lco.global/documentation/archive-documentation/),
[BANZAI processing](https://lco.global/documentation/data/BANZAIpipeline/),
[instruments and filters](https://lco.global/observatory/instruments/).
