# Scientific review

CCDProc calibrates review images and reduction inputs. EXOTIC 4.3.1 does photometry, comparison optimization and the transit fit, with its own calibration directories disabled so corrections are not applied twice. A completed reduction does not certify an observation's accuracy.

## Shared runtime

Both locations run the full EXOTIC calculation from one hash-verified Python archive and WebAssembly libraries. The server hosts it in Node and mounts observation files from disk. The browser hosts it in a worker. Neither delegates to the other.

It covers calibration, mapping selected stars to the first retained frame, registration, photometry, comparison and method selection, clipping and the UltraNest fit. Native process-pool accelerators are off. Inspection, queueing, cancellation, storage checks, result validation and publication stay native.

The server once ran photometry on native SciPy 1.14.1 and Astropy 6.1.7 while the browser used Pyodide's SciPy 1.12.0 and Astropy 6.0.1, so equal seeds could not match. Both now use the pinned libraries. Older results keep their provenance. A source/runtime mismatch fails before calculation and never falls back to native libraries.

Inputs and caches:

- Same FITS bytes, exclusions, reference frame, pixels, metadata, filter, priors and models mean the same inputs. A selected pixel scale beats the FITS value.
- Calibration cache keys include the runtime and dependency versions. A native preview never feeds a WASM reduction.
- Calibration groups are stored as lossless FITS with masks and uncertainties. CCDProc combines in the original order with its average and 128 MiB budget, one image at a time.
- Browser files use OPFS and the server uses its filesystem. Storage code does byte I/O only. ZIP CRC and LCO SHA-256 checks stay enforced.
- Randomness is upstream EXOTIC's. It seeds NumPy from its "Random Seed" setting or from planet name and mid-transit time. The fit continues that stream with the 200,000-call budget. Astroalign's RANSAC keeps its unseeded `default_rng()`, and `science_protocol.seeded_registration` seeds it only for run comparisons.
- Liverpool RISE airmass uses target coordinates, the LT site and topocentric exposure midpoints.
- For a one-dimensional airmass fit both hosts export `a1 = median(F / (T * exp(a2 * X)))` at the maximum-likelihood point, and its deviation over the weighted posterior. Sampling protocol 3 checks the reconstructed chi-square against UltraNest's log likelihood. Products are checked against the full-precision curve and AAVSO rounding before submission.
- astropy-iers-data 0.2026.10.5.1.0.7 ships in both hosts, with automatic updates off. Updating it is a runtime release. The packaging adapter opens the bundled `IERS_B_FILE` because barycorrpy downloads `IERS_B_URL` on import. UT1 conversion selects the bundled A table. EXOTIC imports offline, and dates outside coverage raise errors.
- The server caches Astropy downloads and Matplotlib fonts in `science-runtime/reference-files`. PHOENIX keeps its own cache.
- NASA and PHOENIX responses are external inputs and must match when comparing runs.

`science-protocol.json` records the protocol, archive hash, versions and configuration hashes. `sampling-protocol.json` also fingerprints fit arrays, priors, parameter order and starting random state. Configuration hashes include private paths and notes, so they are not a cross-location equality test.

## Parity checks

Build the browser assets, then:

    python scripts/test-science-parity.py --output /tmp/parity-chromium --browser chromium --disk
    python scripts/test-science-parity.py --output /tmp/parity-webkit --browser webkit --disk
    python scripts/test-science-startup.py --browser chromium
    python scripts/test-science-startup.py --browser webkit

The parity script runs the server entry point and a real browser worker on identical synthetic FITS with calibration frames and an exclusion. It requires exact equality of calibrated pixels, PSF arrays, photometry, fit input hashes, light-curve files and final parameters. Plot pixels, timestamps and location notes are not compared.

`--archive PATH --selection PATH --prepare-only` compares calibrated images and PSF and aperture measurements in the first, 32nd and 67th retained frames of a private archive. Keep it outside Git.

The startup script blocks network access during EXOTIC import, compares IERS hashes and Earth-location timing across hosts, and checks a second server interpreter reuses cached reference bytes.

Against unmodified EXOTIC 4.3.1 with native libraries, the wrappers gave byte-identical PSF data, light curves and parameters. The WASM engine reproduced centroids and the normalized curve, with PSF fits near 1e-4 relative and final values within 0.05 sigma. Exact agreement is a reproducibility check, not proof of accuracy.

## Masked pixels

EXOTIC cannot fit a centroid window with NaN or Inf. Finite windows use its original fitter. A masked window with an intact 5x5 core is fitted with the same Gaussian, starting values and bounds on at least 32 finite samples, and the fitted center must keep an intact core. The fitted center is used, not the flux-weighted one. Pixels are never filled and saturated cores are not repaired. This extension is recorded in observing notes and the private `photometry-review.json`.

