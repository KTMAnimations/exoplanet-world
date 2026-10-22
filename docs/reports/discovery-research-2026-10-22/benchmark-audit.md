# Discovery benchmark and scientific-performance audit

Audit date: 2026-10-22. Pinned source: `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6` in `KTMAnimations/exoplanet-world`. This is a new analysis of retained benchmark summaries and code, not a new transit-search run. Detailed derived rows are in `benchmark-audit.json`; derivation script is `benchmark-audit.py`. No production data, queues or code were modified.

## Main findings

The existing benchmark demonstrates sensitivity to real transit signals but does not establish a new-planet yield or survey-wide reliability. The biggest opportunities visible in these actual results are: better handling of competing periodic structure and multiple planets; a route for near-correct, sparse-event signals to acquire more data before rejection; source attribution before interpreting repeated transits as planetary; and a benchmark which separately measures finding a signal, resolving its timing, preserving it through vetting and declaring it new.

All 24 discovery inputs in the new corpus are **SPOC 120-second light curves**. The pipeline supports other extractions/cadences, but the benchmark does not substantiate their recovery or throughput. The balanced sample consists of sixteen confirmed-planet hosts and eight labelled FP/FA hosts, selected two per partition/stratum. It is too small and too deliberately stratified to estimate population fractions.

## What the saved numbers actually say

An eligible reference is in the *actual* searched period range and has at least two events with at least two retained cadences each. There are seventeen eligible confirmed references, across fewer than seventeen independent hosts. Strict initial recovery requires period error <=0.1% and epoch alignment within one published duration.

| Outcome among 17 eligible confirmed references | Production two-day trend | Half-day experiment |
|---|---:|---:|
| Strict initial detection | 8 | 9 |
| Strict initial detection and shortlisted | 4 | 5 |
| Strict initial detection and Monitoring | 2 | 2 |
| Strict initial detection but screened out | 2 | 2 |
| Strictly matching, unambiguous refined joint fit | 6 | 7 |
| Diagnostic near match: <=0.5% period error and original epoch tolerance | 14 | 13 |

The last row is **not a replacement recovery definition**. It is a post-hoc diagnostic showing that several official misses contain recognizable periodic signals. Such near matches can be wrong aliases or affected by timing variations; they need actual model checks. The joint row is a separate endpoint, not a subset of initial strict detections: TOI-1839 b, for example, becomes strictly correct in the joint fit after failing the initial tolerance.

Production strict initial recovery is 2/9 in the development partition and 6/8 in validation. Among five eligible two-event references, it is 1/5; among twelve references with >=3 covered events, 7/12. Only 2/7 eligible references in the multiple-planet stratum meet strict initial recovery. These counts identify diagnostic priorities, not calibrated subgroup completeness.

Source: [retained benchmark JSON](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/docs/discovery-corpus-benchmark.json); [grading and selection implementation](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/scripts/benchmark-discovery-corpus.py).

## Specific failure cases that should become regression experiments

| Target/reference | Actual baseline evidence | What to investigate |
|---|---|---|
| TOI-1452 b, 11.06201 d | All three trial ranks are consumed by 0.934–0.938 d signals; real period absent. Crowding metric is ~0.48. | Cluster correlated/near-duplicate peaks, investigate variability and contamination, then search residuals with alternative conservative detrending. More ranks alone can simply generate more artifacts. |
| HIP 97166 b | Initial period 10.307265 vs 10.288914 d (0.178% error); epoch residual 0.060 h. Two events retained in Monitoring. Joint fit reaches 10.288858 d but remains ambiguous. | Near detection, not absence. Preserve alternative aliases; obtain discriminating events instead of merely increasing period precision display. |
| HD 15906 b | Initial 10.939469 vs 10.924709 d (0.135% error), epoch residual 0.165 h; fails weak/event/uniqueness checks. | Separate period-refinement limitations from actual low significance. Test multi-sector detection and mask/refit changes before relaxing any threshold. |
| Kepler-25 c | 12.734565 vs 12.7207 d (0.109% error), epoch residual 1.860 h; fails uniqueness. The half-day experiment retains the near signal and later resolves it jointly. | Detrending/multiple-signal interference matters; optimize retention of recoverable signals as well as initial period accuracy. |
| Kepler-25 b | 6.238297 d signal absent from both runs' selected peaks. | Search jointly over sectors; examine interference from the larger c signal and early stop/rank limits. |
| TOI-833 b | Period error 0.104%, just above cutoff; fails model chi-square. Half-day reaches strict timing but still fails dmm/chi. | A scoring near miss plus a real vetting problem. Changing the matching tolerance would not fix the rejected candidate. |
| GJ 341 b | Correct signal at rank 2, 322–330 ppm scale; rejected solely for non_unique. Half-day finds it at rank 3 and shortlists it. | Audit which competing structures trigger uniqueness, with before/after masks and per-event metrics. Preserve original tests; compare alternative baseline/multi-planet models on held-out examples. |
| TOI-1839 b | Initial period 0.124% off, yet shortlisted; joint fit recovers exact period. | Keep detection/retention/timing-refinement endpoints separate. |
| TOI-1839 c | Correct initial signal at rank 3, measured SNR ~5.2; multiple LEO concerns. Half-day worsens period recovery. | Weak multi-planet search is a legitimate gap. Combining sectors at discovery time may help; arbitrary threshold loosening is not justified. |
| TOI-1408 c | A ~2.1754 d signal is shortlisted, while the reference is 2.1664 d (0.417% offset); no matching joint result. A separate TOI identity conflict is explicitly excluded. | Resolve timing variations, ephemeris provenance and alias identity before scoring failure/success. This is a case for scientific adjudication, not a tolerance patch. |
| TOI-1278 b | Two reference events are covered, but 14.47567 d is outside half-baseline search limit; a half-period alias is screened out. | A hard completeness boundary: two observable events do not mathematically require P <= baseline/2. Test a wider period range with actual coverage/event tests and alias monitoring. |
| TOI-5646 b | Correct initial detection passes in baseline; half-day still detects it but a secondary test screens it out. | Direct evidence against globally shortening the trend window based on development gains or speed. |
| HD 158259 b | ~97 ppm recovered; baseline remains incomplete because asymmetry is unavailable. Half-day clears it. | Missing/unstable tests are distinct from low-SNR nondetection. Investigate fit stability and data sufficiency. |

