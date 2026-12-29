# Local transit follow-up windows

The [window calculator](../scripts/roman-windows.py) converts a saved periodic transit ephemeris to UTC at a specified ground observatory. It reports the sampled target and Sun altitudes during each bracket. It runs offline and makes no observing requests or changes to a run.

Use a trusted **single-result evidence ZIP** containing a periodic transit, full BJD_TDB epochs and known ICRS right ascension and declination in degrees. A run summary ZIP, a single dip, an uncorrected UTC light curve or a result with unknown coordinates cannot supply these inputs. Check `data_kind` before using a result. Synthetic events are useful for rehearsal only.

Use the worker environment from the project root. This example specifies an illustrative southern site and a week of UTC dates. Replace all three site coordinates and both dates for your observatory.

```sh
python scripts/roman-windows.py result.zip \
  --latitude-deg -24.6 --longitude-east-deg -70.4 --height-m 2635 \
  --start-utc 2027-07-01T00:00:00Z --end-utc 2027-07-08T00:00:00Z
```

The default report is JSON on standard output. Add `--format csv --output windows.csv` to create a new CSV. Existing files are protected. Add `--refined` only to use a saved joint fit from the same result. An absent or unsuccessful refinement causes an error. Without that option the original discovery fit is used even when a later fit is available.

Latitude is north-positive. East longitude runs from −180° to 180°, with western sites negative. Height is metres above the WGS84 ellipsoid, from −500 to 9,000 m. Both UTC boundaries require an explicit `Z`. Use an increasing interval of at most 31 days in 1973–2099. Events are selected by **nominal midpoint**, including the start and excluding the end. An empty result is valid. The calculator never clips the contacts to the request. Check `fully_in_interval` and `after_fit_baseline` before planning a new test. The latter is true only when the full bracket follows the selected fit's last observation, and is blank when the cutoff is unknown.

## Interpret the windows

The [shared prediction routine](../services/worker/app/roman/transit_vetting.py) evaluates cycle `k` at `epoch + k × period`. It propagates the covariance of the epoch and period with both cross terms, using the saved timing-grid second moment when needed. The bracket includes half the fitted duration and three timing standard deviations on either side of the midpoint. These conditional estimates omit duration uncertainty, alternate periods, transit timing variations and future systematics.

| Timing status | Interpretation |
| --- | --- |
| `resolved` | The timing estimate is positive and the bracket spans less than one period. |
| `duration_only` | There is no usable propagated variance. These are nominal contacts with unknown timing uncertainty. |
| `overlapping_cycles` | Adjacent timing windows overlap. A distinct event time cannot be isolated. |

Both unresolved cases have `timing_resolved=false`. A refined fit already uses its follow-up observations. Test it with additional data collected after its baseline. Keep the original evidence ZIP, the metadata digest and the selected fit with any new observations.

The [numerical implementation](../services/worker/app/roman/observing_windows.py) solves the observer light-time equation independently at the start, midpoint and end. It uses Astropy times and geodetic coordinates with the built-in ERFA Earth ephemeris, site-dependent TDB–TT conversion and the projection of the observer's barycentric position toward the target. The inversion tolerance is 0.1 ms before rounding the output to milliseconds. This numerical tolerance does not describe the accuracy of the candidate's ephemeris.

The calculation uses a fixed ICRS direction, the installed leap-second model and a local Astropy IERS-A table. The report marks Earth orientation as measured, predicted or nearest available when dates extend beyond the table. Recheck future leap seconds, predicted Earth orientation and updated transit timings near the observation. Long-term stellar motion, finite distance and gravitational propagation delays are omitted.

Each bracket includes the boundaries and midpoint, with samples at most five minutes apart. `min_target_alt_deg` and `max_sun_alt_deg` are sampled airless altitudes. Negative values put the corresponding center below the mathematical horizon. Extrema between samples, terrain, twilight criteria, weather, tracking and instrument limits require separate checks. Daylight and below-horizon events remain visible in the report.

Only the manifest and metadata are read, without extracting files or running archive code. The metadata must match the manifest's byte count and SHA-256. This checks consistency within the ZIP and cannot establish its origin. The reader caps archives at 256 MiB, manifests at 64 KiB and metadata at 4 MiB. Requests exceeding 512 events, a 31-day bracket or 50,000 altitude samples are rejected. Try a shorter interval or dates closer to the fitted observations.