Unusable cores become missing measurements, which EXOTIC's target badmask and comparison filtering drop. The chronological target search can skip unusable leading images. Comparisons are checked on the starting image and only those that cannot initialize are omitted. A fully unusable target sequence or comparison set stops with a review instruction. The launcher carries that exception past EXOTIC's catch-all, which would otherwise raise an empty-list IndexError. The child uses one captured log stream, and retries archive the earlier log first so old counts cannot advance new progress.

## Frame screening

The timeline below the contrast controls scrubs every frame. **Play** has **Normal** and **Fast**. Playback stops on Pause, navigation, scrubbing, exclusion changes, a hidden tab, the end, an unreadable frame or a failed preload. It never changes which frames EXOTIC uses. Zooming above 1x requests full detail, and star selection always uses full pixels. LCO overviews are cached while decoding and for older observations on first use.

**Exclude frames** shows lower-quartile sky background and robust noise in ADU, following [TransitLab's background estimate](https://github.com/ArtTrail/TransitLab/blob/25cbe7d/Services/FitsImageService.cs#L14-L58): the 25th percentile of a regular pixel grid per frame, compared with the group median. Spread is 1.4826 times the MAD, at least 1 ADU. Medians take the sorted middle element, the upper one for even counts. A frame more than eight robust deviations from the group median shows the difference on its card. Sky brightness alone neither flags nor affects reference selection. Pixel defects still appear under **Flagged**. See also TransitLab's [frame flags](https://github.com/ArtTrail/TransitLab/blob/25cbe7d/ViewModels/FrameAnalysisViewModel.cs#L503-L534).

Compatibility checks need at least five frames with matching dimensions, exposure, detector, filter, binning and calibration steps. Unknown exposure and short sequences get measurements without an outlier label. Every readable frame is prepared in the background with the same CCDProc routine and content-identified cache as star selection and reduction. Uploaded pixels stay available under **View, Uploaded images**. Failed corrections must be fixed or the frames excluded. Background failures are reported apart from calibration failures. **Exclude flagged** removes flagged frames, or pick individually.

Checks are cached by screening version and never change FITS files or exclude frames automatically. They are not a cloud detector or a quality score. Bulk exclusion and star selection wait for screening to finish. Interrupted preparation resumes from cache.

## Comparison diagnostics

Browsing frames in **Select stars** keeps the reference frame, target and comparisons. Coordinates belong to the reference image. **Return to reference frame** restores editing. **Use this frame as reference** asks before clearing selections.

Checks run in the background, and edits are debounced by 500 ms. Calibration, plate solving, catalog lookup and suggestions still lock selection while they run.

Choosing target and comparisons starts the check. The server tracks the field through retained frames with astroalign and measures each comparison with a fixed aperture and local sky. It reports coverage, SNR, FWHM, saturation and relative scatter. Saturation limits come from headers or detector data, and unknown ones are marked.

Relative scatter compares a median-normalized comparison with the median of the other comparisons, never the target. It needs at least two comparisons and five measurements. Saturated measurements are left out. With two comparisons the culprit is ambiguous.

The check uses uploaded pixels (the green channel for Bayer) without new calibration. It is not EXOTIC photometry. Flags (unmeasurable or saturated in over half of tracked frames) are advisory and need at least five tracked frames and 80% alignment. Otherwise candidates stay with a warning. Positions outside the earliest retained frame are removed when alternatives exist, since EXOTIC cannot start from them. Removing a comparison reuses saved measurements if reference, target, exclusions and review revision match. Reload restores an active check. Starting EXOTIC, cancelling or removing the upload cancels it. It runs in the selected location.

EXOTIC still needs 1 to 10 input comparisons. It tries them across photometry settings and may pick its no-comparison fit if scatter is lower. Empty input is unsupported in its noninteractive FITS flow, and it does not build an ensemble of all ten.

**SNR** in summaries and the gallery is `abs(Rp/R*) / uncertainty(Rp/R*)`, the EXOTIC/TransitLab convention. It is approximate and not a detection significance. Missing uncertainties show an em dash. Old jobs use saved metrics or the primary `FinalParams` output.

## Color cameras

2D raw mosaics with `BAYERPAT` of RGGB, BGGR, GRBG or GBRG work, with integer XBAYROFF and YBAYROFF adjusting the pattern. Previews, plate solving, suggestions and tracking use bilinear green images at full size. Raw pixels stay unchanged. CCDProc runs before EXOTIC's green demosaic. All retained frames need the same effective pattern. Confirm the filter or bandpass first, since green is not Johnson V. Missing or unsupported patterns need outside preparation, and none is guessed.

## Report refit

Choose **I already have a ZIP or report** and upload an EXOTIC `AAVSO_<planet>_<date>.txt`. It needs comma-separated BJD_TDB, normalized flux, positive uncertainty and airmass, plus EXOTIC's orbit, result and filter metadata. A fifth detrending column is ignored. Malformed, nonfinite, duplicate or unordered rows are rejected. The original is kept privately.

Sign into the AAVSO account of the original observer code. Check the recovered orbit and wavelength bounds, then confirm site, telescope, image size and exposure, and review or enter NASA stellar values. Eccentric orbits need the original argument of periastron.

**Start report refit** runs EXOTIC's `-pre -ov` on the four columns without repeating photometry. Orbital priors and the starting transit time come from the report. Limb darkening is recomputed from the stellar parameters and report wavelength bounds. A band name is recovered only when the bounds match, otherwise the band is Custom and the original name stays in provenance. Results may differ from the original. A private manifest records the source checksum and settings. Submission is separate and existing AAVSO records are untouched.

## Transit geometry visualizer

Expand **Transit geometry visualizer** during star selection or after a reduction. It lists your EXOTIC radius ratio, depth, inclination and duration beside NASA PSCompPars values. Period and a/R* are labelled **Fixed input**. Depth on both sides is `100 * (Rp/R*)^2` with linear uncertainty propagation, and the saved native depth is preferred. Duration converts days to hours. Mid-transit epochs are not compared because time systems differ. Other planets' results never appear, and running jobs never show an earlier attempt.

Catalog lookup normalizes name case, validates the response, and retries once under size and time limits. Public rows are cached in the work root for 24 hours. During an outage a row up to 30 days old shows with its date and source. **Refresh NASA values** has a 15-second minimum interval. A missing a/R* is derived from the semi-major axis and stellar radius with Astropy nominal constants, only when positive non-limit values share one publication reference, as do any radius ratio and inclination. A published a/R* wins, and derived values are labelled without invented uncertainty. Missing inputs open the parameter table. A separate local-result request avoids waiting on NASA, and ownership is checked first.

Adjust radius ratio, distance, inclination and quadratic limb darkening, move the phase slider or play the crossing. **Your calculated values** and **NASA values** choose the geometry. Edits never change the comparison values, and late catalog replies do not overwrite them. The model is a circular-orbit illustration with numerical annular limb-darkening integration and never replaces the EXOTIC fit.

## NASA catalog access

The worker launches EXOTIC through an adapter that checks NASA TAP's HTTP status and CSV columns first. Transient failures, malformed responses and NASA's Oracle failure (HTTP 400) get at most three requests with timeouts and backoff. If TAP stays down, the adapter uses NASA's Planetary Systems table export (PS, DOI 10.26133/NEA12). Only the pinned EXOTIC PS queries are supported. The export needs every numeric column, valid names and transit/default flags. The adapter applies EXOTIC's filters and descending publication-date order, including NULLS FIRST. EXOTIC still picks the parameters. The source is logged.

Each observation keeps EXOTIC's selected parameters in a private `nasa-parameters.json` with source, selection version and retrieval time. Retries for the same planet reuse it for 24 hours. If both NASA services fail, a snapshot up to 30 days old is reused with its date logged. A matching EXOTIC `eaConf.json` can be adopted with its original timestamp. Invalid, mismatched, corrupt or expired snapshots need a live lookup. Snapshots are not shared between observations or replaced by the visualizer's catalog. With neither snapshot nor live data the run stops with a retryable message. Parameters are never invented.

## Performance adapters

Aperture trials run in up to two processes using EXOTIC's installed `aperPhot`, `skybg_phot` and `mesh_box`, loaded without the interactive CLI, with the float64 pixels and masks in one anonymous shared buffer. A worker reuses one aperture mask across annulus trials at the same subpixel position and radius. Tracking, centroiding, the full grid, comparison selection and fitting keep their order and parameters. Tests require bit-identical aperture grids against serial EXOTIC, including masked pixels. One-core hosts use the serial function. The [aperture reuse audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/exotic-aperture-audit.md) is in git history.

Alignment still runs EXOTIC's `transformation`. Only its 5x5 sliding median is chunked by row over up to two threads, with reference medians reused by content. The matcher gets separate arrays with identical pixels. Tests cover fallback, dtypes, signed zero, nonfinite and strided input, and cache bounds.

Startup progress reports extraction, FITS checks, image preparation, input checks and exposure timestamps. Steps without a known total show a named activity, not a fake percentage.

## Quick-look curve

During FITS reductions the quick-look curve shows EXOTIC's selected least-squares fit once aperture and comparison selection finish, before clipping and posterior inference. It reads the existing detrended flux, errors and model with no new fit or draws, and shows no uncertainties or SNR. It is not available for report refits. An owner-only endpoint serves an atomically written, bounded private snapshot while the run is active. Snapshots are archived before a new attempt, left out of results and submission packages, and cannot enable submission or mark completion. Preview failures never interrupt EXOTIC.

TransitLab's standalone Quick Look and ensemble fitting need EXOTIC 4.3.2 prerelease APIs. We stay on 4.3.1, and an upgrade needs a separate regression review. See [plate solving](plate-solving.md) and [third-party notices](../THIRD_PARTY_NOTICES.md).
