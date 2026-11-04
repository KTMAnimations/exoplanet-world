# Run on your computer

For the no-install option, choose **Run in this browser** on the website.
[Browser execution](browser-execution.md) covers comparison analysis, calibration,
EXOTIC, downloads and account sync. The instructions below describe the optional
native helper for observations that exceed browser resource limits.

The local helper runs FITS inspection, frame exclusion, star selection, image aids,
CCDProc calibration, EXOTIC photometry, transit fitting and report/filter refits on
your computer. Original observations stay in its private data folder. Account-bound
progress and completed reports, plots, diagnostics and observing metadata sync to
the website over outbound HTTPS. AAVSO sign-in, disclosure and submission stay on
the website. A local result is identified as locally produced; package validation
does not independently certify its scientific correctness.

## Install and start

1. Install **Python 3.11** for your operating system.
2. Download the local helper from the website's Settings → Local computers and
   extract the ZIP into a folder you can write to.
3. On Windows, double-click `run-local.bat`. On macOS/Linux, run
   `python3.11 launch.py` in the extracted folder. `run-local.command` is also
   provided for macOS. First launch creates a private Python environment and
   installs the pinned scientific dependencies; it requires internet access.
4. Open the displayed `http://127.0.0.1:8765/` address. Choose **Connect account**,
   follow the website link, sign in and approve the matching connection code.
5. Choose a ZIP/report or import directly from MicroObservatory/LCO. Review frames,
   select the target/comparisons and start EXOTIC in the local workspace.
   LCO uses the website's private workspace password. Its unlock is bound to this
   account and computer, expires after twelve hours, and is checked online before
   browsing, importing or flagging LCO data. The password is not saved locally.
6. Keep the helper running and the computer awake. You can close and reopen its
   browser tab without stopping the computation. After results sync, use **Review
   and submit on the website** for the normal AAVSO workflow.

Use `python3.11 launch.py --help` for a different port or data folder, a development
server, and optional installed plate-solving engines/catalogs. No local PostgreSQL,
Node.js or server credentials are needed. The optional Astrometry.net API
key entered in local settings is stored locally; server keys are never downloaded.

The default private data folder is `~/Library/Application Support/Exoplanet World`
on macOS, `%LOCALAPPDATA%/exoplanet-world` on Windows, and
`~/.local/share/exoplanet-world` on Linux. Python dependencies live inside the
extracted helper's `.venv`. Keep the data folder when updating the helper. If you
change `--port`, reconnect the computer so the website opens the right local URL.

Internet is needed for initial setup, uncached catalog/model downloads and sync.
A C/C++ toolchain may be needed to build a native dependency (Xcode Command Line
Tools on macOS, Visual C++ Build Tools on Windows, or the distribution compiler on
Linux). EXOTIC 4.3.1 final nested fitting uses the same compiled UltraNest 3.6.5
WebAssembly runtime as browser/server execution, with the same seed, budget and
convergence settings. The helper downloads the website's checksum-verified science
assets matching its worker source. It uses an existing Node 22/24 or installs a
private checksum-pinned Node executable; users do not need to install Node.
Upstream Windows import compatibility does not select its Dynesty fit: the
shared portable fitter replaces that method before EXOTIC runs. Other scientific
processing remains in the native Python environment. Updating the helper preserves
its observation data and review checkpoints.
A network interruption preserves local computation/results and retries sync.
Stopping the helper or restarting the computer interrupts an active reduction;
restart the helper and retry inspection before running it again. EXOTIC fitting
does not support checkpoint/resume. Device connections expire after 90 days and
can be revoked from website settings. Existing local data is preserved on revoke.
Reconnecting the same account can recover job sync using a private per-observation
recovery key. Deleting local files is explicit and keeps already synced website
results. Deleting a synced website run does not delete local originals and leaves
a small tombstone so an offline helper cannot recreate that deleted run.
Public archive duplicate warnings must be reviewed locally; final website
submission still performs the normal account and duplicate checks.

## Shared discovery searches

The native helper can also contribute initial TESS searches to the server's shared
survey on **macOS and Linux**. Windows discovery execution is not yet supported.
Observation reductions remain available through their existing execution paths.

1. Download and extract the current helper, then launch and connect it as above.
2. On the website, unlock **Discover**. Under **Your computers**, choose
   **Enable discovery** for each computer that should contribute.
3. Press the shared survey's **Play** button. Each enabled computer runs parallel
   initial searches using the same scientific sources and approved platform-specific
   package pins. Follow-up, source checks and rendering stay on the server.
4. Keep the helper running and the computer awake. The local workspace shows its
   worker activity and synced-search count; the website shows each computer's
   connection, capacity, targets and progress. Closing the browser does not stop
   the native helper.

