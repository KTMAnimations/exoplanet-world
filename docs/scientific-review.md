# Additional review and refitting tools

These tools help inspect an observation. Shared CCDProc calibration prepares
review images and reduction inputs. EXOTIC 4.3.1 performs photometry, comparison
optimization and the scientific transit fit; its calibration directories are
disabled for these prepared inputs to avoid applying corrections twice.
A successful solve or reduction does not certify the observation's accuracy.

## Masked pixels during reduction

EXOTIC 4.3.1 cannot fit a centroid window containing NaN/Inf pixels. Fully finite
windows retain its original fitter exactly. A masked window with an intact 5×5
central area is fitted using the same Gaussian, initial values and parameter
bounds on finite samples only (at least 32). The resulting center must also have
an intact 5×5 core. This adapter uses the fitted Gaussian center, avoiding the
flux-weighted centroid's displacement toward an asymmetrically unmasked wing.
It never fills missing pixels or repairs saturated cores. This is an explicit
extension to the pinned fitter, recorded in observing notes and the private
`photometry-review.json` audit. Aperture photometry and transit fitting are unchanged.

Unusable cores produce missing measurements; EXOTIC's existing target badmask and
comparison light-curve filtering omit them. The native chronological target search
can pass unusable leading images to find a valid starting image. Comparisons are
checked on that image before EXOTIC allocates photometry arrays; only candidates
that cannot initialize are omitted. Other selected candidates remain for EXOTIC
to evaluate. An entirely unusable target sequence or starting comparison set stops
with a review instruction. The launcher carries this exception past EXOTIC's
catch-all search, avoiding its empty-image-list IndexError. Original pixels and
bad-pixel masks remain unchanged; skipped frames and omitted candidates are audited.
The child uses one captured log stream so exceptions cannot be overwritten by a
second writer to the same log file, including import-time logging from EXOTIC’s
inputs module; failure messages include the actual exception. Retries archive the
prior attempt’s log before entering the running state, so old registration counts
cannot advance the new attempt’s progress.

## Frame screening

The timeline below the image contrast controls lets you scrub through every frame.
**Play** offers two speeds: **Normal** (the default) gives you time to inspect each
frame; **Fast** advances as soon as the next preview is ready, without an added
wait. Actual playback speed depends on preview loading and rendering.
The next preview is preloaded into the bounded image cache; playback keeps the
current frame visible until its successor is ready. **Pause**, manual navigation,
timeline scrubbing, exclusion changes and hiding the browser tab stop playback.
It stops at the end, and pauses on an unreadable frame or a failed preload.
Playback never changes which frames are included in EXOTIC.
Paused review stays on its compact overview. Zooming above 1× requests full
detail after a short pause, and star selection always requires full pixels.
LCO background checks cache compressed overviews while each image is decoded;
older observations cache them on first use. Repeated seeks reuse the overview
without decompressing the source FITS or recomputing display statistics.

**Exclude frames** shows lower-quartile sky background and robust pixel noise
in ADU. Background screening uses TransitLab's background estimate: estimate each
frame's background from the 25th percentile of a regular pixel grid, then compare
it with the matching group's median. The robust spread is 1.4826 times the median
absolute deviation (MAD), with a minimum of 1 ADU. As in TransitLab, medians use
the sorted middle element, including the upper middle for even-sized groups.

