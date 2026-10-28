# Discovery yield changes — 28 October 2026

The evidence supports a new **optional longer-period search**, a repair to LEO
publication access, cumulative investigation handoffs and more honest benchmark
scoring. It does not support replacing the automatic detector, changing target
priority or preferring different extracted photometry. No experiment measures
our probability of discovering a previously unknown planet.

## Decisions

| Proposal | Measured result | Release decision |
| --- | --- | --- |
| Search more observing history and longer orbits | Five of 23 coverage-eligible 16–60 day injections detected and retained by flux checks; standard search does not cover those periods | Offer explicitly on a result page; keep automatic survey settings |
| Repair unavailable LEO publication transport | Journal tables supply all 172 identities, timing and dispositions in 0.63 seconds in the retained acquisition | Use journal release first, with CDS fallback and strict integrity checks |
| Assemble cumulative investigation evidence | Ten retained reports assembled with 28 prior attempts; scientific classifications and checks preserved | Include dossiers and prior reports in investigation exports |
| Simultaneous correlated-noise/transit prototype | Zero strict SNR ≥7 injection recoveries in either arm on the bounded feasibility sample | Retain research driver; do not enable a new detector |
| Sensitivity-based target ordering | Same recoverable count at every tested star budget | Retain research driver; keep current ordering |
| Prefer alternative extraction | One additional strict named-reference match, zero additional fully flux-clear matches | Keep existing extraction preference |

## Longer-period experiment

The fresh sample has twelve distinct TIC hosts: four each from SPOC, TESS-SPOC
and QLP. Six development hosts and six test hosts were selected by a fixed hash
before reading flux. All twelve are disjoint from the 1,028 hosts in the earlier
manifests available to this study. Selection used the first 500 public metadata
records/keys per pipeline; this is a bounded archive sample, **not a sky-random
sample**. All twelve hosts have real, byte-pinned FITS inputs. The portable input
inventory is [discovery-yield-inputs.json](discovery-yield-inputs.json).

Each host contributes its original curve, an inverted control, a block-permuted
control and three physical transit-injection attempts. Injections multiply the
real flux before detrending, with seven exposure subsamples, measured TIC stellar
geometry, fixed quadratic limb darkening `[0.3, 0.2]`, periods drawn from 16–60
days and nominal depths 300/1,000/3,000 ppm. Eligibility requires two events with
at least two archive-quality samples per event in the selected history, before
search or detrending. A missing stellar mass on one development host makes its
three injection constructions unavailable in **both** arms; no synthetic star
was substituted and these are not detector misses. There are 69 successfully
constructed cases per arm and three unavailable constructions per arm.

The standard arm uses the existing requested-sector reference and recent-eight
combined search, with the usual 0.5–15 day bounds. The extended arm uses all
selected history and a 0.5–60 day phase-drift search. Inputs are capped at the
recent eight plus four earliest additional sectors, preserving requested
references. This is bounded history, rather than an exhaustive archive search.

| Split | Eligible long-period injections | Standard detected / flux retained | Extended detected / flux retained |
| --- | ---: | ---: | ---: |
| Development, six hosts | 12 | 0 / 0 | 3 / 3 |
| Test, six disjoint hosts | 11 | 0 / 0 | 2 / 2 |
| Total | 23 | 0 / 0 | 5 / 5 |

By extraction, the extended arm retained three of eight eligible SPOC injections,
two of nine TESS-SPOC injections and zero of six QLP injections. These small
cohorts do not establish equal performance across the three pipelines.

Strict detection requires period agreement within 0.1% and epoch agreement within
one true transit duration. Aliases do not count. Retention requires a complete
clear LEO flux assessment at that timing. The standard zeros are expected because
these periods exceed its upper bound; they are **not** evidence of better
accuracy within the standard search range. One recovered 30.844-day injection
had maximum individual-event SES 6.891, below the single-dip hunt threshold of
seven, illustrating why coherent repeated-event searches add useful scope.

Across twelve hosts there are 24 structured-control curves. Neither arm produced
a flux-clear control trigger. These two controls per host are dependent and
cannot establish a field false-positive rate. CPU time summed over all cases was
2,091.84 seconds for the standard arm and 5,768.94 seconds for the extended arm,
about **2.76 times** as much. Concurrent execution and different host difficulty
make wall-time comparisons inappropriate here.

This small test establishes additional recoverable signals at a clear compute
cost. It does not establish occurrence-weighted completeness, incremental yield
per survey CPU hour, source attribution, novelty or planetary validation.
Accordingly, **Search longer orbits** starts a separate private search with
explicit coverage and cache identity. It does not replace an existing result or
allocate automatic survey time. Resource-limit failures remain explicit rather
than silently dropping selected history. New searches retain the existing
one-million-cadence limit and a two-million-period limit. Public browser
contributions continue to serve the standard survey.

## Publication coverage and scientific handoffs