These summaries cannot establish the physical cause of each failure without retained cadence/model inspection. They specify hypotheses and useful fixtures.

## False positives repeat across sectors too

Three labelled negative signals enter the baseline shortlist with catalog labels withheld: TOI-1276.01 (FA), TOI-1971.01 (FP), TOI-506.01 (FP). Two more labelled negatives remain Monitoring: TOI-4006.01 (FA), TOI-1989.01 (FP).

**All five receive a joint result with status `refined` across three sectors.** Four of those joint results also strictly match the reference ephemeris under the grader; TOI-506.01's fitted timing differs enough to miss that grading criterion. This is concrete evidence from this code that repetition plus precise timing is insufficient for planet validation. Real astrophysical contaminants can be highly periodic. Source/pixel vetting and independent false-positive analysis must precede any promotion based on a refined period.

These are existing catalogue labels, not independent re-adjudications of those systems. Live catalogue lookup would flag known examples; the blinded experiment asks how similarly behaving, *unlabelled* sources would pass the flux-only pipeline. Do not present the three shortlisted negatives divided by this balanced sample as the field false-positive probability.

## Code-level completeness and interpretability issues

1. **Three ranks can be spent repeatedly on the same nuisance structure.** `science.py:217–253` always selects the strongest next peak and masks it before later vetting. The next peak need not represent an independent source of periodic variability. TOI-1452 is an actual example. Compare peak-clustering, nuisance-model treatment and a bounded adaptive candidate budget; ensure added exploration is charged against false-alarm multiplicity.
2. **The duration grid is narrower than the nominal 1–6 h statement.** `science.py:198` caps every duration at `period_min * .35`. At production `period_min=.5 d`, 4.5 and 6 h both become 4.2 h. Durations below one hour are absent. Fixing this must use period-dependent duration limits, because Astropy requires durations shorter than the tested periods; it should not simply feed an invalid global grid. Add injected long/short/grazing transits to quantify loss.
3. **Vetting uses the final common detrended CSV, while candidates were measured during sequential intermediate baseline fits.** `science.py:243–261` and `reports.py:121–179`. Earlier-signal tests mask earlier ranks, but later detected planets remain in earlier-signal vetting. That can matter for uniqueness/secondary tests. Audit candidate-specific versus common final baselines and re-evaluate all signals with explicit other-signal treatment, without concealing genuine secondaries.
4. **Period-only catalogue matching is a suppression risk.** `catalog_policy.py:4–7` matches within 1% of half/same/double periods without epoch or duration agreement; `:21–22` then excludes confirmed/rejected matches from follow-up. Distinct near-resonant companions can be incorrectly treated as the known object. Require ephemeris/event overlap and uncertainty-aware identity, with ambiguous associations retained for review.
5. **Multi-sector refinement cannot recover every initial miss.** It is conditional on an eligible detected seed. `joint.py:217–227` skips flux-concern candidates; the original full-period search also caps span at 120 d and grid at 220,000 trials. A separate multi-sector discovery lane is needed for signals which are too weak in each sector; simply running current follow-up more often does not solve that gap.

Code: [science.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/science.py), [reports.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/reports.py), [catalog_policy.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/catalog_policy.py), [joint.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/joint.py).

## Benchmark improvements before optimizing against it

The current benchmark has valuable protections: references/labels are withheld from the child, host partitions prevent planet/sector leakage across wrapper splits, previous hand-picked hosts stay out of validation, first-sector selection is independent of expected transit times, code is frozen for child runs, and input hashes are retained. Preserve these.

Address these limitations:

