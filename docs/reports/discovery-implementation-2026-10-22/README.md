# Discovery implementation and measured results

Implementation date: October 22, 2026. Baseline: remote `main` at `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6`. The measurements below describe the original pre-release implementation. Its exact source snapshots remain frozen in the benchmark evidence. Subsequent release integration preserves the search, original reference lane, numerical reports, joint fitting and pixel-analysis code while reconciling newer Investigations and configuration changes from remote main. Unrelated existing LCO edits are excluded from the Discovery commit.

This implements the engineering and scientific analysis paths in the [research report](../discovery-yield-and-throughput-2026-10-22.md). It does not establish population-calibrated source attribution or planet validation. Those scientific gates remain explicit when evidence is insufficient. CUDA benchmark adapters are present, but no CUDA hardware was available for execution.

## Implementation coverage

| Research work package | Implemented behavior | Verification and limits |
| --- | --- | --- |
| Indexed scheduling and counters | Rebuildable SQLite WAL index; durable leases and stage outbox; incremental storage/counts; bounded duplicate batches; indexed pagination; startup reconciliation | Restart, fairness, concurrent claim, private-review, corrected-product, capacity and pause regressions; [metadata measurements](scheduler.md) |
| Separate expensive stages | Persistent/recycled numerical workers; deferred source, follow-up, recheck and render jobs; numerical metrics available before figures; observation priority and global survey pause | Fixed-input worker scaling and exact reference metric comparisons; laptop tests do not validate production Linux resource controls |
| Archive and catalog reuse | Versioned product manifests; batched stellar properties; pooled connections; host-wide request slots and keyed locks; bounded prefetch; official SPOC cloud fallback; catalog outage backoff | Fixed-product identity, concurrency and outage tests. Per-target DV queries run after flux screening unless known-signal masking needs them beforehand; truncated DV scope is explicitly incomplete |
| Scientific evidence | Lossless float64 NPZ and integrity sidecars; native-precision CSV exports; shared hash-addressed source and catalog snapshots; retained pixel/model inputs; offline reproduction scripts | Exact binary round trips, corruption rejection, portable export and immutable-parent tests. Both scientific lanes retain their own arrays; added evidence has a real storage cost |
| Scientific regression guard | Original three-peak lane and its numerical vetting retained separately; up to three additional distinct signals | Original named-reference measurements and vetting dictionaries remain bit-identical. Expanded searches add evidence and cannot replace an original detection |
| Search coverage and competing signals | Period-band/duration-family phase-drift grid; 0.5–12-hour durations; supported two-event periods; initial combined sectors; credible companion masking and own-event protection | Bounded trial/cadence budgets remain. If full coverage exceeds them, the selected contiguous supplemental window and omitted sectors are recorded; omitted sectors are never indexed as searched |
| Catalog identity and novelty | Epoch/duration/observed-window/uncertainty matching; ambiguity retained for harmonics or missing timing; RAVEN, T16, LEO publication tables; raw and normalized catalog provenance | No whole-host exclusion. Missing/stale catalogs never establish absence. Complete literature review and all applicable multi-sector TCE products remain candidate-specific scientific work |
| Source attribution and modeling | Automatic retained TESScut/Gaia evidence; bidirectionally unique Gaia DR2→DR3 reconciliation; proper motion; local event difference images; event-bootstrap covariance and phase controls; independent inverse-variance source templates; sector/nearby-ephemeris diagnostics; physical transit fits | [Pixel controls](../discovery-pixel-controls-2026-10-22.md) found unresolved calibration failures. No localization result automatically validates a source or planet |
| Source-aware false-positive modeling | Optional pinned TRICERATOPS adapter; target-specific priors/background simulation/aperture/completeness requirements; repeated seeded runs; retained full scenario tables and input hashes | Actual planet FPP was not computed without the required scientific inputs. Adapter contract tests are not external model validation; [configuration requirements](../../discovery-validation.md) |
| Reusable combined calculations | Verified enhanced-search cache keyed by input arrays, configuration, catalogs, software and source; reference seeds rerun; disposable cache eviction | Exact reuse/invalidation tests; cache hits are not counted as new independent evidence |
| Engine comparison | Same-preprocessed-input BLS/TLS 2 exact/TLS 2 approximate harness, plus bounded optional cuvarbase/CETRA adapters | [CPU results](engines/README.md) do not justify replacing BLS; CUDA adapters remain unexecuted |
| Evaluation infrastructure | Frozen host partitions, pre-search coverage eligibility, physical pre-detrending injections, native/inverted/block controls, paired host-bootstrap intervals, separate detection/retention/source/novelty/validation endpoints | [Benchmark evidence](../discovery-implementation-benchmark-2026-10-22/README.md). The main 500-host corpus is SPOC-only; injection recovery does not test upstream extraction or establish field false-positive probability |

