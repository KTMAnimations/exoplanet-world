# Second look (retired)

Removed from Discover on 28 October 2026. Dips is now the default TESS view.
The Second look API, automatic admissions and archive monitoring are removed.
Pending automatic TCE investigations stop retrying; saved evidence remains
accessible in Investigations, where an explicit Retry resumes requested work.
Shared curve panels, flags and guide examples remain in use by Survey and Dips.
The rest of this document records the former implementation.

Discover → TESS → Second look lists SPOC threshold-crossing events (TCEs) that never
became TOIs. Bounded automatic selection sends signals to the existing
investigation pipeline while optional review remains available. Code:
`services/worker/app/discovery/second_look.py` and `autonomous.py`.

## Sources

| Input | Source |
| --- | --- |
| TCEs and DV statistics | MAST, `tess2018206190142-s0001-s0096_dvr-tcestats.csv` |
| TOIs | NASA Exoplanet Archive: `select tid,toi,tfopwg_disp,pl_orbper,toi_created,ra,dec from toi` |
| Confirmed planets | NASA Exoplanet Archive: `select pl_name,tic_id,ra,dec,pl_orbper from pscomppars where tran_flag=1 and pl_orbper is not null` |
| Host positions | MAST TIC, cached in `second-look/positions.json` |
| Community TOIs (optional) | ExoFOP `download_ctoi.php?sort=ctoi&output=pipe` |
| Binary stars (optional) | SIMBAD TAP: main name and object type of `ident` = `TIC <id>`, 400 stars per query |

Files are saved by SHA-256 in `second-look/sources/`. The index is replaced atomically.
A failed load keeps the previous index. A reload waits 1 hour after a success and 1
minute after a failure, unless the triage version changed. Decisions are stored per
account in `decisions.sqlite3`. If ExoFOP or SIMBAD fails, the index loads without their tags and
the state records the error.

## Matching

A TCE is excluded when a TOI or confirmed planet on the same TIC has its period, or
1/3, 1/2, 2 or 3 times it, within 1%. TCEs are also matched by position within 2.5′.
A nearby planet or TOI flags the TCE. Position plus a period or harmonic alone
does not establish source or event identity. Same-TIC TOI exclusions still use
the legacy approximate-period rule; auditing that restriction with complete
catalog timing and measured TESS events remains necessary.

## Tags

| Tag | Kind | Rule |
| --- | --- | --- |
| Known planet nearby | flag | CP/KP TOI or confirmed planet within 2.5′, period or alias; identity unresolved |
| Bright secondary | hide | `tce_ws_maxmes` > 7.1 and `tce_albedo_stat` > 3 |
| Halo signal | hide | `tce_hap_stat` > 3 and > `tce_cap_stat` |
| Large fitted radius | flag | `tce_prad` > 22; binary-host and dilution assumptions require checking |
| Binary star | flag | SIMBAD object type SB* (spectroscopic) or EB* (eclipsing binary) |
| Offset binary | hide | `tce_dicco_msky` > 21″ at 3σ, plus secondary, odd/even or V-shape |
| Secondary | flag | `tce_ws_maxmes` > 7.1 |
| Odd/even | flag | `tce_bin_oedp_stat` > 3 |
| V-shaped | flag | `tce_ror` > 0.3 |
| Centroid offset | flag | `tce_dicco_msky` > 7.5″ at 3σ |
| TOI nearby | flag | other TOI within 2.5′, period or alias |
| Community candidate | flag | ExoFOP CTOI on the star at this period or 1/2, 2 times it, within 1% |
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
| Planets hidden | 3 of 215 | 0 of 181 |
| False positives hidden | 17 of 81 | 22 of 101 |
| Planets untagged | 146 of 215 | 110 of 181 |

On identical frozen inputs, changing only the size/nearby-planet hide rules
retains two of five previously hidden CP/KP associations and adds 3,251 queue
entries. Three CP/KP associations remain hidden by halo/offset-binary rules.
These are previously inspected regression associations, not recovered new
planets or a measured field precision. The comparison script and limits are in
[discovery-autonomy.md](discovery-autonomy.md).

## Catalogued context

