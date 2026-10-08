# Additional review and refitting tools

These tools help inspect an observation. EXOTIC 4.3.1 continues to perform
calibration, photometry, comparison optimization and the scientific transit fit.
A successful solve or reduction does not certify the observation's accuracy.

## Frame screening

**Exclude frames** shows median sky background and robust pixel noise in ADU.
Sequences with at least five frames of matching dimensions, exposure, detector,
filter and binning are compared against a local background trend, using up to five
chronological peers on each side and excluding the frame being checked. A robust
[Theil-Sen slope and joint median intercept](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.theilslopes.html)
allow ordinary smooth sky changes without treating a whole night as one constant
background. At least two earlier and two later peers are required; timestamped
sequence boundaries and frames lacking this support remain unclassified.

A warning requires a departure greater than five times the larger of local
residual scatter, robust pixel noise and 1 ADU, and greater than both 5 ADU and
5% of the larger absolute background level. These are conservative advisory
thresholds, not photometric significance or scientific rejection criteria. The
pixel-noise floor is not divided by the number of sampled pixels. If the entire
group lacks timestamps, matching-frame median/MAD statistics use the same floors.
Unknown exposure and short sequences receive measurements without an outlier
classification. Warnings report the ADU difference and expected level.

Checks are cached by screening version; older flags are recomputed on the next
review request. They never change original FITS files or automatically exclude
frames. Background changes may arise from clouds, moonlight, pointing or detector
effects. This is not a cloud detector or a scientific quality score.

## Comparison diagnostics

In **Select stars**, choose your target and comparisons, then press
**Check selected comparisons**. The server tracks the reference field through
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
images), without applying new calibration. It is advisory, not EXOTIC photometry.
Changing the reference, star coordinates or exclusions selects a separate saved
result. Reloading restores an active check. Starting EXOTIC, cancelling the job or
removing the upload cancels it. All work runs on the server.

## Color-camera images

Two-dimensional raw FITS mosaics with `BAYERPAT` of RGGB, BGGR, GRBG or GBRG are
supported. Integer XBAYROFF/YBAYROFF values adjust the effective pattern. Previews,
plate-solving, suggestions and tracking use bilinear green-channel identification
images at the original dimensions. Raw science and calibration pixels remain
unchanged. EXOTIC applies its native calibration and then green demosaicing during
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
Adjust planet/star radius ratio, orbital distance, inclination and quadratic limb
darkening; move the orbital-phase slider or play the crossing. **Load NASA geometry**
loads available catalog geometry, while limb-darkening controls remain illustrative.
The model assumes a circular orbit and uses numerical annular integration for
limb darkening. It is labeled as an illustration and never replaces the fitted
EXOTIC light curve or changes reduction settings.

## Version compatibility

TransitLab's advanced Quick Look and ensemble fitting options require EXOTIC
4.3.2 prerelease APIs. They are not exposed with our pinned, supported EXOTIC 4.3.1.
An engine upgrade requires separate dependency and scientific regression review.
See [plate solving](plate-solving.md) for previously ported solver and comparison
suggestion features, and [third-party notices](../THIRD_PARTY_NOTICES.md) for attribution.
