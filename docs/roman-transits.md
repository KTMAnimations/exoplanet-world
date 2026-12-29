# Roman transit searches

The worker screens one star at a time for repeated and isolated dimmings. The output is a set of signals to investigate. A folded dip can be a planetary transit, an eclipsing binary, a blended neighbor, a variable star or a reduction artifact. Even a highly repeatable signal needs source localization, catalog checks and independent review.

## First analysis

Use the [Roman CLI](roman-cli.md) to search a roster and export the measurements, diagnostics and figures. For a local algorithm check, start in the repository root with the worker dependencies installed.

```bash
PYTHONPATH=services/worker .venv/bin/python - <<'PY'
from app.roman.benchmark import demo_curve
from app.roman.transit import TransitConfig, search_transits, calibrate_transit

curve = demo_curve("transit", seed=1420)
result = search_transits(curve, config=TransitConfig(max_period_days=10.0))
for signal in result["signals"]:
    print(signal["kind"], signal["epoch"], signal["period_days"], signal["flags"])
    if signal["period_days"]:
        test = calibrate_transit(curve, signal, trials=99, seed=1420)
        print(test["status"], test.get("p_value"), test.get("ci95"))
PY
```

The example uses synthetic data. Use `search_transits(curve, config=...)` on an ingested `LightCurve` to run the same analysis on measured data. Save the complete returned dictionary, original input and worker version. `transit_series(curve, signal)` reconstructs the selected measurements, detrended flux and errors relative to a unit baseline, the native flux trend, the exposure-averaged transit template and indices into the original input.

## Coverage and units

- Times stay in the input time system. Epochs and periods use days, durations use hours and exposure lengths use seconds. A depth of `0.001` means 1,000 parts per million of the measured light. Supply a consistent barycentric clock before combining observatories or seasons.
- Use direct linear flux or signed difference flux with its matching measured reference flux. Ensure supplied uncertainties include the relevant reference and calibration uncertainties. The worker does not estimate reference covariance.
- Only finite measurements with positive errors and exposure lengths and zero quality flags enter the scan. Duplicate times in one filter contribute once, selecting the smaller uncertainty. Counts appear in `diagnostics`. At least 12 distinct valid points in one band are needed.
- The worker prefers F146 when it has at least 20 usable rows or as much coverage as any other filter. Otherwise it selects the most sampled band. Additional filters provide a depth consistency check at the measured ephemeris. To search each scientifically useful band independently, subset the observations by band and retain the multiple-search accounting.
- A short initial delivery can support one resolved dip with local baseline on both sides. A period requires at least two separate covered events with independent evidence. Windows in a data gap count as unmeasured. A missed event with no observations carries no negative evidence.

## Search method

The [configuration](../services/worker/app/roman/transit.py) defaults to 0.5–10 days, up to three signals and detection thresholds of 7 for periodic events and 8 for isolated dips. These are screening statistics. They have no universal conversion to false-alarm probability.

