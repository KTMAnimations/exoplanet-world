# Moons survey implementation and completion evidence

## Archive waits and pending outputs

Browser and native contributors opt into `prepare=async` on input requests.
The coordinator returns HTTP 202 with `Retry-After` while at most two archive
preparations run; there is no unbounded background queue. Requests for the same
input share that preparation. Every poll checks task ownership, and ready inputs
retain checksum verification, byte ranges and transfer pins. Older clients keep
the synchronous protocol. Cache reservations begin after network admission, so
waiting for the shared archive allowance cannot expire a not-yet-started transfer.

Contributors display the archive wait and retain their scientific runtime rather
than interpreting preparation as a stale task. Slow preparation and interrupted
streams are exercised by the actual Chromium/Pyodide and native-helper tests.
Pause during Web Lock acquisition releases a late grant.

Search outputs show the remaining campaign count, then queued/running diagnostics.
Sensitivity identifies the orbital-fit prerequisite. The optional **Fit moon
orbits** setting enables the heavier planet–moon fits and recovery tests; transit
measurements and complementary diagnostic searches run without it.

## Current target selection and full reset

The working catalogue contains **only planets whose measured light curves pass
`moons-data-selection-1`**. Planet size is unrestricted, as requested. At least
10 distinct transits must have unflagged fits, depth/error ≥ 5 and midpoint
uncertainty/duration ≤ 0.1. Stellar radius, planet mass and orbital period must
be available for the existing orbital model. Duplicate events in overlapping
campaigns count once, using absolute transit times. An apparent timing signal
is not required. All original retained cadences remain available to a qualified
target's joint fit; the selector does not discard individual points from it.

