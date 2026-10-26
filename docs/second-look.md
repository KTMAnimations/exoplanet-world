# Second look: SPOC signals that never became TOIs

**Discover → TESS → Second look** lists threshold-crossing events (TCEs) that SPOC's
pipeline detected but the TESS team never made into TOIs. Most were rejected
correctly. The review queue exists to find the few that the triage missed: in the
prime mission, 106 of the 169 community candidates later promoted to TOIs were
TCEs rejected during the TESS team's first screening (Guerrero et al. 2021).

The workflow is: published lists → triage from SPOC's own statistics → expert
review (Investigate / Dismiss) → Investigations, which measure the signal
independently at SPOC's ephemeris.

## Data

| Input | Source |
| --- | --- |
| TCEs and Data Validation statistics | MAST TCE bulk download, multi-sector run `tess2018206190142-s0001-s0096` (`*_dvr-tcestats.csv`) |
| TOIs and follow-up dispositions | NASA Exoplanet Archive TAP: `select tid,toi,tfopwg_disp,pl_orbper,toi_created from toi` |

Both files are stored by SHA-256 under the discovery runtime (`second-look/sources/`)
and the index is replaced atomically; a failed reload keeps the previous index.
Loading is started from the page (**Load SPOC's lists**). The index is shared, so a
reload waits an hour after the last successful load, or a minute after a failure.
Review decisions are kept per account in a separate database and survive reloads.

A TCE is excluded when a TOI on the same TIC has a period within 1% of the TCE's
period, or of half, double, a third or triple of it. A TOI on the same star at
another period adds the **Star already has a TOI** tag instead.

## Triage

Triage reads only SPOC's published values; nothing is re-measured or altered, and
hidden signals stay viewable with **Include hidden**. Thresholds follow SPOC DV and
Kepler Robovetter conventions: the 7.1σ search threshold, TESS's 7.5″ centroid
systematic floor (Guerrero et al. 2021), one 21″ TESS pixel and a 22 R⊕ planet
size bound.

| Tag | Kind | Rule (DV statistic) |
| --- | --- | --- |
| Bright secondary eclipse | hide | `tce_ws_maxmes` > 7.1 and `tce_albedo_stat` > 3 |
| Signal strongest outside the star | hide | `tce_hap_stat` > 3 and > `tce_cap_stat` |
| Too large for a planet | hide | `tce_prad` > 22 R⊕ |
| Offset binary | hide | `tce_dicco_msky` > 21″ and > 3σ, with a secondary, odd/even or V-shape flag |
| Secondary eclipse | flag | `tce_ws_maxmes` > 7.1 |
| Odd and even depths differ | flag | `tce_bin_oedp_stat` > 3 |
| Deep or V-shaped | flag | `tce_ror` > 0.3 |
| Centroid offset | flag | `tce_dicco_msky` > 7.5″ and > 3σ (unmeasured errors never count) |
| Transit fit did not converge | flag | `tce_full_conv` false |
| Binary signs on this star | flag | another TCE on the star is hidden or has a binary flag |
| Period under 0.5 days | flag | `tce_period` < 0.5 d |
| Star already has a TOI | rescue | a TOI on the star at another period |
| Two transits | rescue | `tce_num_transits` ≤ 2 |
| Near the threshold | rescue | `tce_max_mult_ev` < 9 |
| Large star | rescue | `tce_sradius` > 3 R☉ |

The queue is ordered clean signals first, then signals with only rescue tags, then
flagged signals, each by MES.

### Measured accuracy

Every load re-measures the rules on TCEs that did become TOIs with a follow-up
disposition (CP/KP planets versus FP/FA false positives), split by a TIC hash. The
rules were chosen on one half and are reported on both. On 25 October 2026:

| | Half 0 | Half 1 |
| --- | --- | --- |
| Confirmed planets hidden | 4 of 215 (1.9%) | 1 of 181 (0.6%) |
| False positives hidden | 26 of 81 (32%) | 27 of 101 (27%) |
| Confirmed planets with no tag | 148 of 215 (69%) | 112 of 181 (62%) |

Of 20,207 TCEs, 1,951 matched TOIs and 18,256 did not. Triage hid 8,030; 327 have no
tag, 1,247 only rescue tags and 8,652 flags. Labelled TOIs are a biased sample: they
already passed the TESS team's vetting, so these figures bound planet loss more
reliably than they estimate the hidden share of other rejected signals.

## Investigate

**Investigate** creates a private investigation from SPOC's ephemeris (period, BTJD
epoch converted to BJD_TDB, duration, depth and SPOC's uncertainties). It is
labelled a SPOC detection, never a TOI. The pipeline is the existing
catalog-candidate path with no period search:

- Up to six sectors are measured, so the signal is checked where SPOC found it; TOI
  investigations keep their two most recent sectors.
- SPOC detections, including the TCE itself, are not prior reports. Real TOI,
  confirmed-planet or false-positive matches remain.
- LEO-Vetter flux checks and the pixel source check then run as for other
  investigations.

Example (TIC 214517426.01, the top clean signal): SPOC reports 522 ppm at 21.59 d.
Measured independently in all five available sectors, the depth was 3,043 ± 14 ppm
with a 270σ odd/even difference, and LEO-Vetter found the signal dominated by a
single event with inconsistent, asymmetric depths: not a planet.

## Limits

- Only the S1–S96 multi-sector SPOC run, which covers 2-minute targets. QLP and
  newer single-sector TCEs are not included yet; QLP does not publish its full TCE
  list.
- The queue links each star's ExoFOP page for SPOC reports and follow-up notes.
- Investigations from Second look are private to the reviewer, with the existing
  limit of 200 per account.

## Checks

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_second_look.py
node --experimental-strip-types --test scripts/test-second-look.mjs scripts/test-candidate-investigations.mjs
```

The Python tests cover every rule, TOI matching and aliases, sibling binaries,
ordering and paging, per-account decisions, SPOC-seeded investigations, loading and
interrupted loads, and the API. The JavaScript tests render the queue and check the
proxy allowlist.