The DV statistics cannot show that a star is a known binary or that a signal was
reported before. On 26 October 2026, 14 of the 40 leading visible signals were
already CTOIs, and SIMBAD named binaries among the rest. TIC 165493409.01 (P =
9.1131 d, 5,412 ppm, no odd/even difference, secondary or centroid offset) is
EBLM J1201-36, an F star eclipsed by an M dwarf with a published spectroscopic
orbit (Triaud et al. 2017). Its 2020 CTOI from photometry alone still reads PC.

| On TOI-matched TCEs | Confirmed planets (396) | False positives (177) | Visible queue (13,472) |
| --- | --- | --- | --- |
| SIMBAD SB* | 1.8% | 12.4% | 7.1% |
| SIMBAD EB* | 0.5% | 0% | 3.6% |
| CTOI at the period | 11.1% | 9.0% | 1.2% |
| TESS-EBs at the period | 10.6% | 15.3% | 5.4% |

SIMBAD binaries therefore flag rather than hide. A CTOI is not evidence either way;
it says the signal needs follow-up, not discovery. TESS-EBs is not evidence either: it lists
almost as many confirmed planets as false positives at their own period. On all TOIs
(27 Oct 2026) it lists 5.8% of confirmed planets and 4.6% of false positives at the
period, and 1.1% and 0.9% at twice it; its morphology does not separate them (median
0.3 for both). Discover's purpose is uncategorized signals, though, and a listing is a categorization,
so since `second-look-triage-6` a TCE whose star is listed at its period or ½, 2 or 3 times
it is hidden ("Catalogued binary") and never selected automatically. The rule is left out
of the validation above, which measures signal quality. Review screens and
investigations name the listing, with its period against the signal's, from the copy
Dips downloads (`hunt.catalogued_binary`, read without fetching). Example:
TIC 150101799.01 (0.7886 d) is TESS-EBs' detached binary at 1.5772 d, twice the period.

## Placeholder uncertainties

The S1–S96 file has one value in every row of each fitted-parameter `_err` column,
for example `tce_period_err` = 0.000351195. Columns that are constant across a run
are listed in `counts.placeholder_columns` and treated as unknown. The DV statistics
used by the tags vary per TCE.

## Review

Start review shows one open signal per screen. Keys: I investigate, D dismiss then
1–5 for the reason, → skip, ← back, U undo. The queue continues with `after=<id>`,
so decisions never shift the position.

Each screen folds TESS light curves at SPOC's period, epoch and duration, unchanged
(`review_curve.py`). Up to six sectors are used: those with a predicted transit
first, then the most recent. Flux is quality-filtered corrected flux, detrended
with a max(2 d, 6 × duration) window and the transits masked, then measured by the
survey's `vet_signal`. Panels: transit, odd and even transits, phase 0.5 on the
same flux scale, each sector with its predicted transits marked, and each transit's own
depth against the folded depth. A transit consistent with no dip and over 3σ (× β) short
of the folded depth is drawn hollow; enough of them raise "No dip at N of M transits".
The shaded band
is SPOC's duration. A missing duration uses min(5% of the period, 6 h) and is labelled.
SNR, odd/even and phase-0.5 significances are divided by a red-noise factor β
(Pont et al. 2006): out-of-transit scatter binned to the duration, over its
white-noise expectation, at least 1. β ≥ 1.5 is shown beside the SNR.

"What to look for" takes one decision at a time: Planet-like, Eclipsing binary,
Variability, Systematics or Nearby source. For each, it says what the decision looks
like in each review panel (`src/lib/second-look-guide.ts`). It then steps through two to
four real examples, one at a time, each drawn with the review's own panels and its "Against a
planet" line:

| Decision | Examples |
|---|---|
| Planet-like | TOI-191.01 (known planet); TIC 345897708 and TIC 355095316 (Second look signals) |
| Eclipsing binary | V690 Pup; TIC 55602946; TOI-184.01 (TESS false positive) |
| Variability | TIC 350559457 and TIC 410421717 (Second look signals); TOI-796.01 (TESS false alarm) |
| Systematics | TIC 300295060, TIC 1740238 and TIC 12435154 (Second look signals); TOI-4341.01 (TESS false alarm) |
| Nearby source | TOI-4279.01 (TOI nearby) and TOI-2550.01 (centroid offset), which look like planets; TOI-189.01, which looks like a binary. All are TESS false positives |

