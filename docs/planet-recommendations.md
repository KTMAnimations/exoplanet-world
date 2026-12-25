# Planet suggestions

Suggestions rank catalog planets from the FITS target and observing group names, then from timing. Short group aliases come from verified host names and suffixes (initials, catalog number, planet letter). There are no system-specific rules.

Every suggestion is selected automatically, low confidence included. Confidence and the reason stay visible. The score is a ranking, not a probability. Manual choices persist across reloads and compute locations.

NASA period and epoch pairs stay within one publication. TTV planets stay eligible, but a linear ephemeris alone never gives high confidence. Published event tables can improve ranking inside their date range. With no timing, metadata still gives a suggestion. With no distinguishing evidence, a deterministic fallback is labelled low confidence. A nearest transit outside the frames is described as outside.

Suggestions never change EXOTIC parameters, timestamps or the rules for excluding sibling transits ([planet-selection.md](planet-selection.md)).

## Published event data

`src/data/published-transit-events.json` holds the model transit times from Agol et al. (2024), *Updated Forecast for TRAPPIST-1 Times of Transit for All Seven Exoplanets Incorporating JWST Data*, [doi:10.3847/2515-5172/ad8b46](https://doi.org/10.3847/2515-5172/ad8b46) (CC BY 4.0).

Source file: `T1_forecast_JWST_chi_19Aug2024.csv` from [arXiv 2409.11620](https://arxiv.org/src/2409.11620). The JSON records the retrieval date and original SHA-256.

- Column 1 is the planet (b to h), column 3 the time in BJD_TDB - 2450000, column 6 the uncertainty in days.
- The adapter uses the larger of that uncertainty and the gap between the model time and linear time plus O-C (columns 4 and 5).
- Values are kept to 1e-9 day, with no extrapolation past the published dates.
- Scheduling adds 3 sigma and a 20 minute UTC allowance.

This is one source. Other TTV systems rely on catalog and metadata evidence with uncertain timing.