## Known real-planet regression

On the 24-host regression, strict detection rises from **8/18 to 9/18 eligible confirmed references**, and retention for further review rises from **6/18 to 7/18**. TOI-1278 b is the added detection. No previously detected or retained reference was lost. All **68** original candidate search measurements, LEO metric dictionaries and statuses agree exactly. The separate three-host pilot preserves all **9** original candidate outputs and **4/5** strict confirmed detections.

The confirmed denominator excludes TOI-1408.02, which the pre-existing label audit already identified as a catalog conflict; a stale manifest label was corrected in a separate audit sidecar without modifying raw execution reports. Retention includes unresolved review states and is not a validation claim. Catalogued false positives remain in the retained set, so these metrics cannot establish purity.

The separate [TOI-270 integration test](../discovery-multisector-smoke-2026-10-22.md) used real sectors 3–5 at initial detection and a subsequent sector-30 measurement. The combined search recovered all three known planets with clear numerical vetting. Five eligible joint fits completed, four refined and one ambiguous. All 19 deferred figures rendered without changing saved numerical metrics; a folded figure was also visually inspected. This is a development smoke test on a known system, separate from the blinded single-sector regression.

In its fixed real-noise injection experiment, a nominal 800 ppm signal was strictly recovered only with combined sectors. Sector 4 alone already had SNR 7.39 but missed the fixed 0.1% period criterion; the result demonstrates better coherent recovery/ephemeris, not a signal below SNR threshold in every sector. Fixed 200/400 ppm injections were not recovered. Official live Gaia queries also successfully resolved the target's DR2→DR3 identity and returned a complete 55-source neighborhood; raw responses and hashes are retained.

A separately frozen six-host QLP/TESS-SPOC supplement covers approximately 1800-, 600- and 200-second cadences: **16/48 → 17/48** strict injection recoveries, zero losses, and **154/154** unchanged reference candidate measurements. Its 66 paired cases all completed. The selection was made before flux inspection but used a limited inventory frame; this is not a representative mixed-pipeline population test.

The final scientific source was also bridged to the frozen benchmark implementation: all **100/100** guarded candidate measurements, LEO metric dictionaries and statuses match across the 24-host reference run, and **267/267** guarded candidate measurements match across the 66-case supplement. Input/coverage hashes agree, all cases complete, and recovered injections are unchanged. These correctness bridges distinguish later orchestration, cache, source-model and evidence fixes from the frozen scientific experiments; their timing is not a new performance claim.

The final release source archive additionally captures metadata-service backoff and HTTP disconnect cleanup. Only `archive.py` and `api.py` differ from the measured final-integration snapshot; these network/HTTP paths are outside the offline scientific measurements. Exact source archives and per-file hashes are retained in the benchmark evidence directory.

## Completed 500-host injection experiment

Both frozen arms completed **5,500/5,500 cases with zero execution failures**: 4,000 finite-exposure physical transit injections, 500 unmodified curves with unknown labels, 500 inverted controls and 500 block-permuted controls. The 500 unique public SPOC hosts were selected before flux inspection. Input bytes, archive-quality timestamps, eligibility and the scorer are identical between arms.

