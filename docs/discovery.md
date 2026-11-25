# Shared TESS survey

`/discover` presents one pipeline: automatic search, candidate review, and saved results. Optional browser computation is available through the compact **Contribute** control in the page header. Anyone can choose **Contribute compute** without an account or installation. Results and shared-survey controls require an AAVSO-linked site session plus the shared Discover password unlock. It enumerates targets; users do not need to choose a TIC ID, sector or period search configuration. Observation reductions remain higher priority. It does not acquire telescope time, publish candidates, or submit TESS photometry to AAVSO. See [browser contribution execution and recovery](discovery-contribution.md).

## User workflow

1. **Search & checks:** start discovery once. The shared server chooses targets and runs search, catalog screening and follow-up checks in the background. Eligible signals enter source checks and report generation automatically, without waiting for a review decision. Pause/resume affects everyone using the shared search. Current-star progress and actionable waits stay visible.
2. **Review:** **Review next** opens one queue interleaving repeating survey signals with [dips](hunt.md) in known systems and binary stars. Decisions save before advancing across search methods. **Keep** records the review and attaches the signal’s report, reusing an existing automatic report. Back reopens earlier evidence and its saved decision; Undo restores it. The address keeps the current review so reload can resume it. The queue excludes this account's existing decisions and incomplete checks before pagination; another account's choices do not hide work.
3. **Results:** reports, kept dips and [observation targets](toi-followup.md) are together below the queue. One list includes this account’s requested reports and reports from the shared automatic search, with completed results first and direct **View report** links. There is no ownership or status filter to operate. Existing account access and private-source boundaries still apply. Kept dips retain their evidence and possible periods; keeping a dip does not initiate a periodic-signal investigation. Reports include downloadable evidence and next steps. Observation targets identify uncertain timing and unresolved two-transit periods.

History, previous decisions, Rubin experiments and connected computers are in **Search history & specialist tools**. Closed tools do not poll until opened. Specialist source and review-state choices use filters inside the relevant tool. A manual **Check a specific target** tool is available there; it is separate from automatic report generation. Existing search, investigation and specialist query links remain supported. Shared goals across sessions: [discovery-plan.md](discovery-plan.md).

## Previously reported signals

The default candidate queue and Results list exclude matches to confirmed planets, TOIs, CTOIs, Kepler KOIs (including rejected signals), K2 candidates, catalogued TESS eclipses, and available indexed publication tables. A known host is still searched: a separate event sequence or different orbital period can remain eligible, including a possible additional planet around an eclipsing binary.

The display filter checks retained results against current shared catalog snapshots without rerunning detection or changing saved scientific files and personal decisions. Matches are removed before pagination and counts. Dip associations compare event timing as well as period; coordinate-only Kepler records are matched within two arcseconds of the target. Period-only associations remain pending when timing cannot distinguish them. Survey summaries without event epochs conservatively withhold matching periods and simple aliases.

Catalog refreshes run in the background with existing shared caches and outage backoff. Incomplete or stale standard-catalog coverage does not establish a new signal; retained positive matches still exclude previously reported signals. Missing optional publication coverage remains explicit in the snapshot. “No match in checked catalogs” is limited to those catalogs and does not establish novelty or planet validation. History, saved decisions and direct evidence links remain accessible. Reopening an old review link applies the current filter.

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

## Optional longer-period search

A completed target result offers **Search longer orbits**. This creates a
separate private search over 0.5–60 days using the recent eight plus four earliest
additional sectors, or all available sectors when there are at most twelve.
Requested reference sectors remain selected. It uses the existing enhanced BLS,
trend and flux checks, up to two million trial periods and one million retained
cadences. It fails explicitly on excessive coverage rather than silently
reducing selected history. The actual searched range and unavailable products
remain in the result. Existing results and the automatic survey settings remain
attributable to their original methods; browser contributions serve the standard
survey.

The [October 28 qualification](discovery-yield-results.md) recovered five of 23
coverage-eligible 16–60 day injections, including two of eleven on disjoint test
hosts, at about 2.76 times the standard arm's CPU cost. Those periods are outside
the standard search range. This limited new capability does not establish a
field false-positive rate or a probability of planetary discovery.

## Recovery of incomplete checks

LEO publication access uses the journal's original timing and disposition tables
before the CDS transport, with raw hashes and strict 172-identity joins. Known
planet/false-positive labels and unspecified time standards are preserved. If
both transports fail, coverage remains unavailable.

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

The paginated audit ledger retains every screening outcome under **Search history & all screening outcomes**. Its filter exposes ready signals, signals awaiting evidence, flagged signals, catalog matches and all searches. Counts cover all pages. Personal assessments override grouping without changing automated scientific evidence, and Undo restores automatic grouping. None of these groups establishes a planet or novelty. No results or observations are deleted by the workflow.

