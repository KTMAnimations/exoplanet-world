# Checking a known OGLE bulge eclipsing binary

A nearby eclipsing binary can imitate a rise, fall or transit in a short Roman sequence. **Check OGLE-IV** compares the observed variation with an optical eclipse profile. This action never adjusts the discovery fit, masks data, changes a decision or sends an alert.

## Run a comparison

1. Open an observed result with coordinates and BJD TDB timestamps. Choose **Check catalogs**. A comparison is available for a single nearby OGLE bulge eclipsing binary within one arcsecond that has a usable published primary eclipse epoch and period. Other sources, ambiguous matches and synthetic runs are ineligible.
2. Choose **Check OGLE-IV** to retrieve the public I-band series using the matched OGLE identifier. This request sends the identifier to the [OGLE Collection of Variable Stars](https://www.astrouw.edu.pl/ogle/ogle4/OCVS/blg/ecl/README). Refreshing the catalogs can change the association and clears the current comparison. Each comparison stays attached to the result revision and saved catalog digest.
3. Inspect **OGLE-IV comparison**. Check the published clock, optical timing shifts, held-out prediction errors and how well a smooth Roman trend predicts omitted visits. Look for blends in the source map and difference images. Download the evidence for reproducible figures and measurements.

After creating a [local run](roman-cli.md), pass its run and result IDs in place of `RUN` and `RESULT`.

~~~sh
python scripts/roman.py catalogs RUN RESULT
python scripts/roman.py ogle RUN RESULT
python scripts/roman.py plot RUN RESULT --kind ogle -o eclipse.png
python scripts/roman.py export RUN RESULT -o event.zip
~~~

An online comparison retrieves the optical file anew. Offline runs only use an existing `RUN/catalogs/ogle-iv/OGLE-BLG-ECL-NNNNNN.dat` under the chosen workspace. Use unmodified OGLE-IV I files with full heliocentric Julian dates. A candidate still needs the corresponding saved catalog match. Downloads and local inputs are limited to 4 MiB and 100,000 lines. An unavailable file leaves the earlier comparison in place. Evidence stores the source URL, input SHA-256, optical summary, seasonal shifts and Roman series. It does not redistribute the optical light curve.

## How the comparison works

- The saved [VizieR OGLE ephemeris](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/66/405) supplies an orbital period and primary eclipse HJD. The current OGLE data files can differ from earlier releases. Verify both when timing matters. A measured phase offset can reflect accumulated period error, orbital evolution or observational effects.
- The code estimates Roman HJD from BJD TDB by applying a time-scale change to UTC and removing the Sun's projected barycentric displacement in light days. It uses the matched coordinates and Astropy's built-in ephemeris. The approximation to the OGLE clock and an uncertain optical time standard can affect phase. The optical data must predate the Roman observations.
- The profile uses OGLE-IV observations through 2015. Magnitudes must lie between 0 and 40, with positive uncertainty below 0.2 mag. At duplicate times the smallest uncertainty wins. Each of 128, 64 or 32 equal phase bins must have at least eight measurements. The finest supported profile is interpolated periodically between bin medians. A sparse or constant profile yields no comparison.
- Each optical season must have at least 150 accepted measurements spanning at least 12 of 16 phase bins. The season is a calendar year. The fit allows a free annual magnitude offset and searches for a shift within ±0.23 cycles. It uses a robust loss with a 0.035 mag error floor. Unbracketed solutions are dropped. Large cycle changes and nearly indistinguishable eclipses can remain ambiguous.
- Forecasts compare the published phase with linear and quadratic fits to annual shifts and a linear fit to the four most recent shifts. Each backtest uses at least six seasons and excludes the test year and preceding calendar year. Only years after 2016 are tested. At least three such tests and a latest season within five years are required for extrapolation. All retained forecasts must fit the same held-out years and stay inside the phase range. The least median absolute timing error selects the clock. **Roman flux never selects the clock.** The error from previous years is descriptive and supplies no calibrated probability for a future season.
- The pipeline uses at least 12 distinct valid samples in the detection filter. With more than 4,096 such times, it samples uniformly in index. The phase adjustment is fixed at the median Roman observation. The profile in linear flux is integrated across each exposure by five-point quadrature. A nonnegative scale and a free offset account approximately for the different passbands and blending. A zero scale means the model can provide no positive covariance. The reported correlation is for the optical template before fitting these two terms.
- The visit test withholds all exposures in one identified WFI visit at a time and fits only the remaining Roman measurements. It compares the template to constant, linear and quadratic trends. The statistic is an unweighted root mean square of withheld residuals relative to the median Roman flux. It requires 3–256 identifiable visits, at least five training points for every omission and a well-conditioned fit. A short smooth arc can make several unrelated profiles agree. The optical profile can have the wrong depth in the Roman filter even for the correct source.

## Commissioning example

For roster row 2442625, the 2016 catalog matched OGLE-BLG-ECL-157987 at about 0.11 arcsec. The I-band data had 16,928 measurements. A quadratic fit to the seasonal shifts gave the smallest median optical forecast error, about 6.83 minutes across six held-out years. On 31 usable F146 image estimates the optical prediction correlated at about 0.956. The same profile using the saved VizieR clock gave only about 0.139. The fitted optical prediction's omitted-visit error was about 3.74% of the median flux. A quadratic trend fitted only to the Roman observations achieved about 2.4%. This supports investigating a known variable or blend. It cannot assign the changing light conclusively.

The [OGLE collection](https://www.astrouw.edu.pl/ogle/ogle4/OCVS/blg/ecl/README) requests attribution to the relevant papers, including [Soszyński et al. (2016), Acta Astronomica 66, 405](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/66/405). Preserve those credits, the measurement date, the actual ephemeris, the input checksum and the [Roman acknowledgements](https://roman-docs.stsci.edu/roman-acknowledgements-and-citation-guidelines) in any subsequent work.
