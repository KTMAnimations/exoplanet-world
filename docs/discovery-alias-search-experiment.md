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

`app.discovery.alias_search` searches the small rational factors 1/3, 1/2, 2/3,
1, 3/2, 2 and 3 for every admitted seed, with an independent 0.5–12 hour duration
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

Before inclusion in the pipeline: add a resumable band scheduler, preserve the
old evidence alongside new native checks, test fixed negative controls, and
evaluate the same rule on every development target. Then freeze the pipeline
for untouched validation. The broad four-worker recovery job has been stopped
at the user's request to prioritize bounded improvement iterations. Its
completed and partial evidence remains intact; no automatic restart is planned.
