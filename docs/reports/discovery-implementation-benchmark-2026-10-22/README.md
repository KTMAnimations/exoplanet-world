# Discovery implementation benchmark evidence — 2026-10-22

The completed paired corpus contains 500 unique public SPOC hosts and 5,500 cases per arm, with identical input bytes, raw-quality timestamps and eligibility. **All 11,000 executions completed; the guarded search gained 91 strict injected recoveries and lost none.** The sealed test alone improved from 367/906 to 387/906 eligible injections (40.51% → 42.72%; +2.21 percentage points, paired host-cluster 95% interval +1.32 to +3.21 points). This is search recovery, not planet validation or post-vetting accuracy. All 13,421 baseline candidate measurements were preserved exactly.

| Host partition | Hosts | Eligible injections | Baseline detected | Guarded detected | Gains / losses |
| --- | ---: | ---: | ---: | ---: | ---: |
| Development | 294 | 2,306 | 945 | 999 | 54 / 0 |
| Tuning | 90 | 711 | 289 | 306 | 17 / 0 |
| Sealed test | 116 | 906 | 367 | 387 | 20 / 0 |
| All | 500 | 3,923 | 1,601 | 1,692 | 91 / 0 |

The remaining 77 of 4,000 injections did not have two nominal transit windows each supported by two archive-quality samples; they stay outside the fixed eligibility denominator. The sealed gains include 15 in the 8–15-day bin (69/199 → 84/199) and 14 among exactly two-event cases (38/126 → 52/126); these groups overlap. Shorter-period, subhour, shallow and other reported strata also had zero losses. Full stratum counts and per-partition intervals are in `corpus-comparison.json`. The interval resamples 116 independent held-out hosts, retaining each host's dependent injections together; it describes this injected population, not natural exoplanet occurrence.

Expanded search costs more CPU: summed load/injection/search CPU was 7,892.242 seconds for baseline and 12,391.850 for guarded (**1.57× cost**). Full-corpus elapsed times contain overlap and pauses and are not throughput evidence. The separately measured **6.6–8.2× cached-input pipeline throughput improvement** below comes from concurrency, persistent processes and deferred plots while preserving numerical results.

| Search control, 500 curves each | Triggered curves, baseline → guarded | Candidates with SNR ≥7 and ≥2 events, baseline → guarded |
| --- | ---: | ---: |
| Inverted | 272 → 290 | 684 → 1,082 |
| Half-day block permutation | 317 → 326 | 838 → 1,447 |
| Unmodified native, unknown labels | 272 → 287 | 690 → 1,105 |

On the sealed 116 hosts, inverted triggers were 63 → 67 curves (156 → 242 candidates), and block-permuted triggers were 75 → 76 (196 → 333 candidates). The sealed paired trigger-rate changes were +3.45 percentage points (95% host interval +0.86 to +6.90) and +0.86 points (0 to +2.59), respectively. Qualifying candidate burden rose by 0.74 per inverted curve (95% 0.56–0.93) and 1.18 per block-permuted curve (0.97–1.39). More recovery therefore comes with more screening work. These controls preserve only some noise features; neither their trigger rates nor unmodified stars with unknown labels are a field false-positive probability. Numerical vetting, source attribution, novelty and validation were not run on this 500-host corpus, so no false-survivor guarantee is claimed.

`corpus-summary.json` provides a compact machine-readable result. `corpus-baseline.json.gz` and `corpus-guarded.json.gz` preserve every normalized per-case record and full provenance. The exact frozen search scorer and source snapshots are included; no raw FITS are committed.

The completed named-reference tests compare pinned `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6` with the guarded search, preserved reference-lane numerical vetting, and deferred plotting. Input FITS and stellar/catalog snapshots are frozen. Source-file, scorer, input and archive-quality timestamp hashes are recorded in each report. Every reference host is regression data.

| Completed cohort | Strict detections, baseline → guarded | Retained, baseline → guarded | Exact baseline numerical outputs |
| --- | --- | --- | --- |
| Three pilot hosts, five confirmed references | 4/5 → 4/5 | See `pilot-endpoints.json` | 9/9 search measurements, LEO metric dictionaries and statuses identical |
| 24 hosts, 18 eligible confirmed references | 8/18 → 9/18 | 6/18 → 7/18 | 68/68 search measurements, LEO metric dictionaries and statuses identical |
| Same regression: eligible catalogued false-positive signals | 4/4 → 4/4 | 3/4 → 3/4 | Included in the 68-candidate comparison |
| Same regression: eligible false-alarm signals | 2/3 → 2/3 | 2/3 → 2/3 | Included in the 68-candidate comparison |