The former LEO CDS transport was unavailable in the retained local acquisition.
The implementation now joins the journal's original machine-readable tables 2
and 4, requiring exactly 172 unique matching TIC identities, finite timing and
valid uncertainties. Publication dispositions, including known planets and
false positives, are preserved. Table numbering differs from CDS. The paper's
unspecified BJD time standard remains unspecified; the code does not invent TDB.
Both raw table hashes are retained. A failed or changed release remains
unavailable rather than being interpreted as an empty catalog. The factual
table fixtures and [original publication](https://doi.org/10.3847/1538-3881/ae070a)
support the parser checks.

Investigation exports now contain `dossier.md`, `dossier.json` and available
prior report bytes with SHA-256 links. The dossier retains current checks,
stellar inputs, individual events, joint period alternatives, observing
opportunities and concrete unresolved questions. Earlier successes never
override a current gap. Prior attempts must refer to the same source hash, TIC
and signal rank. Existing completed investigations gain a dossier when exported
without rerunning their science. The ten-report replay verifies preservation
and evidence assembly, not new validation or resolution of the open questions.
Those reports had no joint alternatives; preservation of nonempty alternatives
is verified separately with fixtures.

## Alternatives not adopted

The optional `nuance` feasibility driver compared a GP/transit search and BLS on
five development hosts, the first eight days of their latest sector, a common
0.5–4 day grid and two searched hypotheses. Sixty arm-cases completed. Each arm
had fourteen coverage-eligible injected signals, including companion scenarios;
neither recovered any under the fixed period/epoch and SNR-seven criterion.
Control curves produced two raw SNR-seven BLS triggers and zero GP triggers.
These are search statistics, not complete flux or source assessments. The short
windows, small sample and bounded prototype do not establish whether the
published method would help in a wider, properly tuned study. No new production
dependency or GP detector is enabled.

The target-priority replay uses six development hosts and fixed two/four Earth
radius, three/ten day injections measured at **supplied** timing. Both orderings
have the same recoverable count at every budget (one in total), while preserving
every fourth FIFO slot. This forced-timing scheduling proxy cannot qualify blind
search recovery or justify a new production ranking.

The extraction rescue experiment preselected five known positive signals missed
by historical SPOC results, then compared SPOC, TESS-SPOC and QLP on matched
hosts/sectors. Fourteen of fifteen planned cases completed; one QLP input was
unavailable. TESS-SPOC added one strict named-reference detection, but no added
alternative match passed the full flux checks. These are correlated extractions
of the same photons. The selection is diagnostic, not a population trial, and
does not justify changing extraction preference.

## Regression and benchmark repairs

The native numerical regression reuses 648 already-inspected hosts and 1,128
cases. It is regression data, regardless of old partition names. Compare final
measurements, eligibility, failures, coverage hashes and retained references,
rather than treating changes in scoring as detector gains. Its detailed receipt
is [discovery-yield-benchmark.json](discovery-yield-benchmark.json).

All 1,128 cases completed. All 4,874 ranked candidate measurements and all 4,106
vetting statuses agree. Both arms detect 167 and retain 51 of 369 eligible
injections, with no gains, losses or input/coverage differences. Of 4,106 vetted
metric dictionaries, 4,065 agree exactly and 41 differ. These are **not all tiny
errors**: some unstable fits produce enormous formal covariance errors or
finite-versus-missing error bars. Rerunning all 41 affected cases against each
unchanged source changes 26 metric records in the old version and 24 in the new
version; the two reruns differ on 18. Candidate measurements and vetting statuses
remain identical throughout. This demonstrates existing fit reproducibility
limits, which remain unresolved. The release preserves recovery and screening
decisions; it does not establish exact fit-metric reproducibility or calibrated
uncertainties.

The original archived corpus uses normalized reference fields, while the paired
driver expected NASA column names. Its 600 resulting adapter errors were fixed
by replaying scoring over immutable numerical outputs after checking source,
input and timestamp hashes. The original records remain intact. Only that exact
historical adapter error is recoverable; scientific search/fit failures stay
failures. Scoring also now evaluates hypotheses appended by numerical timing
fits and treats incomplete vetting as incomplete rather than retained. An early
apparent 51-versus-48 retention difference disappeared after this correction:
both original numerical arms retain 51. It was a scoring defect, not a gain.

The paired driver now snapshots and self-checks the scorer and recursively hashes
the covariance code and frozen JSON model. `--vet-all` assesses every realization
without truth-gated vetting. `--whole-review` additionally executes the frozen
covariance policy and complete protected flux checks for proposed timings. It
separates review alerts from fully flux-clear retention. A twelve-case smoke
completed 101 candidate assessments, including 54 covariance-origin hypotheses;
this verifies execution, not end-to-end discovery reliability. Source identity,
publication completeness and physical validation remain separate endpoints.

## Reproduction and remaining work

Use the fixed input inventory, retained source hashes, scorer hashes and outcome
counts in the JSON receipts. The original local evidence tree is
`runtime/discovery-yield-2026-10-28/`; it contains immutable source snapshots,
input FITS, original outcomes, invalid attempts and the corrected comparisons.
Runtime observations and investigation contents are not committed as source.
The [benchmarking guide](discovery-benchmarking.md) describes the commands and
scope of each driver. Pilots and invalid extraction/binning attempts are retained
for audit and excluded from the results above.

The main unfinished discovery bottleneck is scientific adjudication: resolving
neighboring-source scenarios, aliases, missing stellar constraints and obtaining
independent observations. A dossier makes those tasks reviewable; it cannot
manufacture the evidence. Before expanding automatic search, a larger frozen
host-disjoint study must compare **additional fully reviewed signals per fixed
compute/review budget**, including real FP/FA populations and source-localization
controls. None of the present counts is a probability of a new planet.
