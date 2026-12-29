# Roman injection and recovery

Use the benchmark to check which simulated signals the current searches recover, which produce a period alias or single event, and how many alerts need inspection. The worker runs both search branches on every usable trial. It keeps the injection parameters separate from the search inputs. A benchmark produces no discovery record or submission.

## Run a rehearsal

From the repository root with the worker environment activated, run a complete cycle of 12 scenarios. Add the four image tests with `--include-pixels`.

```sh
python scripts/roman.py run benchmark --offline --seed 1420 --trials 12 --include-pixels --progress
python scripts/roman.py show RUN
python scripts/roman.py export RUN -o output/benchmark.zip
```

Replace `RUN` with the ID returned by the first command. The ZIP includes `benchmark.json` with all settings, version information, limitations, trial details and image measurements. `trials.csv` has one row per light-curve trial. The JSON preserves original source identifiers. The CSV escapes leading spreadsheet operators in text fields.

For a test against actual data, supply light curves using the [worker input format](roman-cli.md#time-series-and-benchmarks).

```sh
python scripts/roman.py run benchmark --offline --curves measurements.parquet --trials 120 --seed 6291
```

The source count and trial count are independent. Each seeded permutation uses every supplied curve once before the next permutation. A short run can sample only a subset. Use `backgrounds_available`, `backgrounds_sampled` and each case’s `background_index` to check which inputs were used. Keep the input file and its original ordering to reproduce a result.

## Design and limitations

The synthetic window defaults to 14 days. It approximates the [STScI high-cadence Galactic Bulge Time-Domain Survey design](https://roman-docs.stsci.edu/roman-community-defined-surveys/galactic-bulge-time-domain-survey) with 66-second integrations at 12.1-minute spacing. Alternating F087 and F213 observations replace a primary F146 visit roughly every three hours. The sequence includes random dropouts, a longer outage, bad samples with nonzero quality flags, and heteroscedastic Gaussian errors. Except for the white-noise control, synthetic backgrounds add an Ornstein–Uhlenbeck process with a 0.08-day correlation scale and sinusoidal variability. The numerical dates and fluxes are simulated. The approximation omits the actual pointing plan, exposure-specific detector behavior and survey population distribution.

For supplied curves the worker retains the native time system, filters, exposure lengths, errors, masks and observation windows. Within each band the injected fractional change multiplies the median usable direct flux. The worker **adds** this change to the original measurement, preserving the existing residuals. Signed difference photometry requires a measured reference to inject fractional signals. A missing baseline, impossible stellar geometry or missing simulation library produces an explicit `unavailable` case. Errors in the searches themselves propagate. Modified trial curves keep the uncertainties, positions and calibration measurements but omit untouched alternate flux series. Aperture, raw and difference fluxes never received the injection and would otherwise create misleading disagreement flags. These trials cannot test the change in shot noise from magnification or event-driven centroid shifts. Use the image tests to check extraction and localization.

The default cycle repeats in this order. Each trial uses separate seeded random streams for the background and the signal.

| Scenario | Challenge |
| --- | --- |
| `transit` | Circular orbit, 1.6–3.4 days, radius ratio 0.084–0.125 |
| `microlensing` | Blended point-source, point-lens event with Einstein time 1.7–2.7 days |
| `noise` | White noise alone, or the untouched supplied data |
| `eclipsing_binary` | A diluted primary eclipse, luminous secondary eclipse and color-dependent blend |
| `transit_diluted` | Radius ratio 0.115 and a host contributing 20% of baseline light |
| `binary_dip` | Finite-source binary lens with separation 0.80 Einstein radii and mass ratio 0.0002 |
| `correlated_noise` | Stronger correlated noise, or reordered blocks of standardized residuals within each supplied band |
| `transit_shallow` | Radius ratio 0.020–0.040 |
| `binary_bump` | Finite-source binary lens with separation 1.25 Einstein radii and mass ratio 0.0005 |
| `flare` | Fast rise followed by a slower decay, strongest in F087 |
| `short_lens` | Einstein time 0.06–0.12 days |
| `transit_sparse` | Orbital period 6.4–9.8 days, often only one or two crossings in 14 days |

The transit generator uses [batman](https://arxiv.org/abs/1507.08285) with quadratic limb darkening, random phase and impact parameter, and a scaled orbital radius from Kepler’s third law. It uses supplied positive stellar mass and radius together, otherwise a solar analogue. Five-point Gauss–Legendre integration averages each light-curve signal over every native exposure. The binary cases use [VBMicrolensing](https://github.com/valboz/VBMicrolensing) and a uniform source with radius 0.002 Einstein radii. The injection rounds binary magnifications to eight decimal places to suppress last-bit variation between native solver calls, well below its 0.00002 integration tolerance. A dense, noiseless trajectory determines the strongest signed deviation from the corresponding point lens and its full width at half maximum. The binary challenges use two fixed trajectories. Estimating a physical detection efficiency would require sampling lens parameters, source sizes and trajectory angles as in the [IPAC MSOS efficiency pipeline](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-detection-efficiency-pipeline).

## Interpret a report

In `lens_characterization`, `classified_timescale` and `correct_timescale_class` share the denominator of all supported matches. An unclassified event earns no class credit. `correct_among_classified` restricts that denominator to provisional classifications. A low upper limit on the timescale alone cannot establish the presence of a planet.

1. Check `trial_completion` and the reasons for unavailable cases. Inspect per-case `coverage` before comparing searches. Unavailable cases are excluded from the scientific denominators. A valid but poorly sampled injection still counts in the unconditional recovery rate.
2. For transits, a resolved crossing has at least three **distinct** valid observation times between first and fourth contact in the selected band. A strict recovery requires at least three resolved and three reported events, relative period error at most 0.001 and timing error within half the true duration at both ends of the covered ephemeris. A correct period at the wrong phase or with excessive accumulated drift gives `period_only`. A phase-consistent period ratio of 1/2, 2, 1/3, 3, 2/3 or 3/2 gives `alias`. `few_events` and `single_event` preserve useful partial detections separately.
3. A lens match requires a peak within half the true point-lens full width at half maximum and a fitted width between one quarter and four times that width. A covered event has at least three distinct usable times within that width and at least three on each side outside it. A binary anomaly match requires recovery of the same parent event and an anomaly of the correct sign within half the true anomaly width. The covered subset also requires at least three measurements during the perturbation. `lens_recovery` counts timing and width matches, including unresolved brightness changes. `supported_lens_recovery` additionally requires the vetting status `candidate` or `partial`. The `lens_characterization` metrics separately measure short-event classification among supported matches, the fraction of all matches with unresolved variability, and a 20% Einstein-time tolerance among all matches. Event detection leaves the masses, orbital interpretation and any binary-lens degeneracies open.
4. Compare `transit_recovery` and `lens_recovery` with their `covered_` counterparts. The case-level `ideal_white_snr` is the norm of the injected change divided by the quoted measurement errors. `centered_white_snr` first removes a freely fitted constant within each band. The latter is useful when a short window captures only a slowly changing part of an event. Both ignore correlated noise and the number of hypotheses searched. The report bins recovery by centered signal strength and transit depth.
5. Check `baseline_searches` on supplied data. A coincident pre-existing ephemeris, phase-consistent alias or lens signal marks the trial `confounded`. It cannot earn strict recovery credit. A block shuffle can retain coherent signals, and supplied backgrounds can already contain astrophysical events. Only the synthetic noise controls have known null truth.
6. Review `control_alerts`, `impostor_alerts` and alerts from the wrong search branch. An eclipsing binary can produce a strong and correctly flagged transit alert. `signals_to_review` includes every returned signal, including warnings, aliases and additional branches. `search_curves_per_second` measures the two screening searches alone. It excludes simulated data generation, reference searches, image tests, ingestion, network I/O and review.
7. Compare `within_reported_one_sigma` for recovered signals with finite uncertainty estimates. Anomalous events are separated because a single-lens fit can give biased timing even when the anomaly is detected. Selection on successful recoveries also affects these fractions.

For synthetic trials each scientific rate includes a nominal 95% [Wilson score interval](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm). Empty denominators give a null rate and interval. Mixtures of different scenarios violate a common-probability assumption, so use `by_scenario` and repeat with independent seeds. Supplied curves can be reused or share systematics, so their intervals are omitted. Two clean null trials still give a 95% upper bound near 66%. Increasing the number of trials, reserving untouched stars and seasons for evaluation, and validating against real control populations are necessary before estimating an operational alert rate.

## Image tests

Four 96 × 96 pixel scenes exercise source detection, forced photometry, ensemble calibration and difference-image localization. Each has 20 exposures, eight in the event, a target with a neighbor 3.16 pixels away, and 24 comparison stars. Integrated Gaussian profiles, varying subpixel offsets and throughput, Poisson counts, read noise and a masked defect provide controlled inputs. A 4% target dimming and 20% neighbor dimming remove equal total light. Target brightening and a constant field check sign handling and the unresolved outcome.

Inspect `target_measured` and `neighbor_measured` alongside the injected depths, `combined_depth` and `localization`. A negative depth denotes brightening. The neighbor test also repeats extraction with a blind first-frame roster when the target is found. Compare `blind_localization` with the forced-roster result, especially when the neighbor was missed. The event windows are supplied to this test. Its score concerns attribution given an event window. A synthetic Gaussian field cannot establish real WFI crowding completeness.

## Targeted tests in Python

Run from `services/worker` in the worker environment. `demo_curves()` returns labeled transit and lens examples. The optional stress cycle adds faint blended lenses and anomalies, rising and falling partial events, a periodic variable and two isolated unflagged outliers. Select any subset with `BenchmarkConfig.scenarios`.

```python
from pathlib import Path
from app.roman.benchmark import BenchmarkConfig, STRESS_SCENARIOS, run_benchmark
from app.roman.ingest import iter_curves

stress = run_benchmark(
    config=BenchmarkConfig(seed=50489, scenarios=STRESS_SCENARIOS, trials=8),
    progress=print,
)
print(stress["summary"]["anomaly_recovery"])

backgrounds = list(iter_curves(Path("measurements.parquet"), max_sources=200))
if not backgrounds:
    raise ValueError("No background curves were loaded.")
report = run_benchmark(
    backgrounds,
    config=BenchmarkConfig(seed=6291, trials=120),
    csv_path=Path("trials.csv"),
)
print(report["summary"]["covered_transit_recovery"])
```

Pass `transit_config` and `lens_config` to compare search settings on identical draws. A `cancel` callback can interrupt by raising between cases, searches and image frames. Save the JSON report with the software revision and retain the original input files. Each case includes a digest of the background measurement arrays. Wall-clock timings depend on the machine and concurrent load.

To inspect a failed recovery without rerunning the entire benchmark, load `benchmark.json` and call `replay_case(report, index)` with a zero-based trial index. For a supplied background, pass `background=backgrounds[report["cases"][index]["background_index"]]`. Replay checks the source ID and the digests of both background and injected measurement arrays. A changed input or numerical implementation can cause a mismatch. The returned curve carries a synthetic label even when the background came from the telescope.