A background warning is raised when the absolute departure exceeds eight times
that spread. This is deliberately less sensitive than TransitLab's three-deviation
default, since ordinary background variation alone does not establish poor
photometry. Pixel noise remains visible; there is no local detrending or relative
floor. Source rules: [background estimate](https://github.com/ArtTrail/TransitLab/blob/25cbe7d/Services/FitsImageService.cs#L14-L58)
and [original frame flags](https://github.com/ArtTrail/TransitLab/blob/25cbe7d/ViewModels/FrameAnalysisViewModel.cs#L503-L534).

The site's compatibility safeguards remain: compare at least five frames of
matching dimensions, exposure, detector, filter, binning and calibration steps. Unknown exposure and
short sequences receive measurements without a background-outlier classification.
Frame review prepares every readable frame in the background using the same
CCDProc routine and content-identified cache as star selection and reduction.
Background and star-field checks use these reduction pixels. Uploaded pixels are
preserved and remain available through **View → Uploaded images**; switching views
does not change screening or reduction inputs. Missing, partial, approximate and
already-recorded calibration are labeled explicitly. Failed corrections remain
visible and must be resolved or their frames excluded before continuing. Background
measurement failures are reported separately from calibration failures.
Existing unreadable-image and geometry checks remain. Use **Exclude flagged** to remove flagged frames
from the reduction selection, or select exclusions individually.

Checks are cached by screening version; older flags are recomputed on the next
review request. They never change original FITS files or automatically exclude
frames. Background changes may arise from clouds, moonlight, pointing or detector
effects. This is not a cloud detector or a scientific quality score.
Preparation progress is shown at the top without preventing image navigation.
Bulk exclusion and continuing to star selection wait for the complete screening.
Interrupted preparation can resume from cached images; it never records an EXOTIC
completion or submits results.

## Comparison diagnostics

Browsing frames in **Select stars** preserves the reference frame, target,
comparisons and their labels, and does not restart preparation or comparison
checks. Star coordinates and markers belong to the reference image; other frames
are available for inspection without projecting unverified coordinates onto them.
Use **Return to reference frame** to edit the stars. **Use this frame as reference**
is an explicit change and asks before clearing existing star selections, since
their pixel positions may differ on the new image.

Across-frame comparison checks run in the background without locking star selection
or observation settings. You can add or remove stars while checking; quick changes
are combined by a 500 ms delay before requesting diagnostics for the latest selection.
Automatic calibration, plate solving, catalog lookup and comparison suggestions
still temporarily lock selection while they prepare the reference image and stars.

In **Select stars**, choosing your target and comparisons starts this
check automatically. The server tracks the reference field through
retained frames using astroalign and measures each comparison with a fixed aperture
and local sky subtraction. It reports measured-frame coverage, estimated SNR,
FWHM, saturation flags and relative scatter. Saturation limits come from available
header/detector information; unknown limits are explicitly marked.

Relative scatter compares a median-normalized comparison flux with the median
of the other comparisons on that frame. The target is never used. At least two
comparisons and five relative measurements are required for a scatter estimate.
Known saturated measurements are omitted from relative ratios. With two comparisons,
the ratio alone cannot identify which star caused a change. Instrumental effects,
tracking, seeing and neighbors also affect these diagnostics.

This check uses uploaded pixels (the derived green channel for supported Bayer
images), without applying new calibration. It is not EXOTIC photometry. Quality flags (unmeasurable or saturated in more than half the successfully
tracked frames) are advisory and retain all selected comparisons for EXOTIC to
evaluate. At least five tracked frames and 80% field alignment are needed for
these flags; inconclusive tracking retains candidates with a warning. Confirmed
positions outside the earliest retained frame are still removed when visible
alternatives exist, because EXOTIC cannot initialize with those coordinates.
Removing comparisons reuses saved measurements or continues the existing scan.
Relative scatter is recalculated using only the remaining comparisons. The reference,
target, exclusions and review revision must match before measurements can be reused;
previously unmeasured stars require a new scan. Reloading restores an active check.
Starting EXOTIC, cancelling the job or
removing the upload cancels it. The check runs in the selected execution location.
Full EXOTIC reductions use the [shared numerical runtime](scientific-runtime-parity.md)
in both the browser and server.

EXOTIC 4.3.1 still requires 1–10 input comparison candidates. It evaluates those
candidates across photometry settings and can choose its internal no-comparison
fit if that has lower residual scatter. Empty input is not supported by its
noninteractive FITS workflow: it prompts for comparisons and assumes their
photometry exists later. It does not construct an ensemble of all ten stars.

Completed summaries and the submitted gallery show **SNR** as
`abs(Rp/R*) / uncertainty(Rp/R*)`, matching the EXOTIC/TransitLab fit-parameter
convention. It is approximate because saved parameters are rounded, and is not
a model-comparison detection significance. Existing jobs use saved quality metrics
or the original primary `FinalParams` output; imported historical records use
their attached fit parameters when available. Missing/invalid uncertainties show
an em dash. No report, fit, AAVSO submission or source artifact is rewritten.

## Color-camera images

Two-dimensional raw FITS mosaics with `BAYERPAT` of RGGB, BGGR, GRBG or GBRG are
supported. Integer XBAYROFF/YBAYROFF values adjust the effective pattern. Previews,
plate-solving, suggestions and tracking use bilinear green-channel identification
images at the original dimensions. Raw science and calibration pixels remain
unchanged. Shared CCDProc calibration is applied before EXOTIC's green demosaicing during
the reduction. All retained science frames must have the same effective pattern.

Confirm green-channel processing and the actual measured filter/bandpass before
starting. A camera's green channel is not automatically Johnson V. Unsupported or
missing mosaic descriptions require preparation outside this workflow; the site
does not guess a Bayer pattern from pixels.

## Refit an existing EXOTIC report

Choose **I already have a ZIP or report**, then upload an EXOTIC
`AAVSO_<planet>_<date>.txt` report instead of a ZIP. Supported reports contain
comma-separated BJD_TDB, normalized flux, positive uncertainty and airmass, plus
EXOTIC's orbital, result and filter metadata. The optional fifth fitted-detrending
column is ignored. Malformed, nonfinite, duplicate or unordered measurements are
rejected. The original report is retained privately.

Sign into the AAVSO account matching its original observer code. Review the
recovered orbital parameters and measured wavelength bounds. Confirm original
site coordinates, telescope, image dimensions and exposure from observation
records; the report cannot reconstruct all of these. Review NASA stellar
parameters and uncertainty magnitudes, or enter verified values when unavailable.
For an eccentric orbit, supply the original argument of periastron explicitly.

**Start report refit** runs EXOTIC's native `-pre -ov` mode on the original four
measurement columns. Photometry is not repeated. Orbital priors come from the
report; its fitted transit time initializes the new fit. EXOTIC recomputes limb
darkening from the reviewed stellar parameters using the report’s measured wavelength
bounds. A standard band name is recovered only when those bounds match; otherwise
the new output is labeled Custom and the original name remains in the provenance. This is a new fit and results
may differ. A private manifest records the source checksum and reviewed settings.
Submission remains an explicit action after reviewing the new outputs; refitting
does not update or remove existing AAVSO records.

## Transit geometry visualizer

Expand **Transit geometry visualizer** during star selection or after a reduction.
The comparison lists your saved EXOTIC radius ratio, radius-ratio depth, inclination
and duration beside NASA's published PSCompPars values and uncertainties. Orbital
period and a/R* come from the run's priors and are explicitly labelled **Fixed
input**, not measurements of that individual transit. Duration is converted from
EXOTIC days to hours; depth on both sides uses `100 * (Rp/R*)²` and the same linear
uncertainty propagation. The native saved depth is preferred over recomputing it
from the rounded saved radius ratio. Display precision follows the uncertainty.
Raw published transit depth is not mixed with this
radius-ratio definition. Native primary reports/FinalParams backfill existing
completed runs without rewriting results or AAVSO submissions. Comparison-star
diagnostics and results for a different planet are excluded. Ready/running jobs
never display a previous attempt as a completed fit. Mid-transit epochs are not
directly compared: published values may refer to different transits and time
systems (e.g. HJD versus BJD_TDB).

The visualizer's independent catalog lookup normalizes name casing (`TRES-3 b`
matches `TrES-3 b`), validates the response's name/schema, and retries a failed
lookup once within bounded time/size limits. Successful public catalog rows are
cached under the existing writable work root for 24 hours, independently of
private jobs. During an outage, a saved row up to 30 days old remains available
with a saved-value label, lookup date and source link. **Refresh NASA values**
rechecks the catalog (a 15-second minimum interval avoids duplicate refreshes).
A missing a/R* can be derived from the published semi-major axis (AU) and
stellar radius (solar radii), using Astropy's nominal unit constants. Derivation
requires positive, non-limit measurements with the same publication reference;
any available radius ratio and inclination must also share that reference.
Directly published a/R* takes precedence. The derived ratio is labelled, with no
invented uncertainty or covariance assumption. Older catalog snapshots are
refreshed for these additional fields, retaining partial saved values on failure.
Other missing fields and limits remain missing. Partial or unsupported geometry
opens the parameter table and identifies missing inputs; it neither hides known
values nor substitutes example geometry for an observation. A separate local-result request makes your values available without
waiting for NASA; account ownership is checked before either worker request.

Adjust planet/star radius ratio, orbital distance, inclination and quadratic limb
darkening; move the orbital-phase slider or play the crossing. **Your calculated values**
and **NASA values** choose which geometry to illustrate. Editing the
illustration never changes comparison values, and late catalog responses do not
overwrite manual edits. Limb-darkening controls remain illustrative.
The model assumes a circular orbit and uses numerical annular integration for
limb darkening. It is labeled as an illustration and never replaces the fitted
EXOTIC light curve or changes reduction settings.

## Version compatibility

The worker launches EXOTIC through a small process adapter that validates NASA
TAP HTTP status and requested CSV columns before EXOTIC reads the response.
Transient network failures, malformed responses and NASA's Oracle connection
failure (returned as HTTP 400) get at most three requests, with bounded timeouts
and backoff. If TAP stays unavailable, the adapter uses NASA's own Planetary
Systems table export from its interactive viewer (PS; DOI 10.26133/NEA12). This
separate download service remains available during some TAP database outages.
Only the pinned EXOTIC PS queries are supported: the export must contain every
requested numeric column, valid planet names and transit/default flags. The
adapter applies the original filters and descending publication-date order,
including Oracle's NULLS FIRST behavior; EXOTIC still selects and fills its
parameters from those published rows. The source is recorded in the run log.
Downloads have bounded timeouts and size, and a validated table is reused within
that one catalog lookup. Each observation also keeps EXOTIC's complete selected
parameters in a private `nasa-parameters.json` snapshot, with source, selection
version and retrieval time. Retries for the same verified planet reuse this
selection for 24 hours. Older selections are refreshed; if both NASA services
fail, a snapshot up to 30 days old can be reused, with its original date recorded
in the log. Existing jobs can adopt their complete, matching EXOTIC-generated
`eaConf.json`, retaining that file's original timestamp. Missing columns, invalid
numbers, different identities, corrupt files and expired snapshots require a
live lookup. Snapshots are never shared between observations or replaced with
the visualizer's composite catalog. Without a usable snapshot or a live response,
the run stops with a retryable explanation. Native reduction/refit flags,
calibration, parameter conversion and fitting remain unchanged; the adapter
never invents planetary parameters.

Independent aperture trials run in up to two processes using the installed
EXOTIC `aperPhot`, `skybg_phot` and `mesh_box` bodies, loaded without importing
the interactive CLI. One anonymous shared image buffer preserves the float64
pixels and masks. Each worker reuses one exact aperture mask for consecutive
annulus trials at the same full subpixel position and radius, extracting fresh
pixels and preserving EXOTIC's original background and flux arithmetic.
Frame tracking, centroid fitting, the full aperture/annulus
grid, comparison selection and transit fitting retain their original order and
parameters. Tests compare complete aperture grids across images, including
masked pixels, bit for bit against serial EXOTIC. Background warnings return to
the parent's status logger. One-core hosts and calls outside the pinned reduction
loop use the original serial function.

Startup progress reports archive extraction, FITS verification/header counts,
selected-image preparation, EXOTIC input checks and exposure timestamps. Work
without a known denominator, including reference loading and limb darkening,
has a named activity instead of a fabricated percentage. The startup adapter
calls the pinned EXOTIC routines unchanged and restores them on exit.
The [archived aperture reuse audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/exotic-aperture-audit.md) records the enabled
worker integration and its local quality/performance evidence.

Alignment still executes the original `transformation` body. Only its 5x5
sliding-window median evaluation is adapted: identical NumPy median operations
run in bounded row chunks with at most two threads, and content-identified
reference medians are reused. The matcher receives separate arrays with exactly
the same pixels, including NaNs; a later mutation cannot alter the cached image.
Tests cover the original fallback call, data types, signed zero, nonfinite
pixels, strided inputs, cache invalidation/bounds and cleanup.

During FITS reductions, Quick-look light curve displays EXOTIC 4.3.1's existing
selected least-squares fit as soon as aperture/comparison selection finishes,
before final clipping and posterior inference. It reads the selected fit's
detrended flux, measurement errors and native transit model without another fit,
changes to inputs, or random draws. The preview has no parameter uncertainties or
SNR claims; final results can differ. It still waits for frame photometry and
comparison selection, and is not available for uploaded report refits. The
authenticated owner-only endpoint serves an atomically written, bounded private
snapshot while the run is active. Snapshots are archived before a new attempt,
excluded from result artifacts and submission packages, and never enable
submission or mark a run complete. Preview failures cannot interrupt EXOTIC.

TransitLab's standalone Quick Look and ensemble fitting options require EXOTIC
4.3.2 prerelease APIs. We keep the pinned, supported EXOTIC 4.3.1 and its full
posterior fit; an engine upgrade requires separate scientific regression review.
See [plate solving](plate-solving.md) for previously ported solver and comparison
suggestion features, and [third-party notices](../THIRD_PARTY_NOTICES.md) for attribution.
