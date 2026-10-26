# Second look

Discover → TESS → Second look lists SPOC threshold-crossing events (TCEs) that never
became TOIs, for expert review. Code: `services/worker/app/discovery/second_look.py`.

## Sources

| Input | Source |
| --- | --- |
| TCEs and DV statistics | MAST, `tess2018206190142-s0001-s0096_dvr-tcestats.csv` |
| TOIs | NASA Exoplanet Archive: `select tid,toi,tfopwg_disp,pl_orbper,toi_created,ra,dec from toi` |
| Confirmed planets | NASA Exoplanet Archive: `select pl_name,tic_id,ra,dec,pl_orbper from pscomppars where tran_flag=1 and pl_orbper is not null` |
| Host positions | MAST TIC, cached in `second-look/positions.json` |

Files are saved by SHA-256 in `second-look/sources/`. The index is replaced atomically.
A failed load keeps the previous index. A reload waits 1 hour after a success and 1
minute after a failure, unless the triage version changed. Decisions are stored per
account in `decisions.sqlite3`.

## Matching

A TCE is excluded when a TOI or confirmed planet on the same TIC has its period, or
1/3, 1/2, 2 or 3 times it, within 1%. TCEs are also matched by position within 2.5′.
A confirmed planet there hides the TCE (example: TIC 178367145 shows WASP-180 A b
from 5″ away), and any other TOI only flags it. Hiding for every nearby TOI would
have hidden 5 more known planets.

## Tags

| Tag | Kind | Rule |
| --- | --- | --- |
| Known planet nearby | hide | CP/KP TOI or confirmed planet within 2.5′, period or alias |
| Bright secondary | hide | `tce_ws_maxmes` > 7.1 and `tce_albedo_stat` > 3 |
| Halo signal | hide | `tce_hap_stat` > 3 and > `tce_cap_stat` |
| Too large | hide | `tce_prad` > 22 |
| Offset binary | hide | `tce_dicco_msky` > 21″ at 3σ, plus secondary, odd/even or V-shape |
| Secondary | flag | `tce_ws_maxmes` > 7.1 |
| Odd/even | flag | `tce_bin_oedp_stat` > 3 |
| V-shaped | flag | `tce_ror` > 0.3 |
| Centroid offset | flag | `tce_dicco_msky` > 7.5″ at 3σ |
| TOI nearby | flag | other TOI within 2.5′, period or alias |
| Fit unconverged | flag | `tce_full_conv` false |
| Binary host | flag | another TCE on the star is hidden or binary-flagged |
| Under 0.5 d | flag | `tce_period` < 0.5 |
| Has TOI or planet | rescue | TOI or planet on the star at another period |
| Two transits | rescue | `tce_num_transits` ≤ 2 |
| Near threshold | rescue | `tce_max_mult_ev` < 9 |
| Large star | rescue | `tce_sradius` > 3 |

Order: untagged, rescue-only, flagged; MES descending within each.

## Validation

Each load measures the hide rules on TOI-matched TCEs with CP/KP or FP/FA
dispositions, split in two halves by TIC hash. On 26 October 2026:

| | Half 0 | Half 1 |
| --- | --- | --- |
| Planets hidden | 4 of 215 | 1 of 181 |
| False positives hidden | 26 of 81 | 27 of 101 |
| Planets untagged | 146 of 215 | 110 of 181 |

Counts: 20,207 TCEs; 1,951 TOIs; 4 confirmed planets; 18,252 left, of which 8,031
are hidden, 323 untagged, 1,245 rescue-only and 8,653 flagged.

## Placeholder uncertainties

The S1–S96 file has one value in every row of each fitted-parameter `_err` column,
for example `tce_period_err` = 0.000351195. Columns that are constant across a run
are listed in `counts.placeholder_columns` and treated as unknown. The DV statistics
used by the tags vary per TCE.

## Investigate

Investigate starts a private catalog investigation at SPOC's period, epoch,
duration and depth. It measures up to 6 sectors and fits the timing jointly; the
fit replaces SPOC's placeholder errors. SPOC TCEs are not prior reports. The archive
checks ([archive-checks.md](archive-checks.md)) then run.

## Tests

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_second_look.py
node --experimental-strip-types --test scripts/test-second-look.mjs
```
