# Roman sampling and measured scatter

Read `coverage.json` for a run's **observed sampling** and **empirical flux scatter**. Use [injection and recovery](roman-benchmarks.md) to estimate detection efficiency. Strong coverage alone gives no assurance that a transit is detectable or planetary.

The worker computes this evidence while staging the same input curves used for search. From `services/worker`, the following reads one saved revision without running a search.

```python
from pathlib import Path

from app.roman.coverage import summarize
from app.roman.files import load_curve

revision = Path("path/to/r000001")
coverage = summarize(
    load_curve(path) for path in (revision / "sources").glob("*/*.npz")
)
```

Pass one `LightCurve` per unique source. The optional `cancel` callback can raise to interrupt before processing or between curves. Version 1 returns a JSON-safe dictionary. Statistical summaries contain `count`, `p16`, `median` and `p84`. Each source contributes at most one value per statistic. These percentiles describe the source distribution. They are unsuitable as confidence intervals. A count of zero gives null percentiles.

## Which measurements contribute

- `sources`, `measurements` and `valid_measurements` count the entire input. Native validity requires zero quality flags, finite flux and finite positive uncertainty and exposure duration. The model requires finite times. `valid_points` describes native valid row counts per source across all filters, including zeros and repeated times.
- For the remaining metrics, reconstruct direct flux from difference flux only with a measured reference. Exclude nonfinite reconstructed values. At identical timestamps in the same filter, retain the lowest reported uncertainty, breaking ties by input order. Select the filter with the most distinct remaining times, breaking ties by filter name. This choice describes the best-sampled band and can differ from a search configured to prefer a specific filter.
- `usable_sources` requires at least 12 distinct primary-band measurements, a positive finite median direct flux and a time span no longer than one million days. `excluded` counts one reason for each ineligible source. A short or sparsely sampled eligible source still contributes to the window denominator.
- `primary_points` and `primary_span_days` summarize selected samples and elapsed first-to-last time. `primary_bands` lists the 32 most common primary filters, with remaining sources counted in `other_primary_band_sources`.

## Precision

Divide each source's direct flux by its primary-band median and express residuals relative to unity in parts per million. A scaled median absolute deviation (MAD) uses the factor 1.4826022. Stellar variability, drift and extraction systematics remain in the data. No detrending, event masking, clipping or noise extrapolation is applied.

| Field | What a source contributes |
| --- | --- |
| `median_error_ppm` | Median reported per-measurement uncertainty relative to the median direct flux. Unreported uncertainty in a difference reference is unavailable. |
| `adjacent_pairs`, `adjacent_spacing_minutes` | Number of consecutive pairs separated by at most 30 minutes, and their median spacing if available. |
| `adjacent_scatter_ppm` | Scaled MAD of consecutive differences divided by √2. Requires at least eight qualifying pairs. Interpretation as single-measurement noise assumes independent, equal-variance Gaussian errors. Positive correlations can suppress this statistic. |
| `two_hour_bins` | Number of complete non-overlapping bins with at least four distinct valid measurements. Each gap over 30 minutes starts a new segment. Anchor the first bin at the segment's first midpoint. Require a midpoint at or beyond the bin end and exclude that end from the bin mean. Discard partial bins. |
| `two_hour_scatter_ppm` | Scaled MAD **across** the arithmetic means of at least five complete two-hour bins. This measures variation of bin means, including changes across visits. A small number of bins gives a noisy estimate. |

## Two- and three-event windows

For each eligible source, `window.periods` evaluates 0.5, 1, 2, 3, 5, 7, 10, 20 and 30 days. For each period, 1,024 equally spaced phases have a deterministic fractional-step shift derived from the source ID. The shift avoids aligning every source to the same grid boundary. Each source has equal weight, independent of brightness, measurement count and inferred transit depth.

An event qualifies when all two hours lie inside one contiguous segment of valid primary-band exposure midpoints. Gaps above 30 minutes split segments. A segment from time `a` through `b` supports event centers in `[a + 1 hour, b - 1 hour)`. The half-open convention gives a segment of exactly two hours zero phase measure. A tolerance of one billionth of a day accommodates rounding of absolute timestamps. Empty cycles contribute nothing. Two observed transits can be separated by many unseen cycles.

