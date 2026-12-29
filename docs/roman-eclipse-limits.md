# Reading eclipse limits

A repeating dip can be one of two eclipses per orbit. Check **both** rows before interpreting a quiet secondary search. For example, a faint blended binary may show little at phase 0.5 of the reported period while its two eclipses alternate at twice that period. If their depths are equal, the parity test cannot distinguish those eclipses from repeated transits.

| Row | Frozen centers relative to the detection epoch | Quantity |
| --- | --- | --- |
| `secondary` | (n + 0.5) P | Depth of a circular, half-phase eclipse at the reported period P |
| `odd_even` | 2nP versus (2n + 1) P | Even depth minus odd depth for an orbital period of 2P |

The integer n includes negative cycles. Moving the epoch by one P reverses the sign of the difference and preserves its magnitude. The `even` and `odd` rows expose the component depths. These measurements run on demand in result detail and evidence exports. They leave the original search, flags and candidate ranking unchanged.

## Using the diagnostic

From the worker environment, use a periodic signal from `search_transits` and its original light curve.

```python
from app.roman.eclipse_limits import eclipse_limits

observed = eclipse_limits(curve, signal)
held_out = eclipse_limits(later_curve, signal, later=True)
```

The observed calculation ends at the original observation cutoff when recorded. Later measurements require the same source, filter and time standard. Only exposures starting strictly after the cutoff and eclipses whose first contact follows it can contribute. The period, epoch, duration and ingress fraction stay fixed. Large propagated timing errors trigger a warning. A timing offset, eccentric orbit, different eclipse duration, transit timing variation, dilution or imperfect detrending can hide a signal.

## Interpreting the numbers

Depth is a fraction of local observed flux. Dimming is positive. A `_ppm` suffix gives parts per million. A `_fraction_primary` suffix divides by the original reported primary depth, with no propagation of that denominator's uncertainty. At half the orbital period the reported primary can itself mix two depths. Ratios can exceed one.

- `depth`, `depth_err` and `snr` describe a signed fit, its estimated standard error σ and their ratio.
- `upper_95` estimates an upper bound given the measured depth d. For a dip it is max(0, d) + 1.645σ. For a contrast it is |d| + 1.960σ, the larger absolute endpoint of a two-sided 95% interval.
- `sensitivity_90` projects the amplitude needed for at least 90% local Gaussian detection power at the **same** sampling and noise. It equals (threshold + 1.282)σ. Reference thresholds are +6σ for a dip and ±3.5σ for the contrast. The original vetting statistics use different windows and may disagree.
- A row with `status: unavailable` has no quantitative limit. Read `reason`. A brightening at 6σ or stronger contradicts the dip model, so its signed fit remains visible and the bound and power projection are withheld. Overall `partial` means only one of the two tests has a limit.

These are conditional Gaussian estimates. Search selection, noise estimation, correlations across windows and uncertainty in the assumed shape and timing can change coverage. The calculations provide no survey completeness estimate, global false-alarm rate or probability of a planetary origin.

## Window and noise checks

The calculation uses the original quality and filter rules, removes duplicate times and masks earlier candidate windows. It detrends outside both eclipse families. The exposure-integrated trapezoid uses the fitted ingress fraction or a flagged fallback of 0.06. Each disjoint half-cycle needs two samples at 5% or more of peak template response and two baseline samples on **each** side. Baseline exposures lie outside 0.65 durations from center, with midpoints within two durations and the assigned half-cycle.

Each weighted fit includes a local intercept and slope. Depth errors include covariance with the intercept and increase with excess residual scatter. The individual depth estimates combine with inverse-variance weights. Their combined uncertainty uses the larger of event scatter inflation and a duration-bin noise factor, each floored at one. Fewer than eight populated noise bins with at least two points per bin prevent a limit. Parity errors combine in quadrature. Compare `event_count` with `events_sampled` and `events_in_span` to distinguish usable, sampled and expected centers. The individual series report a weight-based `effective_events` count.

## Checks on published light curves

Using the [offline Kepler controls](roman-controls.md), the Kepler-10 b discovery-quarter conditional upper bounds were 13.5 ppm at half phase and 41.9 ppm on the absolute alternating difference. Holding that ephemeris fixed in quarter 2 gave 7.6 and 26.6 ppm. The eclipsing binary KIC 10661783 produced alternating differences at 23.4σ and 27.9σ. Both quarters showed a strong brightening at half phase of the reported period, so neither yielded a valid dip limit there. These selected examples exercise the diagnostic. They cannot predict Roman performance.
