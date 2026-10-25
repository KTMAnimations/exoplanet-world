# Blind period and duration coverage experiment

This is a research component, not a deployed accuracy improvement. The frozen
`seeded-uniform120-budget-v2` run and its source remain unchanged. Existing
candidate measurements and native flux checks must remain separate when this
component is evaluated; changing a proposed period cannot inherit the old
ephemeris's passing checks.

Two fully evaluated development misses exposed a structural search gap: their
blind seeds were near three times the true period, outside the existing 1/2,
1 and 2 neighborhoods. One also had a much longer measured seed duration than
the actual transit. This motivates a generic experiment, not catalogue-driven
period injection.

`app.discovery.alias_search` version 2 searches integer factors through five,
their reciprocals, and the 2/3 and 3/2 factors for every admitted seed, with an independent 0.5–12 hour duration
bank. It accepts only measured seed timing, plus discovery and observed time
spans. Catalogue matches and labels cannot change the search plan.

The period uncertainty window still comes from the original measured duration
and discovery span. Each duration band has its own period step, bounded so
that accumulated drift is at most one tenth of its shortest transit duration.
The [Astropy BLS documentation](https://docs.astropy.org/en/stable/api/astropy.timeseries.BoxLeastSquares.html)
likewise makes the shortest tested duration relevant to period-grid resolution.
Our bounded local grid is distinct from Astropy's global automatic grid.

Each band retains its strongest two separated peaks. There is no global top-eight
cut across bands that could discard a shorter transit because broader features
rank higher elsewhere. These are proposals, not independent signals or alerts:
near-identical ephemerides need deduplication, and every admitted alternative
needs its own native flux checks. Integer ratios alone must not merge resonant
companions. Complex harmonics also appear in the
[RAVEN survey's candidate audit](https://academic.oup.com/mnras/article/548/3/stag512/8528996).

Search bounds are explicit: 0.3–60 days, the listed rational neighborhoods,
durations below 20% of the minimum period in each window, at most 200,000 period
trials per band and 1,000,000 per seed. All bands are preflighted before a search.
Exceeding a cap is unresolved coverage; resolution is never silently reduced.
The larger total cap belongs only to this experimental additional search, not
the deployed joint-refinement policy.

Validation includes synthetic regression cases, including a noisy
sub-hour transit seeded at three times its period with an overlong duration.
The old windows exclude its fundamental; the added search recovers the period,
epoch and short duration. Other tests check phase-drift limits, catalogue-field
independence and explicit budget/coverage failures. This does not establish
recovery on real held-out planets or a false-positive rate.

The first bounded real-data diagnosis searched only the one-third neighborhood
for the existing blind seeds of TOI-5988.01 and TOI-696.03, on retained TESS-SPOC
photometry. Both strongest measured peaks match the reference period and epoch;
both pass their own native flux checks and produce review alerts under the
unchanged policy. Each search took under five seconds including process startup;
native checks took approximately thirteen and six seconds. Selection of these
two known development misses makes this a targeted debugging result. It is not
a uniform recovery rate, an independent validation or a false-positive estimate.
No catalogue period or epoch was supplied to either search or native check.

`period_peaks` can now publish a checkpoint after each duration band, and
`seeded_coverage.measure_peaks` applies the existing native checks to saved
measured alternatives without rerunning the periodogram. The original
`follow_seed` path delegates to this function with its original proposals.

A third targeted diagnosis, TOI-540, recovered its measured fifth-period alias.
The original two-day detrending left a native transit-consistency concern;
using a 0.25-day protected trend instead produced a review alert with all native
checks clear. The measured period and epoch independently match the reference.
This adds no threshold exception. Search and native measurement now accept an
explicit `window_days`; their default remains two days, and an exact replay test
rejects any attempt to reuse checks with a different trend policy. Synthetic
third- and fifth-alias regressions pass. Short-window negative controls remain
required before treating this alternative as an evaluated pipeline improvement.

Four negative controls were selected deterministically before new outcomes.
Three completed strongest one-third-alias checks produced no review alert. One
selected seed divided by three was below the declared 0.3-day coverage, so it is
untested rather than a successful rejection. This is a small regression check,
not a false-positive estimate.

Subsequent identical local refinement in each of WASP-132's four available
SPOC sectors recovered a matching review alert in sector 11. All four sectors
were evaluated, and the concerns in sectors 38, 65 and 102 remain recorded. A
combined-data rejection is not relabeled as a clean pass. The four original
misses now have matching review evidence in targeted experiments, not a new
uniform or independently validated recovery rate.

The 0.25-day trend was also checked on the three eligible fixed negative
controls plus the next eligible hash-ranked replacement for the out-of-domain
control. All four completed strongest-alias checks returned no review alert.
This small control set still cannot establish a population false-positive rate.

`additional_search.follow_view` now implements a reusable declared-sector,
declared-trend search with checkpointed independent native checks. It accepts
only measured timing and support for optional companion masks, reports excluded
cadences, and marks erased/undersampled seed-event coverage as unresolved. It
keeps checking alternatives after a review alert and never borrows one
ephemeris's checks for another. The original unmasked evidence must be retained
by the caller, as must every other declared view.

Four focused tests cover catalogue-field exclusion, nonmutating masks,
unresolved harmonic erasure and independent checks without success-dependent
stopping. On real sector-11 photons, the full eleven-factor implementation
evaluated 26 distinct alternatives in about nine seconds including startup;
the matching signal's native photon identity, diagnostics and decision were
exactly equal to the bounded diagnostic. This is an integration check, not
held-out accuracy.

The prepared-photon runner now exposes `--additional-views` alongside
`--flux-vetting --fitted-flux-vetting --weak-short-circuit`. The fixed schedule
retains all original and fitted assessments, groups original blind proposals,
and visits each declared observing campaign with both 0.25- and 2-day trends.
It always retains an unmasked view. Optional companion masks use support and
timing measured on that exact extraction/campaign; they cannot project a
short-baseline period onto unrelated observing years. Fitted ephemerides supply
their own native support rather than inheriting an original hypothesis's checks.
Fitted results remain available but do not multiply the follow-up seed pool.

Each view runs in a bounded subprocess, with a default 60-second wall limit and
two workers. The runner verifies source, dependencies, inputs and original
result receipts, saves atomic checkpoints, and retains partial measurements on
timeout or interruption. A timeout remains unresolved. A user interruption is
retryable; completed views are reused unchanged. Complete execution receipts
count unresolved and failed views separately and do not establish complete
scientific diagnostics or planet validation. If companion masking leaves fewer
than two seed events, the identical native coverage check can return the
unresolved result in the parent, avoiding a worker startup without changing
the scientific outcome.

Focused checks cover label independence, campaign coverage, exact companion
provenance, native-mask preflight parity, worker termination, retry, unchanged
completed artifacts and changed-result rejection. An initial real integration
run completed the original ten search methods and native checks in 61.5 seconds,
then exposed excessive expansion from fitted hypotheses into additional seeds.
It was stopped after 165.8 seconds to revise that schedule. This is runtime and
integration evidence, not a new detection or false-positive rate.

The resumed integration case (TOI-1659, sector 81) reached terminal execution:
ten initial methods, 90 complete unmasked views and 90 masked views with
insufficient remaining events. The two bounded execution windows took about
558 seconds in total; 85 earlier task artifacts were reused byte-for-byte.
The initial 54 candidates and 47 fitted native assessments were also unchanged.
The confirmed 5.88-day signal was detected but did not produce a review alert;
the strongest matching supplementary measurement retained native CHASES and
transit-fit concerns. This is a documented miss, not a recovery success or a
reason to relax individual thresholds. The candidate companion was not detected.

The original mask schedule combined 31–32 locally proposed signals, including
events whose native checks indicated gaps or inconsistency. Schedule version 2
requires native MES/event support and clear event-consistency checks before
using a companion to hide cadences. Binary shape and secondary concerns remain
separate and do not exclude an otherwise coherent repeating eclipse. On the
completed integration input this removes 90 unsupported masked tasks; all 90
unmasked task inputs are exactly unchanged. The measured WASP-132 companion
used in the earlier recovery still qualifies. This fixes mask construction; it
does not by itself recover TOI-1659 or establish faster native search times.

`score-discovery-pipeline.py` verifies the frozen source, photon identities,
original and additional receipts, and each fitted assessment's own ephemeris.
It reports detections, review alerts, incomplete coverage and unadjudicated
alert groups separately. Unknown alerts are never automatically false planets,
and unfinished references remain in the declared denominator. Six scoring
regressions cover these distinctions. Frozen source for the first integrated
measurement is retained at `dbfa079` so later changes cannot alter that result.

The TOI-1659 [OrCAS analysis](https://arxiv.org/html/2411.16836v1) used 16 TESS
sectors and additional validation evidence. Its transit fits began from known
TOI timing, which must not be supplied to this blind search. The single-sector
integration miss motivates checking the declared additional observations; it
does not establish that the entire available observation sequence is unusable.

The additional `epoch_search` experiment restricts BLS box centers to within
one measured seed duration of its epoch. Rational aliases retain every possible
seed-cycle alignment. It reuses the original period/duration resolution and
native box arithmetic; eight tests cover exact unrestricted/native-winner
parity, an independently checked transit depth, phase wrapping, harmonic
alignments, missing phase coverage and budget failures. The unrestricted
search and production path are unchanged.

On the same eight-sector TOI-1659 input, both fixed trend windows completed
all 44 alias bands in about 13 seconds including preparation. Checking every
distinct fundamental-neighborhood proposal took total wall times of 29 and
40 seconds, within the predeclared 90-second limits. Neither produced a review
alert. A nearby first-event epoch still permits other periods to drift away
from the measured event sequence. This is an unsuccessful targeted accuracy
experiment, not a new recovery result or a full-pipeline runtime measurement.
It is not enabled in the integrated runner. The saved unrestricted results
and all native review thresholds remain unchanged.

The fixed schedule still needs its development regression comparison and
untouched evaluation before production use. The broad four-worker recovery
job remains stopped at the user's request to prioritize bounded improvement
iterations. Its completed and partial evidence remains intact; no automatic
restart is planned.