| Host partition | Hosts | Eligible injections | Baseline detected | Expanded search detected | Gains / losses |
| --- | ---: | ---: | ---: | ---: | ---: |
| Development | 294 | 2,306 | 945 | 999 | 54 / 0 |
| Tuning | 90 | 711 | 289 | 306 | 17 / 0 |
| Sealed test | 116 | 906 | 367 | 387 | 20 / 0 |
| All | 500 | 3,923 | 1,601 | 1,692 | 91 / 0 |

The sealed test improves from **40.51% to 42.72%**, a **2.21 percentage-point** recovery gain; the paired host-bootstrap 95% interval is **+1.32 to +3.21 points**. All **13,421/13,421 baseline candidate measurements** remain exactly identical. The other 77 injections remain outside the fixed raw-coverage eligibility denominator. These are search-only endpoints: numerical vetting, source attribution, novelty checks and false-positive modeling were not run on the large corpus. Recovery is incomplete in both arms, and zero measured losses does not guarantee zero losses on every future input.

Expanded searching increases summed load/injection/search CPU from 7,892.24 to 12,391.85 seconds (**1.57× cost**). Its full-corpus wall times include overlapping runs and pauses and cannot measure throughput. Additional sensitivity also increases the number of signals to screen:

| Control, 500 curves each | Curves with a qualifying trigger, baseline → expanded | Qualifying candidates, baseline → expanded |
| --- | ---: | ---: |
| Inverted flux | 272 → 290 | 684 → 1,082 |
| Half-day block permutation | 317 → 326 | 838 → 1,447 |

Qualifying means SNR ≥7 and at least two events. Candidate burden rises by approximately 58% and 73%, respectively. These controls are not a calibrated field false-positive rate; native curves with unknown labels are not negative examples. The result supports improved search sensitivity with additional review work, not a fixed false-positive burden or established population purity.

The frozen v1 injector produced valid circular batman models, but omitted an impact-parameter term when converting requested duration to geometry. Stored durations, eligibility windows and epoch tolerances therefore use nominal requested durations. Actual durations exceed nominal by a median 2.364 seconds, a 95th-percentile 2.112%, and a maximum relative 12.921%; 53/4,000 differ by more than 5%. Both arms used the identical frozen models and scorer, without regrading. The maintained generator is corrected and analytically tested. See the [full evidence and geometry audit](../discovery-implementation-benchmark-2026-10-22/README.md) for exact inputs, scoring, strata, confidence intervals and limitations.

## Throughput scope

The worker comparison uses the same 24 fixed real inputs and frozen stellar values. It includes loading, detrending/search, numerical vetting and evidence writing. The old arm starts a new interpreter per job and renders figures; the new arm reuses a worker and defers figures while preserving the reference lane and adding the expanded search. Both initially write the compatibility CSV, and the new arm additionally saves lane NPZ evidence; it does not receive an artificial speed credit from removing those inputs.

Archive/catalog network access, production scheduler overhead, source checks and follow-up are excluded from this timed scope. Worker counts 1, 2, 4 and 8 are measured directly. Independent accuracy jobs were paused only during timing, then resumed; unrelated user workloads were never changed. The machine was still contended, so these results demonstrate the measured offline throughput improvement, not a production service-level promise. Do not multiply the metadata and worker speed ratios.

| Workers | Old fresh process per job | New persistent workers | Same-count speedup |
| --- | ---: | ---: | ---: |
| 1 | 192.10 s | 119.84 s | 1.60× |
| 2 | 83.47 s | 58.99 s | 1.42× |
| 4 | 45.44 s | 34.37 s | 1.32× |
| 8 | 37.99 s | 23.48 s | 1.62× |

Old one-worker versus new eight-worker throughput improves **8.18×** in the first sequence and **6.59×** in the reverse-order repeat (155.95 s versus 23.68 s). All 24 jobs completed in all ten runs. All five paired comparisons preserve 68/68 original search measurements, numerical vetting dictionaries and statuses. The [full timing summary](../discovery-implementation-benchmark-2026-10-22/throughput-summary.json) retains CPU, p50/p95, peak single-worker RSS, load averages, source identities and compressed raw results. These figures do not imply a 6.6–8.2× improvement from code changes alone: they include increasing concurrency from one to eight workers.

