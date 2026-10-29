# Planet selection from an observing window

A host name does not identify a planet. Explicit planet selections and saved
planet designations take priority. When NASA's verified aliases identify more
than one planet for a host, the review page can ask the timing endpoint for an
advisory selection. This is not transit detection or proof of planetary identity.
It never changes EXOTIC's photometry, scientific time conversions or fit priors.
Both browser and server review controls use the same endpoint and decision code.
No pixels or FITS files are sent for this check, only normalized frame times.
A named planet is checked the same way against the rest of its system, because
EXOTIC fits one planet and another planet's dip in the same frames would bias it.

## Conservative inference policy

The endpoint uses NASA's `ps` table, where one row contains one publication's
parameter set. It never joins an epoch from one paper to a period from another.
A complete prediction requires a confirmed observed transit, a BJD or HJD epoch,
measured period, epoch and duration, finite nonzero two-sided uncertainties, and
measurement limit flags of zero. Any other row with a measured period and epoch
can still contradict it. Most NASA rows label their epoch plain "BJD"; on any time scale
(UTC, TT, TDB, TCB), BJD or HJD is within two minutes of BJD_TDB. Plain "JD" may
be geocentric and cannot make a prediction complete. A recorded transit timing variation prevents
automatic selection. Missing data is unknown, never evidence that a competing
planet is absent. A planet with no published transit in any row cannot be
scheduled and is treated as not transiting.

For cycle n, midpoint uncertainty is bounded with
`3 * (sigma_epoch + abs(n) * sigma_period)`. The linear sum accounts conservatively
for unknown period/epoch covariance. A prediction whose propagated uncertainty
reaches half a transit duration can rule a transit out but never make one
certain. One whose possible window spans half the period carries no timing
information and is ignored. Duration uncertainty also expands each possible
transit window. The most precise complete prediction decides when every other
published prediction puts the planet's transits around the frames within their
combined uncertainty plus the clock allowance. A looser prediction that agrees
cannot overrule it. A contradiction leaves that planet unresolved, keeping every
window any prediction allows.

Review frame timestamps are exposure midpoints converted to UTC by the shared
inspector. Its timezone-free ISOT serialization is explicitly marked UTC before
being sent. This scheduling test does not compute exact BJD times in JavaScript.
Instead, its windows include a deliberately conservative 20-minute allowance for
the barycentric light-travel correction and UTC/TDB clock difference. Supported
frame dates are 1972–2034; dates outside that range remain manual. This allowance
must never be used as an approximation in scientific reduction or transit timing.

Coverage is split at gaps exceeding five median cadences, capped at 20 minutes;
each window needs at least three distinct frame times. Each predicted transit has
two intervals around its midpoint. Any part of it may fall within half the
duration plus three duration sigma, the timing uncertainty and the clock
allowance (the possible window). The planet is in transit throughout half the
duration minus those terms (the certain window). A planet overlaps the frames
when at least three frame times fall in a certain window, so a partial transit
counts even when the frames miss its midpoint. A padded overlap at an edge is
not a certain transit. The observing span is bounded to 31 days and
candidate/cycle counts are bounded.

A planet is selected when exactly one planet overlaps, every competing planet
has a complete, usable prediction, and no competing possible window meets the
chosen planet's. Otherwise a planet is selected by elimination: the only planet
in the system with a published transit (EXOTIC cannot fit the others), or the
only planet whose transit is not ruled out for these frames. The reason says so,
including when the selected planet's predicted transits fall outside the frames.
Both matching, missing or conflicting predictions for more than one planet,
possibly coinciding dips and ambiguous coverage keep the manual planet picker
available with a reason. Unavailable catalogs also fall back to manual selection.
The catalog response is cached for one hour; observation timestamps and responses
are not cached publicly.

Simulated against every NASA system with two or more transiting planets (1,864
planets, frames spanning each one's next transit from November 2026 with an hour
either side), the rule selected the observed planet for 977 and never selected
another. The rest stay manual, mostly because a planet in the system has recorded
transit timing variations or published predictions that have drifted or conflict.

## Other planets in the frames

Frames inside another planet's possible window are cut when the selected planet
is certain to transit in the frames and no other planet's possible window meets
its own. Removing frames chosen from published predictions, not from their
brightness, leaves the fit unbiased; it only loses those frames. The decision is
made once per planet and frame revision and remembered in the browser, so frames
the user restores stay restored. Otherwise those frames are flagged and stay in
the fit until the user excludes them: when restored, when the dip may coincide
with the selected planet's (the page says so), or when the selected planet's own
transit is not certain. A planet whose transit times cannot be bounded is
reported as not ruled out.

## Primary references

- [NASA PS and PSCompPars definitions](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html)
- [NASA TAP interface](https://exoplanetarchive.ipac.caltech.edu/docs/TAP/usingTAP.html)
- [Astropy time scales and light-travel corrections](https://docs.astropy.org/en/stable/time/index.html)
- [NASA timing corrections: approximately ±500 seconds for barycentric light travel](https://fermi.gsfc.nasa.gov/ssc/data/p6v11/analysis/scitools/arrival_time_tutorial.html)
