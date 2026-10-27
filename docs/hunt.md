# Transit hunt (Discover → TESS → Dips)

Pipelines need repeating transits inside one short window. Long-period planets
show one or two dips years apart, and planets around eclipsing binaries transit
at irregular times. The hunt stitches up to 30 TESS sectors per star, removes
what is already known, and lists the remaining dips for people to review.
Code: `services/worker/app/discovery/hunt.py`, `src/components/hunt-review.tsx`.
Nothing is fitted to a planet model and nothing is a disposition.

## Stars

| Campaign | Stars | Removed before searching |
| --- | --- | --- |
| Known systems | Hosts of PC, APC, CP and KP TOIs and of confirmed transiting planets (8,461 on 26 Oct 2026), except catalogued binaries | Every catalogued transit: 0.75 durations each side plus 3σ timing at mid-data |
| Eclipsing binaries | Detached TESS-EBs systems (Prša et al. 2022, morphology < 0.6, P ≥ 1 d; 2,756) | Both eclipses (1.5 half-widths + 0.05 d), then the binary's folded out-of-eclipse shape |

The binary campaign also admits 3,839 additional systems from the vetted
[Kostov et al. 2025 Table 3](https://cdsarc.cds.unistra.fr/viz-bin/ReadMe/J/ApJS/279/50?format=html&tex=true).
Both eclipse epochs and durations must be measured, P ≥ 1 d, their summed
duration must be less than 20% of the period, and the padded masks must not
overlap. The two measured epochs set the secondary phase; no circular orbit or
morphology is invented. Existing TESS-EBs entries keep their original masks.
The catalog's 872,720 unvetted targets are excluded. A failed optional catalog
request is recorded and cached for an hour; the original campaigns continue.

- **Catalogues:** NASA TOI table and `pscomppars`, and VizieR `J/ApJS/258/16/tess-ebs`, cached for a day.
- **Duplicate entries:** a planet listed as both a TOI and a confirmed planet is masked by both entries. The composite table can pair an epoch and a period from different papers; TOI-4562 b's composite epoch is 105 days off its transits.
- **Imprecise entries:** an entry whose 3σ timing exceeds 0.25 days is not masked, because it would hide good data. Dips near its predicted transits with a similar duration and depth are flagged as a known planet.
- **Similar:** duration and, when catalogued, depth within a factor 2. The box grid steps by about 1.5 and the strongest box sits inside a limb-darkened transit, so a 5.3 h transit is often found as a 3 h dip.
- **Missing secondaries:** a secondary eclipse that is missing, or catalogued at phase 0 or 1, is masked at phase 0.5.

## Search

1. Bin to 10 minutes, or the sector's own cadence if longer (30-minute FFI sectors).
2. Detrend each duration group with a running median about four times its longest dip: 0.75 d for 2–4.5 h dips, 1.5 d for 6.5–9 h, 3 d for 13–19 h.
3. Scan boxes of 2, 3, 4.5, 6.5, 9, 13 and 19 h against a baseline the same width each side, separated by a quarter-duration guard.
   - Noise is the per-segment robust scatter times a red-noise factor β (Pont et al. 2006) at each duration.
   - A box needs 75% of its cadences, and half of each baseline side or 90% of one side.
4. Keep the strongest non-overlapping dips at SNR ≥ 7. Re-detrend with them masked and measure again.
5. Search the inverted flux the same way, skipping each dip's own shoulders. The strongest brightening is the star's false-alarm reference.

Flags never delete a dip:

| Flag | Meaning | Hidden by default |
| --- | --- | --- |
| Flux step | Baselines either side differ by > ½ the depth and > 3σ | yes |
| Absent from SAP flux | SAP depth below 30% of PDCSAP | yes |
| Eclipse-deep | Deeper than 3% | yes |
| Repeats at the binary period | Half the covered predictions at the binary period also dip, or a pair or train at ¼, ⅓, ½, 1, 2, 3 or 4 binary periods (within 0.5%) | yes |
| At a masked eclipse phase | Within 2 mask half-widths + 0.1 d of an eclipse | yes |
| A known planet's transit | Near an unmasked catalogued transit with similar duration and depth | yes |
| Part of a wider dimming | Both baselines (or the one available) sit more than 0.4 × the depth, and 3σ, below the flux one baseline further out | no |
| Baseline on one side only, Near a data gap, Asymmetric, Scatter inside the dip, No stronger than this star's brightenings (SNR < 1.2 × inverted maximum) | | no |
| Matches a known planet's period | A pair or train at a catalogued period, or twice or half it, within 1%; a catalogued period n ≥ 3 times the train's (an alias) with the catalogued transit on the train's ephemeris; or a dip one or two catalogued periods (within 2%) from a similar dip | no; listed after clean dips |

## Pairs and trains

Two unflagged dips with depth ratio 0.5–2 and duration ratio 0.6–1.67 are tested
at every gap/n down to max(1 d, 2 durations), at most 1,000 periods. Pairs are
tested widest gap first.

- **Ruled out:** a covered predicted transit with deficit + 3σ below half the dips' depth.
- **Another dip:** a covered prediction above half the depth at 3σ. Three or more dips make a train.

Each dip is reviewed in one group. Trains with the most dips are chosen first,
then pairs with the fewest flags and strongest dips, without overlap.
Review order: clean trains, clean pairs, clean single dips, then anything flagged.
The review's "What to look for" guide takes one decision at a time: Transit (Keep),
Eclipsing binary, Variability or Systematics. For each, it says what the decision
looks like in each review panel (`src/lib/dips-guide.ts`). It then steps through three
real examples, one at a time, drawn with the review's own panels and flags:

| Decision | Examples |
|---|---|
| Transit | TOI-3296.01, TOI-2398.01 and TOI-2350.01 (TESS planet candidates), found again by the search |
| Eclipsing binary | TIC 138650903, TIC 92743594 and TIC 156577475 (TESS-EBs binaries, eclipses under 3%) |
| Variability | TIC 391903064, TIC 142276270 and TIC 143842198 (flagged part of a wider dimming) |
| Systematics | TIC 261136679, TIC 287776397 and TIC 139702105 (flagged near a data gap) |

The search keeps no light curve for eclipses, so the eclipse examples are the
search's own functions run on each binary's two most recent sectors with nothing
masked. `scripts/build-dips-guide.py` builds `public/guides/dips-examples.json`
from the saved dip details, as evenly spaced points with flux in 10 ppm units,
because the release archive has a size limit.
A pair or train is one review item, led by its strongest dip. A decision applies
to all of its dips. The review screen shows the dips folded at the best period,
the surviving periods with duration fit (as in [toi-followup.md](toi-followup.md))
and the next transits.
When a train's dips last over 1.1× as long as a central transit around the star could
at its best period, the screen flags it against a planet. Odd/even and phase-0.5 folds
for trains are not drawn yet: the light curve is not kept after a star is searched, so
they need to be saved by the search.

## Running

The hunt runs in the worker under the survey's pause and reduction priority.

- **Pace:** one star at a time, alternating campaigns. Known-system hosts are
  brightest first. Binaries alternate three P ≥ 7 d hosts with one shorter-period
  host, brightest first within each group. Published transiting circumbinaries
  favor longer-period binaries ([Davies et al. 2026](https://arxiv.org/abs/2604.09435));
  this allocation retains short-period exploration and is not a probability model.
- **CPU:** the thread runs at the lowest priority (nice 19).
- **Failures:** retried after 7 days.
- **Results:** compressed per star in `hunt/stars/`, about 3–24 KB each, with an index and per-account decisions in `hunt/`.
- **Light curves:** kept for the first six unflagged dips on a star.
- **Measured pace:** about 27 s per star on the 2-core production server on 26 Oct 2026, so both campaigns (11,217 stars) take about 3½ days.
- **Versions:** results carry `VERSION` and only the current one is listed.
  When a new version keeps the same detection (`SAME_SEARCH`), its stars without
  dips stay searched, and stars with dips are searched again first, in target
  order. `hunt-4` (26 Oct) added the wider-dimming and known-period checks to the
  4,934 `hunt-3` stars; 3,057 had dips.

## Benchmark (26 Oct 2026)

The sample was 40 reproducibly drawn real stars, 20 known-system hosts and 20
detached binaries, using their 12 most recent sectors and the masks above.

- **Injections:** 400 batman transits (b = 0.3, quadratic limb darkening), each 2.5–16 h long and 200–6,000 ppm deep, injected one at a time into both PDCSAP and SAP flux.
- **Expected SNR:** from the uninjected noise at the nearest searched duration.

| Expected SNR | Injections | Found | Found and unflagged |
| --- | --- | --- | --- |
| < 5 | 273 | 8% | 1% |
| 5–7 | 35 | 63% | 29% |
| 7–10 | 28 | 75% | 46% |
| 10–15 | 24 | 100% | 58% |
| 15–25 | 21 | 95% | 81% |
| ≥ 25 | 18 | 100% | 61% |

At expected SNR ≥ 10, 100% of 51 known-system injections and 92% of 12 binary
injections are found. Most flagged recoveries sit at gaps or sector edges.
`hunt-4` finds exactly the same dips as `hunt-3`. Its factor-2 similarity flags two
more injections at SNR 10–15 as a known planet's transit; both lie within about a
duration of a catalogued transit (10–15: 67% → 58% unflagged).

Without injections, there were 0.25 unflagged dips per known-system star before
the known-period flag. Most were TOI-4199.01's own transits at a period 0.007 days
from its catalogued 4.4466 days. There were 0.3 unflagged dips per binary (0.4
before the wider-dimming flag), most from two binaries with dips at fixed
non-eclipse phases, possibly third-body eclipses. This is a feasibility benchmark
on 40 stars, not a calibrated false-positive rate.

The wider-dimming cutoff comes from the same injections. Recovered injections had
a median baseline drop of 0.00–0.02 depths; at expected SNR ≥ 10 the largest was
0.35, and none of 62 exceeded 0.4. Variability troughs on the stars below measured
0.45–1.4.

## Review list check (26 Oct 2026)

Of the first 150 review items from `hunt-3`, 106 known-system and 139 binary items
came from stars with 8 or more dips. Light curves of the leading stars showed:

- **Variability troughs:** TIC 103448870 (a 3.3-day rotation, ±2.7%),
  143842198, 391903064. The running median cannot follow the variation, and
  chance alignments of its minima formed trains at 30, 67, 85 and 365 days. These
  are now flagged as part of a wider dimming.
- **A known planet off its ephemeris:** TIC 468981993's dips are 7.99–8.01 days
  apart, but TOI-2556.01's catalogued 8.0149-day ephemeris misses them by a day.
  These are now flagged by their spacing.
- **A resolved alias:** TIC 37117064's train at 22.3032 days passes through
  TOI-4706.01's catalogued transit; 735.98 days = 33 × 22.3032 days. The review
  names the ratio.
- **Left for review:** TIC 4918918 (Wolf 327), 0.45% dips every 3.8979 days in
  sectors 21 and 48, which no catalogued signal explains; TIC 422038373, 2.5%
  eclipses every 21.1 days in an 8.2-day binary; TIC 47757785, 40-hour dimmings
  wider than the box and its baselines together.

Known planets, without masks (circumbinary planets with only the eclipses masked):

- **TOI-2180 b:** both transits found (SNR 80, 120). As a pair, only the 260.07-day gap survives; 239 shorter periods are ruled out.
- **TOI-813 b:** all 8 covered transits found; a train at 83.8956 d (catalogue 83.8911 d).
- **TOI-1338 b** (circumbinary): transits found at SNR 10–13, for example BTJD 2331.01, 3085.42 and 4025.63. Its timing is not linear, so the TOI mask leaves them as pairs. The review screen names the star's known planets.

Limits:

- Dips shallower than about SNR 7 per event, and multi-transit planets whose individual transits are below that, are not found. The survey covers short periodic signals.
- Dips at sector edges often lack a full baseline.
- On stars with dips every day or two, excluding each dip's shoulders removes most
  brightenings, so the inverted-flux reference can understate the noise.
- Contact binaries and binaries shorter than a day are not searched.

## Tests

The additional-catalog experiment selected 16 new hosts by a frozen hash order;
eight had public pipeline light curves, all QLP. The original span-uniform test
recovered 5/64 injections, including its data gaps and eclipse overlaps. A
separately declared development test placed centers at observed cadences and
recovered 7/64; both of the two cases with expected box SNR ≥ 10 were retained
without flags. No unflagged dips appeared in the eight original or eight inverted
curves. Missing products were not replaced. These small feasibility tests do not
measure field precision or calibrate population completeness. They expose large
losses from sparse sector coverage, low SNR and eclipse masking; they do not
qualify mono-cbp or change the hunt's detector. The original 2,756 targets have
identical search inputs and detection behavior. Reproduce with a frozen input
directory using `scripts/benchmark-hunt-extension.py`; `--retrieve-only` fetches
at most two products per host, and `--timing observed` selects the separate
conditional experiment.

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_hunt.py
node --experimental-strip-types --test scripts/test-hunt.mjs
```
