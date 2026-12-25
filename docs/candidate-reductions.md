# Candidate reductions

TOI, KOI and EPIC candidates can be located without a confirmed-planet parameter row, but a designation alone does not give EXOTIC its priors.

## Lookup

With a verified confirmed-planet alias, the review adopts that name and EXOTIC uses its normal NASA selection (`-nea`).

Otherwise Select stars looks up **Candidate fit parameters** in NASA's TOI table, cumulative KOI table or default K2 row. The exact decimal candidate identity must match one unique row. TOI and K2 TIC IDs and KOI KIC IDs join one exact MAST TIC record. Ambiguous matches never pick a nearby star.

Values fill an editable form with source links, columns and retrieval times. Missing values and uncertainties stay empty. Catalog outages are reported separately from missing data and can be retried. The site does not estimate stellar properties, assume a geometry, substitute solar metallicity or replace zero uncertainties.

An EXOTIC initialization JSON import and blank template sit under the optional import disclosure. Import reads only `planetary_parameters`, and the planet must match the candidate including its decimal suffix. Coordinates are degrees or colon-separated sexagesimal. Uncertainties become positive magnitudes. Observing location, stars, filters and directories are never imported. The epoch must be BJD_TDB (the field keeps EXOTIC's legacy name `Published Mid-Transit Time (BJD-UTC)`; no conversion is done).

## Conversions

- Asymmetric orbital uncertainties use the larger absolute error. Stellar inputs keep both signs.
- A complete TIC value/error triplet may replace an incomplete NASA stellar triplet. An uncertainty is never paired with a different catalog's value.
- Limits and nonfinite or out-of-range values are not point estimates.
- K2 metallicity must be on the Fe/H scale.
- KOI epochs use the BKJD value plus 2454833. TOI epochs use TESS BJD_TDB. K2 epochs need an explicit BJD_TDB label, otherwise they stay for manual confirmation.

## Running

Edits and provenance stay in the observation's review draft and clear when the planet changes. Late lookups cannot overwrite manual entries or a different candidate. Only a complete validated set reaches the runner, on every compute location. It runs with EXOTIC's `-ov` option, the same as report refits, and the output notes record the origin. Sources are saved in the initialization JSON and the reduction-selection record.

If values are missing, get them from a published source or use a separate candidate-modelling workflow. A candidate fit does not confirm a planet. Failures from missing inputs show **Insufficient candidate information** with a **Review fit parameters** action. They do not mean the images are bad.

Catalog docs: [TOI](https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html), [KOI](https://exoplanetarchive.ipac.caltech.edu/docs/API_kepcandidate_columns.html), [K2](https://exoplanetarchive.ipac.caltech.edu/docs/API_k2pandc_columns.html), [MAST TIC](https://mast.stsci.edu/api/v0/_t_i_cfields.html), [Kepler timing](https://archive.stsci.edu/kepler/manuals/archive_manual.htm), [TIC parameters](https://arxiv.org/html/1905.10694#S2.SS2).
