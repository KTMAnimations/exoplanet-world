# Planet selection from an observing window

A host name does not identify a planet. Explicit selections and saved designations win. When NASA aliases give several planets for a host, the review page asks the timing endpoint for an advisory pick. Browser and server use the same decision code. Only normalized frame times are sent, no pixels. This never changes EXOTIC photometry, time conversion or priors.

A named planet is checked the same way against the rest of its system, since another planet's dip would bias the fit.

## Predictions

Data comes from NASA's `ps` table, one publication per row. Epoch and period are never mixed across rows.

A complete prediction needs:
- a confirmed transit with a BJD or HJD epoch
- measured period, epoch and duration
- finite nonzero two-sided uncertainties
- limit flags of zero

Plain "JD" may be geocentric and is not complete. Any row with a period and epoch can still contradict a complete one. A recorded TTV blocks automatic selection. Missing data is unknown, not evidence of absence. A planet with no published transit is treated as not transiting.

Midpoint uncertainty for cycle n is `3 * (sigma_epoch + abs(n) * sigma_period)`. Duration uncertainty widens each window. If the uncertainty reaches half a duration, the prediction can rule a transit out but never confirm one. If the window spans half the period, it is ignored. The most precise complete prediction decides; a looser one cannot overrule it. A contradiction leaves the planet unresolved and keeps every window.

## Frame times

Frame times are exposure midpoints in UTC. JavaScript does not compute BJD, so each window carries a 20 minute allowance for light travel and the UTC/TDB offset. Do not reuse this allowance in reduction. Supported dates are 1972 to 2034; others stay manual.

Coverage splits at gaps over five median cadences, capped at 20 minutes. A window needs at least three distinct frame times, and the span is limited to 31 days. Each predicted transit has two intervals:
- possible: half the duration plus 3 sigma, timing uncertainty and clock allowance
- certain: half the duration minus those terms

A planet overlaps the frames when at least three frame times fall in a certain window.

## Decision

A planet is selected when exactly one overlaps, every competitor has a complete usable prediction, and no competing possible window meets the chosen one. Otherwise it can be selected by elimination: the only planet with a published transit, or the only one not ruled out for these frames. The reason is shown, including when predicted transits fall outside the frames.

Conflicting or missing predictions, possibly coinciding dips and catalog outages keep the manual picker with a reason. The catalog response is cached for one hour. Observation times are never cached publicly.

## Other planets in the frames

Frames inside another planet's possible window are cut when the selected planet certainly transits in the frames and no other possible window meets its own. The decision is made once per planet and frame revision and kept in the browser, so restored frames stay restored. Otherwise those frames are flagged and kept until the user excludes them. That covers restored frames, possible coincidence with the selected planet, and an uncertain transit for the selected planet. A planet whose times cannot be bounded is reported as not ruled out.

## References

- [NASA PS columns](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html)
- [NASA TAP](https://exoplanetarchive.ipac.caltech.edu/docs/TAP/usingTAP.html)
- [Astropy time](https://docs.astropy.org/en/stable/time/index.html)