1. Estimate a robust local linear baseline within observing stretches. The default half-width is 0.55 days. Iterative bisquare weights apply to the baseline fit. The measured fluxes remain intact for depth fits. The error scale can increase using the dispersion of adjacent differences. A minimum relative error floor limits the leverage of unusually small formal errors. Sustained, highly asymmetric brightenings and their wings are excluded so a lensing peak has less opportunity to create spurious negative residuals. Check the original flux and `excluded_bright_points` when this happens.
2. Run a weighted [Astropy BoxLeastSquares](https://docs.astropy.org/en/stable/timeseries/bls.html) scan. The period range ends at the smaller of the configured maximum or the observation span. Logarithmic grids use shorter trial durations at shorter periods, motivated by the accumulated phase-drift argument in [Ofir 2014](https://arxiv.org/abs/1307.7330). For the shortest duration `D` in a band and time span `T`, the step in log period is at most `grid_step × D / T`, with `grid_step=0.55`. The nearest grid point then drifts by about 0.275 durations or less over the baseline. Measure actual completeness with injection tests.
3. Limit extreme residuals for the initial box scan. Refine the strongest distinct peaks at finer phase, period and duration spacing. Require support outside the strongest event and require a repeated common depth to improve on a single freely placed dip. Search aperiodic sliding windows separately for isolated signals. Require three central measurements, both shoulders, support after dropping the deepest point and a local quadratic-baseline check against the original flux.
4. Mask predicted contacts and refit the trend. Jointly optimize epoch, period when applicable, duration, ingress, depth and local level with a robust least-squares loss. An analytic trapezoid integral accounts for the exposure length at each timestamp. Fit a common profile to each event so differences in ingress sampling do not masquerade as depth changes. Mask accepted windows before searching again. Overlapping signals can still hide one another.
5. Estimate the scatter of weighted, out-of-event residuals in duration-sized bins, with two offsets. Use the larger of a robust dispersion and bounded RMS, floored at the formal white-noise level. Both the refined periodic scan and the event-depth statistic must meet the threshold after this correction. `red_noise_factor` is null when fewer than eight populated bins support the estimate. In that case the effective multiplier is one and a warning is attached. This approximation addresses [time-correlated noise](https://arxiv.org/abs/astro-ph/0608597) without fitting a full covariance process.

Each pass records its period bounds, trial durations, grid size and truncations. Defaults limit a single pass to 60,000 trial periods and 350 million measurement–period combinations. A larger grid skips periodic scanning with a reason in `diagnostics.passes`. A later single-dip alert from that pass does not exclude recurrence. The coarse scan retains up to 12 local peaks per range before de-duplication, and the default downstream cap is 12 candidates per branch and pass. Inspect the search boundaries before interpreting a null result. For wider searches on long time series, use separate seasons or planned period partitions and account for all trials.

Inspect `diagnostics.passes[].periodic_scan` for the best coarse signal-to-noise ratio, local peaks above the initial screen, peaks retained for refinement, and independent-support failures. `best_corrected_snr_checked` covers the fine scans actually evaluated before the first accepted signal. A null value means that no peak reached the noise-correction step. `rejections` records failures at the subsequent depth, coherence and isolated-event checks. These counters describe screened hypotheses and may include several aliases of one source.

## Timing low-significance detections

At modest signal strength, weakly sampled ingress can leave several nearly equivalent fits. A single optimizer solution can then give an unstable period or a singular covariance. After the original detection and coherence checks pass, the worker can assess timing uncertainty for a periodic signal with at least three covered events and a combined signal-to-noise ratio below 20. Disable this step with `TransitConfig(refine_timing=False)` to compare against the joint contact fit alone.

The calculation evaluates a 19 × 19 local grid of central time and period, using up to 12 exposure-integrated trapezoids spanning four ingress fractions and three equivalent widths. It solves for a nonnegative depth and a constant level at each point, scales the errors by the measured noise factor and averages the profile likelihoods with equal shape weights. The resulting timing covariance is conditional on that neighborhood, shape family and noise model. The search does not integrate over distant period aliases.

The measured ephemeris, detection strength and coverage remain fixed. A resolved joint contact fit keeps its original errors. For unresolved timing, the grid can supply a conditional uncertainty around the original period and epoch. The second moment adds the outer product of the offset between the original ephemeris and the grid mean to the grid covariance. This includes their disagreement in the propagated prediction errors. A grid clipped by search bounds, too concentrated to resolve, close to a numerical boundary or inconsistent with the measured phase provides no fallback. A failed contact fit stays marked as failed. The calculation uses only discovery data and never refits held-out measurements.

## Read a signal

| Field | Interpretation |
| --- | --- |
| `epoch`, `period_days`, `duration_hours` | Central time near the first covered event, constant-period hypothesis and fitted contact duration. A single dip has no period. |
| `depth`, `depth_err`, `depth_method` | Fitted peak depth and conditional uncertainty, or the measured event-window estimate when a covariance cannot be resolved. |
| `scan_snr`, `scan_red_noise_factor` | Refined box statistic before protective transit masking and its noise multiplier for a periodic signal. |
| `snr`, `event_count`, `events` | Combined depth significance and all covered cycles with at least two supported points, including weak and bright events. Per-event depth and error estimates share a baseline. |
| `events[].timing` | For resolved periodic events, a fixed-shape local time fit with a profiled depth and level. Offsets from the predicted center and formal one-unit chi-square interval widths use minutes. The diagnostic leaves the linear ephemeris frozen. |
| `fits.timing_grid` | When evaluated, the reference ephemeris, original detection significance, grid resolution, conditional covariance, and any fallback second moment. `adopted` means the uncertainty was used for prediction. The original period and epoch always stay fixed. |
| `vetting` | Odd–even difference, event scatter, drop-the-strongest significance, unmeasured windows, off-primary dimming and brightening scans, harmonic fits, filter depths and noise diagnostics. Unsupported values are null or explicitly marked. |
| `vetting.periodic_variation` | Comparison on the original unmasked detrended data. Positive `delta_bic` favors a sinusoid plus first harmonic over the fixed dip template. `snr_after_harmonics` measures remaining dip evidence in a joint linear fit. The comparison is conditional on the fitted period, shape and approximate noise scale. |
| `aliases` | Selected alternatives at harmonic periods, integer cycle counts between two events and neighboring cycle counts across large gaps. This list is incomplete by design. |
| `fits.physical` | A [batman](https://arxiv.org/abs/1507.08285) circular, dark-companion model at the measured ephemeris with fixed quadratic limb darkening, two starting geometries and exposure quadrature. Radius ratios, impact parameter, orbital inclination, scaled axis and circular stellar density are conditional on that model. |
| `flags` | Reasons to review a signal. A flag is a diagnostic, and an empty flag list cannot establish planetary origin. |

The physical model defaults to quadratic coefficients `(0.25, 0.2)`. Supply appropriate band and host values when available. A companion radius in Earth units requires a host radius in solar units. Blending, host misidentification, stellar-parameter uncertainty, eccentricity and limb-darkening error can dominate this estimate. The fit assumes no dilution and negligible companion mass. Local covariance errors exclude those uncertainties as well as alias and detrending uncertainty. A model can be unavailable or fail while a measured dimming remains in the output.

## Conditional false-alarm check

Run `calibrate_transit(curve, signal, trials=99, seed=1420)` on the original periodic discovery data. For CLI runs use `python scripts/roman.py calibrate RUN RESULT --trials 99 --seed 1420 --progress`. A scan fingerprint and stored configuration guard against applying the statistic to a different search. Isolated events have no recurrence statistic.

The test permutes contiguous blocks of standardized residuals within observing stretches. It keeps the original timestamps, errors, gap pattern, detection filter and earlier masks. The target block length defaults to the longest of twice the fitted duration, 0.2 days and eight median sampling intervals. Boundaries vary across draws to limit phase locking. At least eight blocks covering 70% of the measurements are required. Short stretches may stay fixed. The observed dimmings remain in the residuals, so the test asks how often such structure can line up at a scanned period.

For each draw, the worker reruns the configured periodic grid and candidate refinement. A draw counts once if any eligible red-noise-adjusted box score equals or exceeds the observed candidate score. The test stops short of refitting physical models and performing catalog vetting. For `k` exceedances in `B` draws, `p_value` uses the [finite-simulation correction](https://arxiv.org/abs/1603.05766) `(k + 1) / (B + 1)`. With zero exceedances in 99 trials the reported value is 0.01 and the exact binomial 95% interval on the simulation exceedance rate is approximately 0 to 0.0366.

The interval covers Monte Carlo uncertainty only. Dependence across block boundaries, varying cadence within a block, nonstationary systematics, data-dependent block selection and unexplored search settings all limit the interpretation. Check sensitivity to plausible block lengths. The result applies to a single star, filter and search pass. It omits other stars, repeated releases and astrophysical impostors. No value from this test certifies discovery or novelty.

## Test predictions before refitting

`predictions` contains five future centers. Start and end extend half a duration plus three propagated formal timing errors around each center. The variance at cycle `n` is `var(t0) + 2 n cov(t0, P) + n² var(P)`. When the covariance is unavailable the window covers the nominal duration alone and `timing_resolved` is false. Integer-cycle ambiguity, timing variations and systematics can widen the true range substantially.

Use `check_predictions(later_curve, signal)` on new data from the same source, band and time system. It ignores exposures that start on or before the discovery cutoff, excludes partial carry-over events and masks earlier signals at their original ephemerides. It requires observations on both sides of the predicted center and local baseline. It measures depths at the saved times without optimizing them on the new data. Inspect `event_count`, `snr`, `contrast_sigma`, `flags` and `status`. A poorly timed or unobserved event cannot rule out a planet.

After saving that test, use `refine_transit(combined_curve, signal, period_window_days=0.004)` for a new joint search over earlier and later observations. The argument is the half-width in days around the prior period. An omitted value derives a bounded window from the prior period and its formal error. This search reuses the discovery data and can favor a different cycle count. Compare the resulting `prior_epoch_offset_hours` and aliases with the original prediction before updating an ephemeris.

## Reproduction checks

Run the deterministic transit tests from `services/worker` with `../../.venv/bin/python -m pytest -q tests/test_roman_transit.py`. Coverage includes exposure integration, two signals, a weak gapped orbit, isolated events, binary parity, secondary eclipses, signed reference flux, mixed filters, invalid inputs, held-out data, block calibration and three seasons over three years. Use the [CLI benchmark](roman-cli.md) on representative local light curves to measure sensitivity and false triggers for the actual field, cadence, source crowding and data reduction.
