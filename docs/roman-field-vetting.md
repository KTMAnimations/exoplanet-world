# Roman field comparisons

A dip or brightening can coincide with a change in many other stars. A nearby source can also produce a copy of the event in the target photometry. The worker checks both possibilities after the blind searches. It attaches review evidence to each detection and preserves the original search record.

| Status | Meaning |
| --- | --- |
| `review` | A shared excursion, a nearby timing match, or repeated ephemerides on separated stars need inspection. |
| `no_coincidence` | At least one event had enough comparison measurements and no review criterion was met. Other windows can still be untested. |
| `insufficient_data` | The comparison could not establish a usable field baseline and no separate timing check triggered review. |

None of these outcomes proves or excludes a planet. Check the individual `shared_exposures` and `ephemerides` entries, especially when only one test could run.

## Matching measurements

The worker uses the signal's reported band and time standard. It compares distinct valid samples without resampling another light curve. A signed difference curve with a measured reference is converted back to direct flux. With no reference, the check uses local changes in signed flux and makes no inference about fractional depth.

The default pool contains at most 64 other stars. A spatial index finds nearby targets within 720 arcseconds, excluding the target and positions within 2 arcseconds of it or another selected comparison. Source keys break ordering ties. Unpositioned references come from a deterministic source-key sample. Missing positions prevent a complete check for blended comparison stars.

The alignment checks all of the following.

- Known detector numbers must agree. Integration lengths must agree within 1%, with a 0.05-second floor.
- Two populated exposure IDs must agree. Unknown positions require IDs on both curves. Known positions permit a timing match when an ID is absent. Reused IDs, ambiguous repeated times and many-to-one matches are discarded.
- Native timestamps must agree within 0.05 seconds, with an extra allowance of 520 seconds times the angular separation in radians for `BJD_TDB`. This conservative geometric allowance reflects the direction dependence of [barycentric light travel times](https://docs.astropy.org/en/stable/time/index.html#barycentric-and-heliocentric-light-travel-time-corrections). When the separation is unknown the field radius bounds the allowance. The tolerance never exceeds one fifth of the shorter exposure.
- Where both curves have native UTC midpoints, those times must independently agree within 0.05 seconds. The routine does not transform one time standard into another.

## Shared exposures

Up to eight crossings are selected from the target's own measurements, prioritizing the strongest reported events. A lens search also checks up to two reported anomalies using their own epochs, widths and signs. The window selection never uses the comparison fluxes.

Let `D` be the reported duration, or the full width at half maximum for a lens. The central samples lie within half of `D` on either side of the event center. The two local baseline windows extend from 0.8 to 2.5 durations on each side, limited to 0.45 orbital periods for periodic signals. A change of detector or a gap longer than `min(D, max(5 × cadence, 0.3 × D))` breaks the segment. Only the target segment containing the nearest measurement is retained. A comparison star is excluded for that window if its own usable measurements cross a detector change or an equivalent gap between matched samples. Two central points and three baseline measurements on each side are required. Large windows are sampled at up to 32 points per baseline side and 64 central samples plus the most extreme target value.

Each comparison must have at least three matched points on each side and at least half the selected central samples, with a minimum of two. A line through the two median time and flux pairs estimates the local baseline for that star. Residuals are divided by the largest of the individual measurement error, median baseline error and robust baseline scatter (1.4826 times the median absolute deviation). The residual sign is chosen so positive values indicate a change in the reported direction. The target is excluded from every field statistic.

The worker evaluates two contrasts. One uses the median directional residual per star across the window. The second tests a single exposure chosen by the strongest standardized target residual. There is no multiplication by the square root of the number of epochs. Consecutive residuals can be correlated.

| Review condition | Whole window | Target peak exposure |
| --- | ---: | ---: |
| Matched comparison stars | ≥ 8 | ≥ 8 |
| Target directional residual | ≥ 0.25 | ≥ 3 |
| Median other-star directional residual | ≥ 1.5 | ≥ 3 |
| Other stars agreeing in sign | ≥ 80% | ≥ 80% |
| Nominal adjusted sign tail | ≤ 0.025 | ≤ 0.025 |

Every condition in a column must hold to produce that warning. The evidence includes the comparison count, median residual, robust between-star scatter, agreement fraction and the selected peak time. `sampled_source_keys` identifies the comparison pool within the revision. The maximum usable reference count, evaluated windows and exclusions for discontinuities are reported separately. Match counts refer to star–exposure pairs and can include the same exposure in overlapping windows.

The nominal tail is the upper [binomial sign-test probability](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.binomtest.html) for the observed number of positive signs with probability one half. Ties count against agreement. The adjustment multiplies this tail by two tests per sampled window, the number of windows on this target and the number of detections assessed in the run, capped at one. This is a conservative screening calculation under independent symmetric reference signs. Ensemble corrections, local crowding and shared backgrounds can violate that assumption. The output is unsuitable as a calibrated false-alarm probability or a planet probability.

## Coincident events and aliases

The comparison checks distinct sources with known positions, the same clock, band and event direction, and durations within a factor of three. Event centers must agree within 35% of the shorter width. A predicted date alone is insufficient. The worker checks for usable exposures in both event windows.

- A nearby pair within 2 arcseconds can trigger review for one shared isolated event with at least three matched exposures.
- Two periodic signals require at least two distinct coincident cycles with two or more matched exposures each. Where individual event statistics are available, a contributing crossing needs at least two measured points and signal-to-noise of at least two. The comparison period divided by the target period must agree within 0.2% of 1, 1/2, 2, 1/3, 3, 2/3 or 3/2.
- One nearby periodic match triggers review. Farther away, a common-period warning requires two other matching stars separated from the target and each other by more than 2 arcseconds. A lone distant match is recorded for inspection.

The timing index uses three-dimensional unit sky positions, with log period as an additional coordinate for periodic searches. Each signal checks at most 48 candidate records and lists up to eight matching sources. Very crowded fields, changing positions, other period ratios and events falling entirely in gaps can escape these tests. A timing match does not identify which star varied.

## Reproduce a check

Run from `services/worker` using the worker environment. The Python entry point reads an existing revision without changing the stored files.

```python
from pathlib import Path
from app.roman.field_vetting import vet_field
from app.roman.files import ledger

revision = Path("/path/to/run/r000001")
checks = vet_field(revision, ledger(revision), max_references=64)
for result_id, evidence in checks.items():
    if evidence["status"] == "review":
        print(result_id, evidence["flags"])
```

The return value is keyed only by 24-character detection IDs. `max_references` accepts 8 through 256. A bounded cache retains at most 64 MiB of measurement arrays. A `cancel` callback can interrupt by raising. Run `python -m pytest -q tests/test_roman_field_vetting.py` for seeded tests of field changes, isolated artifacts, aliases, unusable data and timing mismatches.

When a comparison flags an event, inspect the same raw and calibrated exposures, check which stars share the detector and extraction method, and localize the variable flux in independent difference images. Recheck the recovered period or event on later measurements before drawing physical conclusions.
