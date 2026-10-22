# Candidate reductions

Identifying a star and fitting its transit require different information. NASA's
TOI, KOI and EPIC catalogs can locate a candidate even when no confirmed-planet
parameter row exists. A candidate designation alone does not supply a complete
set of EXOTIC priors.

When a candidate has a verified confirmed-planet alias, the review adopts that
name and retains EXOTIC's normal NASA parameter selection. Otherwise, Select
stars automatically looks up **Candidate fit parameters** in NASA's TOI,
cumulative KOI or default K2 candidate row. The exact decimal candidate identity
must match one unique row. TOI TIC IDs, K2 TIC IDs and KOI KIC IDs can then join
one exact MAST TIC stellar record; ambiguous matches never choose a nearby star.
Available values fill an editable form and retain source links, columns and
retrieval timestamps. Missing values and uncertainties remain empty. Catalog
outages are distinguished from missing data and can be retried.

Supply any remaining values from a published or independently reviewed source.
An EXOTIC initialization JSON import and blank template remain available under
the optional import disclosure. The application does not estimate missing
stellar properties, assume a transit geometry, substitute solar metallicity,
or silently replace zero uncertainties. A false-positive/alarm catalog
classification is shown for review. This lookup cannot guarantee that every
candidate has enough public information for a complete fit.

Orbital inputs with asymmetric uncertainties use the larger absolute error when
EXOTIC accepts only one uncertainty. Stellar inputs retain separate positive
and negative uncertainties. A complete TIC value/error triplet may replace an
incomplete NASA stellar triplet, but an uncertainty is never attached to a
different catalog measurement. Limits and nonfinite/out-of-range values are
not point estimates. K2 metallicity must explicitly use the Fe/H abundance scale.
KOI epochs use the more precise BKJD value plus 2454833 days. TOI epochs use the
TESS BJD_TDB convention; K2 epochs require an explicit BJD_TDB time-system label.
An unknown/different K2 time standard remains for manual confirmation.

Import reads only `planetary_parameters`. The planet must match the selected
candidate, including its decimal suffix. Coordinates accept numeric degrees or
EXOTIC's colon-separated sexagesimal format. Uncertainties are normalized to
positive magnitudes. Missing optional distance/proper-motion information stays
unknown; required fitting inputs cannot be null. The import never copies
directories, observing location, stars, filters or other observation settings.
Use a BJD_TDB transit epoch, matching EXOTIC's fitted time axis. The initialization
field retains EXOTIC's legacy `Published Mid-Transit Time (BJD-UTC)` name; importing
does not infer or convert a different time scale.

Review the values before starting. Partial edits and catalog provenance remain
in the observation's review draft and are cleared when the planet changes. Late
lookups cannot replace manual entries, JSON imports or a different candidate.
Only a complete validated set reaches the runner. Public catalog sources are
saved in the EXOTIC initialization JSON and reduction-selection record. All compute
locations use the same validation rules and EXOTIC's existing `-ov` option for
these explicit observer priors. The output notes record their origin. Confirmed
catalog reductions continue to use `-nea`; report refits retain `-ov`.

Catalog definitions: [NASA TOI](https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html),
[NASA KOI](https://exoplanetarchive.ipac.caltech.edu/docs/API_kepcandidate_columns.html),
[NASA K2](https://exoplanetarchive.ipac.caltech.edu/docs/API_k2pandc_columns.html),
[MAST TIC](https://mast.stsci.edu/api/v0/_t_i_cfields.html),
[Kepler timing](https://archive.stsci.edu/kepler/manuals/archive_manual.htm),
and [TIC stellar-parameter provenance](https://arxiv.org/html/1905.10694#S2.SS2).

If required values are unavailable, obtain a parameter set suitable for EXOTIC
or use a separately reviewed candidate-modeling workflow. Repeating the
confirmed-planet lookup cannot create missing scientific information. Candidate
fit results do not establish that the object is a confirmed planet.
Existing candidate failures also display **Insufficient candidate information**
and a **Review fit parameters** action. This diagnosis concerns missing model
inputs; it does not classify the FITS images as bad or unusable. Genuine catalog
service errors and image-quality failures retain their own diagnostics.