- `window.sources` counts eligible sources evaluated. `excluded_sources` counts ineligible sources. `unsampled_sources` counts eligible sources outside the sample.
- At each period, `trials = window.sources × window.phases`. `two_events` and `three_events` count source–phase pairs with **at least** two or three qualifying events. Divide by trials for `two_fraction` and `three_fraction`. Fractions are null when trials are zero.
- A continuous 68-hour visit supports a 66-hour range of event centers. At a one-day period, all phases allow two events and 75% allow three. A 5.22-hour commissioning visit yields zero repeat coverage even at the shortest period. A ten-point source is excluded from this calculation.

This is a sampling-only calculation conditional on periodic two-hour events. It omits orbital inclination, finite-integration effects, timing variations, transit shape, signal strength, out-of-event baseline requirements and selection by the search. Narrow windows can fall between grid points. Phases share observations, so a binomial interval treating trials as independent is inappropriate.

## Resource limits and reproducibility

The worker reads each curve once and folds the supported time intervals onto the phase grid. Per-curve workspace scales with the number of measurements plus the phase grid, independent of the length of seasonal gaps.

Totals and eligibility counts are exact. Up to 4,096 sources contribute to native-count percentiles. Separately, up to 4,096 eligible sources contribute to filter counts, remaining percentiles and window trials. Larger inputs retain the lowest source-ID hash priorities in each population. The `sampling` object lists the method, limit, contributing counts and omitted counts. The same unique IDs give the same sample regardless of input order. This sampling describes the supplied roster and makes no correction for how that roster was chosen.

## Shared exposure checks

`exposure_checks` highlights detector exposures where many stars change together. This is a review aid. It leaves the original source measurements, quality flags, noise estimates, coverage statistics and search rankings intact. A change in pointing, field coverage, blending, detector response or calibration can produce a flag. A common astrophysical cause is also possible. Inspect the pixels and observation metadata before deciding how to interpret the exposure.

The check uses native, direct WFI photometry and the corresponding per-exposure detector catalogs. Ordinary time-series uploads and synthetic curves without the native extraction metadata do not produce a field check. Native data require unique Roman detector exposure IDs with matching filters. The same timestamp alone cannot establish an association. Separate detectors and filters have separate comparison populations. The diagnostic refuses mixed reduction origins or clocks. Where supplied, detector numbers must match the exposure IDs. UTC midpoints must agree within 0.5 s, with a 5 s allowance for source-dependent arrival times when using the curve clock. Valid integration times must agree within 0.05 s.

### How to read the summary

- `assessed` counts sampled exposures with enough reference stars for the retention check. `ratios_assessed` counts the subset with enough valid positive fluxes to measure the field ratio. `unassessed` counts other sampled exposures. `flagged` counts each suspect exposure once.
- `status` is `measured` for full assessment, `partial` for sampling, exclusions or incomplete ratio coverage and `unavailable` when nothing can be assessed. Zero flags under limited coverage provide no assurance about unassessed exposures.
- `examples` contains at most 20 flagged exposures. They are sorted by the largest normalized threshold exceedance and then by exposure ID. The score orders examples only. It has no probability interpretation.
- In each example, `sources` counts sampled stars with a supplied row for that ID. `valid` and `valid_fraction` count all unrejected measurements, including zero and negative direct flux. `positive` and `positive_fraction` require positive valid direct flux. Both fractions use `sources` as their denominator. Missing rows do not count as rejections.
- `reference_stars` counts stars that qualify for the retention check. `comparisons` counts positive measurements with four or more other positive reference epochs. When fewer than 64 comparisons survive, field ratios and measured scatter are null. The retention test can still identify an epoch with no surviving positive measurements.

### When a few exposures dominate the fit

`flagged_ids` lists all flagged exposure IDs in the assessed sample. The downloadable list uses one ID per line. `weight_by_field` groups the results by detector and filter. For each star with valid fluxes in both sets, divide the sum of inverse squared measurement errors on flagged exposures by the same sum on all valid exposures in the sampled group. The median treats each star equally. The denominator can include epochs with inadequate field coverage to assess. This calculation precedes model weighting, clipping and any allowance for correlated noise.