These are documented operational data cuts, not universal exomoon detectability
limits. The 10-transit minimum is consistent with the timing-model constraint
used in [this Kepler TTV study](https://academic.oup.com/mnras/article/501/2/2378/6019892).
The S/N and uncertainty cuts are this application's choices, not thresholds
claimed by that paper. A failed cut is not evidence that a planet has no moon.

The full NASA catalogue remains an internal metadata inventory. Metadata can
reject inventories too short to contain 10 events but cannot certify usable
transits. Small distributed measurement tasks perform the quality checks;
only qualifying planets appear in the public working catalogue and receive
complementary/orbital searches. Insufficient-data tasks never expand into
expensive orbital searches. Eligibility is fenced by source, parameter identity
and reset generation. An empty fresh catalogue is shown honestly until data
checks pass; the summary does not display the unscreened catalogue count.

For the explicitly requested complete reset, plan with
`scripts/reset-moons-analyses.py --root LEDGER --plan PLAN --fresh`, review the
plan, then use `--apply` against the same plan. This clears active Exomoons tasks,
leases, checkpoints, accepted results, visible history, contributor counts and
reproducible cache files. It verifies an operator SQLite rollback backup outside
the active survey, under the sibling `moons-operator-backups` directory. It does
not touch observation originals or other surveys. Old workers cannot publish
into the new generation. New planets inherit that generation. All validation
must finish before applying the production reset; do not publish validation
contributions after it. Full restore requires operator recovery from the backup
with the coordinator stopped; it cannot mix old and new active survey records.

## Kepler and complementary outputs, October 2026

The next release adds original Kepler DR25 quarter products, linked through the
NASA Exoplanet Archive `keplernames` KIC mapping. It selects complete long-cadence
quarters and retains monthly short-cadence alternatives in the inventory, without
counting overlapping extractions twice. Short-cadence stitching and K2 are not
implemented. Kepler BKJD is converted to BTJD using each FITS BJD reference; the
FITS TIMEDEL sets exposure integration. Campaign IDs below zero encode Kepler
quarters internally (`-quarter-1`); the interface displays mission and quarter.

Original timestamps are retained separately from quality-filtered photometry.
Coverage plots show both, and expected-transit inventories distinguish observation
gaps, quality exclusions and fitting failures. Long-cadence fitting windows expand
to include surrounding baseline samples; they retain native cadences. Historical
TESS plots use their original window convention and verify source checksums.

A contributor `diagnostics` task runs after all campaign measurements, before the
orbital search. Separate Bokeh views expose timing, duration and depth periodograms
and phase folds, the timing sampling window, residual dip searches, Transit
Origami and planet-aligned residual stacks. The orbital model overlays, reserved
transits and noise/injection controls remain separate evidence. Periodograms scan
sinusoidal variations at sampled periods, not unique physical satellite periods.
Maximum scores from each complete search are compared with matching upstream
controls. Four initial null trials imply 20% probability resolution; this is not
a survey-wide false discovery rate or a posterior exomoon probability.

Transit Origami follows [Kipping (2021)](https://arxiv.org/abs/2108.02903): for each
trial moon/planet mass ratio q, predicted moon timing is minus the measured planet
O−C divided by q. Planet contacts are masked. This implementation propagates local
Gaussian timing covariance and profiles per-event flux constants; it does not
sample a timing posterior. Slow moon motion and approximately coplanar geometry
are assumptions. Planet-fit distortions from overlapping moon transits can prevent
recovery. A weak scan cannot exclude moons. The residual stack is a diagnostic,
not a fitted orbital-sampling-effect population model. The joint search is a
bounded optimiser, not Bayesian model evidence.

All search frequencies are retained. Large phase displays use documented weighted
bins; full per-transit fits remain in measurement runs. Large alignment displays
retain a labelled sample and the exact reconstruction rule. This prevents repeated
copies of campaign inventories and fit arrays from inflating result uploads.

Local evidence includes all five HD 219134 c TESS sectors (16 transit windows),
Kepler TrES-2 b Q0/Q1 (18 transit windows from two of 15 available quarters),
real native subprocesses and HTTP streaming. The bounded 180-evaluation orbital
runs validate execution, not exhaustive searches: approximately 87 seconds and
244 MB peak child RSS for TESS, 77 seconds and 202 MB for Kepler, including archive
retries. Kepler Q1 has 1,410 retained samples and a 1,765.462886-second integration.
Physical upstream moon injections and nulls exercise measurement, period search
and Origami; native/Pyodide parity, interrupted transfer/resume, method exports,
all-transit navigation and mobile layouts are covered by regression scripts.

An authorised reset uses `scripts/reset-moons-analyses.py --root LEDGER --plan PLAN`
to write a concrete inventory, then adds `--apply` to back up the SQLite ledger,
fence old leases and select new per-target generations. It targets only planets
with accepted contributions. Results and credit are retained; prior run links
remain readable. `--restore` selects the prior generations without deleting later
results. Apply/restore are idempotent and unavailable through public HTTP routes.
Among untouched planets, fresh tasks for reset planets receive priority. Source upgrades rebuild other
cached-coverage queues in bounded metadata-free batches.

Release/reset verification is still required before this revision is reported
as live; local reports are under the ignored `runtime/moons-validation` and
`output/moons-methods*` directories.

The requested deliverable is a complete, deployed `/moons` workspace, separate
from Discover, powered by local contributions. This document tracks the whole
deliverable; an implemented foundation or passing unit test is not completion.

## Product and scientific contract

- Inventory confirmed transiting planets internally. Only data-qualified targets
  enter the working catalogue and orbital search. Refresh available campaigns.
- Measure individual transit midpoints, duration, depth and uncertainties with
  exposure integration, time-reference and quality checks. Retain crowding and
  pipeline provenance; identify independent dilution/pixel vetting as follow-up.
- Search timing, duration and shape variations and direct moon transits in
  parallel. A timing–duration ellipse is an indicator, never a required gate.
- Fit physical planet–moon configurations within explicitly recorded orbital
  assumptions. Explore aliases, test competing planet/activity/instrumental
  explanations, retain convergence diagnostics and predict held-out observations.
- Run upstream signal injections and null controls. Publish detection sensitivity
  only for the tested parameter region and calibrated search procedure. A budget
  limit, missing data, or poor sensitivity never means that a planet has no moon.
- Preserve complete candidate provenance, scientific source versions, parameters,
  inputs/checksums, independent checks, useful negative results and contributor
  credit. Anonymous execution agreement is not proof of a moon or unique people.

## User experience

Use the site's existing restrained typography and colours. The defining layout
connects a compact local-contribution control to the evidence it produces, with
the target catalogue and candidate review as the main workspace. Avoid a separate
operator dashboard masquerading as the public flow.

Top-level desktop/mobile navigation and direct links use **Moons** and `/moons`.
Start is explicit; merely viewing the page must never start a scientific worker.
Explain resource use before first contribution. Show start/pause/resume, actual
download/compute/publication stages, credit and actionable errors. Resource
preferences belong beside the local-run control. A planet's detail view exposes
coverage, individual events, model comparisons, validation and sensitivity.
Use real results or honest empty states; no demonstration candidates in production.

## Execution and storage

Reuse the established signed-contributor, source-pinning, web-worker, native-helper
and streaming patterns. Give Moons its own queue and directory under the runtime
work root. No production PostgreSQL migration or receiver change is assumed.

Work identities include input revisions, scientific source/configuration and
stage/shard. Only one live fenced lease may own an ordinary task. Heartbeats,
atomic claims, durable checkpoints and idempotent publication handle multiple
runners, retries, browser refresh, sleep and worker restarts. Independent
verification is a distinct, labelled task and excludes the original contributor
where possible. A stopped worker's stale upload cannot replace a newer attempt.

Fetch and normalize public light curves only when needed, one bounded product at
a time. Deduplicate by product identity across planets sharing a host. Stream
bounded inputs with backpressure, integrity checks and restart/range handling.
Limit both on-disk bytes and outstanding download reservations. Protect active
tasks, open transfers and promising evidence; evict old reproducible cache data
first, preferring completed unpromising inputs. Keep durable measurements,
constraints and provenance. Never sweep observations, Discover results, private
uploads or arbitrary files. Pause admission when protected data consumes the
budget, rather than deleting it or exceeding the limit.

All sectors remain in the scientific record. Small tasks can prepare/measure
sector batches, but joint moon inference must retain coherent orbital phase across
the full time baseline. An expensive fit is not split into independent sector
fits and then misrepresented as a joint result. Large targets use explicit staged
input/checkpoint handling, with omissions reported rather than silently truncated.

Browser execution requires a tested portable scientific implementation. Native
Numba cannot simply be imported into Pyodide. Validate any adapter against native
reference output; native acceleration must not change scientific semantics.
Prioritize active observations over background Moons work and coordinate the
device's contribution capacity across tabs and survey types.

## Completion checklist

- [x] Atomic Moons task allocation, fenced publication, checkpoint/retry recovery.
- [x] Bounded cache, concurrent reservations, active-transfer protection and safe
      regular eviction tested with crashes, pressure and mixed retention classes.
- [x] Dynamic confirmed-planet and complete TESS coverage ingestion, provenance,
      public-input validation, bounded preparation and streamed downloads.
- [x] Real transit measurements and all complementary search lanes.
- [x] Physical joint moon fits, alias exploration, convergence diagnostics, alternatives and
      held-out predictions.
- [x] Independent verification and upstream injection/null calibration.
- [x] Shared native/browser science sources, tested supported local execution,
      honest resource admission, pause/resume and attribution.
- [x] Standalone responsive Moons navigation, contribution flow, catalogue,
      candidate/constraint review and accessible error/empty/loading states.
- [x] Tests on this computer with real public TESS data and injected moons;
      multiple actual local/browser runners, interrupted transfers, expired
      leases, late uploads, restart/resume, cache pressure and scientific parity.
- [x] Measured end-to-end time, memory, bandwidth, storage and recovery scope.
- [x] Relevant repository tests, lint and complete production build.

Release gate: commit and push the intended changes to main, run native
build/verify/deploy against current origin/main, and verify the deployed
SHA, service health and live Moons contribution flow. Record that evidence
against the released revision; source tests alone do not satisfy this gate.

## Evidence collected before implementation

The read-only inventory under `runtime/exomoon-assessment` found 4,815 transiting
planets, 4,582 with matching public SPOC/TESS-SPOC/QLP light curves and 23,346
primary host-sector products on 28 October 2026. Metadata coverage does not prove
usable transits. Fifteen sampled file sizes imply approximately 74 GB if every
primary FITS file were kept, which this design explicitly avoids.

The synthetic Pandora benchmark there is a forward-model throughput measurement
on one M1 Pro CPU core, not a converged survey or detection-accuracy measurement.
It must not be used as completion evidence for the above scientific checks.

## Implementation evidence, 28 October 2026

The implementation includes public routes, a responsive workspace and native
and browser contributors. `app/moons/store.py` owns atomic task claims, dependency/capability and
memory admission, expiring fenced leases, ordered tab controls, checkpoints and
transactional result receipts/credit. `app/moons/cache.py` accounts for both
stored inputs and outstanding reservations, pins live transfers and leased
inputs, preserves protected evidence and expires reproducible cache files only.
Its default cache ceiling is 2 GiB; tests also exercise much smaller ceilings.
This is Moons-local SQLite, not a production PostgreSQL schema change.

`app/moons/archive.py` refreshes the confirmed-transiting catalogue, inventories
every matching sector, chooses one primary pipeline/cadence per sector, retains
alternatives, streams FITS into the bounded cache and creates individual NPZ
batches. Catalogue refresh preserves existing assessments. Missing identities,
partial metadata responses and data-quality failures remain explicit.

A real local run ingested 4,815 catalogue entries and WASP-18 b's ten matching
sectors. It downloaded only sector 106 for the decoding check: 79,088 good
20-second cadences produced a 1,814,093-byte NPZ. Raw plus prepared cache use was
14,134,733 bytes under a 128 MiB test ceiling. Metadata ingestion did not download
the remaining light curves. Detailed evidence is in the ignored
`runtime/moons-validation/archive/real-input-check.json`.

The physical forward model uses exact projected Keplerian orbits with Pandora's
analytic occultation and mutual-eclipse code, exposure integration and explicit
collision/fluid-Roche/instantaneous-Hill admissibility. These bounds are not a
long-term stability proof. The straight transit-chord approximation was tested
against batman and replaced because close-in planets can leave residuals of
order 100 ppm. The complete planet-only model now agrees with independent batman
cases within 0.2 ppm, including eccentric and close-in cases, before fitting.

Pandora 1.3 is pinned, attributed and reproducibly adapted with its GPL licence.
Regression checks also cover historical negative transit epochs and eccentric
satellite coordinates against an independent Kepler solve. Its native and
portable NumPy paths agree within 0.0002 ppm over the tested model fixtures.
Browser/WebAssembly continuation and conditional recovery tests are recorded below.

Checks run successfully on this computer:

```
runtime/discovery-science-venv/bin/python scripts/test-moons-storage.py  # 16 checks
runtime/discovery-science-venv/bin/python scripts/test-moons-archive.py  # 7 checks
runtime/discovery-science-venv/bin/python scripts/test-moons-model.py    # 7 checks
```

## Measurement, inference and distributed workflow evidence

The scientific stages now measure individual midpoints, durations and radii,
refine the shared shape after aligning those measurements, scan complementary
timing/duration/radius and direct-shadow indicators, and fit a joint physical
moon model to the original retained cadences across all supplied sectors.
Reserved transits test orbital predictions. Local polynomial trends and freely
varying transit shapes provide alternatives, with their limitations recorded.
The bounded optimiser reports its budget and convergence; it is not presented
as a Bayesian sampler or proof that all period aliases have been exhausted.

Injection tests initially found timing-smearing bias in the shared shape and
noise inflation absorbing a possible moon shadow. A second shape-refinement
pass and a noise estimate outside the protected transit region fixed the tested
recoveries. Controls enter before location, detrending and measurement. They
retain sampling, slow trends and correlated residuals under explicitly recorded
resampling assumptions. Calibration compares only matching procedures and
reports binomial intervals and finite-trial resolution. The initial scheduling
wave contains four null trials and four conditional injection cells; this is
coarse sensitivity evidence, never a strong discovery significance.

The coordinator now builds the measurement, all-sector joint, independent and
control task graph. It performs no scientific fitting on the server. Source
versions, numerical identities, prerequisites, capacities and active attempts
bind each task. Stable numerical JSON encoding prevents JavaScript's conversion
of `15.0` to `15` from changing scientific identities. Daily catalogue metadata
refreshes do not repeat unchanged planetary computations. Stronger searches
continue the earlier population and random-generator state. The HTTP boundary
supports authenticated streaming, checksums, ETags and byte-range resumption.
Cache maintenance also reclaims owned crash leftovers without sweeping unknown
files or another survey. All simultaneous slots share the advertised memory
and input allowance.

An actual isolated workflow on this computer completed 19 tasks through two
contributors: one sector measurement, two independent orbital searches and
eight two-stage calibration experiments. Tests also exercise restart from a
saved scientific checkpoint, immutable receipts, late-upload rejection,
resource fencing, range downloads and unchanged-catalogue deduplication.

A native eight-transit injected-moon experiment took 151.8 seconds for 131,072
model evaluations. It improved the reserved-transit prediction while retaining
ambiguous orbital parameters and incomplete optimiser convergence. This is one
fixture's measured time, not a survey-wide runtime estimate or a confirmed moon.
The evidence is in `runtime/moons-validation/injected-joint-long-fit.json`.

An actual Chromium/Pyodide test loaded the pinned 60,228-byte Moons source bundle,
matched the native physical model to about 3.3e-10 ppm in the tested geometry,
and resumed native measurement and joint-search checkpoints. The eight-event
measurement task took 2.5 seconds, with maximum native/browser midpoint difference
about 0.000012 seconds. The 180-evaluation joint task took 24.1 seconds and matched
the native chi-square in this deterministic continuation. Both results were
accepted by the coordinator, with no page errors. This performance supports
default browser measurement batches; long orbital fits require an explicit
browser resource option or the faster native helper. The detailed report is
`runtime/moons-validation/browser-science.json`. The complete continued population
and exact random state also matched, including through a real Node JSON boundary.

Additional checks implemented and run successfully:

```
runtime/discovery-science-venv/bin/python scripts/test-moons-measurements.py
runtime/discovery-science-venv/bin/python scripts/test-moons-inference.py
runtime/discovery-science-venv/bin/python scripts/test-moons-calibration.py
runtime/discovery-science-venv/bin/python scripts/test-moons-workflow.py
runtime/discovery-science-venv/bin/python scripts/test-moons-api.py
runtime/discovery-science-venv/bin/python scripts/test-moons-browser.py
node scripts/build-browser-runner.mjs
```

The standalone `/moons` page and desktop/mobile navigation are implemented.
The catalogue supports name search, status filtering and pagination. Planet
pages show individual measurements and uncertainties (including flagged events),
timing residuals, complementary search indicators and extra dips, binned review
plots of the actual fitted curves, independent fits, alternatives and conditional
calibration. The original native-cadence fits are unchanged by plot binning.
Exports retain full results and provenance. All validation targets remain in
explicitly synthetic, isolated fixtures; production displays real data or empty
states. Connected native computers expose their own contribution counts instead
of showing the browser's count in helper mode.

`scripts/test-moons-ui.py` exercised actual Chromium workers through the Next
proxy against the loopback fixture. Viewing did not allocate compute. Two browser
profiles received distinct assignments; a second tab in one profile waited for
the shared worker. Pausing released its lease, and the waiting tab acquired a
new attempt for the saved task. The old attempt's checkpoint was rejected with
409. A deliberately lost acceptance response was retried with an idempotent
receipt. Search, an empty result, target navigation and JSON export passed.
Desktop (1440px) and mobile (390px) layouts had no page overflow or browser errors.
Screenshots and receipts are under ignored `output/moons-ui/`.

The native helper now exposes Start/Pause Moons, CPU count and RAM-per-worker
controls. Numerical children are separate single-CPU processes; a coordinator
heartbeats them independently of downloads and fits. They share a 1 GiB cache
with one-hour expiry and stream/checksum/range recovery. Per-worker and aggregate
RAM admission are separate. After measurements establish normalized input sizes,
durable small input-size bounds allow many-sector tasks to fit realistic input
allowances instead of reserving 16 MiB for every small file forever. Native tasks
reserve Discovery worker slots and yield to foreground observation reductions.

`scripts/test-moons-helper-ui.py` exercised the built helper's React UI against
actual native children. It selected two workers, started Moons while a simulated
foreground execution was active, verified zero background tasks, released that
foreground reservation, observed two accepted contributions and paused until no
workers remained. Desktop and mobile layouts had no page errors or overflow.
At that point the native cache held 120,107 bytes. Private crash leftovers are
cleaned even when the helper is paused; unknown files are preserved.

`scripts/test-moons-native.py` ran actual children and an HTTP coordinator on this
computer. Two slots completed seven tasks, resumed a deliberately interrupted
download by range, and retried a lost receipt without duplicate credit. A helper
restart resumed a joint search from 1,920 saved evaluations and finished its
8,192-evaluation budget. Its shared cache used 160,275 bytes under the 1 GiB
ceiling. The helper's file lock rejected a second process for the same data
folder. The successful run took 38.7 seconds including fixture/server startup,
multiple child starts, the intentional interruptions and cleanup.

The current `moons-measurements-3` code was rerun against the real WASP-18 b
sector 106 input: 22 measured events, 21 usable in the timing comparison and a
median midpoint uncertainty of 14.1 seconds. Measurement took 0.70 seconds in a
warm native environment; the process peak RSS was 197,754,880 bytes. This is a
single-sector check. Its evidence is
`runtime/moons-validation/archive/wasp18-measurements-v3.json`.

Checkpoint review found that PCG64's 128-bit integers could be rounded by a web
JSON boundary. `moons-joint-search-4` serializes that random state as exact decimal
strings. A real Node JSON round-trip now preserves the uninterrupted optimiser
trajectory, and the Chromium continuation test compares the whole population and
random state, not merely the best chi-square. The API also checks scientific
checkpoint identities, versions and cursor structure before retaining them.
Structural validation is not proof that an untrusted contributor performed a fit.

### Automatic contributor resources

Contributions include orbital fits and recovery tests automatically; the task
graph still waits for measurements and quality checks before scheduling them.
The browser no longer restores the old opt-out or fixed 512 MiB default. It
selects half the reported device RAM, up to 4 GiB across two workers when the
browser reports at least 8 GiB and four CPU threads. Smaller devices run one
worker (1 GiB fallback if the browser withholds the memory estimate). Each
worker stays within the bundled Pyodide 0.26.4 heap's 2 GiB maximum.
Input admission scales to one quarter of that budget, so multi-campaign jobs
are not rejected by the former fixed 64 MiB input allowance. This is admission
capacity, not memory allocated in advance. One ordered coordinator session
renews both leases; each worker keeps its own progress, checkpoints and result.
The page, helper and pop-out show measured transit/orbit counts or open-ended
planet-model evaluation counts, plus elapsed time. After 15 seconds without a
changed stage or counter, they show the age of the last update. Heartbeats and
repeated archive-wait replies do not reset that age. Loading libraries and
prerequisite results have their own counters; elapsed time never creates a
percentage or an estimated finish time. This presentation preserves the
scientific source identity and existing checkpoints.
A single Web Lock prevents a second tab from starting another pool. Pausing
waits for pending result uploads before releasing both assignments.

The native helper defaults to automatic CPU and memory selection. It admits up
to eight tasks, leaving one CPU available when possible. Memory is shared
across tasks instead of split equally per worker: the pool can use physical RAM
minus the larger of 2 GiB or 10%, within the coordinator's 64 GiB protocol bound.
Each admission also checks currently available RAM and accounts for assigned
inputs whose arrays have not been allocated yet. Actual child RSS replaces an
estimate when larger. Under severe pressure (less than 512 MiB available), the
helper interrupts one task at a time through its checkpoint/release path.
Manual controls remain available by disabling automatic resources. Starting
contribution remains explicit; no resource setting starts a worker.

Validation: browser admission/migration regressions, native memory accounting,
real native children with interrupted-fit continuation and duplicate receipts,
and helper desktop/mobile Start/Pause, foreground priority and resource controls.
The 8-core, 16 GiB test computer selected seven CPU slots and a 14 GiB shared
ceiling; actual admission was constrained by available RAM. Numerical science
and accepted results are unchanged.

Permanently unusable archive products are recorded with their raw-file checksum
and decoder version. A verified alternative product is tried before excluding
its campaign. Excluded campaigns remain visible with the reason and do not
block searches using the remaining observations; the same ten-transit and
precision checks still apply. Transient download failures remain retryable.
Unusable inputs receive no completed-task credit. Remaining campaigns for a
partially measured planet and ready sensitivity controls take priority over
new planets. Assignment first resumes saved computation, then chooses runnable
work for the earliest planet already started in the current science/generation.
Stage priority applies within that planet, so a newer orbital fit cannot jump
ahead of an older planet's control trials. Active fits are never preempted.
Unavailable dependencies, retry delays and resource limits are skipped; independent
replication still requires a different contributor and does not hold other work idle.

`scripts/test-moons-parallel-ui.py` exercises two actual Pyodide workers against
the fixture API: unique assignments, shared heartbeats, accepted results,
second-tab exclusion, pause and desktop/mobile layouts. Archive and workflow
tests cover unusable campaigns, alternative products and follow-up priority.

For local UI validation, run `scripts/fixtures/moons-api.py` with a unique
`MOONS_TEST_ROOT` through uvicorn on 127.0.0.1:8811. Point an isolated Next server
at that worker, set the fixture worker token to `moons-local-test`, a test-only
session secret, `NEXT_PUBLIC_APP_URL=http://localhost:3111` and
`EXOPLANET_WORLD_NEXT_DIST_DIR=runtime/moons-next`. Run
`scripts/test-moons-ui.py` with that exact app origin. The native helper fixture
is `scripts/fixtures/moons-helper.py` on 127.0.0.1:8872, using the built helper's
static assets and the same synthetic coordinator. It never starts Discovery or
observations. Neither fixture is part of a production runtime.

## Complete real-data run and final checks

`scripts/validate-moons-real.py --controls` then exercised the complete HTTP/native
workflow against all ten available WASP-18 b sectors: 2, 3, 29, 30, 69, 96, 103,
104, 105 and 106. Two separate local contributors completed 100 tasks, including
the ten sector measurements, two orbital searches and all eight initially
scheduled controls. The fit retained 367,449 cadences across 238 transit windows.
This validation used a deliberately bounded 512-evaluation orbital budget, not
the production 8,192-evaluation initial budget or 131,072-evaluation follow-up.

The run took 603.0 seconds. Peak observed child RSS was 568,524,800 bytes. Server
cache plus reservations peaked at 66,393,713 bytes under a 67,108,864-byte (64 MiB)
ceiling; final cache was 19,439,262 bytes with no reservations. Inputs streamed to
the two contributors totalled 34,869,584 bytes. Temporary cache pressure deferred
work and recovered without dropping durable measurements. The report is
`runtime/moons-validation/real-compute/report.json`.

Neither bounded orbital fit improved the reserved observations; the UI reports
`limited-search`. The four null controls and four single-trial injection cells
remain explicitly coarse and conditional. This outcome is not a moon exclusion,
validated population occurrence rate or discovery. Broader calibration, pixel
localisation, dilution verification and follow-up observations are scientific
next steps for a promising target, not claims made by this initial survey.

The full existing JavaScript suite passed 796 tests, lint passed, the production
build passed, and 87 existing native-helper integration tests passed. All 51
Moons Python checks passed on the final source, and the downloadable helper was
checked against every packaged native and Moons scientific source file. The
final Chromium interruption test resumed at byte 20,007 and preserved exact
native continuation state; its 180-evaluation joint fit took 23.8 seconds. Final
current-source Moons and interface regressions are retained under
`runtime/moons-validation/` and `output/moons-ui/`. Release verification is recorded
separately against the deployed revision after its live flow is checked.
