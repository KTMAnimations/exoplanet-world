# Discovery throughput and scaling audit

Audit date: 2026-10-22. Code pinned to `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6`. This investigation uses remote source, the committed benchmark, and a new isolated synthetic metadata benchmark. No production jobs, settings, database or repository source were changed.

## Principal finding

The fastest path to substantially more useful searches is a staged, indexed, manifest-driven survey with pooled workers and deferred presentation, rather than immediately replacing BLS or purchasing a GPU. The present implementation is a safe small-workspace design: one star per process, one shared worker, multiple full-history scans, plots and full evidence for every search, and a 2 GiB evidence budget. These design choices impose large costs before and after numerical detection. Bigger storage/CPU alone exposes additional scaling bottlenecks.

No end-to-end speedup is measured yet. The parent investigation is profiling numerical science separately. Keep the following distinct: code-proven scheduling limits; newly measured local metadata timings; existing catalog-blinded benchmark timings; and proposed optimizations whose benefit still requires measurement.

## 1. Already-completed targets consume a scheduler interval each

`survey.advance` considers only `pending[0]`. If it already completed, it removes that single entry, writes state, and returns (`survey.py` 308–320). `manager._loop` invokes maintenance at most every ten seconds (231–248), and polls in 0.75-second increments. This affects overlapping SPOC/TESS-SPOC/QLP catalogs and every later sweep through previously completed stars.

The nominal ceiling for duplicate consumption is therefore 8,640 entries/day, normally lower because of polling, scans and other work. One million already-done entries require at least ~115.7 days at ten seconds/entry without doing one new scientific search. This is arithmetic from control flow, not a measured production sweep. A complete daily re-enumeration is not feasible at large N under this implementation.

**Fix first:** deduplicate the incoming manifest and remove completed target/version keys in batches. Advance through already-done entries in one bounded CPU/time slice, and immediately schedule available work. Rate-limit external requests, not local dictionary/database membership checks. Preserve an explicit cursor and cancellation responsiveness.

