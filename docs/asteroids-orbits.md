# Local asteroid orbit estimates

Clicking **Yes** saves the existing attributable review and advances immediately.
A dedicated browser worker then evaluates the measured ICRS positions, UTC exposure
midpoints, per-position errors and MPC W84 observatory position. Orbit computations
and results stay on the device. **Orbit results** shows the outcome and provides a
JSON download with the input measurements, reviewer/observer code, source digest,
input digest, epoch, model and diagnostics. This does not submit anything to MPC
or AAVSO. Revising Yes to another decision removes the local result and cancels
pending computation. Back still permits a revision of the saved classification.

The image search produces **same-night tracklets**. A Yes runs the local geometry
check and requests a bounded archive search on the eight adjacent nights (±1–4 days).
The server retrieves pixels around linear extrapolations; the browser measures and
links each night independently into catalog-unmatched hypotheses. Neither stage
asserts that these are one object. Image and orbit computation stop when the
workspace closes; the saved follow-up can resume on a device.
When those searches finish, the device tests every combination (at most 32),
requires four night groups and a withheld final night, and reports elements only
if exactly one association passes. Missing coverage, too many hypotheses, an
ambiguous association or failed validation withholds elements. A six-arcminute
linear search can miss real counterparts; this is not exhaustive orbit recovery.
Revising Yes cancels follow-up. Being unmatched in the checked catalog does not establish a discovery. See [the archive feed](asteroids-feed.md) for selection and limits.

## Corrected SSP workflow

`services/worker/app/asteroids/orbits.py` implements the Gauss workflow from Jane's
SSP work with explicit AU/day units and heliocentric ICRS vectors. It rotates both
position and velocity into mean ecliptic J2000 for elements, retains physical
positive-distance roots, applies bounded universal-variable propagation and
light-time correction, and fits all training measurements with weighted
least squares. A singular or ambiguous solution never silently returns elements.
This replaces the mixed-frame position/velocity and Gaussian-time/day errors in
the original standalone exercise. The original SSP files and archive are preserved.

Reporting elements requires eight positions over four
night groups (a gap of at least 12 hours), six fitting observations and two from
a completely withheld final night. This is a conservative **product validation
policy**, not a mathematical minimum for Gauss's method. The withheld-night limit
is max(1.5 arcseconds, five times the declared uncertainty). Poor conditioning,
large formal uncertainties, inconsistent observations, ambiguous roots, missing
provenance, unbound solutions and unsupported observatories withhold elements.
Arcs above 60 days are unsupported. Multi-night inputs can also be tested locally:

```sh
python scripts/asteroid-orbit.py measurements.json --output orbit.json
```

Requires NumPy, SciPy and Astropy. Input schema:

```json
{
  "coordinate_frame": "ICRS", "time_scale": "UTC", "observatory": "W84",
  "observations": [
    {"mjd_utc": 56767.083333333, "ra": 205.0, "dec": -13.0,
     "uncertainty_arcsec": 0.3}
  ]
}
```

The row above illustrates the schema only, not a usable observation or orbit.

## Validation and limits

Frozen JPL Horizons quantity-1 astrometric coordinates from W84 provide four
independent numerical controls: Ceres, Vesta, Pallas and Eros, eight epochs over
12 days in 2014. Reference heliocentric elements are requested separately at the
actual fit epoch in TDB, in the same ecliptic J2000 frame. Queries, full responses
and reference values are in `services/worker/tests/fixtures/asteroid-orbits`.
All four recover elements within the preselected tolerances, all four pass with
seeded 0.3-arcsecond Gaussian measurement noise, and all four reject a final night
shifted by 30 arcseconds in RA. Short arcs and invalid inputs cannot publish
numbers. Independent numerical integration checks forward/backward propagation.
The actual browser WASM worker must match the native solver in all 16 cases;
`python scripts/test-asteroid-orbits-browser.py` checks the served source digest,
numerical parity and that requests are exclusively same-origin GETs.

These are **synthetic ephemeris controls**, not real-image accuracy or completeness
measurements. The model is preliminary two-body dynamics, with local ERFA Earth/Sun
ephemerides and packaged Earth-orientation tables. A provisional, uncalibrated
0.3-arcsecond astrometric floor limits formal precision. Reported formal errors
are local linear uncertainties, not calibrated confidence intervals; they omit
perturbation errors and shared astrometric systematics. Date coverage of the
bundled Earth-orientation table is checked. This release is not a high-precision
NEO follow-up, orbit-confirmation or MPC submission system.

The browser downloads the existing pinned Pyodide/NumPy/SciPy/Astropy tools once
through normal HTTP caching; the asteroid-specific Python ZIP is only a few KB.
One computation runs at a time and yields to foreground observations. Startup
and computation have deadlines; a failure offers Retry. Up to 200 completed
reports are cached per account on that browser and invalidated when the measured
input, review or deployed worker changes. Disabled storage still allows download.
Closing/locking the workspace stops work; returning to an accepted track resumes
or restores its result. No server orbit endpoint or database migration is added.

Primary references: [JPL Horizons manual](https://ssd.jpl.nasa.gov/horizons/manual.html),
[JPL API](https://ssd-api.jpl.nasa.gov/doc/horizons.html),
[Astropy ephemerides](https://docs.astropy.org/en/stable/api/astropy.coordinates.get_body_barycentric_posvel.html),
[MPC W84 observatory constants](https://ssp.imcce.fr/webservices/data/displayIAUObsCodes.php).