The queue examples come from the first 40 open signals on 27 Oct 2026. All 40 were
untagged, and 57 of the first 100 had three or four transits.

`scripts/build-second-look-guide.py` builds `public/guides/second-look-examples.json`
from the saved review curves. The examples load when the guide opens. Sectors keeps up
to three sectors with transits, each averaged to 100 points, because the release
archive has a size limit. The file also carries the worker's labels for the
examples' tags, so Survey, which has no Second look status, shows the same flags.

The Dips review has its own guide, laid out the same way (see [hunt.md](hunt.md)).
The guide is open until a reviewer hides it. On screens 1280 px and wider it sits in a
column beside the review and stays in view while scrolling; the pair widens into the
window's margins so the signal's panels keep close to their usual size. On narrower
screens it sits above the review.

"Against a planet" lists what argues against each signal (`secondLookFlags`). Curve
significances are divided by β and use the survey's 3σ:
- "No clear dip in this light curve" when the SNR is under 3, or "No measurable
  transits" when none could be measured.
- "No dip at k of n transits": transits whose own box depth is below 1 error (× β)
  and more than 3 errors below the folded depth. This appears at up to eight transits,
  or when at least a quarter are missing. It replaces the odd/even line, because
  missing transits cause that mismatch.
- "Odd and even depths differ", "Dip at phase 0.5" and "Brighter at phase 0.5". A
  brightening is how a wave looks.
- "Catalogued binary at this period" for a catalogued eclipsing or ellipsoidal binary
  at the signal's period or ½, 2 or 3 times it. A binary over 5″ away also gives its
  distance, which points to a nearby source.
- Every SPOC flag or hide tag, with the threshold it tripped.

"Catalogued" lists up to three variable stars within 2.5′, nearest period matches
first, in plain words (for example "V690 Pup (VSX: eclipsing binary, 2.4496 d)").
The list comes from `known_variables`, the investigations' query of VSX, ASAS-SN,
ZTF and Gaia DR3 eclipsing binaries. The background curve build runs it at the TIC
position (`review_curve.variables`), so Survey reviews get it too. A catalogue
outage shows as unavailable and never fails the curve. Curves from before
`second-look-curve-3` rebuild when opened.

"No flags against a planet" appears once the curve is measured and nothing argues
against it. TESS does not publish why it passed over a TCE, so these are the
checks, not TESS's stated reasons. CTOIs and rescue tags stay on the context line.
The review links SIMBAD beside ExoFOP; tags name the CTOI and the SIMBAD entry.

"Has TOI or planet" lists the star's known TOIs and planets with their periods, read
on demand from the loaded catalog snapshot (`host_signals`), so aliases can be checked
without ExoFOP.

Curves build in the background (two at a time, up to eight queued) and are saved in
`second-look/curves/`; the newest 2,000 are kept. A failure is shown and retried after
10 minutes.

## Investigate

With the shared survey enabled, the server admits at most four new Second Look
signals per rolling day, with two ready/running records and one numerical investigation
at a time. Every fourth admission explores flagged/hidden signals in deterministic
hash order. Other admissions use published triage category and MES. Missing timing
or subthreshold inputs cannot be admitted. Observation reductions, global pause
and the existing resource limits remain authoritative. A large search backlog
does not veto the ledger's reserved investigation turn.
Completed reports waiting through an archive-service backoff do not occupy the
two admission slots.

Completed automatic TCE cases get a bounded daily product check and weekly
catalog refresh. Changed product URIs or source rows queue a fresh attempt;
unchanged measurements are reused. Earlier reports survive retries. This is a
pilot budget, not an empirically optimized planet-yield policy.

Investigate starts a private catalog investigation at SPOC's period, epoch,
duration and depth. It measures up to 6 sectors and fits the timing jointly; the
fit replaces SPOC's placeholder errors. SPOC TCEs are not prior reports. The archive
checks ([archive-checks.md](archive-checks.md)) then run.

## Tests

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_second_look.py
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_review_curve.py
node --experimental-strip-types --test scripts/test-second-look.mjs
```
