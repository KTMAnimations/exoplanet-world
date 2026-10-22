# Increasing Discovery's scientific yield and throughput

Research date: October 22, 2026. Source revision: [`8ec6740d0a2d901ebcb8da2331fe6c6e148298d6`](https://github.com/KTMAnimations/exoplanet-world/commit/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6), fetched from remote `main`. Production code, settings, queues, databases, and observations were not changed. This report combines source inspection, reanalysis of committed benchmarks, primary literature, and new isolated experiments. The deployment's actual CPU/storage utilization and sustained throughput were not measured.

## Recommendation

Build a **staged, indexed, per-star survey that can search combined sectors**, then reserve expensive source verification, modeling, and figures for a much smaller set of useful signals. Optimize **recoverable true signals retained per compute-hour at a controlled false-survivor and review burden**, rather than raw searches or candidate counts.

The first work should be scheduler/index fixes, separating numerical vetting from plots, and repairing specific scientific blind spots. A GPU is a later experiment, especially valuable for expanded multi-sector searches. Replacing BLS alone will not deliver a large improvement to the present pipeline.

Highest-priority actions:

1. Remove the ten-second-per-duplicate scheduler behavior and repeated full-history scans.
2. Use bulk product/catalog manifests, pooled connections and bounded prefetch; preserve product versions and hashes.
3. Split search, numerical vetting, follow-up, source checks and rendering into separate queues. Make plots lazy and cadence storage lossless binary.
4. Fix period-only catalog attribution and the clipped duration grid; improve competing-signal handling using the observed failure cases.
5. Search multiple sectors at the initial detection stage, with an efficient grid and a deliberately chosen cohort.
6. Add calibrated automatic source attribution and broader novelty checks. Establish an untouched evaluation set before tuning further.

Detailed supporting analyses: [science and literature](discovery-research-2026-10-22/science-audit.md), [speed/scaling audit](discovery-research-2026-10-22/speed-audit.md), [benchmark reanalysis](discovery-research-2026-10-22/benchmark-audit.md), and [reproduction guide](discovery-research-2026-10-22/README.md).

## What we measured ourselves

### Numerical search versus rendering

I downloaded three public TESS FITS files from the official S3 copy and verified that their SHA-256 values exactly matched the committed benchmark inputs. The experiment used the pinned application search/report code and its installed library versions on this laptop: Apple M4 Pro, 48 GiB memory, macOS ARM64, Python 3.11.15, Astropy 6.1.7, Lightkurve 2.5.1, LEO-Vetter 1.2.0, NumPy 1.26.4 and SciPy 1.14.1; numerical libraries were limited to one thread.

A temporary headless report prototype removed figure construction/rendering while retaining the numerical LEO computation. Full/headless reports were run twice each in balanced alternating order. **Every returned numerical vetting field agreed exactly in all twelve report runs.** This is a small equivalence experiment, not proof for every input or a production-ready patch.

| Input | Initial search | Full report + vetting | Headless vetting | Report-stage speedup | Search + report speedup |
|---|---:|---:|---:|---:|---:|
| WASP-46, TIC 231663901 | 2.174 s | 4.750 s | 2.379 s | 2.00× | 1.52× |
| pi Men, TIC 261136679 | 0.997 s | 7.254 s | 5.136 s | 1.41× | 1.35× |
| TOI-270, TIC 259377017 | 0.574 s | 3.984 s | 1.663 s | 2.40× | 2.04× |

The aggregate search-plus-report comparison is **1.53× faster**. It excludes live catalog queries, scheduling, additional-sector measurements and joint fits. Stellar inputs for profiling came from a saved NASA Exoplanet Archive `pscomppars` query, not the production TIC request. These are selected known-planet hosts, not the typical archive population. Search was timed once per input; the first includes first-use Lightkurve overhead. Report timings are medians of two warm runs. Concurrent research processes and laptop/server differences limit precision.

**BLS itself accounted for only approximately 11–15% of these measured search-plus-report totals.** Even making that kernel instantaneous would improve this measured scope only about 1.12–1.18×. The balance will change for broad multi-sector searches, where the period grid becomes much larger. This is the reason to address architecture before expecting a GPU to transform the current workload. [Raw profile and qualifications](discovery-research-2026-10-22/profile.json).

A same-data, same-grid BLS experiment also compared 512-period chunks, 4,096-period chunks, and one 17,988-period call. Median times were 0.309, 0.298 and 0.301 seconds, with **zero difference in the returned powers**. Larger chunks are a small possible improvement here, not an orders-of-magnitude opportunity. The first run was much slower; three samples are insufficient to make a precise 3–4% performance claim. [Kernel and policy probes](discovery-research-2026-10-22/kernel-probes.json).

### Evidence storage

On these same retained cadence arrays, lossless compressed NPZ files were **3.05–3.41× smaller than CSV**. All float64 values, including missing-value placement, round-tripped exactly. Uncompressed NPY reads were roughly 150–198× faster than CSV parsing, but the CSV reads were only around hundredths of a second: that impressive component ratio does not imply a similar job speedup. Compressed binary data are the more useful storage result. Keep CSV as an export format; preserve columns, units, masks, input hashes and schema versions beside the binary arrays.

The code also copies 160,257 bytes of identical Python source into each normal job. One million jobs would duplicate about 149 GiB and sixteen million source files before counting scientific data. Store each immutable source bundle once by content hash; exports can still include a complete copy. The current **2 GiB total evidence cap is a pilot limit**. A scalable implementation needs explicit durable storage capacity and an archival design, without deleting existing results or observations. [Storage implementation](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/limits.py).

### Scheduler and history costs

The scheduler removes **one** already-completed pending star/sector and returns. Its maintenance loop normally runs no more often than every ten seconds. Therefore, 100,000 duplicate entries imply at least approximately **11.6 days of scheduler intervals** before considering science work, I/O or contention. This is control-flow arithmetic, not a measured production run. Duplicate products across pipelines and subsequent archive sweeps both trigger it. Batch membership checks and bulk cursor advancement can remove this artificial wait without changing any science. [Scheduler code](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/survey.py#L308).

An independent experiment executed the actual pinned manager/status/capacity functions against synthetic minimal completed jobs:

| Saved jobs | Status request | Evidence-size scan | One duplicate scheduling step |
|---:|---:|---:|---:|
| 100 | 0.012 s | 0.008 s | 0.033 s |
| 1,000 | 0.124 s | 0.083 s | 0.359 s |
| 5,000 | 0.646 s | 0.425 s | 1.631 s |
| 10,000 | 1.272 s | 0.967 s | 3.448 s |

These are local warm-cache medians, three repetitions, with tiny synthetic results and no network. The UI polls every five seconds; status reads the whole history before returning a page and does so under the manager lock. The existing storage cap may prevent reaching these counts before storage is expanded. Nevertheless, the source and experiment expose approximately linear per-operation work, leading to roughly quadratic accumulated overhead as the survey grows. Merely adding cores would retain this bottleneck. [Measurements](discovery-research-2026-10-22/metadata-benchmark.json).

## A pipeline designed for scale

```mermaid
flowchart LR
    A[Versioned archive and catalog manifests] --> B[Indexed durable task queue]
    B --> C[Bounded prefetch and shared input store]
    C --> D[Parallel numerical search]
    D --> E[Candidate vetting queue]
    E --> F[Source checks and multi-sector follow-up]
    F --> G[Scientific review and validation]
    D --> H[Immutable evidence and indexed summaries]
    E --> H
    F --> H
    H --> I[On-demand figures and exports]
```

### Index work instead of repeatedly scanning files

Use indexed records for product versions, active tasks, next retry time, candidate status, and input/evidence references. Keep aggregate counts and cursor pagination. Account for storage transactionally, with periodic reconciliation, rather than recursively stat-ing every evidence file for each admission. Reconcile restart gaps at startup and process new completions incrementally. An index is not a substitute for immutable scientific evidence; both are required.

Database/schema or privileged infrastructure changes remain a separate reviewed implementation step. This report does not authorize or perform those production changes.

### Bring archive discovery out of the per-star critical path

Sector enumeration already receives product metadata, but only TIC and sector survive into the pending queue. The job then discovers those products again. Preserve the chosen URI/version and metadata through scheduling. Download sector target manifests once, batch stellar metadata, and snapshot/index confirmed planets and published candidate tables. Keep unavailable/stale catalogs explicit; no failed lookup should become evidence of novelty.

Use persistent HTTP sessions, bounded prefetch, shared in-flight deduplication, and a global request budget. The current network semaphore is process-local and would not limit a worker pool globally. Prefer manifest-driven cloud URLs where supported, with verified hashes and fallback. In this investigation the MAST gateway timed out, while the official S3 copy supplied the three identical ~2 MB FITS files in 0.8–1.4 seconds each. This is an availability observation from this laptop, not a general cloud speed ratio. [MAST bulk access](https://archive.stsci.edu/tess/bulk_downloads.html), [official cloud access](https://astroquery.readthedocs.io/en/latest/mast/mast_obsquery.html#cloud-data-access).

Key completion records by **product/version + science configuration**, not TIC/sector forever. MAST documents corrected QLP v02 products for sectors 74–79; already-successful analyses otherwise never see corrected data. Manifest diffs also replace one-star-per-minute new-data checks. That existing cap permits at most 1,440 checks/day, before worker contention, so ten thousand monitored entries cannot all be checked daily. [QLP products and corrections](https://archive.stsci.edu/hlsp/qlp).

### Stage expensive work and keep it reproducible

First separate numerical metrics from rendering, an engineering change with an exact-equivalence gate. Then investigate a calibrated cheap-screen/expensive-vetting split. A weak peak currently reaches expensive reports because it is appended before the search stops; simply discarding weak signals earlier would change sensitivity and needs injection tests. Preserve a sample of rejected cases for audit.

Make additional-sector fitting and source checks separately scheduled, with budgets that prevent them starving new targets. Cache/pass prepared arrays between joint fitting and plotting rather than detrending, parsing CSV and loading them repeatedly. Render plots when a candidate is inspected, exported, or deliberately selected for scientific review. Store metrics and evidence immediately even if rendering is delayed.

Use persistent/recycled numerical workers to amortize imports, but retain per-job time/memory limits, cancellation, resumability and fault isolation. Measure 1/2/4/8 workers on a dedicated research service. Preserve observation priority on the application host. Global Play/Pause must apply to all survey queues and workers coherently.

**Performance ambition:** aim for an order-of-magnitude increase in sustained scientifically useful throughput after the queue/data redesign and measured parallel scaling. That is an engineering target, not an achieved or guaranteed 10× result. It should be demonstrated with matched input/science and explicit hardware, cache, bandwidth, error and storage conditions. Do not multiply independent paper speedups or extrapolate the 21-second catalog-blinded pilot into a production promise.

## Scientific changes that can improve actual yield

### Repair catalog identity matching

The current matcher uses period alone, within 1% of half/equal/double a catalog period. It ignores epoch and duration, then can exclude a match to a confirmed planet from follow-up. Executing the pinned function with a known five-day planet at epoch 2458000 and a distinct ten-day candidate at epoch 2458002 classifies the candidate as confirmed and ineligible even though its event times do not overlap.

Separate “possible harmonic association” from “same transit events.” Use uncertainty-aware event-time overlap across the actual observed windows, duration, source location and catalog provenance. Missing or stale timing should preserve ambiguity. Never exclude a whole known-planet host: it may contain additional planets. [Reproduction](discovery-research-2026-10-22/kernel-probes.json), [matching code](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/catalog_policy.py).

### Fix duration and two-event coverage boundaries

The nominal 1–6-hour duration grid is actually **1, 2, 3 and 4.2 hours** under default settings: every duration is clipped against the global minimum period. Shorter than one-hour templates are absent. Test period-band/stellar-density-aware duration bounds with broad margins and a fallback for uncertain stellar metadata. This can improve sensitivity and reduce unnecessary template evaluations. Do not simply provide Astropy with durations invalid for the shortest periods.

The half-baseline maximum period also excludes some planets with two observed events. TOI-1278 b is a saved benchmark example: two reference events are covered, yet its 14.4757-day period is out of range. Extend this as a separately calibrated two-event search based on actual coverage and alias handling, not by asserting that two events establish a unique period. [Scientific analysis and references](discovery-research-2026-10-22/science-audit.md).

### Search combined sectors at detection time

The current joint fit starts only after a single-sector seed survives. It cannot discover a planet that is below threshold in every separate sector but coherent when combined. Add a host-level combined search after independent per-sector detrending and exposure/error handling. Update the search when new coverage changes its sensitivity; keep prior versions.

Do not concatenate years of data and lift the existing safety caps. The current frequency grid grows approximately with baseline squared: roughly 17,362 trials at 27.4 days versus 3.09 million at one year at otherwise fixed settings. Current guards prevent the latter. Benchmark phase-drift/physical-duration-informed grids, contiguous-sector blocks plus broader host searches, and appropriate kernels. [Ofir's optimal BLS sampling](https://arxiv.org/abs/1307.7330).

### Handle competing signals and variability explicitly

TOI-1452 uses all three search ranks on nearly identical ~0.935-day structure; the known 11.06-day signal is absent. Multiple-planet examples show actual detection, ranking, baseline and vetting problems. Cluster correlated peaks, preserve alternative ephemerides, model credible nuisance structure, and use a bounded adaptive candidate budget. More ranks alone may just create more artifacts.

After finding a credible set of signals, refit a common baseline with their transit windows masked and rerun each candidate's checks while explicitly handling the others. Earlier-ranked signals currently retain later signals in their vetting data. Preserve original flags; do not automatically waive secondary or uniqueness tests because a planet might be present.

Keep the two-day trend as the baseline until a new comparison supports change. The half-day experiment improved development recovery but harmed validation recovery and screened out TOI-5646 b. Compare a small predeclared family of detrenders rather than selecting whichever produces the nicest signal. Include that selection procedure in false-alarm calibration. [Wotan's comparative detrending study](https://arxiv.org/abs/1906.00966).

### Make source attribution part of the pipeline

The benchmark's three shortlisted catalogue-labelled FP/FA signals, plus two more in Monitoring, **all receive refined three-sector joint fits**. A repeating, precisely timed event can still be a contaminant or other false positive. Those catalogue labels were not independently re-adjudicated here, and the deliberately balanced benchmark cannot estimate field false-positive probability.

The repository's manual pixel diagnostic is not calibrated automatic source attribution. For promising survivors add Gaia-aware neighboring-star/aperture analysis, difference-image localization with uncertainty, sector-by-sector source consistency, and nearby-target ephemeris matching. Low-quality localization remains unresolved. Use established LEO pixel machinery where suitable; its published performance does not transfer automatically to this sample. Then use physical transit fits and a source-aware false-positive analysis such as TRICERATOPS for a much smaller subset. An on-target pixel centroid still cannot exclude an unresolved stellar companion. [LEO-Vetter](https://arxiv.org/abs/2509.10619), [TRICERATOPS](https://arxiv.org/abs/2002.00691).

## Where a new discovery is most plausible

Short-period TESS data are heavily searched, but not exhausted. RAVEN's 2026 work searched >2.2 million stars over a similar period range and newly detected 31 of its 118 newly validated planets. The 2026 T16 study reports 10,091 new candidates, mostly still awaiting validation. Both demonstrate opportunity and strong competition. Multi-sector search by itself is not an untouched niche; QLP already does it. [RAVEN](https://arxiv.org/abs/2603.22597), [T16](https://arxiv.org/abs/2604.18579), [QLP GPU search](https://arxiv.org/abs/2302.01293).

I recommend measuring discovery potential in three targeted lanes before an indiscriminate all-archive sweep:

- Nearby small stars with substantial good coverage, prioritizing increased combined sensitivity and feasible source verification/follow-up.
- Known systems with residual search opportunity after accurate handling of known signals, preserving near-resonant companions.
- Fresh, corrected, or substantially expanded archival observations that materially improve the accumulated data for a host.

Faint/crowded targets and alternative extractions such as TGLC form a later lane. They can open additional sensitivity, but raise contamination and follow-up costs. Compare extractions of the same pixels as robustness checks, never as independent observations. TGLC's bulk-access coverage should be checked separately from its query API. [TGLC archive](https://archive.stsci.edu/hlsp/tglc).

Build a versioned novelty index including published RAVEN, T16, LEO and other candidate tables plus applicable multi-sector TCEs, then literature-check surviving signals. “No TOI/CTOI match” is insufficient. Previously reported unresolved candidates remain scientifically valuable follow-up work, but are not new detections attributable to us.

## Search engines and hardware

Keep current Astropy BLS as the regression baseline. Its fast method is already compiled; selecting `method='fast'` is not a new acceleration. Compare a physically informed BLS grid and current TLS 2.0.1 on CPU first. Upstream TLS 2 claims large improvements over TLS 1, but that does not establish superiority to this implementation or for every data shape. Pin the exact/approximate backend and include compilation/startup.

We also executed a bounded single-core TLS 2.0.1 comparison on the same pi Men input, with identical pinned preprocessing and 7,442 search bins, no ephemeris hints, and a 120-second timeout for each engine process:

| Search engine | First search call | Warm median, three calls |
|---|---:|---:|
| Current BLS, first broad peak and local refinement | 0.343 s | 0.340 s |
| TLS 2 exact `fused` backend | 6.102 s | 0.958 s |
| TLS 2 default approximate `fused-pl` backend | 5.132 s | 0.335 s |

All recovered pi Men c. TLS used 2,553 periods and different templates/statistics; BLS used 17,988 periods plus 1,001 local refinements. TLS used generic default stellar priors. The default TLS runtime was effectively tied with BLS; exact TLS was about 2.8× slower. Fresh JIT caches explain much of TLS's first-call cost. One child also created an empty Matplotlib font cache, so total process times are not a fair comparison; the table isolates search calls. This is one positive control, not a sensitivity, false-alarm or long-baseline comparison. **There is no measured massive speedup from a TLS library swap on this case.** TLS remains a scientifically interesting challenger. [Full experiment and limitations](discovery-research-2026-10-22/tls2/README.md), [raw results](discovery-research-2026-10-22/tls2/summary.json).

For larger combined searches, compare cuvarbase GPU BLS and CETRA on identical frozen inputs. QLP provides a real large-survey GPU precedent; CETRA uses NVIDIA CUDA and reports sensitivity/speed improvements whose synthetic-test assumptions need validation on real noise. GTLS is a newer preprint, with comparisons against a reference TLS version rather than necessarily current TLS 2. None of these published multipliers are measured Exorelay speedups. A CUDA approach needs suitable hardware; the tested Apple laptop is not an NVIDIA CUDA worker. [TLS upstream](https://github.com/hippke/tls), [CETRA](https://arxiv.org/abs/2503.20875), [GTLS](https://arxiv.org/abs/2607.00348).

Measure candidate retention at fixed false-survivor burden, not just the largest detection statistic. Different grids and templates change sensitivity, null distributions and the number of trials. Choose the engine from the scientific/throughput tradeoff on the intended cohort, then size dedicated compute. No GPU purchase or cloud workload has been started for this investigation.

## Evaluation that can support a discovery-rate claim

The current corpus has only 24 hosts, all 120-second SPOC inputs. Among seventeen eligible confirmed references, default settings produce eight strict initial detections but only four strict-and-shortlisted results; two are Monitoring and two screened out. Fourteen have a diagnostic near-period match under a looser post-hoc test, which must not replace the original success criterion. Some failures are refinement/alias problems, some are vetting failures, and some are actual missed signals. [Detailed cases](discovery-research-2026-10-22/benchmark-audit.md).

Before tuning further:

1. Freeze raw quality/time coverage for eligibility. Current coverage depends partly on the algorithm's final mask, which can change the denominator between experiments.
2. Keep all sectors of a host in one partition. The existing validation set has already influenced the trend-window choice; use it as regression evidence and reserve new untouched hosts for final evaluation.
3. Freeze search, scorer, catalogs and follow-up input hashes. Separate detection, alias resolution, post-vetting retention, source attribution, novelty and validation endpoints.
4. Begin with about 500 representative real host curves and approximately 4,000 predeclared transit injections, including subthreshold single-sector signals, different durations, multiplicity, variability, contamination and cadences. This is a proposed initial experiment size, not enough for every precision target. Inject before our detrending; corrected-flux injection does not test upstream extraction completeness. Add selected pixel-level tests for source attribution.
5. Include real eclipsing binaries, variables and labelled false alarms, plus structured controls with their assumptions recorded. Point shuffling alone destroys the time correlations that make real data difficult.
6. Use paired host-level uncertainty estimates and predeclared scientific noninferiority margins. Evaluate weak and sparse-event strata separately so improvements on easy deep transits cannot conceal losses of the targets we most want.

For pure engineering changes require unchanged scientific outcomes/provenance on fixed inputs, with documented numerical tolerances. For intentional science changes require a measured recovery-versus-false-survivor improvement on the new held-out set. Track p50/p95 CPU/wall/RSS, network calls/bytes, retained bytes, candidates requiring review, and scientifically usable results/hour under 1/2/4/8 workers.

## Implementation sequence and reviewable deliverables

| Order | Work package | Evidence required before expanding |
|---|---|---|
| 1 | Stage telemetry; batch duplicate skips; bounded immediate scheduling; avoid repeated lock-held history work | Fixed scientific outputs; duplicate batches advance promptly; responsive controls; restart/queue invariants preserved |
| 2 | Separate figures from numerical vetting; binary cadence schema; content-addressed source/data; pass prepared arrays | Exact numerical comparison, lossless round trips, reproducing old/new exports; no loss of scientific evidence |
| 3 | Versioned manifests/catalog indexes; durable indexed queue/counters; pooled network and prefetch | Correct new/corrected-product detection, scope/outage semantics, shared request limits, bounded status latency |
| 4 | Ephemeris-aware identity; corrected duration grid; duplicate-peak/multiple-signal handling | Targeted fixtures plus fresh injection/control evaluation; no blanket threshold waivers |
| 5 | Dedicated worker pool and initial combined-sector search; CPU/GPU engine bake-off | Measured 1/2/4/8 scaling, cost/storage accounting, held-out recovery and false-survivor bounds |
| 6 | Automatic source attribution; expanded novelty index; candidate validation and observer-ready timing | Localized source with uncertainties, alternative-source checks, appropriate validation assumptions and human scientific review |

Some work can run in parallel: pure engineering changes versus benchmark/data preparation and science prototypes. Keep their releases and evaluation identities separable. The first implementation batch should make the current survey cheap to run and easy to measure while eliminating demonstrated scientific routing mistakes. Larger compute should follow those measurements, with dedicated research capacity preserving the production application's observation priority.

## Evidence and reproduction

All newly saved artifacts are under [discovery-research-2026-10-22](discovery-research-2026-10-22/README.md). They include raw profile timings, exact-equivalence results, lossless storage comparisons, scheduler-scaling measurements, benchmark-derived rows, policy probes, public input hashes, public stellar metadata, and scripts. Public FITS inputs remain in temporary experiment storage and can be downloaded again with hash verification. No live discovery queue was run and no new planet detection or production speedup is claimed.