**Pause after these searches** lets that computer finish and sync its current
searches, then stops assigning it work. The label is singular when one search is
assigned. The shared survey's **Pause** suspends running local
searches on their next check-in (normally within ten seconds). Local observations
also suspend discovery until the foreground computation finishes. Network failures
suspend computation until coordination is restored. Sleeping or disconnecting for
more than three minutes releases the assignment for another worker; a late result
cannot overwrite a reassigned search. An interrupted native calculation restarts
at the search boundary, not at an arbitrary instruction inside BLS or vetting.

Completed evidence is uploaded automatically, including retained cadence arrays,
catalog snapshots, input hashes and scientific provenance. Results appear in the
same survey history and trigger normal server follow-up. Review notes remain on
the server. Already accepted uploads are idempotent. After the server validates
and accepts an upload, the helper durably records its attempt and checksum,
removes that attempt's local working files and transfer ZIP, and releases their
storage accounting. Interrupted cleanup resumes after restart without uploading
again. Missing or uncertain acknowledgements keep all evidence for retry;
expired assignments and account changes also preserve unaccepted evidence.
Local observation reductions are unaffected. The default working-evidence
quota is the larger of 2 GiB or twice the per-search storage allowance multiplied
by the worker count. An explicitly configured evidence quota is preserved. The helper stops
taking work when its evidence/disk budget is reached. Completed discovery
results live on the server; the helper retains active work, unaccepted evidence
and reusable scientific caches.

The helper chooses its worker count from available CPU and memory resources, up
to 32 workers. Launch with `python3.11 launch.py --discovery-workers 14`, or set
`EXOPLANET_WORLD_LOCAL_DISCOVERY_WORKERS` before launching, to request a different
count; CPU and total-memory limits still apply. Memory and
disk-pressure checks prevent new work from exhausting the computer. Each worker
runs the unchanged scientific search in a separate process, with BLAS threads
limited to one and a twenty-minute active wall budget. Numerical processes stay
warm between searches to avoid repeated library startup; they are recycled after
16 searches or when retained memory exceeds 2.5 GiB. Completed searches sync
independently so a slow upload does not stop
other workers' check-ins, and a free worker requests its next search promptly.
If an enabled idle worker briefly reaches an empty queue before refill, it retries
in two seconds; active, paused and resource-blocked workers retain the normal
ten-second heartbeat interval.
The helper queues packaging and uploads through four shared transfer slots.
The website admits up to four uploads, limited to half its database pool so
controls and heartbeats retain capacity. Waiting searches start transferring as
soon as a slot is free and keep renewing their assignments every ten seconds.
Transient server pressure retains the package for retry. Device heartbeats
remain available during publication.
The server validates up to two evidence packages concurrently outside the
supervisor lock. Claims and heartbeats continue during checksum, JSON and cadence
validation. Each upload has isolated staging; publication rechecks its lease,
receipt and scientific inputs under the lock before the existing journal commits
it. Revocation remains ordered by the website's device-row transaction.
Automatic investigation promotion also releases the queue lock between searches,
reads each result once for all its candidates, and yields its historical scan
after a 250 ms batch. Its cursor resumes until every search has been checked.
Requests reuse a bounded HTTPS connection pool; uploads do not occupy all of its
connections, so heartbeats can continue while evidence is transferring.
While a native helper computes, the server reserves up to 64 MiB for that search
instead of its full evidence allowance. Before accepting an upload it must obtain
the full per-search reservation, with the same validation, evidence quota and
free-disk checks. New compute claims leave a full publication allowance of quota
headroom so a batch of small reservations cannot block every completed upload.
If that capacity is temporarily unavailable, the helper keeps
the completed evidence and renews its assignment while retrying synchronization.
This changes admission scheduling, not the scientific evidence limit.
The server keeps cached initial searches ready independently of slow archive
monitoring, with a buffer of two searches per available local worker and the
existing total queue limit. For a large local pool, set
`EXOPLANET_WORLD_DISCOVERY_NETWORK_SLOTS=8` before launching to allow the supported
maximum of eight concurrent archive requests across this helper's processes.
This keeps per-provider retry/backoff and shared cache locks intact. It affects
only that helper; restart after current searches finish to apply the setting.

On macOS and Linux with an existing C compiler, BLS can use the source-embedded
Astropy 6.1.7 kernel in `app/discovery/bls.py`. It reuses cycle indices along sorted
timestamps and avoids square roots only for scores safely below the current
winner. Periods, durations, cadences, sums, winning scores and tie order are
unchanged. Boundary and near-tie cases use the original arithmetic. A cached
native build is accepted only after exact parity checks against the installed
Astropy wheel, with no fast-math flags. Changed upstream sources, unsupported
inputs, missing compilers or failed verification fall back to ordinary Astropy.
The native source and its BSD license remain in scientific source exports.