**Review next** shows one signal with Transit, Odd · Even, Phase 0.5 and Sectors panels, the "Against a planet" line, guide and keys. These are built by `review_curve.survey` at the search's own period, epoch and duration (`GET /discovery/<owner>/survey/signals/<job>/<rank>/curve`). The inbox's `survey?view=pending` applies account-specific decisions before selecting each page and returns `pending_count` as a signal count. It uses existing ledger tables without a schema change. Dip listings include the total for the chosen campaign and review filter.

Decisions are this account's assessments:
- **Keep** saves "follow-up", attaches or promotes the existing report request, and advances the review. Automatic report generation continues independently of this decision. **K** is the displayed shortcut; **I** remains accepted for older muscle memory.
- **Dismiss** saves "rejected" with a Second look reason, moving the signal to Flagged.
- **Undo** restores automatic grouping.

**Details** opens the full search page.

The status line distinguishes processing stages, waiting for observation priority, queuing behind other searches, saving a completed result, archive retry and an idle/paused survey. Pressing Pause suspends the shared server process; the activity panel distinguishes this from observation priority and reports a brief pausing state before suspension. Stage percentages describe that star, not progress through the entire archive. Personal assessments are optional and separate from automatic result storage.

## Access and resource controls

Paired native helpers on macOS and Linux can contribute initial searches through
**Discover → Your computers**. The shared server assigns targets, accepts verified
evidence, and schedules all follow-up stages. Device pause finishes the current
search; shared survey pause suspends local computation at the next heartbeat.
Assignments survive server restarts, expire after disconnected helpers stop
checking in, and reject superseded uploads. See [local discovery setup and
recovery](local-execution.md#shared-discovery-searches).

Run `node scripts/discovery-password.mjs` with the password on stdin. Store its salted hash privately as `EXOPLANET_WORLD_DISCOVERY_PASSWORD_HASH`; never commit the password/hash. `EXOPLANET_WORLD_SESSION_SECRET` must contain at least 32 characters. Discover and Asteroids share one HttpOnly, SameSite=Strict signed unlock cookie, bound to the account, login session, hash and secret for 12 hours. Eight attempts/account/15 minutes are persisted. State-changing requests require same origin. Every web proxy and figure/export request requires authentication/unlock; all worker routes additionally require the worker bearer token and owner UUID scope.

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

**Discover → TESS → Investigations** keeps candidate reports in the same workspace
as signal review. The library lives at `/discover/investigations`, with individual
reports below that path. Older `/investigations` links redirect there, preserving
candidate and observation parameters. Discover supplies the shared account and
password access controls; the Next proxy and worker authentication also protect
list, detail, figures, retries and exports. Investigations use the same server
survey switch and scientific figure viewer. The site never labels a result a
confirmed planet.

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

Like LEO-Vetter, an investigation whose transit checks failed skips the image and
archive checks ("Skipped after a failed transit check."): it cannot become ready.
Until 27 Oct 8 of 13 reports had failed transit checks and still spent their time on
TESS images and catalogs.

The source position also rules out nearby stars (`source_offset`,
`archive_checks.ruled_out`), as Kepler and TESS do (Bryson et al. 2013; Guerrero et
al. 2021). Each difference-image fit with quality ≥ 0.3 (LEO-Vetter: below that, do not
trust it) gives the source's offset from the target. Its σ propagates the image's
pixel errors through transit-diffImage's unweighted PRF fit and adds 0.2 pixel, LEO's
stated accuracy at high SNR, in quadrature; SPOC's floor is 7.5″ at 3σ. A star that
could cause the dip is cleared when every such sector puts the source over 3σ from
it, after moving both stars by their Gaia proper motions to that sector. The
propagated σ matches the scatter of repeated noisy fits (test). Until 27 Oct, only ZTF
or Rubin photometry could clear a neighbour, and none of 13 reports cleared every one.
On TIC 153046031 the centroid clears 7 of its 14; the 3 within one TESS pixel stay open.

TESScut cutouts from astrocut 1.x put the cutout WCS only on the APERTURE extension
and omit the CCD corner that transit-diffImage reads from `1CRPX4`, `1CRVL4` and
`1CRV4P`. Without them every source check failed with "Keyword '1CRPX4' not found"
(111 retained inputs). `legacy_cutout` reads from a temporary copy with those
keywords restored; the retained download is unchanged.
- The corner is tess-point's CCD position of the WCS reference, rounded. This
  recovered the recorded corner in all 218 retained astrocut 0.11 cutouts (largest
  error 0.39 px).
- Legacy and new cutouts of the same target and sector have identical pixel arrays.
- On sector 96, TOI-191.01, a known planet, passes with a 1.1″ offset.

`INVESTIGATION_VERSION` 10 reassesses earlier reports once with the corrected check;
11 does so with the two changes above.

A shared search keeps its full details (light curves, pixels, figures) for 7 days
within a cache of a tenth of the evidence budget, at least 2 GiB
(`retention.CACHE_BYTES`; 4 GiB in production; a quarter, 10 GiB, until 25 Nov, when it
left the server disk too full to build a release). Over budget, searches whose signals
were all screened out expire first, then the least recently used. Until 27 Oct the cache
was a fixed 2 GiB for 24 hours: follow-up stages then rebuilt 275 searches 427 times in
12 hours, which filled the queue and kept the survey from starting new stars.

Automatic investigation history has a separate, explicitly enabled storage policy
(`detail-cache-policy.json`, `history_enabled: true`). After 24 hours, superseded
attempts can discard FITS, cadence arrays, CSV inputs and timing kernels while
retaining their exact JSON reports/results, original-source documents, figures,
source code and per-file deletion hashes. The latest displayable report, latest
reusable attempt for the current source hash, current source searches, active
dependencies, pinned evidence, account notes and user-requested investigations
are protected. Missing or unreadable investigation records never qualify an
attempt for cleanup. A historical summary export remains available; the API does
not offer a complete reproduction export once its inputs have expired.

The low-priority compression thread performs this work without restoring cold
archives. Replacement archives are checksum-verified before publication, and
interrupted input expiry resumes from `history-storage.json`. It also deduplicates
legacy Python snapshots by verified content while preserving every path and byte.
`history_jobs` optionally restricts the first pass to a reviewed canary set;
`history-storage-status.json` records progress and errors. Completed historical
attempts no longer permanently pin their obsolete parent searches. Ordinary
observations, current candidates and research/benchmark archives are outside this
cleanup.

With no computer connected, follow-up stages may fill the queue's 12 places only up to
one place per server worker; those stay for new stars (`manager.create`,
`ledger.fresh_search_count`). Until 27 Oct, 450 waiting follow-up requests kept all 12
places full and the survey started no new star for 25 hours.

Details rebuilds (`cache_rebuild_of`, `local_only`) prefer paired computers. If none
claims one within `LOCAL_GRACE_SECONDS` (15 min), the server runs it. Without this,
eight rebuilds queued on 26 Oct never ran, which stalled the survey and 523 automatic
investigations waiting on `DetailsPending`.

The supervisor runs investigation maintenance every 5 s, not every second. The detail
endpoint returns only the signal's figures and the report (`viewer_result`) plus the
processing switch. The page polls a detail view only while it is active, and the list
every 10 s; an unchanged response is not re-rendered.

Plots come from LEO-Vetter `plot_diffimages`; its unused second subplot row is
removed for a single sector. Export includes the original photometry, package
plots, source/check reports, cutout queries and hashes, PRF inputs, image arrays and star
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
The list opens on Yours: private investigations and shared ones this account
requested (`investigation-contributions/`). Automatic holds the rest of the shared
work, mostly signals the server selects; on 27 October 2026 that was 546 records
against 12 for the main account. Each side has its own state counts (`scope` on
`GET investigations`); the choice is remembered in the browser.
Remove hides an investigation only for that account, including queued or running
items; shared jobs and evidence remain intact. Undo, Restore on its direct link,
or Investigate from Discovery restores it without duplicating work. Automatic
promotion and worker restarts do not restore removed items.

Cutouts are downloaded up to 384 MiB, written gzip-compressed (under the subprocess's
128 MiB single-file limit), measured and deleted; the difference images, catalogue,
query and SHA-256 stay. The 55-day 200-second sectors 97 and 98 are 195 MiB and
exceeded the former 192 MiB limit ("Image cutouts too large to check."); on the
server one now completes in 70 s with 802 MiB peak memory. Investigations keep
about 11 MiB of pixel evidence instead of 30–90 MiB. Temporary
package pickles retain the images and catalogue used by LEO without duplicating
the raw cadence cube. When the package's bundled orbit kernel lacks coverage,
the wrapper loads [TESS definitive orbit kernels](https://archive.stsci.edu/missions/tess/models/)
(up to 32 MiB of new downloads; they are shared between investigations). Every cadence must have valid coverage and pass the package's
unchanged timing correction; predicted kernels and extrapolation are excluded.
Exports retain kernel URLs, hashes and coverage with the inputs. An integration
check of TIC 140284353, sector 107, completed in 45 seconds with 51.2 MiB retained
and a 2.59-arcsecond source offset. This verifies input handling and the source
check, not planet validity or survey reliability.
