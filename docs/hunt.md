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
| Baseline on one side only, Near a data gap, Asymmetric, Scatter inside the dip, No stronger than this star's brightenings (SNR < 1.2 × inverted maximum) | | no |
| Matches a known planet's period | A train at a catalogued period, or twice or half it, within 1% | no; listed after clean dips |

## Pairs and trains

Two unflagged dips with depth ratio 0.5–2 and duration ratio 0.6–1.67 are tested
at every gap/n down to max(1 d, 2 durations), at most 1,000 periods. Pairs are
tested widest gap first.

- **Ruled out:** a covered predicted transit with deficit + 3σ below half the dips' depth.
- **Another dip:** a covered prediction above half the depth at 3σ. Three or more dips make a train.

Each dip is reviewed in one group. Trains with the most dips are chosen first,
then pairs with the fewest flags and strongest dips, without overlap.
Review order: clean trains, clean pairs, clean single dips, then anything flagged.
A pair or train is one review item, led by its strongest dip. A decision applies
to all of its dips. The review screen shows the dips folded at the best period,
the surviving periods with duration fit (as in [toi-followup.md](toi-followup.md))
and the next transits.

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

## Benchmark (26 Oct 2026)

The sample was 40 reproducibly drawn real stars, 20 known-system hosts and 20
detached binaries, using their 12 most recent sectors and the masks above.

- **Injections:** 400 batman transits (b = 0.3, quadratic limb darkening), each 2.5–16 h long and 200–6,000 ppm deep, injected one at a time into both PDCSAP and SAP flux.
- **Expected SNR:** from the uninjected noise at the nearest searched duration.

| Expected SNR | Injections | Found | Found and unflagged |
| --- | --- | --- | --- |
| < 5 | 273 | 8% | 1% |
| 5–7 | 35 | 63% | 31% |
| 7–10 | 28 | 75% | 46% |
| 10–15 | 24 | 100% | 67% |
| 15–25 | 21 | 95% | 81% |
| ≥ 25 | 18 | 100% | 61% |

At expected SNR ≥ 10, 100% of 51 known-system injections and 92% of 12 binary
injections are found. Most flagged recoveries sit at gaps or sector edges.

Without injections, there were 0.25 unflagged dips per known-system star before
the known-period flag. Most were TOI-4199.01's own transits at a period 0.007 days
from its catalogued 4.4466 days. There were 0.4 unflagged dips per binary, most from
two binaries with dips at fixed non-eclipse phases, possibly third-body eclipses.
This is a feasibility benchmark on 40 stars, not a calibrated false-positive rate.

Known planets, without masks (circumbinary planets with only the eclipses masked):

- **TOI-2180 b:** both transits found (SNR 80, 120). As a pair, only the 260.07-day gap survives; 239 shorter periods are ruled out.
- **TOI-813 b:** all 8 covered transits found; a train at 83.8956 d (catalogue 83.8911 d).
- **TOI-1338 b** (circumbinary): transits found at SNR 10–13, for example BTJD 2331.01, 3085.42 and 4025.63. Its timing is not linear, so the TOI mask leaves them as pairs. The review screen names the star's known planets.

Limits:

- Dips shallower than about SNR 7 per event, and multi-transit planets whose individual transits are below that, are not found. The survey covers short periodic signals.
- Dips at sector edges often lack a full baseline.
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