Apple Silicon helpers also include an optional Metal BLS backend. The GPU uses
software IEEE-754 binary64 arithmetic, rather than converting the search to
float32. Trial periods run in parallel, cadence sums retain their original order,
and parallel phase windows retain the first winning duration/phase on ties.
Runtime parity probes check all seven periodogram arrays against pinned Astropy
before a process can use Metal. Small batches and large phase tables stay on CPU.
Only one process submits BLS GPU work at a time; other workers immediately use
the CPU, without waiting for the device. GPU failures fall back to the CPU.

The default `EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND=auto` requires a local benchmark
qualification. Without one, it uses the existing CPU implementation. The
qualification records the device, implementation, OS, exact scientific-output
checks and worker-pool speed. It is accepted only after repeated full-pool wins
and at least a 5% median throughput improvement. `cpu` explicitly disables GPU
use; `metal` is a benchmark override that retains the correctness checks, input
bounds, and nonblocking device coordination.

`scripts/benchmark-discovery-gpu.py` replays retained enhanced cadence tables with
the same CPU and GPU inputs, full reference and expanded searches, lossless
cadence storage, and LEO flux vetting. It bypasses the disposable search cache,
warms every worker, alternates engine order, and compares complete scientific
result hashes. It does not contact archives or upload results. Stop assigning
new local searches and let current work sync before benchmarking. For example:

```sh
python scripts/benchmark-discovery-gpu.py /path/to/curve-*-enhanced.npz \
  --workers 14 --repeats 3 --output gpu-benchmark.json \
  --qualify-root "/path/to/helper-data/work"
```

Restart the helper after changing its qualification or backend setting. The
result telemetry records actual GPU calls, periods, elapsed GPU time, contention
fallbacks, and GPU errors. All Metal bridge/shader sources and third-party
licenses travel in the existing scientific source bundles. The server's result
format, ownership, validation, and pause controls use the existing protocol.

The server resolves complete host-product listings and available TIC stellar
metadata before returning a new assignment, outside the queue lock and HTTP
request pool. At most two preparations run at once; repeated polls reuse the
same attempt and return promptly while its lease is renewed. Optional preparation
stops starting further host lookups after 30 seconds; an in-flight lookup keeps
its normal archive timeout. The helper
validates and records that snapshot, then applies the same latest-eight-sector
plus requested-sector selection and numerical checks. Missing or stale metadata
falls back to the ordinary archive lookup. This avoids repeatedly contacting an
archive endpoint that may be unreachable from a particular computer.

After an accepted upload, the helper remembers immutable catalog hashes already
held by that server. Later packages reference those catalogs; the server verifies
their complete bytes and provenance before accepting the result. If a retained
catalog is unavailable, the helper retries with a full package. Cadence evidence
and search results are always transferred. The server caches catalog semantic
validation by both canonical identity and verified byte hash. Every upload still
hashes its complete evidence, and every referenced dependency must be present in
that upload's evidence. This avoids reparsing unchanged catalogs without trusting
file timestamps or omitting checks. The bounded cache retains only dependency
hashes, not parsed catalogs. `scripts/benchmark-discovery-sync.py` replays retained
packages against a trusted Git revision without publishing them; measured output
is in `docs/discovery-sync-benchmark.json`.
Storage admission also wakes as soon
as released reservations make room, while retaining the evidence quota and free
disk floor.

Enabling discovery from the unlocked website grants that paired device access to
shared search assignments until paused, disconnected, or its connection expires.
The helper does not receive server secrets or access other accounts' private jobs.
Its discovery heartbeat is distinct from ordinary observation synchronization.
The ARM64 Linux server uses `batman-package` 2.5.2; macOS uses the approved 2.5.3
pin. Admission permits this declared platform difference, while each assignment
and uploaded result retains its actual software versions. Other package versions
and the scientific source fingerprint must match exactly.
Older helpers remain usable for observations but must be updated to contribute
discovery. After a science release, finish any assigned old search, then replace
the extracted helper while preserving its private data folder.

### Discovery implementation and checks

Discovery reuses the existing local-device authentication and opt-in local
execution feature. There is **no additional PostgreSQL migration or production
dependency requirement**. Server-owned device preferences and durable assignments
live in the existing private discovery runtime. The server retains the queue and
canonical evidence; neither SQLite files nor runtime directories are synchronized.
Result validation checks paths, sizes, checksums, numerical array types, assignment,
configuration and software provenance. It does not independently certify the
scientific correctness of a trusted computer's calculations.

