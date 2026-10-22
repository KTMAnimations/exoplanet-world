# Discovery scheduling and metadata implementation

Date: 2026-10-22. Baseline: remote commit `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6`. Measurements are local development measurements, not production throughput measurements.

## What changed

`ledger.py` maintains a rebuildable SQLite WAL index under the discovery runtime. Saved JSON and numerical artifacts remain the evidence record. The index holds job state, leases, queue order, product identities, search coverage, per-viewer survey counts, private reviews, stage-dispatch intent, storage blocks and reservations. Successful JSON replacement updates the index; startup reconciliation repairs an interrupted JSON/index update. No production PostgreSQL schema migration is needed.

Survey polling reads one indexed page of at most 30 entries. The job API requests its newest 50 rows. Storage admission reads indexed bytes and transactionally reserves the remaining job allowance, so concurrent workers cannot both claim the same capacity. Hardlinked evidence is counted once by inode. Each active job refreshes its own directory accounting every five seconds; startup and hourly reconciliation detect interrupted or non-JSON filesystem changes. Those recovery scans deliberately remain proportional to retained history.

The survey enumerates manifest pages of 500 products and applies each page to all monitored targets it contains. Product/configuration keys distinguish corrected inputs and different scientific settings. Completed-coverage dedup requires one previous combined run to contain the requested exact products **and** every requested reference sector; separate single-sector runs are not treated as an equivalent joint search. A batch of already-completed requests is removed together. Concurrent requests for the same host wait for the active result, then reevaluate coverage. A new seed reference still receives its independent legacy search.

Cheap cohort ordering uses indexed sector coverage, cached stellar radius and recorded known-system status. Each new manifest page prefetches at most 100 distinct stars in one TIC batch before ranking; the selected search workers reuse those same seven-day cache records. This also makes the small-star priority operate on fresh inventory. Outages back off for 30 minutes without blocking enumeration. It performs no extra per-target network request for scheduling. Every fourth position preserves the incoming order, and every target is retained. This is a concrete scheduling policy, not an empirically established discovery-yield ranking; each request records the reasons for its position.

`execution.py` supervises a default pool of two persistent numerical processes. Imports survive between jobs; processes recycle after 16 jobs or a configured memory threshold. A transactional weighted queue services search, follow-up, source attribution, recheck, rendering and pixel work, with FIFO order within a stage. The same shared pause and observation-priority signals suspend active numerical children. Paused time does not consume the active wall-time budget. Cancellation terminates a whole process group; restart requeues interrupted work and retains completed evidence. Linux children also terminate if their supervisor dies, including while suspended.

Follow-up, source attribution and rendering are immutable child jobs. A durable dispatch outbox retains work when capacity is temporarily unavailable. Completion and startup recovery enqueue missing stages, including source checks after a failed follow-up with retained useful evidence. Manual searches with three targets measure each target separately; a failure on one target preserves its original evidence and continues the other targets. On-demand rendering reuses saved numerical evidence.

Source-stage keys additionally include the source implementation, numerical dependency versions, private configuration/model-input hashes and a daily retry generation. Configuration contents are not copied into scheduling keys. A due-time index schedules at most three automatic daily retries for an outage under the same configuration; later manual requests or configuration changes can create new evidence. Missing validation prerequisites do not themselves trigger repeated model computation. Root result views include descendant stages, so polling continues while a follow-up's source child is active. Private child views and exports inherit the account's original assessment and never another account's notes.

Final review also restricted coverage reuse to visible shared evidence or the same private owner, and removed coverage/retry/outbox records when a user deletes private evidence. Downloaded-but-omitted sectors and failed enhanced lanes are excluded from indexed scientific coverage. Summary initialization and file accounting use serialized write transactions. A writer barrier prevents suspending a numerical child while it holds the shared index's write transaction, and shutdown retains its runtime lease until pending maintenance has stopped committing updates.

`search_cache.py` reuses the enhanced combined-sector search across independent seed-reference searches. The key includes exact scientific arrays, dtype and shape, stable catalog content, scientific options and stellar inputs, source identity and numerical dependency versions. Only orchestration fields, reference-sector selectors and volatile cache timestamps are excluded. Results are immutable JSON plus NPZ with a completion manifest and SHA-256 integrity checks. A bounded per-key lock avoids duplicate computation while its 30-second wait limit permits progress if another computation runs longer. Corrupt, unavailable or unwritable cache entries cause computation, never substitution of other evidence. Reference searches still run independently. A separate 512 MiB disposable-cache budget and storage reservations bound this optimization; saved job evidence is never evicted.

## Measured metadata cost

The reproducible driver is `scripts/benchmark-discovery-scheduler.py`. Both runs use the same synthetic minimal completed-job fixtures, warm filesystem caches, three timed samples per operation, and isolated temporary runtimes. Neither run downloads data or executes science. The current run reconciles its index before timed hot-path operations. Each duplicate trial restores the same 50-entry pending page. Raw samples, Python version and platform are in `scheduler-baseline.json` and `scheduler-current.json` beside this note.

Median seconds at 10,000 completed jobs / 30,001 fixture files:

