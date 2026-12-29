# Roman forced photometry and event positions

Use the [image path](roman-cli.md) when you need light curves from Roman WFI Level 2 exposures, control over source positions, or a check on which star changed brightness. The [WFI reader](roman-wfi.md) validates the calibrated ASDF arrays, geometry, time and spacecraft state. Keep one detector and one observing field per run. A single exposure measures a scene. Discovery searches need a time series.

## Run on calibrated images

From the repository root, supply local files and a CSV with `source_id,ra_deg,dec_deg` in ICRS degrees. Omit `--sources` to use detections on the first frame.

```sh
python scripts/roman.py run archive --images data/*_cal.asdf \
  --sources stars.csv --max-sources 1000 --ramp-policy recovered --offline
```

For public commissioning data, use the [rehearsal roster](roman-wfi.md#reproduce-the-commissioning-roster). The first three field 3 visits on WFI06 provide one short test of the reduction.

```sh
python scripts/roman.py run archive --program 1054 --product image \
  --detector WFI06 --band F146 --visit 0105402002001002003 \
  --visit 0105402002001002009 --visit 0105402002001002015 \
  --sources services/worker/app/roman/data/rehearsal_sources.csv \
  --max-sources 1000 --max-exposures 15 --ramp-policy recovered \
  --cache runtime/roman-cache --progress
```

Record the product revision, checksums, calibration contexts and mask policy. In a separate run use `--ramp-policy strict` to measure sensitivity to flagged pixels. The `partial` policy can retain finite slopes based on the unsaturated part of a ramp. Check the [flag definitions and caveats](roman-wfi.md#pixel-selection), especially for commissioning jitter. Every policy rejects `DO_NOT_USE`. A result with no strict coverage needs an explicit qualification.

## From pixels to flux

1. **Reference list.** Blind selection uses 256-pixel tiles, robust local sky levels, a threshold of six times the delivered pixel error and at least three times the tile's robust dispersion. Morphology, fitted centers and signal-to-noise determine the ranking. Close, resolved peaks get a joint centroid fit. The list is frozen for later frames. A source invisible on the initial frame, including a faint object magnified only later, can be missed. Supply a deeper external list to measure such sources.
2. **Positions.** The worker propagates catalog proper motion using `pmra_masyr` including the cosine of declination, `pmdec_masyr` and Julian `ref_epoch`. It projects each star with GWCS. Reciprocal matches within 1.8 pixels constrain a robust translation with at least four anchors. With at least 20 well-distributed anchors it fits an affine correction. Weak or inconsistent matches leave the calibrated WCS unchanged. The summary records the mode, support and residuals where fitted. The measured photocenter is a diagnostic. Each forced position stays fixed during flux fitting.
3. **Response.** The worker fits the widths and positions of high-S/N isolated stars with a pixel-integrated Gaussian. With at least 80 bright, phase-diverse references it adds an empirical residual grid sampled four times per pixel. A field with at least 540 such stars can support nine spatial nodes, with sparse nodes shrinking toward the pooled grid. Each sampled pixel phase has unit sum. Sparse fields use the measured Gaussian or a disclosed 0.7-pixel width assumption. Inspect `provenance.psf` before interpreting small flux changes.
4. **Scene.** The fit uses a 13 × 13 native-pixel stamp, the target, nearby roster stars and additional detected peaks within six pixels. A plane models the sky. Iterative weighted least squares includes the delivered errors, a robust additive term for unresolved sky structure and downweighting of large isolated residuals. The reported PSF error includes covariance with the fitted neighbors and sky. Signed amplitudes are retained.
5. **Two aperture checks.** A 2.5-pixel circular aperture uses exact fractional areas and a 4–6 pixel annular median for the independent measurement. If its aperture is masked, that diagnostic is missing. A second estimate subtracts the fitted neighbors and plane, sums the remaining target light and divides by the fitted response inside usable aperture pixels. It propagates the shared pixel noise through the subtraction and sum. This estimate can reduce sensitivity to phase-dependent PSF errors.
6. **Estimator selection.** Selection is per star, detector and filter for the entire input series. Use the corrected aperture only with at least four usable epochs, median excess sky noise over three times the typical delivered pixel noise, nearest modeled source at least 2.8 pixels away, modeled spillover below 10%, and over 75% aperture response retained throughout the usable epochs. Otherwise use the forced PSF. A refresh can change the estimator as coverage changes. Compare the preserved individual measurements across revisions.
7. **Ensemble.** Each detector/filter group uses the median of per-star log flux ratios from stable, adequately measured comparison stars, excluding the target itself. Fewer than three comparisons leave the frame scale at one. For small science rosters the image workflow adds up to 32 comparison candidates, excluded from the science output. With enough references, separate subsets of stars train and validate a correction for detector position and subpixel phase. The worker applies it to a disjoint set only when held-out median absolute scatter improves by at least 10%. Scale uncertainty contributes to the final error.

The response calibration is local to this implementation. The [IPAC MSOS photometry pipeline](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-photometry-pipelines) describes mission processing, including deeper reference images. The [commissioning catalog paper](https://arxiv.org/abs/2612.19240) describes empirical WFI PSFs and their limitations. A single exposure cannot fully separate optical variation, jitter, color, detector response and unresolved companions.

### External PSF

Use `--psf /path/to/library.fits` for a local [RST1PASS STDPSF](https://www.stsci.edu/~jayander/RST1PASS/LIB/STDPSFs/STDPSF_BREAKDOWN.txt) grid. This reader supports 101 × 101 profiles at four samples per detector pixel. It checks the internal WFI detector and filter number, uses cubic response interpolation and bilinear field interpolation, and records the SHA-256 digest. Library normalization is preserved. Choose the appropriate color variant for a broad band. The [WFI06 G146 file](https://www.stsci.edu/~jayander/RST1PASS/LIB/STDPSFs/F146/STDPSF_RST_G146_WFI06_5x5_101x101.fits) was checked with digest `3ae5084bb4d52f9a389d4e9b4f309e908f785fa296d17e41764c43ad1944d17c`. No library is downloaded during extraction.

## Read the measurements

The [Python API](../services/worker/app/roman/photometry.py) processes one detector at a time. From `services/worker`, the following example expects a local `data` directory and a roster. Use a fresh output directory when changing inputs or the extraction configuration.

```python
from pathlib import Path
from app.roman.ingest import read_sources
from app.roman.photometry import build_curves, extract_frame, select_comparisons
from app.roman.wfi import read_frame

stars = read_sources(Path("stars.csv"))
controls = []
products = []
for index, path in enumerate(sorted(Path("data").glob("*_cal.asdf"))):
    with read_frame(path, allow_recovered_jumps=True) as frame:
        if index == 0 and len(stars) < 30:
            controls = select_comparisons(frame, stars)
        target = Path("measurements") / (path.stem + ".npz")
        measured = extract_frame(
            frame, [*stars, *controls], exposure_id=path.stem, save_to=target
        )
        print(measured.summary())
        products.append(target)
    del frame, measured

curves = build_curves(products, stars)
```

The [cache](../services/worker/app/roman/photometry_cache.py) stores numeric rows, a local sky transformation and optional stamps in compressed groups of 32. Writes use atomic replacement. Curve assembly skips the stamp arrays. Localization decompresses only the target group. With `keep_stamps=False`, the time series remains available but later pixel localization requires re-extraction. Source IDs and astrometric fingerprints guard against mixing rosters. Duplicate exposure IDs and incompatible signal units fail the build.

| Quantity | Meaning |
| --- | --- |
| `flux`, `error` | Signed direct flux and propagated one-epoch error after comparison-star correction |
| `reference_flux` | Median of valid direct measurements in each detector and band |
| `extras.difference_flux` | Signed direct flux minus the scalar reference. A long event can bias the median. |
| `extras.raw_flux`, `raw_error` | Selected measurement before ensemble correction |
| `psf_flux`, `psf_error`, `scene_flux`, `scene_error` | Original forced fit and corrected aperture in image units |
| `aperture_flux`, `aperture_error` | Independent aperture including nearby light |
| `scene_aperture_used`, `ensemble_scale`, `spatial_scale`, `comparison_count` | Estimator and calibration diagnostics |
| `x_px`, `y_px`, `centroid_dx`, `centroid_dy` | Forced position and linearized photocenter displacement in pixels |
| `neighbors`, `nearest_px`, `blend_fraction` | Local modeled scene. Undetected blends remain possible. |
| `core_dq`, `mask_dq` | Raw central DQ and bitwise union of DQ over the stamp |
| `information_fraction` | Fraction of squared PSF response on usable pixels |
| `reduced_chi2`, `effective_chi2` | Residuals relative to delivered errors and to the final robust weighting |
| `confusion_noise`, `confusion_ratio` | Estimated additive sky structure and ratio to typical pixel uncertainty |

Flux units follow the calibrated pixel scale and the chosen response normalization. A sum over pixels in MJy/sr requires the appropriate solid angle and calibration for an absolute flux density. Treat these curves as relative photometry. The worker uses BJD_TDB only with complete timing, falling back to MJD_UTC for the entire star otherwise. It preserves UTC and, when available for every epoch, the midpoint observer position in barycentric kilometers.

Measurement quality is a separate unsigned mask. Zero denotes a usable point. Bits 1, 2, 4, 8, 16 and 32 respectively flag an incomplete detector stamp, missing core information, insufficient pixels, strong degeneracy, a failed fit and more than 12 neighbors. Invalid observations stay in the curve. Check the masks, PSF model, context warnings and control stars independently of a search score.

## Identify the variable star

Pass exposure IDs for the event and comparable reference epochs. Exclude other events and lensing wings. Use `brightening=True` for a positive-flux excursion.

```python
from app.roman.photometry import localize

location = localize(
    products, curves[0].source_id, in_event=event_ids,
    out_event=quiet_ids, brightening=False, save_to=Path("event.npz")
)
```

The [localizer](../services/worker/app/roman/photometry_difference.py) selects a common detector, band and orientation. It pairs distinct exposures by time and fractional pixel phase without reusing a reference. Each image is convolved with the other image's sampled PSF, then the signed difference is shifted to the target origin. Bad-pixel support, propagated errors and empirical pair scatter enter the stack. The optional NPZ holds the reference, difference, error and template. Positive difference pixels indicate the requested event sign.

The fit searches up to 4.5 pixels around the target and includes a residual plane. A noise-equivalent area accounts approximately for correlated pixels. A weak, ambiguous, poorly constrained or dipole-like residual remains `unresolved`. A displacement larger than both 0.55 pixels and three estimated position errors can be `off_target`. A compact peak near zero can be `consistent`. Relative sky coordinates use the first contributing event's local WCS and omit absolute catalog and registration systematics. A coincident difference image cannot rule out an unresolved eclipsing binary. Check alternate apertures, nearby stars, different epochs and independent observations.

## Verification and limitations

```sh
cd services/worker
python -m pytest -q tests/test_roman_photometry.py
ROMAN_TEST_WFI06_ASDF=/path/to/r0105402002001002003_0001_wfi06_f146_cal.asdf \
  python -m pytest -q tests/test_roman_photometry.py
```

The [tests](../services/worker/tests/test_roman_photometry.py) cover signed recovery, joint fits, masked cores, edges, proper motion, sky rotation, timing, independent synthetic transits and brightenings, contaminating eclipses and a constant field. The optional test runs the full detector on the [archived WFI06 fixture](roman-wfi.md#replay-a-real-image-check). The [pixel benchmark](roman-benchmarks.md) also injects before adding Poisson and read noise. The `inject_frame` helper adds signed light to a copy. It preserves the original error and DQ arrays, so generate a new noise realization when testing full sensitivity.

A commissioning check on the 1,000-star rehearsal roster used the 15 images in the three visits above with recovered jumps. The first eight images informed development. The next seven were checked separately. For stars with at least 75% valid coverage, the median per-star standard deviation divided by the mean was 1.66% over the first eight images (939 stars), 1.51% over the next seven (902 stars) and 1.65% over all 15 (905 stars). The pure PSF comparison on those groups gave 2.18%, 2.14% and 2.25%. This small, selected commissioning sample measures short-term repeatability under one mask policy. It cannot establish survey completeness, a false-positive rate, transit sensitivity at longer periods or a planet discovery.

### Replay a synthetic event on observed backgrounds

Place the 15 calibrated files for the visits above in one directory and use the local G146 file described under [External PSF](#external-psf).

```sh
cd services/worker
ROMAN_TEST_WFI06_SERIES=/path/to/calibrated \
ROMAN_TEST_G146_PSF=/path/to/STDPSF_RST_G146_WFI06_5x5_101x101.fits \
  python -m pytest -q tests/test_roman_photometry_series.py
```

The [replay test](../services/worker/tests/test_roman_photometry_series.py) uses an independent template for injections into the five middle images. The pipeline estimates its PSF independently from each resulting frame. In the December 29 rehearsal the unchanged control stayed unresolved. The artificial −450 DN/s excursion localized 0.14 pixels from the input target. An artificial +600 DN/s source offset by (+3, −1) pixels localized at (+3.00, −1.03). These strong simulated signals test attribution on a crowded background with real masks. They do not measure shallow-event completeness. The noise and mask reflect the original illumination.

A changing neighbor can cause apparent variability of the opposite sign on a forced target. Inspect `opposite_sign` when the primary fit is unresolved. The localizer records signed support for each pair, a registration uncertainty floor and any flagged central pixels. Interpret a detection dominated by a single pair with particular caution.