One additional eligible reference, TOI-1408.02, is a catalog conflict and is excluded from the confirmed denominator. `reference-label-audit.json` restores the label already present in the historical corpus audit; the raw selected-reference manifest had retained a stale confirmed label. Raw execution reports remain unchanged for provenance.

TOI-1278 b is the additional strictly recovered and retained confirmed reference. No previously recovered or retained reference was lost. Retained includes incomplete cases awaiting more evidence; it does not mean validated. All 16 confirmed-host records have the required frozen NASA stellar inputs. The eight FP/FA hosts lack those properties because MAST was unavailable, so their newly measured numerical endpoint is photometry-only. Their survival is a reminder that flux screening is insufficient for planet/source claims.

On this busy laptop, the three-host offline search-plus-report CPU sum fell from 24.411 to 17.646 seconds (1.38×); wall time fell from 91.288 to 55.154 seconds. The 24-host CPU sums were 134.771 and 132.068 seconds (1.02×), with wall times 209.593 and 170.590 seconds. These are persistent-worker, cached-input comparisons. The expanded search consumes some of the CPU saved by deferred figures. Unrelated builds and concurrently running accuracy experiments make these wall-time ratios unsuitable as isolated throughput claims.

`reference-endpoints.json` and `pilot-endpoints.json` separate detection, retention, flux passing and the unevaluated source/novelty/validation endpoints. `*-comparison.json` contains the exact-equivalence count. Full numerical reports are preserved in `*-baseline.json` and `*-guarded.json`; public FITS remain in local scratch and can be restored with their pinned download URLs/hashes.

`corpus-manifest.json` freezes 500 unique public SPOC hosts and 5,500 cases: 4,000 injections, 500 unmodified curves with unknown labels, 500 inverted controls and 500 block-permuted controls. It is a SPOC-only corpus. Selection and host splits precede flux inspection. Its search-only results are reported separately above, and never pooled with the named-reference retention endpoint.

The saved scorer scripts are the exact executables used for their corresponding runs. Later fixes/additions in the maintained `scripts/benchmark-discovery-paired.py` include explicit failure eligibility, lane-evidence persistence, cold-worker measurement, additional comparison diagnostics and portable input restoration. The frozen search-only scorer has no failed cases in the completed samples; all comparisons must check final completion before interpreting denominators.

See [the benchmark guide](../../discovery-benchmarking.md) for endpoint definitions and reproduction commands. No production jobs, observations, or deployment were involved.

## Repeated cached-input pipeline throughput

The same 24 named hosts were run sequentially at 1, 2, 4 and 8 workers. The legacy arm starts a fresh scientific process for every target and produces all plots; the guarded arm reuses scientific workers and defers plots. Both perform load, search and numerical vetting. Both write the main cadence CSV, and the guarded arm additionally writes lane NPZ files, so this comparison does not credit the production main-table binary format. Archive acquisition, source checks, live queue operations and follow-up are outside this measurement.

| Workers in each arm | Legacy seconds | Guarded seconds | Same-worker speedup |
| --- | ---: | ---: | ---: |
| 1 | 192.097 | 119.841 | 1.60× |
| 2 | 83.471 | 58.986 | 1.42× |
| 4 | 45.443 | 34.370 | 1.32× |
| 8 | 37.988 | 23.475 | 1.62× |

Legacy one-worker versus guarded eight-worker throughput improved **8.18×** in the first sequence (192.097 → 23.475 seconds), and **6.59×** in a reversed-order repeat (155.953 → 23.682 seconds). This **6.6–8.2× observed range** combines concurrency, persistent imports and deferred rendering with the more expensive expanded scientific search. It is not a search-kernel acceleration or a live production SLA. The scientific corpus jobs were paused during these measurements and resumed afterward; unrelated user builds/emulator activity remained. The changed background load is visible in the repeated legacy timing. Reaped child CPU totals include scientific imports and are recorded alongside wall time in `throughput-summary.json`.

All five corresponding comparisons retain exact search measurements, LEO metric dictionaries and vetting statuses for **68/68 baseline candidates**. No known-reference recovery or retention was lost. Peak single-worker resident high-water marks were approximately 335–345 MiB for legacy and 272–290 MiB for guarded in the first sequence; this is not an aggregate pool-memory measurement.