The final indexed metadata validation at 10,000 minimal jobs measured 5.12 ms for status, 0.712 ms for evidence size, 17.15 ms for advancing 50 duplicates and 1.019 ms for a 50-job list. Startup reconciliation remained a separate 24.12 s operation under concurrent benchmarking. These tiny synthetic records test history-scaling overhead, not astronomical processing throughput.

An additional same-input, same-engine report experiment isolates deferred figures: full numerical reports plus plots used 19.272 CPU seconds versus 10.813 seconds for headless numerical reports (**1.78×**). Later rendering used 8.566 CPU seconds. All nine saved vetting dictionaries were identical, and 24 figures were generated with numerical recomputation explicitly forbidden. Deferred rendering saves critical-path work; generating those figures later still has a cost.

## Release integration verification

The release integration includes remote main through `6bcc1bc720f8132a069217f6078055581fe90fe0`, preserving candidate investigations and account-scoped removal/restoration. Canonical `EXOPLANET_WORLD_*` settings take precedence while legacy names remain supported. Investigation jobs use the persistent queue, respect the shared pause switch, and retain binary cadence/source evidence through later stages. The original search, expanded search, numerical reports, joint fitting and pixel-analysis kernels are unchanged from the benchmarked implementation.

The combined final local suite passed **260 worker, Discovery, investigation and configuration tests** in 26.381 seconds, plus **437 frontend tests**, lint, TypeScript and a production Next build. Native ARM64 packaging, receiver verification and live checks remain separate deployment steps; the earlier throughput measurements are offline results.

## Operational limits

Defaults remain conservative: two workers, two network slots, bounded CPU/wall/RSS/file budgets, a 512 MiB job reservation and a 2 GiB discovery evidence budget. More workers do not create more storage. Dedicated sustained survey operation needs provisioned capacity, measurement of observation latency and production Linux limit/cancellation tests through the normal reviewed deployment process.

Source jobs retain failures per target and continue the other targets. Mutable Gaia/model/figure files are copied when inherited; immutable evidence can be hard-linked. Source retries use code/configuration identities and a bounded daily retry policy. A failed or incomplete stage never rewrites the parent science. Saved private assessments inherit through child stages while remaining owner-scoped.

ZIP exports are written to anonymous temporary disk storage and streamed to the client; CSV rows are written incrementally, including cleanup after ASGI disconnects. Cadence conversion still loads one full cadence array and its structured copy, so memory scales with the largest cadence file rather than remaining constant. The entire ZIP is no longer duplicated in RAM. Public-cloud downloads now cover verified mission SPOC, QLP and TESS-SPOC URI patterns, with persistent download threads retaining their HTTP sessions across jobs.

## Code verification

The final complete Discovery suite passed **215 tests** in 32.019 seconds, including corruption detection, precision-preserving ZIP round trips, private evidence, failure isolation, shared stellar-service backoff and client-disconnect cleanup. The benchmark specialist also passed all 32 owned benchmark/corpus tests. Frontend tests passed **411/411**, and TypeScript, ESLint, the production Next build, Python compilation and `git diff --check` passed.

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MPLBACKEND=Agg \
  PYTHONPATH=services/worker python -m unittest discover \
  -s services/worker/tests -p 'test_discovery*.py'
npm test
npm run lint
npx tsc --noEmit
npm run build
```

All described code checks and paired CPU experiments are complete. Pixel controls did not pass the population source-calibration gate, so source attribution and planet validation remain unresolved. Actual target-specific FPP runs require the documented scientific inputs, and CUDA validation requires suitable hardware. Production Linux resource enforcement, live archive/queue throughput and observation latency still require measurement through the normal reviewed deployment process; the offline results do not establish those properties.
