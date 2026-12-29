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