Full reports, including every per-case outcome, are saved as deterministic `throughput-*.json.gz` files. `throughput-scorer.py` is the exact executed runner. `source-snapshots.json` indexes deterministic source tarballs for baseline, guarded search, numerical regression and throughput snapshots. Source hashes can be verified after extraction. No FITS data or private runtime state are included.

The frozen runner's detrend-stage timer captures the first case when the legacy lane is imported lazily. Its later persistent-case **detrend attribution is invalid**; complete search and whole-run CPU/wall measurements and numerical outputs are unaffected. The maintained runner initializes and times both lanes explicitly. Do not derive a detrending speed claim from frozen stage counters.

## Rendering isolation

On the same frozen guarded source and three pilot hosts, search ran once per host and identical copied results went to full and headless numerical reports. CPU totals were 19.272 seconds for full reports and 10.813 seconds for headless reports (44% less CPU in this report stage). Rendering afterward from saved metrics used 8.566 CPU seconds. All nine candidate vetting dictionaries were identical between full and headless processing and unchanged by deferred rendering; 24 figures rendered with no figure errors and no call to LEO's numerical flux recomputation. This saves interactive-path work, while the cost remains if every plot is eventually requested. Host order alternated, and the accuracy experiment continued in the background, so CPU measurements—not the contended wall times—support this stage comparison. See `render-isolation.json` and its exact runner.

## Separate mixed-pipeline/cadence supplement

Six public convenience hosts cover QLP and TESS-SPOC at approximately 1800, 600 and 200 seconds (sectors 1, 27 and 56). Selection was fixed before flux inspection: minimum seeded key hash within the first 1000 lexicographic S3 objects per pipeline/sector, excluding already selected TICs. This bounded frame and six-host sample are not representative. `supplement-selection.tar.gz` preserves original inventories and selection provenance; the full pinned manifest and both compressed execution reports are included separately from the 500-host SPOC corpus.

All 66 paired cases completed with identical input/coverage hashes and eligibility. QLP strict injected recovery was 8/24 in both arms; TESS-SPOC was 8/24 → 9/24, with one two-event gain and zero losses. All 154 baseline candidate measurements remained identical. This search-only supplement did not run numerical vetting, source attribution or validation; its 48 injected signals are not additional known planets. No algorithm or threshold was changed after its results.

## Frozen injection geometry

The executed v1 scorer generates valid circular, finite-exposure batman transit models, but its conversion from requested duration to scaled semimajor axis omitted an impact-parameter term. Its stored `duration_hours` and duration bins are therefore **nominal requested durations**, also used unchanged for the one-duration epoch tolerance and raw-cadence eligibility window. Both arms receive exactly the same models and scoring policy; no result was regraded or threshold relaxed.

Across all 4,000 injections, actual geometric duration exceeds nominal duration by a median 2.364 seconds (0.0416%), a 95th-percentile relative difference of 2.112%, and a maximum 38.535 minutes (maximum relative difference 12.921%). The minimum difference is effectively zero; 53/4,000 exceed 5% and 7/4,000 exceed 10%. These are geometry-only calculations from saved truth parameters, not outcome-based adjustments. `injection-geometry-audit.json` preserves exact statistics. The maintained v2 generator now uses the exact circular contact-duration formula and tests it analytically. Reproducing this experiment requires the preserved v1 scorer, not silently substituting the corrected generator.

## Bridge to the final workspace source

Later source changes add bounded multi-sector selection, failure safeguards, ndarray cadence transport and source/evidence handling. The final immutable source snapshot was checked against the frozen guarded throughput snapshot with the same maintained runner and frozen 24-host reference inputs. All 24 cases completed; **100/100 guarded candidate measurements, LEO metric dictionaries and statuses were exactly identical**. A second bridge reran the original 66-case mixed-pipeline supplement with its frozen injection scorer: **267/267 guarded candidate measurements were identical**, with no recovery gains or losses. These are correctness checks, not new speed measurements. See `final-reference-bridge.json`, `final-supplement-bridge.json`, the full compressed bridge reports and `final-integration-source.tar.gz`.

The separate `final-release-discovery-source.tar.gz` captures the subsequent metadata-service backoff and HTTP streaming cleanup changes. Only `archive.py` and `api.py` differ from the measured final-integration snapshot. Search and report science are unchanged; network/HTTP changes are outside the offline scientific measurement. The complete source index lists each file hash.

The maintained benchmark/corpus suite passed all 32 owned tests. The final integration run reported 215 discovery tests passing. Reversible benchmark work did not create production observations or deploy application code.
