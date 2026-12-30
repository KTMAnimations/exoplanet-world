# Roman microlensing search

Use the [Roman CLI](roman-cli.md) to search a fixed set of exposures. Review rising or falling sources as more data arrive. A positive excursion measures variability. A planetary interpretation requires evidence that a physical lens model explains the measurements better than competing models, plus independent checks on the source, photometry and existing event reports.

The search runs locally on one source at a time. Its cuts are development settings. IPAC describes the separate mission workflow in the [Roman MSOS Events documentation](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-event-pipelines).

## Run a synthetic example

From the repository root, with the [worker environment](roman-cli.md#first-offline-search) installed, run this offline test. It freezes the fit from an early cut, checks the later epochs, then runs a separate targeted comparison on the complete synthetic series.

```sh
PYTHONPATH=services/worker .venv/bin/python - <<'PY'
from app.roman.benchmark import demo_curve
from app.roman.lensing import fit_lens, lensing_series, search_lensing
from app.roman.microlens_forecast import check_lens_prediction

curve = demo_curve("binary_dip", seed=1420)
early = curve.subset(curve.time <= curve.time.min() + 6.4)
frozen = search_lensing(early)
if frozen["signals"]:
    update = check_lens_prediction(curve, frozen["signals"][0])
    print(update["status"], update["points"], update["reduced_chi2"])

result = fit_lens(curve)
if result["signals"]:
    signal = result["signals"][0]
    series = lensing_series(curve, signal)
    print(signal["stage"], signal["vetting"]["status"], len(series["time"]))
    binary = signal["binary_lens"]
    if binary["status"] == "fitted":
        best = binary["best"]
        check = binary["mass_ratio_check"]
        print(check["status"], best["q"], best["s"], best["delta_bic_vs_two_source"])
        for reason in check["reasons"]:
            print(reason)
else:
    print(result["diagnostics"]["reason"])
PY
```

For an existing run, inspect the source and residual images before running `python scripts/roman.py fit RUN RESULT`. To explore a different feature, supply `--anomaly-epoch` in absolute days using the signal's recorded time standard. An explicit epoch seeds the search. The optimizer can move away from it. Keep the original result and all alternative solutions when comparing fits.

## Read the result

| Field | Interpretation |
| --- | --- |
| `stage` | `rising`, `falling`, `partial` or `peaked` describes coverage against the fitted trajectory. A future or extrapolated peak can move considerably. |
| `vetting.status` | `unresolved_variability` indicates an implausible baseline or a weakly identified lens shape. `partial` denotes incomplete coverage. `candidate` still requires review. |
| `epoch`, `duration_hours` | Time of closest approach and full width at half the modeled excess flux for an instantaneous exposure. The event window may extend outside the observations. |
| `t_e_days`, `u0`, `rho` | Einstein-radius crossing time, closest separation and angular source radius in Einstein radii. `rho` is absent from the point-source model. |
| `short_lens` | A provisional Einstein time whose local one-sigma upper limit falls below the configured threshold, two days by default. Lens mass, distance and proper motion remain degenerate. |
| `vetting.timescale_status` | `unconstrained` with weak geometry or unresolved variability, `threshold_overlap` within one local standard error of the boundary, otherwise `provisional`. A generic microlensing alert can have no duration class. |
| `snr` | Square root of the constant-to-lens improvement in χ², divided by the time-averaging noise scale. It is a ranking statistic with search trials and fitted parameters. |
| `single_lens` | Model used for residuals. Local errors are conditional on the lens model and weights. They can underestimate uncertainty with correlated noise, anomalies or incomplete coverage. |
| `anomalies` | Signed residual windows in individual bands. The epoch is the positive-weight centroid of the signed, clipped residuals. `peak_epoch` gives the most extreme sample. `support_start` and `support_end` include adjacent detections. |
| `binary_lens.best` | Local binary solution with the lowest full-data χ² among evaluated fits. A successful solver run alone provides no evidence for an extra lens. |
| `binary_lens.mass_ratio_check` | [Limits on the fitted mass ratio](#how-much-support-does-the-mass-ratio-have), including residuals and alternative ratios. Missing on older results and when the binary fit did not run or failed. |
| `binary_lens.alternatives` | Other local fits including possible duplicates, opposite separation branches and poorly constrained mass ratios. |
| `achromaticity` | Compares shared geometry to separately fitted trajectories in well-sampled filters. Uneven coverage of a sharp anomaly can mimic a color effect. |

A few hours of measurements can constrain the presence and timing of a change while leaving the physical timescale indeterminate. Inspect `vetting.observed_hours`, `span_over_fwhm`, `points_beyond_two_fwhm`, `all_elevated`, signed blend flux and the fit boundary flags. The smooth-control ΔBIC equals the lowest smooth-control BIC minus the ordinary single-lens BIC. Small or negative values indicate a competitive alternative. A monotonic quadratic is a diagnostic for smooth curvature. A well-sampled trough can veto a partial event. If a trough remains competitive within ten BIC units, inspect `vetting.competitive_trough` and the measurements before the fitted minimum. Short rising events can share this ambiguity.

### Distinguish an alert from a crossing time

At high magnification, a smaller impact parameter, fainter source and longer Einstein time can describe nearly the same peak. [Woźniak and Paczyński](https://arxiv.org/abs/astro-ph/9702194) discuss the blending degeneracy. `vetting.geometry_test` checks two particular alternatives at the same epoch, with one-third and three times the fitted Einstein time. Scale the impact parameter and any source radius inversely. This preserves the products of those parameters with the Einstein time. Integrate each model over the exposure and refit the baseline and nonnegative source flux in each band with the same ordinary weights, including for a robust nominal solution.

Read `factor_three_trials` for bounds and changes in χ² relative to the nominal geometry. A permitted trial with Δχ² ≤ 1, including a better fit, triggers `factor_three_degenerate`. Absence of this warning cannot establish uniqueness. No confidence level is assigned to this diagnostic. Other signs of weak geometry include reaching a bound, failure to converge, a missing time error or a local error above half the fitted time.

The primary band is split at gaps wider than both ten times its median spacing and twice the fitted full width at half maximum. Points farther than two widths from the peak are counted separately inside and outside its observing block. A peak inside a large gap has no local baseline. An extrapolated peak uses the nearest edge block. A weak single lens with reduced χ² above three stays at `unresolved_variability` if a threefold alternative fits or there are fewer than six local baseline points. The peak stays in the ledger and the complete trial parameters remain available. A poor single-lens fit can also signal a real binary anomaly. Inspect its residuals and alternative models.

For example, the commissioning F146 experiment added artificial short events to measured detector catalog light curves. Of 100 trials testable both with and without a sparse earlier observing block, 23 matched the peak timing and width with the earlier data present. All 23 allowed a threefold change in crossing time. None earned model support after this check. Removing the earlier block yielded 98 peak matches and 13 supported events. Only two of those fitted times were within 20% of the injected time. These numbers describe a selected commissioning sample. They cannot estimate the survey yield.

## Measurement model

Times are exposure midpoints in the original `LightCurve.time_system`. The code uses relative days internally and returns absolute epochs. Input errors and fluxes must use the same linear units within each filter. The quality mask, positive errors and finite rows determine usability. For repeated times in one filter, only the usable measurement with the smallest reported error contributes. A filter needs three distinct usable epochs for photometric fitting and twelve by default to trigger the search. Exclusion counts are in `diagnostics`.

For each filter the fit solves

```text
F(t) = F_base + F_source × [A(t) − 1]
u(t)² = u0² + [(t − t0) / tE]²
A_point(u) = (u² + 2) / [u × sqrt(u² + 4)]
```

The source contribution must be nonnegative. The intercept is free to accommodate blending and signed photometry. A significantly negative inferred blend is flagged. With a measured reference, difference flux is converted to direct flux. Without a reference, the signed baseline remains arbitrary and no absolute blend is reported. Changes of zero point within one filter must be reconciled upstream or assigned separate photometric series.

The finite-source single-lens model integrates a uniformly bright disk using a lens-centered radial integral and angular quadrature following [Lee et al.](https://arxiv.org/abs/0901.1316). Exposure integration uses Gaussian quadrature and an analytic contribution for a narrow point-source cusp. Very short integrations use the midpoint approximation. The reported geometry omits limb darkening.

## Selection and controls

1. Within each band, a robust estimate of scatter around local linear interpolation can inflate the reported errors. A multiscale scan tests positive excursions with at least three supporting measurements by default. A second pass records downward excursions. The most extreme epoch must leave support in the remaining samples.
2. Multiple initial impact parameters explore the blend and timescale degeneracy. Point-source fits run first. Screening tries a finite disk for short events with excess residuals or structured peaks. Targeted fitting always tries both. Finite-source adoption requires convergence and a BIC improvement above ten. Robust reweighting can protect the residual model from localized anomalies. All retained epochs still enter the quoted χ².
3. An event needs at least three measured and predicted brightenings above one error and above ten percent of the largest predicted excess. Removing the largest individual χ² improvement must preserve at least ten percent of the total gain. The default corrected Δχ² threshold is 100, in addition to the configured minimum SNR. Block-sum scatter on timescales up to the event width estimates a conservative noise multiplier.
4. Test a line, periodic sinusoid, abrupt change of level, quadratic trough, Gaussian dip or pulse, and fast-rise slow-decay exponential. A control ahead by more than ten BIC units normally suppresses the signal. A quadratic minimum needs at least three primary-band measurements on each side. For incomplete peaks even a small BIC advantage for a line with reduced χ² below 2.5 suppresses the signal. Inspect negative blends, independent per-band shapes, aperture agreement and centroid or calibration correlations. Aperture and PSF fluxes from the same image can share systematics.
5. Both signs of the model residuals are scanned, since real perturbations can be dips as in [Hwang et al.](https://arxiv.org/abs/2106.06686). Each signed window needs repeated support. The nominal minimum anomaly statistic is five after a block-noise correction where sampling permits. Multiple trials, changing calibration and sparse coverage limit its significance. Windows farther than the larger of two Einstein times or `u0 × tE` from the estimated peak remain available but do not automatically seed the binary fit.

## Monitoring an ongoing event

Closely spaced exposures can form short visits separated by much longer gaps. The ordinary scan keeps each window inside a contiguous sequence. A second scan can find an extended rise or decline across visits when a gap exceeds ten median sample intervals, at least six visits exist and the median visit contains 2–15 exposures. It uses the median standardized flux within each visit to seed the fit. The full fit still uses every retained exposure and competes against the ordinary solution.

Inspect `diagnostics.visit_trigger` for the proposed window, selected solution and measured support. A detection that relies entirely on this path needs at least three supporting visits. Excluding the two strongest visits from the gain on supported visits must leave at least 10% of the total χ² gain and pass the noise floor. With twelve or more visits, the robust scatter of normalized visit residual sums can inflate the event noise estimate. Treat these as screening checks. Adjacent visits can share calibration errors.

A real rise can acquire a second feature that favors a flare even when both full fits are poor. If both reduced χ² values exceed or equal three, the search can recheck one earlier interval ending half a fitted rise time before the flare maximum. This interval must independently show a rising event with SNR ≥ 15, at least six supporting and six baseline measurements, reduced χ² ≤ 2.5 and a BIC advantage of at least ten over smooth controls. An inconsistent multi-band shape disqualifies it. A retained signal carries `vetting.prior_rise` and stays at `unresolved_variability`. The flare fit determined the cutoff, so this check is retrospective. A genuine forecast needs data acquired after freezing the model.

### Replay of archived observations

The following development check uses the [published-event inputs and timing conventions](roman-controls.md#microlensing-checks). Each row reports days relative to the published peak. The first three time columns use the last measurement available at the corresponding search. Negative values precede the published peak.

| Event | First unresolved variation | First rising fit with partial status | First positive residual in a published window | Peak error at first partial status |
| --- | ---: | ---: | ---: | ---: |
| OGLE-2005-BLG-390 | −22.16 | −6.07 | +10.97 | −2.96 |
| OGLE-2012-BLG-0406 | −155.72 | −125.71 | −28.03 | −83.76 |

To reproduce the cuts, use `ground(event, fetch, 1.0)` in [the control script](../scripts/benchmark-roman-controls.py). Use its `LENS_REFERENCE` peak and windows, applying `geocentric_jd` to both for the 2012 event. For each offset in days call `search_lensing(curve.subset(curve.time <= peak + offset))` without parameter seeds. Use daily offsets −40 through +15 for 2005. For 2012 use five-day increments from −195 through −45 and daily offsets −40 through 0. Count repeated sets of measurements once. Match positive residual centroids to the published windows only after searching.

The 2012 series retained nine disputed cuts for review with the earlier-rise flag. Even six days before the published peak, one fit placed it 43 days late. Recheck forecasts on new observations before scheduling around a fitted peak. These two deliberately selected events informed development. The offsets depend on archive sampling and the search grid. They cannot estimate Roman release latency, false-alarm rates or discovery completeness.

## Targeted alternatives

The static two-source model, 1L2S, allows independent source colors and closest approaches with a shared Einstein time. The two source fluxes are nonnegative. Compare against the static binary-lens model, 2L1S, including `delta_bic_vs_two_source`. Positive values favor the binary lens on this metric. `delta_chi2` and `delta_bic` in the binary fit use the ordinary preferred single-lens solution as reference. They can differ from a subtraction involving the robust residual fit. BIC uses χ² plus the nominal parameter count times ln(sample count). Correlated noise, local minima and parameter boundaries limit its interpretation.

[VBMicrolensing](https://pypi.org/project/VBMicrolensing/5.7/) supplies uniform-source binary magnifications in its [center-of-mass convention](https://github.com/valboz/VBMicrolensing/blob/main/docs/python/LightCurves.md). The secondary lies on the positive x-axis. `alpha_rad` is the trajectory angle, `q` the smaller-to-larger lens mass ratio and `s` the projected separation in Einstein radii. When the native solver is missing or fails, the result explicitly reports `unavailable` or `failed`.

For a measured anomaly the optimizer tries both single-lens image locations with offsets, mass ratios including stellar competitors and several source sizes. Nearby samples from different sites can extend a fragmented trigger. Without a selected anomaly it tests a central grid. Search bounds include 10⁻⁷ ≤ q ≤ 1 and 0.1 ≤ s ≤ 10. These are computational limits. Neither the grid nor the starting points exhaust the parameter space.

The default targeted search ranks seeds on a weighted subset sampling the anomaly, peak and baseline. It starts up to four local optimizations with a budget of 60 evaluations each. A promising winner receives denser refinement when available. The optimizer evaluates exposure midpoints. Final comparisons rescore every retained epoch with exposure integration, using five quadrature nodes or fifteen when an exposure spans a source-radius crossing. Review `optimization_points`, `refinement_points`, `comparison_points`, `converged`, `at_bound`, `solver_failures` and `competing_geometries`. For a deeper check increase `LensConfig(binary_starts=8, binary_max_nfev=150, binary_grid_points=512, binary_refine_points=3000)`. Recheck sensitivity to the integration grid for unresolved caustic crossings.

When sky coordinates, BJD_TDB and measured BCRS observer coordinates in km are present, follow-up also tests single-lens parallax after at least 30 observations spanning a week. The three exposure columns are `observer_x_km`, `observer_y_km` and `observer_z_km`. The Earth state defines a reference tangent. Only actual observer positions supply the trajectory. Following the [geocentric formalism](https://arxiv.org/abs/astro-ph/0311548), the code projects the tangent minus the observer position onto north and east and fits both signs of the impact parameter. Compare `opposite_sign` and `sign_delta_chi2`. The search omits joint binary parallax, lens orbital motion, source orbital acceleration and astrometric fitting. No physical masses are inferred.

### How much support does the mass ratio have?

Choose **Run detailed fit** and open **Binary solutions and residuals**. The [evidence download](roman-reports.md#review-a-result) preserves the local fits, checks and model comparisons. The initial screen does not run a binary fit. Older saved fits without checks need a new fit to populate this section. Save the earlier evidence first.

`binary_lens.best.q` is a local numerical result. The **Trial mass ratio** label means one or more checks failed or remain incomplete. **Local mass ratio** means all checks below passed. Neither result establishes uniqueness, a confidence interval, a lens mass or planetary origin. A time-sensitive brightening or anomaly retains its review priority even if its mass ratio remains uncertain.

| Check | When to withhold interpretation |
| --- | --- |
| Optimization | No convergence, an active boundary or competing geometries among the retained solutions |
| Competing explanations | A missing comparison or a BIC improvement of ten or less against one lens, a binary source or single-lens parallax. Missing observer positions leave parallax untested. |
| Overall residuals | No residual degrees of freedom, or reduced χ² above the larger of 1.2 and `1 + 5 sqrt(2/dof)` |
| Residual windows | Absolute sum of residuals in units of the scaled uncertainties divided by √N above eight. Check windows of 1, 5, 20 and 100 same-band points without gaps over ten median sample spacings. |
| Individual measurement | Removing the most favorable point leaves at most ten ΔBIC units over the ordinary preferred single lens. Both fits and the original BIC penalty stay fixed. |
| Alternate ratio | Halving or doubling q within the search bounds gives Δχ² ≤ 1, including a better fit. At each trial refit the source and baseline flux in each band, holding the remaining geometry and exposure integration rule fixed. |
| Numerical checks | The stored binary χ² cannot be reproduced or an admissible trial fails |

These are conservative review criteria. They have no calibrated false-positive interpretation. Inspect the flagged times and fluxes, including adjacent observations and other bands. Check changing the sampling, weights and model starts. Test alternative trajectories and motion. Finding no equally good solution on the two restricted paths cannot rule out other mass ratios elsewhere in parameter space. The detailed numerical values, issue codes and reasons are in `binary_lens.mass_ratio_check`. Its two possible statuses are `unconstrained` and `local_fit`.

## Verification and follow-up

Run `cd services/worker` and `../../.venv/bin/python -m pytest tests/test_roman_lens*.py -q`. The suite checks analytic center and limb limits, a source-centered numerical integral, exposure integration, the [published solver example](https://github.com/valboz/VBMicrolensing/blob/main/docs/python/BinaryLenses.md), close and wide synthetic trajectories, photometric replay and false-positive controls. Use the [published-event regression checks](roman-controls.md) and [injection benchmarks](roman-benchmarks.md) to assess changes on broader samples.

Keep each release revision. `check_lens_prediction` compares later data against fixed geometry, baselines, source fluxes and error scales. It accepts the complete refreshed light curve or only new measurements. Time standard, source and flux units must agree. Verify unchanged reference images and zero points. A positive `delta_chi2_vs_baseline` favors the stored model over the stored constant baseline. A poor reduced χ² can reflect a changed trajectory, incorrect extrapolation, variability or photometric drift. The comparison excludes parameter uncertainty and residual covariance.

Before escalating an anomaly, inspect the individual exposures, independent photometry, centroids, neighboring stars, alternate calibrations and prior event catalogs. Preserve all viable modes and document biases from the observing window. A new report requires independent review of the physical interpretation and novelty.
