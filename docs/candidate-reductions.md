# Candidate reductions

Identifying a star and fitting its transit require different information. NASA's
TOI, KOI and EPIC catalogs can locate a candidate even when no confirmed-planet
parameter row exists. A candidate designation alone does not supply a complete
set of EXOTIC priors.

When a candidate has a verified confirmed-planet alias, the review adopts that
name and retains EXOTIC's normal NASA parameter selection. Otherwise, Select
stars accepts an EXOTIC initialization JSON under **Candidate fit parameters**.
It also offers a blank parameter template. Supply published or independently
reviewed orbital and stellar values, including nonzero uncertainties. The
application does not estimate missing stellar properties, assume a transit
geometry, or silently replace zero uncertainties.

Import reads only `planetary_parameters`. The planet must match the selected
candidate, including its decimal suffix. Coordinates accept numeric degrees or
EXOTIC's colon-separated sexagesimal format. Uncertainties are normalized to
positive magnitudes. Missing optional distance/proper-motion information stays
unknown; required fitting inputs cannot be null. The import never copies
directories, observing location, stars, filters or other observation settings.
Use a BJD_TDB transit epoch, matching EXOTIC's fitted time axis. The initialization
field retains EXOTIC's legacy `Published Mid-Transit Time (BJD-UTC)` name; importing
does not infer or convert a different time scale.

Review the imported values before starting. Imported priors remain in the
observation's review draft and are cleared when the planet changes. All compute
locations use the same validation rules and EXOTIC's existing `-ov` option for
these explicit observer priors. The output notes record their origin. Confirmed
catalog reductions continue to use `-nea`; report refits retain `-ov`.

If required values are unavailable, obtain a parameter set suitable for EXOTIC
or use a separately reviewed candidate-modeling workflow. Repeating the
confirmed-planet lookup cannot create missing scientific information. Candidate
fit results do not establish that the object is a confirmed planet.
Existing candidate failures also display **Insufficient candidate information**
and a **Review fit parameters** action. This diagnosis concerns missing model
inputs; it does not classify the FITS images as bad or unusable. Genuine catalog
service errors and image-quality failures retain their own diagnostics.
