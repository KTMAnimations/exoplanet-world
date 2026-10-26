# TESS follow-up planner

Discover → TESS → Follow-up lists TOIs worth observing from the ground. Code:
`services/worker/app/discovery/toi_followup.py`, `src/components/toi-followup.tsx`.

## Source

NASA Exoplanet Archive TOI table, PC and APC only, cached for one day:

```sql
select toi,tid,tfopwg_disp,pl_tranmid,pl_tranmiderr1,pl_tranmiderr2,pl_orbper,pl_orbpererr1,
pl_orbpererr2,pl_trandurh,pl_trandep,st_tmag,st_rad,st_logg,pl_rade,ra,dec,rowupdate
from toi where tfopwg_disp in ('PC','APC')
```

The table omits ground-based timings posted on ExoFOP, so some ephemerides may
already be refreshed. A missing or zero error is unknown, not perfect timing.

ExoFOP's TOI export (`download_toi.php?sort=toi&output=csv`, refreshed in the
background daily, because it can take over a minute) adds
the Time Series Observations count per TOI. Rows show it as ground light curves,
and "No ground light curves" keeps only TOIs with a count of 0. On 26 October 2026,
45 of the 373 lost-timing TOIs within 0.4 m reach had none. The uploads' timings are
not used. Until the first refresh lands, or if ExoFOP is unavailable, counts stay
unknown; a failed refresh is retried after an hour.

## Timing lost

A TOI is listed when the 1σ uncertainty of its next transit exceeds half the
duration (Zellem et al. 2020). σ² = σ_T0² + n²σ_P², with the larger published error
and zero covariance. Rows are sorted by the time to cover, duration + 2σ. Times
are BJD_TDB; UTC removes the barycentric light travel time at the geocentre.

Telescope filters use the report's rough reach, not measured precision: 6-inch
needs depth ≥ 1% and Tmag ≤ 12; 0.4 m needs depth ≥ 0.3% and Tmag ≤ 13.

## Two transits

A listed period above 300 d is usually the gap between two transits. Check
periods downloads up to 30 TESS sectors, detrends them with the catalog transits
masked, and tests each gap/n down to max(1 d, 2 durations), at most 1,000 values.

- A predicted transit counts only when cadences cover 60% of the central half of
  the transit and a local baseline exists.
- A period is ruled out when a covered prediction has deficit + 3σ below half the
  catalog depth. σ is the larger of the formal error and the baseline scatter
  divided by √N.
- A covered prediction with deficit − 3σ above half the depth counts as another
  transit seen.
- Duration fit compares the catalog duration with a central transit on a circular
  orbit, using the star's density from st_rad and st_logg. Above 1.1 needs an
  eccentric orbit or different stellar parameters; it is not ruled out.

Checks run one at a time in the background and are saved in `toi-followup/periods/`.
TOI-1812.01 (listed 1,453.8 d) leaves 8 of 1,000 periods, including 111.8 d (gap ÷ 13),
the period Unistellar observers measured.

## Tests

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_toi_followup.py
node --experimental-strip-types --test scripts/test-toi-followup.mjs
```
