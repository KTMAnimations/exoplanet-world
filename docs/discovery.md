# Shared TESS survey

`/discover` offers public, opt-in browser computation above a private automated screening workspace. Anyone can choose **Contribute compute** without an account or installation. Results and shared-survey controls require an AAVSO-linked site session plus the shared Discover/LCO password unlock. It enumerates targets; users do not need to choose a TIC ID, sector or period search configuration. Observation reductions remain higher priority. It does not acquire telescope time, publish candidates, or submit TESS photometry to AAVSO. See [browser contribution execution and recovery](discovery-contribution.md).

## Scientific implementation

The survey discovers ordinary sectors (1–999) from MAST's published light-curve bulk-download index, newest first, then paginates SPOC, TESS-SPOC and QLP separately. Versioned product manifests preserve URIs and metadata through scheduling. Completion keys include product identity and science configuration, so corrected inputs remain eligible. The preferred available extraction is SPOC, then TESS-SPOC, then QLP; alternative extractions never count as independent observations. The sector inventory's URL, timestamp and content hash are saved. A full sweep restarts daily after completion; this does not mean the entire archive can be processed in a day.

The initial automated search expands to the latest eight available sectors plus requested seed coverage. Recency uses MAST observation end dates (`t_max`, falling back to `t_min`), because special sector identifiers such as 1751 are not chronological. Dated products take priority; undated products use sector order and are listed explicitly in the expansion metadata. Native and browser preparation share this selection, and explicitly requested reference products remain selected. Candidate investigations use the same date ordering for their initial two sectors.

The automated search preserves an independent reference search on the requested sectors and adds an expanded combined search over 0.5–15 days, including supported two-event periods beyond half the baseline. The expanded search uses five-minute weighted bins, period-dependent valid duration families from 0.5–12 hours and a phase-drift grid bounded at 600,000 trials and one million retained cadences. If all downloaded sectors exceed those limits, the supplemental search chooses the most sectors, then the most retained cadences, then the latest feasible contiguous coverage window. Selected and omitted sectors stay explicit; omitted coverage never counts as searched. Reference arrays, ranks and vetting policy remain separately attributable. Single events, an exhaustive long-period/TTV search, and new extraction of all full-frame images remain outside this pass.

