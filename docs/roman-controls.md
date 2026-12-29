# Replay published events with the Roman detectors

The [control script](../scripts/benchmark-roman-controls.py) runs the same searches used on Roman light curves against independent, previously published observations. These targets exercise period recovery, later observations, eclipses, quiet photometry, sparse monitoring and binary lenses. The small, deliberately selected sample measures neither Roman completeness nor a false-alarm rate. Some controls informed development, so keep these as regression cases.

## Run

Use the [worker environment](roman-cli.md#first-offline-search) from the repository root.

```sh
mkdir -p output
.venv/bin/python scripts/benchmark-roman-controls.py --download --check > output/controls.json
.venv/bin/python scripts/benchmark-roman-controls.py --check > output/replay.json
.venv/bin/python scripts/benchmark-roman-controls.py --group kepler --first-days 7 > output/week.json
.venv/bin/python scripts/benchmark-roman-controls.py --group kepler --sap > output/aperture.json
.venv/bin/python scripts/benchmark-roman-controls.py --group microlensing --deep --check > output/lenses.json
```

Only `--download` permits fetching missing files. The 21 files total 4.86 MB. The script verifies SHA-256 before reading each file under `runtime/roman-controls`. Use `--cache DIR` to move the cache. Each JSON receipt contains input and code hashes, package versions, per-source measurements, flags, comparisons and `regression_failures`. The deeper fit can take several minutes.

## Transit checks

The script loads [Kepler long-cadence data from MAST](https://archive.stsci.edu/missions-and-data/kepler) for quarters 1 and 2. It uses PDCSAP flux and errors, the FITS barycentric TDB time reference and a boxcar spanning the cadence to approximate the coadds. Times missing from the file are excluded. The valid sample requires zero SAP quality flags. The default transit and lens searches use Q1 alone. For each recovered period, Q2 tests the frozen Q1 ephemeris without changing its period or phase.

Reference periods, epochs, durations and depths come from the [NASA Exoplanet Archive cumulative KOI table](https://doi.org/10.26133/NEA4), accessed 29 December 2026 at 08:19–08:21 UTC. A match requires a period within 0.2% and an epoch within half a published duration of the calculated center. Harmonics and isolated dips earn no periodic credit. The denominator includes all ten listed planets within 0.5–10 days, including five around Kepler-80 where the default search returns at most three signals.

| Control | Q1 recovery | Q2 fixed-window signal-to-noise of at least 5 |
| --- | --- | --- |
| Kepler-1, Kepler-8 and Kepler-10 | All three inner planets. One dip at the expected time of Kepler-10 c | All three inner planets |
| Kepler-18 | b and c, plus one dip consistent with d | c only |
| Kepler-80 | b, c and e. Missed d and f | b only |
| [KIC 10661783](https://academic.oup.com/mnras/article/505/3/3206/6294915) | Eclipsing binary. Strong odd/even disagreement at half the orbital period | Its eclipse signal also repeats |
| [16 Cyg A](https://doi.org/10.1088/2041-8205/748/1/L10) | No alert in the usable Q1 samples | No prediction |

The reference run recovered eight periods, five with Q2 signal-to-noise of at least five after masking previously identified signals. None of the seven stars triggered the lens search. Kepler-18 c also showed a large odd/even difference. Review individual events before rejecting a system or interpreting a weak fixed-window test. [Kepler-18](https://arxiv.org/abs/1110.0820) and [Kepler-80](https://doi.org/10.3847/0004-6256/152/4/105) have published transit timing variations. Repetition alone cannot establish a planetary origin.

To test early decisions, `--first-days N` truncates Q1 before searching and keeps Q2 separate. The first 3, 7, 14 and 21 days recovered 0, 3, 5 and 7 of the same ten reference periods. At day 3 Kepler-10 b produced a signal-to-noise ratio of 10.2, but its trial period of 0.83260 days missed the reference of 0.83749 days. The resulting prediction failed in Q2. With full Q1 coverage the Q2 test reached 47.9.

These are retrospective cuts of photometry already conditioned over a quarter. The `--sap` stress test uses [simple aperture flux before conditioning](https://spacetelescope.github.io/mast_notebooks/notebooks/Kepler/lightkurve_analyzing_lc_products/lightkurve_analyzing_lc_products.html). It recovered seven reference periods but raised four lens alerts with incomplete or unresolved variability. Both stress tests still report the full regression criteria and can legitimately miss them.

## Microlensing checks

The script reads [published microlensing photometry](https://exoplanetarchive.ipac.caltech.edu/docs/microlensing.html) from the NASA Exoplanet Archive. Each instrument has its own baseline and source flux. Magnitudes become linear flux with first-order error propagation. The tables omit per-exposure durations. A one-second model integration approximates instantaneous samples. Set `--ground-exposure-s` to test sensitivity. Julian dates are assumed to use UTC. The 2012 heliocentric correction is inverted using the published position and Astropy's built-in ephemeris. These assumptions limit timing precision.

Both events triggered the search. Each produced positive residuals in the reported anomaly windows. The follow-up fits use no published parameter seeds. Here `q` denotes the mass ratio and `s` denotes separation in Einstein radii.

| Event | Measurements | Published static q and s | Standard fit q and s |
| --- | --- | --- | --- |
| [OGLE-2005-BLG-390](https://doi.org/10.1038/nature04441) | 650 from six sites | 0.000076 and 1.610 | 0.0000782 and 1.608 |
| [OGLE-2012-BLG-0406](https://doi.org/10.1088/0004-637X/782/1/48) | 3,013 OGLE I-band only | 0.00533 and 1.346 | 0.00577 and 1.347 |

Compare the 2012 result to the standard static model in Table 2. The paper also uses additional observatories, parallax and orbital motion. Repeating the fit with 12 starts and up to 4,096 optimization samples gave q of 0.0000770 and 0.00578 respectively. Changing only the assumed integration to 30 seconds gave 0.0000757 and 0.00577 in the standard fit. Inspect convergence, residuals, competing geometries and the two-source comparison before interpreting a mass ratio.

## Interpreting the checks

`--check` exits nonzero on source changes during execution, a missed primary period or weak Q2 result for Kepler-1 b, 8 b or 10 b, an unexpected Kepler lens or quiet-star trigger, or a leading binary signal lacking a five-sigma secondary or odd/even diagnostic. Each microlensing case requires a positive residual in at least one reported window and each tested binary fit must recover q within a factor of two and s within 15%. These are development tolerances. Passing them confers no discovery status.

Credit the original authors, NASA's Kepler mission, MAST and the [NASA Exoplanet Archive](https://doi.org/10.3847/PSJ/ade3c2), operated by Caltech for NASA. For publication follow the archive's [acknowledgment guidance](https://exoplanetarchive.ipac.caltech.edu/docs/acknowledge.html).