`majority_weight` counts stars where this share exceeds one half. `majority_with_twelve_remaining` counts how many of those have at least 12 remaining valid measurements. That threshold gives no guarantee of distinct times, phase coverage or a positive baseline. `only_flagged` counts stars with no usable measurements outside the flagged set. These stars do not enter the median.

In a 45-exposure WFI06 commissioning sample, ten early F146 exposures were flagged. The median weight share among stars measured on both sets was 86.3% for catalog PSF flux (391 stars), 3.3% for standard image extraction (548 stars) and 7.4% for uniform slopes (547 stars). Flagged data dominated 391, zero and one, respectively. A partial footprint alone can lower retention. Inspect the images and run a separate comparison before discarding data.

### Reference stars and thresholds

Require at least five supported epochs in one detector and filter and at least 64 reference stars per assessed epoch. A reference star has positive valid flux on at least four epochs. For every source and exposure, withhold the tested point before estimating the reference median, median reported uncertainty and scaled MAD. The uncertainty and scatter must each be at most 10% of the reference median. At least 60% of the other positive measurements must lie within 20% of that median. The last condition keeps a variable with two plateaus from passing solely because its MAD is small.

Each eligible positive flux is divided by its own stellar reference median. The median of these ratios gives `median_ratio`. Their scaled MAD divided by `median_ratio` gives `scatter_fraction`. Typical retention and scatter are medians across at least four other supported exposures of the same detector and filter. `excess_scatter_fraction` is the square root of the positive part of measured scatter squared minus typical scatter squared. All scatter and retention quantities are fractions, so 0.10 means 10%.

| Issue | Review threshold |
| --- | --- |
| Low positive-flux retention | At least 20 percentage points below typical, and under 65% of the typical positive fraction |
| Many valid fluxes are nonpositive | At least 16 such measurements and more than 15% of the valid sample |
| Shift in median flux ratio | A departure from unity above both 0.10 and five times the approximate median error, using 1.2533 times the scaled ratio MAD divided by the square root of the comparison count |
| Excess field scatter | Above both 8% and 2.5 times the typical scatter |

These are conservative screening thresholds. Shared noise, correlated samples and changes in the source population limit the nominal median error. Conditions affecting most epochs may shift the reference itself. No test here calibrates a false-alarm probability or identifies the physical cause.

### Scope and replay

Use the [exposure exclusion test](roman-combine.md#test-sensitivity-to-specific-exposures) to measure how a specific selection affects a completed WFI search. The command requires exact dataset IDs and preserves the original results. Inspect the full selection before deciding what to omit. A single flag by itself is insufficient evidence of a bad measurement.

The diagnostic runs during the existing coverage pass. It retains at most 1,024 sources and 1,024 exposure IDs, independently selected by lowest deterministic hash. Reported counts refer to that sample. Check `sampled_sources`, `sampled_exposures`, `eligible_sources`, `exposures_truncated` and `limitations` before interpreting them. The two fixed-size numeric arrays together use at most 16 MiB. Temporary reference calculations use blocks of 32 stars. A single validated exposure layout may be cached for reuse. No additional pass through the source files is required.

In the seven-exposure F087 rehearsal, the first two WFI06 images yielded 384 and 517 positive valid measurements among 1,000 stars. They had 375 and 503 reference comparisons. Their median ratios were 0.350 and 0.848. The per-exposure relative scatter was 92.3% and 39.9%, against a typical 2.7%. These ratios and scatters describe individual exposures. The separate comparison of visit medians has a different normalization and a different stellar sample. Only these two images were flagged. Their detector catalogs retained zero and 49 positive measurements and were flagged on retention alone. The original 35-exposure F146 image and catalog replays had no flagged epochs in either reduction. These examples check behavior on one field and cannot establish survey-wide specificity.

The optional offline tests accept the extended rehearsal directory via `ROMAN_TEST_EXTENDED_FIELD` and the original 35-exposure revision directories via `ROMAN_TEST_FIELD_F146_IMAGE` and `ROMAN_TEST_FIELD_F146_CATALOG`. From `services/worker`, run `../../.venv/bin/python -m pytest -q tests/test_roman_coverage.py tests/test_roman_exposure_checks.py`.