| Operation | Baseline | Current | Work performed |
| --- | ---: | ---: | --- |
| Survey status | 3.247501 | 0.003727 | Same visible survey summary and result page |
| Evidence-byte count | 3.391590 | 0.000535 | Physical evidence bytes, with current indexed hardlink accounting |
| Duplicate-page advance | 12.078792 | 0.010720 | Baseline removes 1 duplicate; current removes all 50 |
| Full job list | 1.504843 | 0.233396 | All 10,000 jobs; intentionally still proportional to output size |
| API job page | — | 0.000819 | Newest 50 jobs; baseline had no equivalent bounded call |
| All job paths | 0.171628 | 0.092685 | All 10,000 paths; proportional to output size |
| Startup index reconstruction | Not applicable | 10.749650 | One recovery scan, excluded from polling timings |

Current survey-status medians at 100, 1,000, 5,000 and 10,000 jobs were 0.005764, 0.005409, 0.003725 and 0.003727 seconds. Duplicate processing stayed between 0.010720 and 0.013648 seconds while removing the full page. This supports the intended removal of repeated historical directory scans from these hot paths.

The laptop was also doing other research work. The baseline's 10,000-job survey-status samples ranged from 2.872 to 3.392 seconds; an earlier research run measured 1.272 seconds for that operation. The large raw timing differences are therefore component measurements with contention, not a universal speedup factor. They do not establish total targets/hour, science-kernel speed, or planetary completeness. The scientific paired benchmark and its recovery criteria are separate evidence. Cold startup, huge result payloads, real archive latency and sustained production concurrency remain outside this metadata benchmark.

A separate 10,000-job validation after transaction/lifecycle hardening is saved in `scheduler-current-validation.json`: survey status 0.005117 seconds, indexed evidence count 0.000712 seconds, duplicate-page advance 0.017146 seconds for all 50 entries, and the 50-job API page 0.001019 seconds. Startup reconstruction took 24.116 seconds and the full 10,000-job list took 0.286066 seconds. Other scientific benchmarking was running on the laptop; the variation reinforces the need to distinguish the bounded hot paths from startup and total scientific throughput.

To repeat:

```sh
/tmp/exorelay-local-tests/bin/python scripts/benchmark-discovery-scheduler.py \
  --source /absolute/path/to/checkout \
  --output /absolute/path/to/scheduler-results.json
```

Use an existing suitable Python environment rather than relying on the example temporary environment path elsewhere.

## Runtime controls and verification

| Environment variable | Default | Meaning |
| --- | ---: | --- |
| `EXORELAY_DISCOVERY_WORKERS` | 2 | Numerical workers, bounded to 1–8 |
| `EXORELAY_DISCOVERY_RECYCLE_JOBS` | 16 | Completed jobs before recycling a child |
| `EXORELAY_DISCOVERY_RECYCLE_RSS_BYTES` | 2,500 MiB | Peak RSS threshold for recycling |
| `EXORELAY_DISCOVERY_WORKER_MEMORY_BYTES` | 3 GiB | Linux per-process address-space ceiling |
| `EXORELAY_DISCOVERY_TIMEOUT_SECONDS` | 1,200 | Active wall seconds per job; excludes pauses |
| `EXORELAY_DISCOVERY_CPU_SECONDS` | 900 | Linux CPU seconds added to each persistent job's starting usage |
| `EXORELAY_DISCOVERY_FILE_BYTES` | 128 MiB | Linux per-file ceiling |
| `EXORELAY_DISCOVERY_JOB_BYTES` | 512 MiB | Maximum job evidence and admission reservation |
| `EXORELAY_DISCOVERY_EVIDENCE_BYTES` | 2 GiB | Total retained evidence ceiling; minimum 2 GiB |
| `EXORELAY_DISCOVERY_SEARCH_CACHE_BYTES` | 512 MiB | Disposable enhanced-search cache bound, also counted in evidence |

The small default evidence budget remains a deliberate admission limit. It must be raised to retain a large survey; these changes do not delete historical job evidence to make space. Worker-count increases must fit the actual CPU, RAM, archive service limits and storage allowance. The existing 2 GiB free-space floor is retained.

Tests cover restart reconciliation, failed-follow-up stage recovery, private review isolation, exact product/config/reference coverage, all-target manifest updates, bulk duplicate removal, bounded status reads, weighted/exclusive queue leases, stage idempotence, durable outbox retries, transactional reservations, hardlink accounting, observation pause, shared pause, cancellation, active timeouts, persistent-process reuse/recycling, cache integrity/fallback/invalidation, and multi-target follow-up failure. Numerical-worker reuse is exercised with a real child executing two empty-target jobs without archive access. Platform-specific Linux resource-limit and parent-death code requires Linux integration validation; local lifecycle tests run on macOS.

The final focused run passed 104 tests in 14.457 seconds using `tests.test_discovery_search_cache`, `tests.test_discovery_scheduler`, `tests.test_discovery_background`, `tests.test_discovery_recheck`, `tests.test_discovery_shared`, `tests.test_discovery_survey` and `tests.test_discovery`. Python compilation and the owned tracked-file whitespace check also passed.

The expanded review run of those suites passed 111 tests in 31.304 seconds. Additional targeted regressions cover private-coverage isolation/deletion cleanup, source config/day retry identity, descendant-stage polling, failed or omitted enhanced coverage, private child assessment inheritance, total-budget pauses, maintenance shutdown and intentional TCE deferral. Scientific source-stage failure handling and evidence-copy isolation are tested in the separate evidence integration suite.

The implementation does not claim zero lost real planets from scheduler tests. Conservative coverage rules and the independent reference lane prevent these scheduling optimizations from silently treating different scientific searches as interchangeable; measured recovery claims belong to the paired scientific corpus results.