Code: [manager loop](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/manager.py#L231), [single-entry skip](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/survey.py#L308).

## 2. History scans make metadata work grow with the entire survey

On each maintenance step:

- `background_followup.reconcile` scans/parses all jobs; `recheck.reconcile` does it again.
- `manager.list` loads every relevant job, including completed jobs, to discover whether any are active.
- `check_capacity` recursively scans every evidence file and stats each file, deduplicating hard links in memory.
- Follow-up scheduling reads/sorts all entries. Recheck scheduling reads/sorts all entries, then may read result JSONs even when their next retry is in the future.
- The queue's idle loop scans jobs every 0.75 seconds.
- The UI requests status every five seconds; `survey.status` reads, sorts and groups all entries before slicing out 30 rows. Shared entries are initially read to get IDs, read again for content, and their job files are read for private assessment overlays. `api.survey_status` does this while holding the manager lock. Multiple viewers amplify the load and can delay Pause/scheduling.

Repeated per-star full scans produce roughly quadratic cumulative metadata work as a survey grows. Some scans can be cached now, but an indexed persistent ledger is the appropriate large-survey design.

### New measured microbenchmark

The actual pinned manager/survey/limits functions were run against isolated synthetic completed jobs on local macOS, with warm filesystem caches and no network. Entries have one small signal; results are minimal. Three timed repetitions per function after warmup. Other research profiling could cause some contention. These are scaling demonstrations, not forecasts for the ARM64 server or realistic larger result files.

| Completed jobs | Files | UI status, median | Evidence byte scan | One duplicate advance |
|---:|---:|---:|---:|---:|
| 100 | 301 | 0.012 s | 0.008 s | 0.033 s |
| 1,000 | 3,001 | 0.124 s | 0.083 s | 0.359 s |
| 5,000 | 15,001 | 0.646 s | 0.425 s | 1.631 s |
| 10,000 | 30,001 | 1.272 s | 0.967 s | 3.448 s |

Every measured `advance` removed exactly one of fifty completed pending targets. At 10,000 synthetic jobs, `manager.list` was 0.675 s and `all_jobs` was 0.084 s. Real evidence has many more files than this fixture; latency may be worse. The existing 2 GiB cap may prevent reaching these populations before storage is changed.

Reproduction: `metadata-benchmark.py`; results: `metadata-benchmark.json`. Fixture files are isolated beneath the `data_root` recorded in that JSON.

**Fix:** indexed task rows by `(state, next_attempt_at, priority)`; indexed product-version/target/sector keys; materialized counts; cursor pagination; transactional byte reservations with periodic audit reconciliation; reconciliations on startup and new completions rather than all-history scans every scheduling step. Use a persistent index appropriate to the native deployment; adding/modifying production database schemas requires operator review. Retain immutable evidence files/object records alongside the index.

Code: [ledger reads](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/survey.py#L103), [lock-held status](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/api.py#L80), [capacity scans](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/limits.py#L17).

## 3. Every star takes the expensive presentation and vetting path

For each star the process downloads data, fetches catalogs, searches, writes CSV, then reads that CSV back in `build_reports`. It plots the full light curve and periodogram, plots every sequential BLS peak, runs LEO's complete metrics/model fits where stellar properties exist, and renders a diagnostic report. This happens even for obvious failures. Search appends a peak before breaking on missing/SNR<5, so low-significance targets can still incur all reporting work. Follow-up eligibility can then trigger additional download/fit work before the next star starts.

`build_reports` combines scientific vetting and rendering in one function. Split those concerns before optimizing: preserve the measured vetting outputs, but make figure generation asynchronous/on-demand for inspected candidates, with reproducible rendering from immutable evidence. For known failing signals use an audited staged gate: cheap core metrics first, then expensive fits for survivors. A gate that changes which signals are evaluated must be tested against held-out injections, including the two-event monitoring policy. Do not simply weaken/skip thresholds to improve speed.

`joint.refine` detrends each included sector twice; `joint_figure` calls `prepare` and detrends again to render. `load_saved` parses CSV and hashes input files; `add_joint_report` loads data again for figures. Cache or pass arrays/prepared data between these stages. This is same-computation reuse, so it can be tested for numerical equivalence.

Code: [main process stages](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/process.py#L48), [report pipeline](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/reports.py#L110), [repeated preparation](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/joint.py#L178).

## 4. Bulk manifests and catalog snapshots should replace per-star discovery queries

The survey already receives MAST product rows during sector enumeration, but stores only TIC and sector in `pending`. The process asks MAST again for target-wide products, queries TIC for one star, and makes a per-TIC NASA confirmed-planet TAP query. TCE checking can add product-list queries and XML downloads. Repeated identical MAST queries within an hour use the cache, which is good; nevertheless the first search on each new target pays sequential network latency. TOI/CTOI successful six-hour snapshots already exist; retain their outage semantics.

`request_bytes` calls top-level `requests.request` rather than a persistent `Session`. It buffers chunk lists then joins them, and FITS content is written afterward. The semaphore is process-local; increasing subprocess counts would not establish a global archive request limit.

**Fix:** ingest sector product manifests into a versioned local index; preserve selected product metadata and URIs through the queue; batch TIC metadata; periodically snapshot/index the confirmed catalog by TIC instead of issuing a TAP request for each target. Build a global TCE index from published sector files if its scope is sufficient, preserving explicit gaps. Use persistent HTTP pools, bounded asynchronous prefetch, shared in-flight download deduplication and a cross-worker request budget. Keep source hashes, catalog scope, availability, provider and freshness explicit. Never drop an entire known-planet host: it can contain additional planets.

Official support:

- MAST [QLP access](https://archive.stsci.edu/hlsp/qlp) supplies sector target lists and bulk scripts, and explicitly recommends local target-list cross-matching before MAST queries for very large lists.
- MAST [TESS bulk downloads](https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_ffi-tp-lc-dv.html) supplies mission light-curve/product scripts.
- [Astroquery cloud documentation](https://astroquery.readthedocs.io/en/latest/mast/mast_obsquery.html#cloud-data-access) documents public TESS/QLP/TESS-SPOC/TGLC datasets and cloud URI access. Test actual supported products and fallback behavior; no bandwidth or cost reduction is guaranteed on the current host.
- [Requests Session documentation](https://docs.python-requests.org/en/latest/user/advanced/#session-objects) documents connection pooling and TCP reuse.

### Product-version invalidation also affects scientific validity

The success ledger is keyed by TIC/sector, and successful searches are not automatically repeated. MAST's QLP page documents corrected v02 data for sectors 74–79 after an ephemeris bug. A manifest keyed only by star/sector misses later corrections. Queue a new immutable analysis when the selected product version/hash, scientific policy or intended search changes; keep earlier evidence attributable to its original inputs. Also note that the [TGLC archive page](https://archive.stsci.edu/hlsp/tglc) says sectors 12–55 are available through bulk scripts but not the Portal/API. Relying only on query enumeration would omit those data if TGLC is added.

## 5. Storage is a hard throughput ceiling, not only an operating cost

Current limits are 512 MiB disposable cache, 2 GiB total scientific evidence, 128 MiB per-job reservation, and a 2 GiB free-disk floor. Hitting the evidence cap pauses admission; evidence is never automatically removed. This is intentional protection, but cannot support an archive-scale survey without a new storage plan.

The 24-host baseline experiment occupied 177.8 MiB including cache. Do not extrapolate this directly to a per-star durable-evidence constant: cache, sample selection and follow-up vary. It nevertheless establishes that a 2 GiB total is a small pilot budget.

Each normal job also copies 16 Python wrapper files totaling 160,257 bytes into its evidence. That alone is about 149 GiB and 16 million files over one million jobs if the code is unchanged. Follow-up hard links for existing evidence already avoid some duplication; preserve this property. Use content-addressed source bundles once per code hash and compressed, lossless binary cadence stores once per input/derived-data hash. Export can materialize a self-contained ZIP with CSV and source on demand. Lazy figures avoid retaining PNGs nobody opens, while allowing faithful regeneration.

Preserve all existing observations/results. Any retention changes should be reviewed as an explicit scientific storage policy; compression/deduplication and archiving must not silently discard prior evidence.

## 6. Throughput architecture

A suggested order:

1. Versioned product/catalog manifest and indexed durable queue.
2. Bounded download/prefetch stage with cache and cross-process limits.
3. CPU search pool using shared read-only input stores and calibrated detection settings.
4. Cheap, reproducible screening; expensive LEO/source vetting in a separate candidate queue.
5. Separate multi-sector follow-up and joint-fit queue, with a defined budget so follow-ups cannot indefinitely starve new-target searches.
6. Figures/exports generated on demand or in a low-priority rendering pool.
7. Web service reads materialized state and submits controls; it does not own heavy computation.

Start with 2/4/8 CPU workers in a dedicated research worker service and measure effective throughput, memory, download latency and science equivalence. Persistent workers amortize Python/scientific-library imports; recycle workers after a bounded number of tasks and retain per-task limits/isolation. On the shared application host retain observation priority and strict resource budgets. A separate compute host/queue can scale independently without causing web or observation outages. Global Play/Pause must control queue admission and checkpoint/suspend workers coherently.

For new-sector monitoring, current `watch_new_data` permits one entry per minute globally: at most 1,440 checks/day, and fewer when the single scientific worker is busy. Ten thousand monitored entries cannot each be revisited daily. Manifest diffs should identify which stars acquired products once per sector release, then enqueue affected targets. Retry indexes by due time avoid repeated scans.

## 7. What the existing timing numbers do and do not imply

The committed baseline median is 21.02 s/host. The benchmark replaces `known_signals` with a synthetic empty catalog and calls `process.main` directly. It does not measure the production manager/ledger and real TOI/CTOI/confirmed/TCE lookups. Its runtime may include target inventory, downloads, fits, plotting and follow-up depending on cache and target. It is therefore not a measured live sustained rate.

Arithmetic illustrations only: at a sustained 21.02 seconds, 100,000 targets consume 24.3 single-worker days; one million consume 243.3 days. Ideal eight-way parallelism alone would reduce those to 3.0 and 30.4 days before contention, I/O, retries and service interruptions. Avoid promising those figures or multiplying speculative speedups. On representative frozen inputs measure pipeline stage timing and real end-to-end completed scientifically usable results/hour.

Instrument per job: queue wait, network requests/bytes/cache hits, catalog time, load/filter/detrend time, BLS time/grid count, vetting time, plots, follow-up, serialization, CPU/wall/RSS and durable bytes. Report p50/p95 plus throughput under 1/2/4/8 worker configurations, cold and warm cache, positive and realistic negative controls. Benchmark a frozen sample without leaking reference ephemerides into detection, and keep a held-out set for scientific regressions.

BLS itself uses a frequency grid growing quadratically with the total time span and min duration; a naive all-years concatenation increases cost sharply. Larger BLS chunks and throttled progress writes can help: progress currently creates/fsyncs a JSON file after every 512 trial periods. Astropy already defaults to its compiled fast method, so selecting `method='fast'` alone is not a novel speedup. The [official BLS API](https://docs.astropy.org/en/stable/api/astropy.timeseries.BoxLeastSquares.html) explains the frequency-grid and oversample cost. Evaluate numerical changes separately, with blind recovery and alias checks; do not trade away transit recovery for a headline benchmark.
