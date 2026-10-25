# Planet selection from an observing window

A host name does not identify a planet. Explicit planet selections and saved
planet designations take priority. When NASA's verified aliases identify more
than one planet for a host, the review page can ask the timing endpoint for an
advisory selection. This is not transit detection or proof of planetary identity.
It never changes EXOTIC's photometry, scientific time conversions or fit priors.
Both browser and server review controls use the same endpoint and decision code.
No pixels or FITS files are sent for this check, only normalized frame times.

## Conservative inference policy

The endpoint uses NASA's `ps` table, where one row contains one publication's
parameter set. It never joins an epoch from one paper to a period from another.
It requires a confirmed observed transit, explicit BJD_TDB epoch, measured period,
epoch and duration, finite nonzero two-sided uncertainties, and measurement limit
flags of zero. A recorded transit timing variation prevents automatic selection.
Missing data is unknown, never evidence that a competing planet is absent.

For cycle n, midpoint uncertainty is bounded with
`3 * (sigma_epoch + abs(n) * sigma_period)`. The linear sum accounts conservatively
for unknown period/epoch covariance. Predictions whose propagated uncertainty
reaches half a transit duration are not used to choose a planet. Duration
uncertainty also expands each possible transit window. Complete published
predictions that disagree leave that planet unresolved.

Review frame timestamps are exposure midpoints converted to UTC by the shared
inspector. Its timezone-free ISOT serialization is explicitly marked UTC before
being sent. This scheduling test does not compute exact BJD times in JavaScript.
Instead, its windows include a deliberately conservative 20-minute allowance for
the barycentric light-travel correction and UTC/TDB clock difference. Supported
frame dates are 1972–2034; dates outside that range remain manual. This allowance
must never be used as an approximation in scientific reduction or transit timing.

Coverage is split at gaps exceeding five median cadences, capped at 20 minutes;
each window needs at least three distinct frame times. A matching midpoint's
entire uncertainty and clock allowance must be inside one coverage window.
A padded overlap at an edge is insufficient to auto-select. The observing span
is bounded to 31 days and candidate/cycle counts are bounded.

Selection occurs only when exactly one planet overlaps and every competing
planet has a complete, usable prediction placing its transits outside coverage.
Both matching, neither matching, missing predictions, conflicting predictions,
and ambiguous coverage keep the manual planet picker available with a reason.
Unavailable catalogs also fall back to manual selection. The catalog response is
cached for one hour; observation timestamps and responses are not cached publicly.

## Primary references

- [NASA PS and PSCompPars definitions](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html)
- [NASA TAP interface](https://exoplanetarchive.ipac.caltech.edu/docs/TAP/usingTAP.html)
- [Astropy time scales and light-travel corrections](https://docs.astropy.org/en/stable/time/index.html)
- [NASA timing corrections: approximately ±500 seconds for barycentric light travel](https://fermi.gsfc.nasa.gov/ssc/data/p6v11/analysis/scitools/arrival_time_tutorial.html)