- **Inputs:** actual MAST FITS light curves. TIC identity, sector, TDB time system and BJD reference are checked. QUALITY == 0 and finite positive flux are required. Native retained cadences, quality counts, flux column, source URI, SHA-256 and pipeline are preserved. Missing formal errors use measured cadence noise, recorded in metadata.
- **Detrending:** `lightkurve.LightCurve.flatten`, Savitzky–Golay polynomial order 2, a two-day window, split at sector boundaries and gaps over half a day. No symmetric sigma clipping removes negative dips. Identified transits are masked when re-estimating the trend; positive-outlier exclusions are recomputed against that corrected baseline. Unmeasurable depth and SNR remain null. This is an established implementation; the particular window and selection policy still require survey-specific injection/recovery testing.
- **Detection:** `astropy.timeseries.BoxLeastSquares`, objective `snr`, with local peak refinement. The original three-peak search is retained as a reference lane. The expanded lane adds up to three distinct signals, clustering duplicate event sequences and retaining alternative evidence. Credible companion windows are masked without erasing the candidate's own overlapping events; reference vetting still uses the original preceding-rank masks. An expanded-search failure preserves a successful reference result with an explicit failure state. Its score is not a planet probability or a calibrated false-alarm probability.
- **Flux vetting:** the installed `leo-vetter==1.2.0` implementation computes flux metrics, transit/trapezoid models, odd/even, secondary, event-consistency, gap, sinusoidal and other published tests. The package's default thresholds are recorded with every test result. Missing/nonfinite accessed metrics become `not_evaluated` rather than silently passing a NaN comparison. Stellar inputs come from TIC. When core properties are missing, LEO still runs `get_SES_MES`; its measured signal-strength thresholds apply, while stellar-dependent tests remain `not_evaluated`. This partial pass can flag a weak signal but cannot mark all flux checks clear. Limb darkening uses LEO's Claret tables, with solar metallicity when TIC lacks metallicity; this assumption is recorded.
- **Two-event monitoring:** `two-transit-monitoring-1` retains signals with exactly two observed and retained LEO events and post-filter MES at or above LEO's recorded threshold (6.2 by default). Only the `invalid_transits` count failure becomes `needs_data`; its original LEO verdict/description and three-event threshold stay in the evidence. Other failed checks still screen the signal out. Otherwise it stays unresolved in Monitoring and can receive normal bounded additional-sector checks; it is never awarded a clear flux pass. This is an application follow-up policy, motivated by [NASA's two-consistent-dip TESS candidate description](https://science.nasa.gov/universe/exoplanets/10-steps-to-confirm-a-planet-around-another-star/), not a changed LEO standard or planet confirmation. Saved qualifying rejections receive immutable child rechecks, preserving measurements and original reports; policy-only changes do not repeat BLS or photometry. The supplemental search can propose supported two-event periods beyond the original half-baseline bound. Event count describes crossings for one proposed orbit, not the number of planets in a system. Sequential masking can still leave interference from later-detected planets; secondary and uniqueness checks are not automatically waived.
- **Prior reports:** TOI, community candidates, confirmed planets, selected-sector DV XML, and versioned RAVEN, T16 and LEO publication tables. Identity requires compatible transit timing, duration, observed-window overlap, uncertainty and time-system provenance. A period/harmonic association with insufficient timing evidence remains ambiguous and does not suppress a possible companion. Absence of a match does not establish novelty; catalog outages and scope gaps stay explicit. Publication bytes and normalized snapshots are retained by hash and expanded in exports. Literature and complete multi-sector TCE checks are still needed.
- **Other observations:** unmatched signals and unresolved published TCE/TOI/CTOI detections are eligible when there is no measured flux concern. Confirmed planets, known planets and identified false positives are excluded. These catalog dispositions are exact values; “not a confirmed planet” in TCE metadata must never be mistaken for confirmation. Catalog matches stay attributed to the published report, not presented as new discoveries. The period/epoch/duration are saved before downloading up to two additional sectors. Astropy BLS `compute_stats` measures the original fixed predictions; coverage, depth/errors, corrected cadences, source hashes and remaining sectors are retained. This is a private audit record, not public preregistration. A missing dip at the old prediction is not a definitive rejection.
- **Combined timing:** a separate bounded joint fit combines the discovery data, the new sectors and retained earlier measurements, up to six distinct sectors. Original inputs and predictions remain immutable. New data and original training sectors take priority; remaining slots maximize sector separation. Excluded sectors and input hashes are recorded. Astropy BLS explores neighborhoods around the detected period, its half/double aliases and published catalog periods, at most 200,000 trial periods per signal. Grid spacing limits accumulated phase drift to roughly one tenth of the original duration. This is seeded refinement, not an exhaustive all-period or single-transit search. Credible companion signals are masked while preserving the fitted candidate’s overlapping events; available refined ephemerides remain separately recorded. This is not a simultaneous multiple-planet model. All plausible peaks share one Lightkurve baseline refit with their transits masked, so alias likelihood comparisons use the same data. SciPy `least_squares` fits Astropy `Trapezoid1D` with common period/epoch/shape and independent sector depths/offsets. Five midpoint subsamples approximate native integration (median cadence, at least the five-minute bin). Duration/shape bounds, all search windows, model parameters, Jacobian covariance and alternatives are saved. Formal errors are scaled up when reduced chi-square exceeds one; timing propagation includes epoch-period covariance. Boundary/singular fits withhold formal timing errors. These errors are conditional on an alias, independent flux errors and the model; correlated noise and transit timing variations are not included. Two sectors with formal depth SNR ≥3 and at least three covered events are required before displaying a refined period. Alternatives within Δχ²≤9 keep the result ambiguous. These are explicit screening heuristics, not calibrated confidence levels. Combined timing never automatically promotes a candidate or confirms a planet.
- **New data:** while enabled, check unresolved stars at most daily using cached sector manifests and bounded batches, independently of the archive sweep. Newly available sectors queue follow-up before the next new star, with unresolved published detections prioritized among ready follow-ups. Each job has its own result, prediction, retained lossless cadence arrays, software versions and exact wrapper source; it links to the original. Only successfully measured sectors count as examined. Unfinished downloads retry after a day, and restart reconciliation recovers both scheduling/history write gaps. Combined-fit or figure failures preserve the completed individual measurements. New fits run on initial follow-up and future follow-up jobs; historical results are not silently rewritten.

Promising results receive a separately scheduled source stage: retained TESScut pixels, local difference images, event-bootstrap centroid covariance, shifted-phase controls, Gaia DR3 neighbors with proper motion, nearby published ephemerides, and sector-consistency diagnostics. A DR2 identifier is not equated with a DR3 identifier. Results remain unresolved when localization or source completeness is inadequate; these heuristics are not population-calibrated probabilities. Exposure-integrated `batman` physical fits retain their assumptions and conditional covariance. The optional pinned TRICERATOPS adapter requires target-specific reviewed background/contrast inputs and source completeness, runs repeated seeded Monte Carlo calculations, and retains all scenario tables. Missing prerequisites are recorded rather than filled with invented priors. There is no automatic planet-confirmed state. Survey-calibrated reliability and a publishable validation analysis still require scientific evidence and review.

## Recovery of incomplete checks

ExoFOP TOI/CTOI downloads share a six-hour successful cache and a one-hour outage backoff across processes. When ExoFOP is unavailable, TOIs fall back to NASA Exoplanet Archive’s official `toi` table, whose upstream refresh is approximately weekly. This mirror does not supply complete CTOI coverage. Retained stale/previous positive matches remain evidence of prior reports; stale or unavailable checks never establish absence and never qualify a signal for the automatic shortlist. Schema errors and empty/HTML responses remain failures. Provider, scope and check times are recorded.

Missing stellar inputs no longer skip photometry-only LEO tests. The wrapper calls LEO’s unchanged SES/MES, linear/trapezoid/half-trapezoid fits, SWEET, box/trapezoid odd-even checks, individual-event metrics and modshift. Physical transit fits, stellar-dependent thresholds and the planetary-secondary exemption remain unevaluated. The remaining-transit count can conservatively fail before the unavailable model chi-square cut, but cannot pass that complete test. No mass, density or limb darkening is invented to fill a missing catalog value.

While the survey is enabled, at most one saved recheck is admitted per minute under the existing queue, observation-priority, CPU and storage limits. Unfinished flux checks have priority. Failed catalog checks retry daily; missing stellar metadata is revisited weekly when catalogs are available. Newly processed results wait a day before retrying. Historical incomplete checks receive an initial recovery pass. Each recheck is a new immutable child with the original ranked periods and retained photometry; it does not repeat BLS or download the light curves again. Flux checks rerun only when the partial-vetting version or stellar inputs change. The ledger points to updated checks, private assessments remain attached to the original search, and original evidence stays accessible. Recheck source, the basis result/hash and any original search source are included in exports. Follow-up eligibility uses the latest checks while predictions remain attributable to the original search.

## Scientific figures and audit

The custom SVG chart renderer has been removed. Native package-generated PNGs are served privately:

- Lightkurve `LightCurve.scatter` for corrected/detrended brightness;
- Lightkurve `BoxLeastSquaresPeriodogram.plot` for the peak-preserving display periodogram;
- Lightkurve `FoldedLightCurve.scatter`, `bin`, and `errorbar` for aligned transits;
- Lightkurve per-sector `FoldedLightCurve.bin / errorbar` for combined timing evidence;
- LEO-Vetter `plot_summary` for its diagnostic report and model plots.

Plots are rendered on demand in an immutable child job, using saved numerical metrics without rerunning vetting. Generated plots open at full size and are included in the evidence ZIP. Cadences are stored as lossless float64 NPZ with schema and hash sidecars; CSVs are generated at native precision for export. Exports also include reference/expanded lane inputs, held-out measurements, settings, input hashes, package versions, per-test metrics and thresholds, private notes, retained catalog and source evidence, and verified shared wrapper-source bundles. `python replot.py` regenerates plots and flux metrics offline after installing the recorded package versions. `python replot_combined.py` repeats combined fits and figures using retained inputs and recorded follow-up code. `python replot_source.py` recomputes local source diagnostics from hash-verified retained pixels and the saved Gaia query without archive requests. Full detection can be rerun from hashed archive FITS inputs. Earlier searches remain readable/exportable and are not relabelled as having used newer methods.

The paginated audit ledger retains every screening outcome. The Candidates tab contains unmatched signals with clear flux tests and completed catalog checks, plus signals explicitly kept by the user. Monitoring shows unresolved signals awaiting further checks or observations; candidates can appear in both tabs. History retains every search, including catalog matches and screened-out signals. The Needs checks badge includes unresolved published detections and unfinished flux/catalog checks; Screened out contains failed flux checks or user exclusions; Catalog matches contains resolved/ineligible catalog matches or user-marked reports. Group counts cover all pages. Manual assessments override grouping without changing the recorded automated evidence; restoring automatic screening reverses the override. Older ledgers read catalog status from their original result files without rewriting scientific measurements. None of these groups establishes a planet or novelty. No results or existing observations are auto-deleted.

The activity panel distinguishes processing stages, waiting for observation priority, queuing behind other searches, saving a completed result, archive retry and an idle/paused survey. Pressing Pause suspends the shared server process; the activity panel distinguishes this from observation priority and reports a brief pausing state before suspension. Stage percentages describe that star, not progress through the entire archive. Personal assessments are optional and separate from automatic result storage.

## Access and resource controls

Paired native helpers on macOS and Linux can contribute initial searches through
**Discover → Your computers**. The shared server assigns targets, accepts verified
evidence, and schedules all follow-up stages. Device pause finishes the current
search; shared survey pause suspends local computation at the next heartbeat.
Assignments survive server restarts, expire after disconnected helpers stop
checking in, and reject superseded uploads. See [local discovery setup and
recovery](local-execution.md#shared-discovery-searches).

Run `node scripts/discovery-password.mjs` with the password on stdin. Store its salted hash privately as `EXOPLANET_WORLD_DISCOVERY_PASSWORD_HASH`; never commit the password/hash. `EXOPLANET_WORLD_SESSION_SECRET` must contain at least 32 characters. Discover and LCO use the same HttpOnly, SameSite=Strict signed unlock cookie, bound to the account, login session, hash and secret for 12 hours. Eight attempts/account/15 minutes are persisted. State-changing requests require same origin. Every web proxy and figure/export request requires authentication/unlock; all worker routes additionally require the worker bearer token and owner UUID scope.

A persistent low-priority process pool runs two workers by default, configurable from one to eight with `EXOPLANET_WORLD_DISCOVERY_WORKERS`. BLAS/OpenMP remain single-threaded per worker. Interpreters recycle after 16 jobs or the configured RSS ceiling. Search, follow-up, source, recheck and render queues are scheduled fairly with durable leases and an outbox. Observation/import/reference-aid work has priority. Default limits remain 20 minutes active wall time and 15 minutes CPU per job, with a 3 GiB Linux address-space ceiling per worker. CPU limits account for the persistent interpreter's previous usage. Play/Pause suspends all shared running work; manual cancellation retains completed evidence. The server switch persists across browser and worker restarts. Browser visibility and old heartbeat files cannot override it. Linux workers receive a parent-death signal, and only one supervisor may own the runtime.

Each account has at most one active manual search in addition to shared work; the global queue limit is the greater of 12 or four times the worker count, with 12 explicit manual requests/hour and 200 saved manual searches. Internal stage jobs bypass only manual count/rate limits. Disposable downloads remain bounded to 512 MiB. The enhanced-search result cache is separately bounded by `EXOPLANET_WORLD_DISCOVERY_SEARCH_CACHE_BYTES` (512 MiB by default); exact array, catalog, configuration and software hashes are required for reuse, and the reference search still runs. Eviction removes cache copies only. Default evidence admission reserves 512 MiB/job against a 2 GiB total discovery budget, counting hard-linked files once; these budgets are configurable. A 2 GiB free-disk floor is checked before admission and while processing. A running process suspends under disk pressure and resumes when capacity returns. Individual subprocess output files are capped at 128 MiB. Queued capacity blocks retry after five minutes, or immediately when indexed evidence and reservations show available capacity, without losing pending work. All retained evidence, metadata and private assessments count toward the budget. Only disposable cache is evicted; scientific evidence and observation data are never automatically deleted. These are admission/polling guards, not a filesystem quota. Archive-scale operation needs deliberately provisioned storage and compute.

All accounts use one archive cursor, queue and completed star/sector ledger. Results and the automatic shortlist are shared with authenticated, unlocked accounts. Optional assessment overrides and notes are stored separately per account (shared between the original search and its follow-ups), overlaid on list/detail/export responses, and never written into shared scientific evidence. One account cannot cancel or delete shared evidence. Any unlocked account can pause or resume the shared survey. Queue admission is still bounded, and transient failures remain eligible for the next daily retry.

Shared state, entries and jobs live under `EXOPLANET_WORLD_WORK_ROOT/discovery/shared/`. The server switch is saved in `shared/survey.json`; optional private assessments live under `discovery/surveys/<owner>/`; private manual/historical jobs remain under `discovery/jobs/<owner>/<job>/`. Completed legacy automatic searches with matching configuration are reused as sanitized scientific snapshots (hard links to immutable evidence), without publishing the original job file or private notes. Existing notes are preserved in the originating account’s assessment file. Pending legacy automated jobs are retired at restart in favor of the shared queue; completed evidence remains. Original scientific files and manual jobs are retained. No observation database/schema change is required. Product revisions and declared science versions have distinct completion identities; original evidence remains authoritative. Completed combined coverage suppresses a later request only when its exact products and required reference sectors are covered by one completed analysis.

## Indexed scheduling and configuration

A rebuildable SQLite WAL ledger under the discovery runtime indexes jobs, product versions, leases, candidate groups, private review overlays, storage and deferred stage requests. Authoritative scientific JSON/files are retained. Startup reconciliation repairs interrupted writes; steady-state status uses persisted per-viewer counts and cursor/page queries rather than walking history. New completions update indexes incrementally. Periodic storage reconciliation accounts for external changes. There is no production PostgreSQL migration.

Persistent thread-local HTTP sessions, cross-process request slots and keyed download/catalog locks bound network concurrency and deduplicate in-flight requests. Supported SPOC public-cloud URIs have a validated fixed origin with MAST fallback. Product versions have separate cache identities. Stellar metadata is batched and cached; publication tables have a TIC-indexed snapshot. Stored enhanced-search results are reusable only for matching arrays, scientific configuration, catalogs, software and source hashes; seed-sector reference evidence remains independent.

The environment template lists worker count, request slots, recycling and CPU/wall/memory/file/evidence budgets. Keep the default worker count until throughput, memory and observation latency have been measured on the intended host. Increasing workers does not expand evidence storage automatically. No production resources are changed by these local implementation tests.

`DISCOVERY_NOVELTY_MANIFEST` optionally points to a schema-1 JSON manifest of additional SHA-pinned publication tables; built-in RAVEN/T16/LEO tables do not need it. `DISCOVERY_TRICERATOPS_CONFIG` points to explicit per-target scientific configuration; see [validation setup and evidence requirements](discovery-validation.md). Install `services/worker/requirements-validation.txt` in a separate optional science environment. A target-specific verified TRILEGAL simulation, appropriate sky coverage, aperture provenance, source-completeness review and declared prior mode are required; contrast curves must be retained and hashed when supplied. The adapter records concrete missing requirements and never interprets a missing engine or background model as a pass.

## Verification and references

The [archived implementation and paired benchmark report](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-implementation-2026-10-22/README.md) records the measured implementation, worker scaling, known-reference regression, injection/control experiments and unresolved scientific validation gates. The measurements below retain their original experimental scope. The [research archive index](reports/README.md) links the frozen supporting evidence.

### Local catalog-blinded recovery

`scripts/benchmark-discovery.py` runs the actual worker locally on public MAST
FITS, withholding catalog matches and supplying no expected planet ephemeris to
the search process. TIC stellar properties remain available. Each isolated child
uses the normal quality filtering, Lightkurve detrending, broad BLS search,
LEO-Vetter thresholds, grouping and automatic follow-up. NASA's confirmed-planet
ephemerides are used only afterward for grading. The test's simulated empty
catalog is explicitly marked `LOCAL BLIND TEST ONLY`; it is not a successful
real-world novelty check. No jobs or results are published to the site.

With worker dependencies installed:

```sh
python scripts/benchmark-discovery.py --output /tmp/discovery-blind-test
```

The default includes one seeded shuffled control per star. It saves inputs,
hashes, package figures, scientific source snapshots, a NASA truth snapshot and
`report.json`. `--summarize` regrades retained outputs without repeating the
search. Exact recovery requires period agreement within 0.1% and epoch agreement
within one published transit duration. Half/double-period aliases are separate.

The 2026-10-22 UTC pilot used five planets around three stars, selected before
looking at results. These baseline runs used the original three-event screening policy:

| Planet | Sector | Blind detection | Automatic screening |
| --- | --- | --- | --- |
| WASP-46 b | 1 | 1.430444 d; reference 1.430368 d | Shortlisted |
| pi Men c | 1 | 6.267772 d; reference 6.267840 d | Shortlisted; 267 ppm depth |
| TOI-270 b | 3 | 3.361718 d; reference 3.359920 d | Screened out: transit model fit failed |
| TOI-270 c | 3 | 5.661904 d; reference 5.660510 d | Screened out: two valid events, local uniqueness and secondary flags |
| TOI-270 d | 3 | Half-period alias, 5.689696 d | Its true 11.381940 d period exceeds this sector's 10.132796 d search limit; two events |

All three shuffled controls were screened out (seven trial peaks). With the
reference catalog restored afterward, recovered signals move to Catalog matches.
WASP-46 b and pi Men c also completed automatic additional-sector checks and
joint fits. The initial WASP-46 period drifted enough over the long baseline to
miss the later transits at fixed predicted times; the joint fit recovered
1.430372606 d with transit support in all three sectors. The pi Men joint fit
recovered 6.267824243 d. Measurement completion alone must not be described as
independent confirmation.

Two additional TOI-270 sectors were examined diagnostically after the initial
results, and are kept separate from the original sample. Sector 4 shortlisted c,
detected d but rejected its two events, and missed b among the three trial peaks.
Sector 5 recovered all three periods: b retained incomplete asymmetry checks, c
failed the secondary test, and d again failed the event-count threshold. These
show actual false negatives/unfinished vetting on confirmed planets. They do not
justify simply disabling the tests; multi-planet interference, fit failures and
sparse-event follow-up need evaluation on a larger independent sample.

After introducing two-event monitoring, a new catalog-blinded sector 4 run kept
TOI-270 d (11.380919 d) in Monitoring instead of screening it out solely for two
events. It automatically measured sectors 97 and 98; the combined fit found nine
covered events across three sectors. TOI-270 c still passed flux checks, and the
third trial peak still failed other checks. Applying the policy to the original
shuffled controls kept all seven trial peaks screened out. This targeted re-test
demonstrates routing and follow-up, not survey-wide reliability or independent
planet validation. Original pilot evidence is retained alongside the new check.

The compact evidence is in the [archived blind benchmark measurements](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/discovery-blind-benchmark.json).
This is a selected recovery pilot, not measured survey completeness or reliability.
Shuffling removes time correlation, so these controls do not estimate the false
positive rate on real variable stars, eclipsing binaries or instrumental trends.
Sky-wide enumeration, catalog-service availability and pixel/source validation
are outside this test.

### Catalog-scale local experiments

`scripts/benchmark-discovery-corpus.py` snapshots NASA's transiting confirmed
planets with TIC identifiers and the TOI table, then groups references by host.
The 2026-10-22 snapshot contains 4,812 confirmed-table rows and 8,151 TOI rows,
covering 10,109 distinct hosts after combining the tables. This is a reference
inventory; it does not imply every host has a supported or detectable TESS signal.
TOI CP/KP labels are positive references, FP/FA are negative references, and PC/APC
remain unknown. The snapshot retains the catalog source of every label. Confirmed
depths in percent and TOI depths in ppm are explicitly normalized. Same-host,
same-period catalog aliases are deduplicated; half-period aliases remain distinct.
An unmatched CP/KP ephemeris on a host already represented in the confirmed table
is an unresolved catalog identity, not an additional confirmed planet for scoring.

The default pilot preselects two hosts per partition and stratum: long-period,
shallow, multiple-planet and other confirmed systems, false positives and false
alarms. Host-hash partitions keep every planet/sector of a host together; the
earlier hand-selected pilot cannot enter validation. Selection precedes detection
and uses TESS-listed hosts with an in-range reference. MAST then chooses the
earliest sector from the preferred available pipeline, independently of the
expected transit times. Missing products and failed cases remain in the report.
Children receive TIC, sector and search configuration, with reference labels and
ephemerides withheld. Each experiment freezes the discovery source and runs the
normal filtering, search, LEO vetting, package plots and other-sector follow-up.

```sh
python scripts/benchmark-discovery-corpus.py prepare --output /tmp/tess-corpus
python scripts/benchmark-discovery-corpus.py run \
  --corpus /tmp/tess-corpus/corpus.json --output /tmp/tess-baseline --workers 2
python scripts/benchmark-discovery-corpus.py run \
  --corpus /tmp/tess-corpus/corpus.json --output /tmp/tess-short-window \
  --workers 2 --trend-days 0.5
python scripts/benchmark-discovery-corpus.py compare \
  --baseline /tmp/tess-baseline --experiment /tmp/tess-short-window \
  --output /tmp/tess-comparison.json
```

`--all` plans all labeled hosts; `--include-candidates` adds exploratory candidate
hosts without treating them as confirmed planets. Default admission limits are
32 new cases or 30 minutes per invocation, one child (at most two), a 20-minute
timeout per child, 2 GiB local evidence/cache and a 5 GiB free-disk floor. Running
children finish after admission stops. The normal disposable cache stays bounded
to 512 MiB; scientific evidence is never pruned. `--resume` continues the same
experiment/configuration after interruption, retaining partial attempts; changed
code or selection requires a new experiment. No production queue is involved.

Reports separate detection, vetting disposition, period aliases and final joint
fits. The strict initial recovery criterion remains period agreement within 0.1%
and epoch agreement within one published duration. In-range references with at
least two covered events (two retained cadences per event) have a separate
denominator; this is not a signal-to-noise completeness cut. Stale ephemerides,
timing variations and marginal single-sector period precision can fail strict
matching, so period errors and timing offsets remain visible. The comparison
checks identical FITS hashes and scores both arms identically. An ambiguous joint
fit never counts as a resolved recovery. FP/FA labels apply only to the matching
signal; a different unlabelled peak on that star is not automatically a false
positive. Catalog-blinded false positives passing flux checks demonstrate the
remaining need for source/pixel validation; live catalog matching is separate.

These experiments test settings without changing production defaults. A shorter
trend window can suppress variability but can also attenuate transits; compare
both recoveries and negative controls before adopting it. The [Lightkurve
preprocessing tutorial](https://lightkurve.github.io/lightkurve/tutorials/3-science-examples/exoplanets-machine-learning-preprocessing.html)
explains transit masking during detrending. Catalog-selected benchmarks do not
replace injected-transit recovery across the actual survey's noise population.

The first comparison completed 48 searches on 24 preselected hosts (16 confirmed
hosts, four FP and four FA hosts), with identical discovery FITS hashes in both
arms. Only the Lightkurve trend window changed, from two days to half a day.

| Strict initial detection | Two-day window | Half-day window |
| --- | --- | --- |
| Development, in-range and covered confirmed references | 2/9 | 4/9 |
| Validation, in-range and covered confirmed references | 6/8 | 5/8 |
| Labelled FP/FA signals entering the shortlist with catalogs hidden | 3 | 3 |

Recovery means period **and** epoch agreement, before vetting disposition; it is
not the number of validated planets. Three distinct negative controls passed
flux vetting (TOI-1276.01, TOI-1971.01 and TOI-506.01). The half-day window also
moved TOI-5646 b from shortlist to screened out. The two-day production default
was retained. The validation denominator excludes a conflicting TOI-1408.02
reference whose catalog period disagrees with the canonical confirmed-host
references; the initial unreviewed denominator of nine counted it separately.
No searches or raw catalog snapshots were rewritten for that correction.

Baseline median elapsed time was 21.0 seconds/host and total local storage was
178 MiB for 24 hosts, including the disposable cache. This suggests hours to
days of work and tens of GiB of retained evidence for thousands of hosts, not a
guaranteed runtime/storage forecast. Newer sectors, archive availability and
additional-sector follow-up can differ substantially. Detailed references,
outcomes, package versions and source/input hashes are retained in
[archived corpus benchmark measurements](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/discovery-corpus-benchmark.json).

Frontend checks: `npm run lint`, `npm test`, `npm run build`. Worker checks include `test_discovery.py`, `test_discovery_survey.py`, `test_discovery_shared.py`, `test_discovery_background.py` and `test_discovery_joint.py`: injection recovery, odd/even flags, noise, FITS provenance, queue restart/cancellation, automatic enumeration, extractor deduplication, pause races, storage pauses, archive retries, held-out fixed-ephemeris measurement, synthetic joint timing recovery across a 351-day gap, covariance propagation, sparse-transit alias ambiguity, noise rejection, bounded input reuse, legacy published-detection migration, daily data watch, missing-metric handling and owner-scoped image/survey routes. Live integration enumerated the latest published SPOC sector and recovered known WASP-46 b (TIC 231663901, sector 1) at approximately 1.43044 days with LEO flux tests clear. This is an integration check, not a completeness/reliability calibration.

Primary references: [MAST TESS](https://archive.stsci.edu/missions-and-data/tess), [sector inventory](https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_ffi-tp-lc-dv.html), [Astropy BLS](https://docs.astropy.org/en/stable/timeseries/bls.html), [Astropy trapezoid model](https://docs.astropy.org/en/stable/api/astropy.modeling.functional_models.Trapezoid1D.html), [SciPy least squares](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.least_squares.html), [Lightkurve transit tutorial](https://lightkurve.github.io/lightkurve/tutorials/3-science-examples/exoplanets-identifying-transiting-planet-signals.html), [Lightkurve flatten](https://lightkurve.github.io/lightkurve/reference/api/lightkurve.LightCurve.flatten.html), [LEO-Vetter paper](https://arxiv.org/abs/2509.10619), [LEO-Vetter code/default thresholds](https://github.com/mkunimoto/LEO-Vetter), [TRICERATOPS paper](https://arxiv.org/abs/2002.00691), [ExoFOP](https://exofop.ipac.caltech.edu/tess/).

Production browser audit (2026-10-20): automatically selected two stars, paused/resumed scheduling, opened completed results, used browser Back, rendered native Lightkurve and LEO reports, saved/restored reviewer assessments, and downloaded/hash-checked the evidence. Local failure fixtures exercised HTTP 503 recovery, image retry and missing-job handling. The audit exposed skipped weak-signal checks on missing stellar inputs and stale baseline exclusions after masked detrending. A re-search of the downloaded TIC 37307440 data recovered two primary events and approximately 30.1% mean depth; the previous wrapper had substituted zero for a missing baseline. Historical measurements remain unchanged and attributable to their original source version. These tests verify operation, not survey completeness or planet validity.


## Investigations

`/investigations` uses the same account-bound private-workspace password cookie
as Discover and LCO. The Next proxy and worker authentication protect list,
detail, figures, retries and exports. The tab reuses the workspace navigation,
scientific figure viewer and progress styling. Its Play/Pause controls the same
server survey switch. The site never labels a result a confirmed planet.

Completed searches with clear LEO flux checks, completed catalog checks and an
unmatched or unresolved candidate automatically enter Investigations. Discovery
also provides an Investigate button. A deterministic parent-search/TIC/rank key
makes repeated clicks and follow-up/recheck transfers idempotent. Different
search lineages are retained separately rather than merging uncertain periods
or harmonic aliases. Shared evidence remains shared; private legacy evidence and
account attribution remain account-scoped. A request timestamp records a
contribution, not a discovery claim or automatic authorship.

The existing low-priority manager executes one investigation at a time within
its memory, time and disk budgets, yielding to observation work. Original
searches are immutable. New evidence creates a new attempt; completed reports
remain downloadable. A transient failure retries up to three attempts with an
hour between attempts. Successful source checks are reused on catalog-only
retries. Server restarts resume checkpoints. No observations or scientific
results are deleted to make room.

The investigation refreshes catalog matches, reuses saved additional-sector
measurements and runs LEO-Vetter 1.2.0 pixel source checks with transit-diffImage
revision `2b13199132ce67f437b8cd9bb4eb128bd78e0d81`. Up to two discovery sectors
use the package's expected 21-by-21 pixel cutouts and unchanged PRF offset rule
(15 arcseconds). Downloads and compressed retained inputs are bounded; missing
TESS timing corrections, nonfinite centroids or unavailable inputs cannot pass.
A passing offset test does not rule out unresolved blends. There is no
survey-calibrated source probability or completeness claim.

Plots come from LEO-Vetter `plot_diffimages`; its unused second subplot row is
removed for a single sector. Export includes the original photometry, package
plots, source/check reports, cutouts and PRF input hashes, image arrays and star
catalogue used by the package, software versions, wrapper source, and account-only
request attribution. `replot_source.py` regenerates the source plot offline.

**RAVEN inference is not enabled.** Its released models require a separate
Python 3.12/NumPy 2 runtime, while the production observation worker uses Python
3.11/NumPy 1.26. Investigations record applicability (0.5–16 days, depth above
300 ppm, TESS-SPOC FFI data through sector 55) and export a typed validation
handoff. Neither a compatible input nor a passing centroid test is treated as
statistical validation. Ready for review means the available catalog, flux and
source checks support human investigation; literature review and planet
validation remain. Incomplete checks or concerns show Needs follow-up. A fresh
catalog identification as confirmed/false-positive shows Previously reported.

Local verification used real archived benchmark inputs: TIC 381714186 sector 23
had a best-quality source offset of 7.09 arcseconds; TIC 274138511 sector 7, a
catalogued false-positive example that passed blinded flux vetting, had an offset
of 22.67 arcseconds and was flagged. These two examples verify integration, not
completeness or reliability. API tests cover authentication, account isolation,
idempotency, automatic selection, retries, immutable evidence and exports.
Desktop/mobile browser checks cover unlocking, navigation, shared pause/play,
figure tabs and relocking using isolated API fixtures and actual package figures.

Investigation retries display their cause and local retry time; an explicit retry
can release the one-hour backoff without duplicating an active job. Waiting for
observations, another search or storage is shown separately. Private investigation
jobs retain their identity across worker restarts.
Remove hides an investigation only for that account, including queued or running
items; shared jobs and evidence remain intact. Undo, Restore on its direct link,
or Investigate from Discovery restores it without duplicating work. Automatic
promotion and worker restarts do not restore removed items.

Recent-sector cutouts allow 192 MiB transport and 48 MiB losslessly compressed
FITS per sector, within the existing 128 MiB job evidence budget and the
subprocess's 64 MiB single-file limit. Temporary
package pickles retain the images and catalogue used by LEO without duplicating
the raw cadence cube. When the package's bundled orbit kernel lacks coverage,
the wrapper loads [TESS definitive orbit kernels](https://archive.stsci.edu/missions/tess/models/)
(up to 12 MiB). Every cadence must have valid coverage and pass the package's
unchanged timing correction; predicted kernels and extrapolation are excluded.
Exports retain kernel URLs, hashes and coverage with the inputs. An integration
check of TIC 140284353, sector 107, completed in 45 seconds with 51.2 MiB retained
and a 2.59-arcsecond source offset. This verifies input handling and the source
check, not planet validity or survey reliability.

## Reproducible seeded coverage evaluation

`scripts/run-discovery-seeded-coverage.py` follows saved blind proposals through
all available independent prepared extractions. It preserves the original search
results, groups equivalent seeds on the discovery timestamps, and applies the
same local period search and native-cadence flux checks to every target. The
runner accepts a JSON object with `cases`; each case contains only `tic`,
`partition`, `manifest` (expanded prepared photons), `seed_manifest`, and
`seed_results` (completed `run-discovery-pipeline.py` artifacts). Scoring labels
and catalogue ephemerides stay in a separate evaluation file.

```sh
python scripts/run-discovery-seeded-coverage.py freeze \
  --manifest /path/to/blind-cohort.json --output /path/to/new-run \
  --workers 4 --chunk-size 4 --chunk-seconds 240
python scripts/run-discovery-seeded-coverage.py run --output /path/to/new-run
```

Run both commands in the pinned scientific environment. The frozen protocol
records input, source, dependency and method hashes. Repeating `run` verifies
and reuses completed seed checkpoints; it retries incomplete work. Each
checkpoint and its checksum are published in one atomic file. Chunk timeouts
leave partial results and unvisited seeds explicit. A terminal coordinator is
not proof that every scientific check completed. Host-level coverage records
also retain targets with no additional prepared extraction.

After the original coordinator is terminal, a separate execution amendment can
give every unfinished chunk more time without changing its scientific source:

```sh
python scripts/retry-discovery-seeded-coverage.py \
  --run /path/to/new-run --attempt /path/to/new-run/recoveries/attempt-1 \
  --chunk-seconds 1200 --workers 4
```

Use the same pinned Python environment. Recovery refuses a live run and cannot
increase its concurrency. It invokes the original frozen worker, skips complete
seeds, archives partial checkpoints before recalculating them, and preserves the
first-pass protocol and execution records. Each attempt needs a new directory.
Chunks with only completed seeds and recorded scientific errors are not rerun;
more wall time does not change a fixed scientific limit. Errors remain unresolved.
Report its amendment and remaining unresolved work alongside the original
timeouts. A seed-complete receipt still does not establish complete input
coverage or independent accuracy.

When a short reference campaign and years of additional data exceed the period
grid's trial-count cap, extra wall time alone cannot finish the search. The
current cap is 200,000 trials; grid spacing, duration templates and vetting
thresholds are unchanged. To recover an older frozen run, freeze a separate run
with the exact same blind manifest and a committed source whose only scientific
change is the larger `MAX_TRIALS` integer. Keep task grouping unchanged, do not
increase concurrency, and allow adequate time per chunk. After the parent is
terminal:

```sh
python scripts/adopt-discovery-seeded-budget.py \
  --parent /path/to/old-run --output /path/to/new-frozen-run
python /path/to/new-frozen-source/scripts/run-discovery-seeded-coverage.py run \
  --output /path/to/new-frozen-run
```

Adoption verifies both frozen sources and environments, exact inputs and seed
identities, and that only the budget assignment changed. It copies every
completed seed byte for byte and records unresolved seeds for fresh execution.
It rejects active runs, changed search rules, incomplete parent task coverage,
and destinations that already contain results. The original run stays intact.
Report the adoption receipt with the new result; increasing a compute cap is
not evidence of improved recovery until the additional searches finish.

Weak-check early exits calculate the same native MES and published threshold;
remaining diagnostics are explicitly unevaluated. Stronger proposals receive
the complete native checks. A retained review alert is neither a validated
planet nor a calibrated probability. Evaluate the fixed method uniformly and
on untouched hosts before reporting general accuracy.

Reference acquisition can run before freezing search options:

```sh
python scripts/prepare-discovery-reference.py \
  --input-plan /path/to/blind-input-plan.json --tic 123456789 \
  --source /path/to/pinned-source --output /path/to/reference \
  --minimum-free-gib 4
```

The input plan contains `cases` with `tic`, `partition`, `products`, `star`,
and `expected_input_hashes` (source URI to FITS checksum). Optional
`input_record_source` and `input_record_sha256` document acquisition provenance.
Do not put labels, catalogue transit timings, or earlier predictions in cases.
The command verifies supplied FITS checksums and native target/sector identity,
then writes `input-curves.npz`, `input-curves.json` and integrity receipts. It
does not search for transits or assign classifications. Missing reference
observations remain errors; there is no replacement target. When no product was
supplied, the existing archive recency rule chooses one public reference.
The choice persists across retries, and completed photons are reused only after
their hashes and normalization source are verified. Only this command's own
download cache is removed. Acquire in bounded batches under the overall storage
budget; the free-space reserve applies before each download.

Completed seeded follow-ups can be exported to the same native RAVEN interface:

```sh
python scripts/export-discovery-seeded-raven.py \
  --run /path/to/frozen-seeded-run --case 123456789-TESS-SPOC \
  --fits-dir /path/to/exact-source-fits --output /path/to/new-export
```

This exports every measured alternative from complete seed checkpoints. Flux
verdicts and catalogue matches never select classifier inputs. Running, failed
and unvisited seeds stay in the export ledger; an export snapshot is not proof
of completed evaluation. Use a new output directory for a later snapshot.
The native runner consumes the resulting schema-1 manifests and performs its
own released processing on the exact original FITS files, verified by checksum.
Its flux is distinct from the search's detrending. Scores remain attached to
the precise exported ephemeris, source campaign and seed-checkpoint identity.

The existing source restrictions remain explicit: TESS-SPOC sectors 1–55,
followed by the native parameter and fitted-feature domain checks. Other
extractions, later sectors, missing FITS files and unsupported parameters stay
in the plan; none becomes a negative classification. The adapter never removes
sectors, fabricates centroid data, or substitutes an earlier score from the same
target. An unsupported full campaign remains unsupported as a full campaign.

Join native results back to a seeded export with:

```sh
python scripts/discovery_seeded_assessments.py \
  --ledger /path/to/frozen-native-ledger.json --output /path/to/new-assessment-snapshot.json
```

The ledger declares `run`, `export`, `release_source`, `release_receipts`, the
native environment's `expected_packages`, and a `native` list whose entries
contain exported `group`, native `manifest`, and native `results` paths. Freeze
these processing choices before evaluating a benchmark. The join verifies
the native runner, release assets, numerical environment, exact source FITS,
and every candidate's period, epoch, duration and depth. It reads only closed
native output under the writer's lock. A terminal failed batch can still supply
its verified completed candidates; incomplete candidates remain incomplete.
Duplicate assessments for one hypothesis are rejected instead of choosing a
favorable score. New completed seeds cannot rewrite an earlier export snapshot.

The result retains both the original pending-model decision and the combined
decision under the seeded run's frozen review policy. It contains no reference
labels, and neither low scores nor unsupported assessments delete detections.
Keep this combined endpoint separate from the original flux-only comparison;
it does not turn a review priority into independent accuracy or planet validation.