- **Use a new untouched test set.** The present validation sample was consulted to choose the two-day baseline. Future changes can use these targets as regression/development fixtures, but repeated tuning against them should not be advertised as fresh validation. Check upstream LEO development-sample overlap where feasible.
- **Freeze the coverage denominator.** `grade_references` computes eligible events using the *result's final* `included_in_search` mask. That mask changes with detrending/selection. Base a primary denominator on fixed input quality/time coverage; separately report coverage lost to each algorithm. Two cadences per event is merely minimal coverage, not adequate signal-to-noise or ingress/egress sampling.
- **Do not equate ephemeris mismatch and missed detection.** Retain strict published-ephemeris matching, but add injection-ground-truth event overlap, correct alias handling, candidate retention, final joint ephemeris and confidence/ambiguity endpoints. Resolve historical ephemeris/TTV conflicts using independent provenance; keep an adjudication ledger. Do not silently widen period tolerances post hoc.
- **Broaden input representation.** Include QLP, TESS-SPOC, 20 s/120 s/200 s/600 s/1800 s cadences where actually available, fresh/old sectors, high/low contamination, variability, gaps, faint stars and multiple systems. Cluster splits by host and preserve sector/camera cohort information.
- **Control grading provenance.** Search children are frozen, but grading imports current application grouping helpers and the comparison retains prior group fields rather than recomputing all groups. Freeze a scorer version and catalogue identity mapping per experiment, or deliberately regrade *both* full artifacts with the same scorer and preserve old scores.
- **Freeze follow-up inputs for paired comparisons.** Existing pairing verifies discovery FITS hashes. Compare held-out FITS/hashes and sector selection too, or separately evaluate fixed-input science and live-archive orchestration.
- **No percentage of candidates being planets yet.** Positive/negative proportions were constructed and unknown peaks are not labelled. Calibrated reliability requires realistic nulls and astrophysical false positives with proper prevalence/selection treatment.

## Practical experiment program and acceptance criteria

1. **Profiling corpus first:** use the existing 24 hosts plus a small representative new set of other pipelines/cadences. Record download/query count and bytes, filtering, detrending, BLS, vetting, joint fitting, plotting, serialization, peak RSS, CPU seconds and elapsed time separately. Replay fixed inputs locally; also run cold-cache and warm-cache end-to-end modes, alternate baseline/experiment order, and repeat enough to expose variability. Report p50/p95 and total resource use, not only fastest case.
2. **Pure engineering changes:** demand unchanged retained inputs, coverage, candidate identities, scientific classifications and provenance, allowing documented numerical tolerances. Investigate every changed decision near a threshold. Figures may be lazy but must regenerate from the same measurements. Speed cannot come from silently skipping weak planets, unresolved sectors or incomplete checks.
3. **Injection/recovery:** proposed initial scale is ~500 real host light curves with ~8 injections each (about 4,000 cases), expanded where uncertainty matters. Sample period, epoch, depth, duration/impact parameter and multiplicity independently of the search grid. Include 0.5–15 d as baseline and separately label any expanded scope. Preserve real stellar/systematic noise, gaps and dilution; inject before detrending and, for attribution/quality-pipeline tests, at pixel/SAP level. Flux-level corrected-curve injection does not test upstream extraction losses and must be labelled accordingly. Cache immutable inputs and reuse model-independent transformations.
4. **Controls:** real labelled eclipsing/blended binaries and instrumental false alarms, plus inverted/suitably scrambled real light curves, with their changed-noise assumptions stated. Unknown real sources are not automatically negative. Include near-resonant companion injections and overlapping events to test catalogue suppression and multi-planet masking. Global random shuffling alone is inadequate because it destroys time correlation.
5. **Keep a sealed host-level final set:** use development for parameter fitting, a separate tuning set for model selection, and a final test set opened once per released method. Use paired host-cluster bootstrap intervals and stratified reporting. State noninferiority margins before looking, concentrating on near-threshold and scientifically valuable weak signals. Choose sample size from the desired interval width, not a convenient count.
6. **Measure both science and throughput:** primary scientific endpoints are event-level detection, correct period/alias, retained true signals, false alarm/background-source rejection and successful source localization. Operational endpoints include recoverable injected signals retained per worker-hour, false-positive review burden per searched star, and time/storage per statistically useful target. A faster run with fewer recoverable planets is not automatically better.

The half-day experiment has summed case wall time 388.24 s versus 538.74 s (ratio 1.388), and a median paired ratio 1.225. These totals include archive operations and do not randomize run order or isolate cache state. They are **not** evidence that shortening the trend window causes a 39% end-to-end speed improvement. It changes science outcomes adversely in validation and should not be deployed for speed on this evidence.

## Suggested immediate regression gate

Before shipping a scientific change, keep the existing blinded examples and specifically add: TOI-1452 nuisance-peak exhaustion, GJ 341 uniqueness interference, HD 15906 sparse timing, TOI-1839 weak companion, TOI-1278 two events beyond half-baseline, TOI-5646 detrending regression, all five repeating negative controls, and synthetic near-resonant companions with different epochs. For performance-only changes, all existing scientifically material outcomes should agree. For intentional science improvements, adjudicate each changed fixture and require gains on the new untouched data without an unbounded increase in false alarms, CPU or retained evidence.