The helper uses outbound HTTPS only. Normal release packaging includes the new
client and the website controls. Relevant checks are `scripts/test-local-execution.mjs`,
`services/worker/tests/test_discovery_remote.py`,
`services/worker/tests/test_discovery_remote_slots.py`, and the existing discovery and
local-helper suites. The remote tests cover exclusive claims, account/device
isolation, global/device pause, lost responses, lease expiry, restart recovery,
interrupted publication, corrupt packages, concurrent per-device claims and
shared-survey follow-up. Each worker slot has its own attempt and lease, so an
expired or interrupted search cannot overwrite a sibling worker's result.

## Contributing to Moons

The website's **Moons** tab is separate from Discover. Open the local workspace,
connect your account, then choose **Start Moons**. Merely opening either workspace
does not start a Moons worker. The helper can continue while the website is closed;
keep the helper running and your computer awake. **Pause Moons** stops numerical
work and saves its latest available checkpoint for another contribution.

Moons defaults to one CPU worker and a 2 GiB RAM allowance. Pause before changing
the worker count or RAM per worker. Available choices respect this computer's CPU
and physical memory. Each Moons worker reserves one of the helper's Discovery
slots; observation reductions take priority over both surveys. The website's
browser worker also shares a single background-computation allowance across
Moons, Discover and other tabs. Browser orbital fits are optional because native
fits are substantially faster for this workload.

Only assigned light-curve batches are downloaded. Native workers share a 1 GiB
input cache, reserve transfer space before downloading and leave at least 1 GiB
free on disk. Unused cached inputs expire after one hour; active inputs remain
pinned. The cache is separate from observations and discovery evidence. Temporary
task contexts are removed after acceptance; an unacknowledged completed result is
kept for an exact retry for up to 24 hours within a 32 MiB allowance. Active task
prerequisites have a separate 64 MiB allowance per worker. Checkpoints and accepted scientific
summaries live in the website's durable Moons ledger. A disconnected helper stops
fitting after it can no longer renew its assignment, preventing continued stale
computation. Interrupted transfers resume with byte ranges and checksum checks.

Contributor credit counts accepted tasks. Independent orbital fits deliberately
go to another contributor and are separate work. A fitted moon remains a hypothesis:
inspect convergence, reserved-transit predictions, alternatives and conditional
injection/null controls on the planet's evidence page. Neither an unfinished fit
nor a quiet light curve establishes that the planet has no moon.

After a Moons science update, replace the extracted helper with the current
download and restart it. Existing runtime data and the private Python environment
can remain; unchanged dependencies do not need reinstalling.

## Automatic asteroid search

In the local workspace, **Start asteroid search** searches public DECam fields
continuously (see [Automatic search](asteroids-feed.md#automatic-search)). Each
worker slot downloads one field at a time (under 160 MiB), runs the same pixel
pipeline as the browser in an isolated child process and deletes its scratch
copy after the upload. Worker choices respect CPU count and allow about 1.5 GiB
of RAM per worker; pause to change them. Each asteroid worker reserves one
Discovery slot, and observation reductions take priority. If the website's
science version changes, the helper pauses itself until it is replaced with the
current download.

## Operator activation

The feature is opt-in and does not apply a database migration at startup.
Review and apply `docs/migrations/local-execution.sql` to the intended database,
then set `EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED=true` in the private web environment.
This is an additive migration; no observations or results are deleted.
Build the helper with `npm run build:local` (also part of `npm run build`). Its
download is included in the existing native web release archive. Production must
continue through the committed-main native release process documented in
`docs/automatic-deployment.md`; this feature does not require a privileged receiver
change or per-release server dependency installation.

The helper listens only on IPv4 loopback, rejects unrecognized Host/Origin values,
requires a SameSite Strict HttpOnly local session, and has no CORS allowance.
Device bearer tokens stay in owner-only local runtime files; PostgreSQL stores
their hashes. One-time pairing codes expire after ten minutes. Results are bound
to user, device, observation, attempt, source digest, pinned EXOTIC version and
worker source digest. Stale attempts, revoked connections and protected AAVSO
submissions cannot be overwritten. ZIP members, types, sizes, hashes and native
report ownership are checked before publication. Raw FITS and executable/pickle
formats are excluded. File checksums and provenance are records of local input,
not remote attestation of an untrusted computer.

## Development

Run `npm run build:local` to generate `.local-build/exoplanet-world-local` and the
download ZIP. With a Python 3.11 environment containing the worker requirements
and `httpx==0.28.1`, start the built helper with:

```sh
python3.11 .local-build/exoplanet-world-local/launch.py --no-install \
  --server http://localhost:3000 --data-root /tmp/exoplanet-local-dev
```

Only explicit application sources and generated static assets are packaged.
Private environment files, runtime observations and secrets are never included.
