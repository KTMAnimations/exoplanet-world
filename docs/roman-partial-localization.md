# Locating a change during an incomplete Roman brightening

The primary localization needs a comparison outside the event. When every available exposure could be magnified, its status remains `unresolved`. The supplementary `localization.variation` asks a narrower question. Where did the light change between the times the original fit predicts a higher state and the times it predicts a lower state?

A position consistent with the target means that the change could come from light at the forced coordinates. An unresolved neighbor, stellar variability, pointing changes or detector effects could also explain it. The same fitted profile determines the sample split, and the same observations supply the pixels. This check cannot establish an unlensed flux, validate a lens model, or independently detect a planet.

## Interface

Call `app.roman.partial_localization.localize_change(measurements, curve, signal, save_to=path)` with the cached WFI measurements, the corresponding image light curve, and the frozen signal. The optional stamp path must be separate from any primary image. Omitting it leaves the saved run unchanged.

The JSON-safe result includes its own `status`, `reason`, `warnings`, `selection`, `diagnostics`, `pair_count` and fitted offsets. The caller attaches this result under `variation` without replacing the primary verdict. All outcomes have `conditional=true`, `baseline_measured=false`, `independent_detection=false` and `reference_role=predicted_fainter_state`.

- `consistent` means the difference photocenter is compatible with the forced position.
- `off_target` means the changing light is significantly displaced. Check the direction, separation, uncertainty, neighboring sources and residuals.
- `unresolved` means the comparison is inapplicable, lacks support or fails a stability or association check. Numeric diagnostics may remain available even when a quality check withholds classification.

The optional NPZ contains the PSF-matched bright-minus-faint difference, the predicted-fainter stack in `reference`, the propagated error and the effective PSF template. The reference can contain magnified light. Use the paired exposure IDs to inspect the native stamps. The presence of an image does not imply a resolved result.

## Which exposures enter

1. Use a single incomplete brightening in one filter. Reject periodic signals, dips and events with a valid standard reference beyond the greater of the full width at half maximum and twice the Einstein crossing time. Require at least 12 valid, nonoverlapping integrations, including four inside the half-maximum window.
2. Evaluate the frozen single-lens magnification excess, averaged over each exposure, with the original epoch, impact parameter, Einstein time and optional finite-source radius. Divide by the instantaneous peak excess. These dimensionless values describe the predicted shape. Their differences are fractions of the **peak excess**, unrelated to the measured percentage change in total flux.
3. Select the highest and lowest thirds of that sequence, with at most 32 exposures per side sampled uniformly in rank. Measured brightness plays no role in ranking. Require at least 0.05 separation between the closest tails and at least 0.10 between their medians. A weak geometry or negative fitted blend raises a warning. The lens flux decomposition is unnecessary for this spatial test.
4. Verify the selected exposure IDs, source identity and coordinates, filter, integration length and timestamp against the image cache. Share the primary [photometry](roman-photometry.md) pairing algorithm, which keeps detector, orientation and filter fixed, matches pixel phase and time, and uses each exposure once. The two sets need at least four usable disjoint pairs with median profile difference of 0.10 or greater.

## Checking the position

The primary estimator subtracts sky and corrects throughput, cross-convolves the native stamps with each other's PSFs, and propagates masks and noise. It searches for a positive difference over the local field and accounts for registration error, correlated pixels and residual scatter. A high signal-to-noise ratio on this difference alone does not quantify the probability of lensing.

The supplementary check requires signed matched-filter support of at least one noise unit in at least two thirds of pairs, with a minimum of three. One pair supplying more than 60% of the summed positive support blocks a resolved verdict. Read the DQ bit union, counts of flagged cores in each group, masked fractions, information retained, neighboring sources and residual warnings.

When saved throughput measurements are available, the check reproduces the full position with that calibration. It then refits the image without the nearest pixel to the fitted peak and after removing each disjoint pair in turn. These fits retain the original pairing, calibration and registration floor.

- `unmasked_peak_pairs` counts pairs with support at the fitted peak after PSF matching. Sparse coverage triggers a warning. If the central-pixel omission changes the verdict with sparse support, or changes it to the opposite resolved classification, the result is unresolved.
- `leave_one_pair_out` reports counts, minimum fitted signal-to-noise, largest offset and largest shift. A contradictory resolved position or loss of the same classification in at least half of the trials makes the result unresolved. Lesser sensitivity raises a warning.

These thresholds support review. They have no calibrated population false-alarm rate. Nearby exposures can share systematics even though the pairs never reuse a measurement.

## Controlled checks

A stress run used 20 realizations of each synthetic scene in the test module, with seeds 670 through 689. All 20 on-target brightenings were spatially consistent. All 20 neighboring brightenings were displaced, with a maximum location error of 0.038 pixel relative to the simulated neighbor. Flat scenes, single-exposure outliers and heavily masked stamps all remained unresolved. All 240 single-pair deletions across the 40 varying scenes retained the correct classification. These bright, idealized trials test implementation behavior. They do not estimate completeness in crowded Roman fields.

The seed 688 regression puts a shifted PSF across a stamp boundary. Interpolating continuously across that edge prevents a jump in the residual function from trapping the fit at an integer grid position.

## Commissioning replay

Both F146 signals below lacked a usable standard reference. The primary localization remained unresolved. The table describes only the conditional spatial fit. Offsets and their formal uncertainties are in detector pixels.

| Source | Pairs | Offset | Difference S/N | Peak pixel retained | Offset with peak omitted | Stable pair deletions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2442625 | 10 | 0.042 ± 0.115 | 9.37 | 3/10 | 0.031 | 10/10 |
| 1956834 | 9 | 0.072 ± 0.145 | 5.76 | 2/9 | 0.073 | 8/9 |

Both changes were spatially consistent with their target coordinates. Every retained core carried DQ bit 4. The fits had large spatial residuals, weak geometry and negative blended fluxes. The least favorable single-pair deletion for 1956834 lowered the difference S/N to 4.99. Neither spatial result supplies independent evidence for an exoplanet. Inspect strict-mask reductions and seek further observations outside the event before interpreting the source physics.

Run the synthetic tests with the worker environment installed. Set `ROMAN_TEST_PARTIAL_REVISION` to the absolute path of the optional 35-exposure image revision to enable the read-only replay. The revision must include the two saved curves, fitted signals and inventory, with its original measurement cache alongside it.

```sh
cd services/worker
../../.venv/bin/python -m pytest -q tests/test_roman_partial_localization.py
```
