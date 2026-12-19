# Native production deployment

The canonical source is `KTMAnimations/exoplanet-world`, branch `main`, checked
out at `/Users/jdoe/exoplanet-world`. `transitbridge` is read-only history.

GitHub workflows are manual-only. Pushing code does not start a build, test job or
deployment. The normal release path uses `scripts/manual-release.py`, with no
GitHub Actions jobs or successful GitHub CI run required. This is the current
operator-approved release path, including when Actions billing is unavailable.
Run the relevant checks locally and fix test failures before releasing. Do not
wait for a GitHub check or request another CI-bypass approval for an already
authorized deployment. The operator's Linux ARM64 host builds an
archive of committed `origin/main` in a temporary workspace, then the existing
deployment receiver verifies and activates the release. Local edits are excluded.
Node dependencies are shared by Node major version and package/lockfile hash under
the unprivileged operator's `~/.cache/exoplanet-world-native-build`; temporary source/build trees
are removed afterward. Verified build outputs and the Next.js compilation cache
persist separately from those source trees. Only the two newest dependency caches are retained.
The builder never loads the production environment or uses its application tree.
Git source archives and packaged frontends omit `docs/reports`, whose index links
historical evidence preserved in a pinned research archive tag.
They also omit service test programs and `scripts/test-*`; run these checks
from the Git checkout before release. Runtime sources, build scripts and the
instrument inventory fixtures used by the release audit remain. Other worker test
fixtures and offline benchmark scripts remain in Git and are omitted
from the production package.
The Oracle application remains native systemd/PostgreSQL. Python 3.11 service
environments remain shared by requirements hash. No privileged receiver updates
or database changes are performed by the manual release command.

## Agent quick start

Work in `/Users/jdoe/exoplanet-world`. Run the relevant local checks, commit
only the intended changes and push `main` first. The release command fetches and
builds `origin/main`, so unpushed commits and local edits are excluded.

This laptop's operator connection is configured in
`runtime/native-release-operator.json`, which is ignored by Git. It contains
`host` and `identity` (an absolute path to the existing SSH key), not key contents.
Read that existing file; do not ask the user to provide the connection again or
commit its contents. From the repository root:

```sh
EXOPLANET_RELEASE_HOST="$(python3 -c 'import json; print(json.load(open("runtime/native-release-operator.json"))["host"])')"
EXOPLANET_RELEASE_IDENTITY="$(python3 -c 'import json; print(json.load(open("runtime/native-release-operator.json"))["identity"])')"
# One coordinator serializes requests on this laptop and coalesces completed work.
python3 scripts/manual-release.py release --host "$EXOPLANET_RELEASE_HOST" \
  --identity "$EXOPLANET_RELEASE_IDENTITY"
```

`release` runs build, verify and deploy against the same archive. If main advances,
it rebuilds the latest revision using cached stages. Concurrent requests on this
laptop share a coordinator lock; a waiting request checks the live SHA and health
before reusing a completed deployment. Do not start separate build pipelines from
other sessions while a coordinated release is running.

The individual `build --output ARCHIVE`, `verify --archive ARCHIVE` and
`deploy --archive ARCHIVE` commands remain available for inspecting a release
before deployment. They preserve the latest-main check. The native builder shares
completed archives by SHA across all callers, including different computers.
Verification and deployment read the checksum-matched archive on the operator
host when available; a missing or damaged remote copy falls back to uploading
the validated local archive. The existing privileged receiver is unchanged.

Helper and science outputs use source/dependency hashes and verified file
manifests. Browser JavaScript still rebuilds for each source revision. Next.js
retains `.next/cache` by dependency hash, without copying previous application
source or private environment settings into a build. Logs identify cache hits
and report build-stage timings. The first build primes these caches.
The production host has two disks. The 45 GB system disk holds the releases, the
native toolchain and other projects; `/opt/exoplanet-world/runtime` is a separate
49 GB data disk. The build cache (`~/.cache/exoplanet-world-native-build`, about
3.6 GB) is on the system disk, so the 3 GiB free-space check before a build
measures that disk. From 25 Nov to 18 Dec 2026 it was a link to the data disk; it
moved back when observation data left that disk under 3 GiB free. When a release
reports too little space, run `df -h / /opt/exoplanet-world/runtime` first to see
which disk is short: runtime data never fills the system disk, and the build cache
can move to whichever disk has room.

Only four completed archives and two versions of each build-stage cache are kept;
these are disposable operator-owned build files, never runtime observations.

Validation on the Linux ARM64 operator host (2026-10-29), with a subsequent UI
revision exercising cache reuse:

| Stage | Cold cache | Warm cache |
| --- | ---: | ---: |
| Science bundles and bytecode index | 92.0 s | Cache hit; generation skipped |
| Next.js build, including type checking and page generation | 71.9 s | 23.0 s |

A second concurrent `release` request waited for the coordinator, confirmed the
live revision and health, and returned without another build or deployment.
Both verify and deploy used the archive retained on the operator host, avoiding
two additional uploads of the approximately 100 MB archive. These timings are
one measured run, not a release-time guarantee; packaging, transfer, queue time
and waiting for active observations are additional.

After deployment, check the release and services:

```sh
ssh -i "$EXOPLANET_RELEASE_IDENTITY" -o IdentitiesOnly=yes -o BatchMode=yes \
  -o StrictHostKeyChecking=yes -o ConnectTimeout=15 "$EXOPLANET_RELEASE_HOST" \
  'sudo -n readlink /opt/exoplanet-world-releases/current; sudo -n systemctl show exoplanet-world-web exoplanet-world-worker exoplanet-world-submission -p ActiveState -p SubState -p WorkingDirectory'
curl --fail --silent --show-error https://exoplanet.world/api/health
```

Confirm the live SHA matches the built revision and verify the changed behavior.
The receiver restarts only changed services, so an unchanged service may still
use an earlier release directory while remaining healthy.

On another machine without the local operator file, use an authorized operator
connection explicitly:

```sh
python3 scripts/manual-release.py build --host OPERATOR@HOST \
  --identity /path/to/operator-key --output /tmp/exoplanet-release.tar.gz
python3 scripts/manual-release.py verify --host OPERATOR@HOST \
  --identity /path/to/operator-key --archive /tmp/exoplanet-release.tar.gz
python3 scripts/manual-release.py deploy --host OPERATOR@HOST \
  --identity /path/to/operator-key --archive /tmp/exoplanet-release.tar.gz
```

The operator account needs native Linux ARM64 Node 22 or 24, npm, Python and existing
noninteractive sudo access to `/usr/local/sbin/exoplanet-world-deploy`. Builds run
unprivileged at reduced CPU priority and require at least 3 GiB free before the
build; only the reviewed receiver performs deployment. SSH host checking
stays enabled. An archive becomes stale if `main` advances; build again rather
than deploying an older revision. The commands run the production build and
packaged Sharp smoke check, without running the full test suites.
Before building, the native command also runs the quick offline LCO instrument
inventory check. It compares shared worker/submission definitions and public FITS
hardware expectations without contacting an external service or running EXOTIC.

Scientific runtime libraries use cached Brotli compression in the release.
Every decompressed library retains its original pinned checksum. The runtime API
negotiates Brotli or uncompressed bytes; existing downloaded helpers still get
valid gzip files at their original `.gz` URLs. Native readers accept either
format. Bokeh uses the same verified wheel. No scientific libraries or runtime
data are removed, and the receiver's 100 MiB limit is unchanged. Build logs report
the final archive size and remaining headroom. Regression checks:
`node --experimental-strip-types --test scripts/test-science-runtime-asset.mjs`.

The frontend archive includes the self-hosted browser science runtime. Packaging
omits the separate browser build-input wheels from the production source tree
and Next's traced standalone frontend;
their verified compiled code is already included in the frontend's Python bundle.
The wheels remain in Git and in the isolated build workspace. Packaging
keeps Sharp's native glibc build for the build/production architecture, removes its
unused optional musl/WASM fallbacks, and checks a PNG conversion using the
packaged dependency. The source tree’s duplicate `public/` assets are omitted from the temporary
release only after every file matches the copy in `.native/web/public/` by
SHA-256. The web server serves that verified frontend copy.
This keeps releases within the existing receiver limits.
Historical Discovery reports and benchmark evidence remain in the pinned tag
linked from [the research archive index](reports/README.md). The index is excluded
from source/release archives by `.gitattributes`. Deployment instructions and runtime source
remain in the archive. The receiver's reviewed upload limit is unchanged.

## Services and private state

- `exoplanet-world-web`: Next standalone server, loopback port 3000.
- `exoplanet-world-worker`: EXOTIC/FastAPI, loopback port 8001.
- `exoplanet-world-submission`: AAVSO/FastAPI, loopback port 8002.
- `postgresql@17-main`: native PostgreSQL 17, loopback port 5432.
- Cloudflare's existing tunnel still forwards to port 3000; no DNS change.

Service accounts are unprivileged, source/dependencies are root-owned, and systemd
restricts filesystem writes to each service's needed runtime directories. Private
configuration is in `/opt/exoplanet-world/.env` and root-only per-service files under
`/etc/exoplanet-world`. Database files are under `/var/lib/postgresql/17/main`.
Uploads, results and the EXOTIC reference cache stay in
`/opt/exoplanet-world/runtime`. `/data` and `/work` are compatibility symlinks for
existing initialization files, not duplicate datasets. Do not commit private data.

Completed observations with a confirmed AAVSO receipt are compacted during idle
worker maintenance. Their entire `output/` tree is stored losslessly in the
private `results.zip`; SHA-256 verification and an atomic, durable archive publish
precede removal of identical loose copies. Plots, scientific values and artifact
URLs continue to read individual ZIP members without extracting the tree. The
public download still applies the scientific allowlist and report privacy filter;
the private storage archive is never published directly.

A package, refit or new reduction restores the original bytes when ordinary files
are needed. Restored results stay loose for an hour to cover browser submission
work, then compact again while idle. Settings, logs, source-retention rules,
submission packages, job records and previous attempts are preserved. Per-job
`results-storage.json` records file counts and logical/allocated before-and-after
sizes. Existing submitted observations use this same maintenance path; no database
migration or privileged receiver change is required.

## Deployment controls

The SSH receiver is root-owned `/usr/local/sbin/exoplanet-world-deploy`, installed
from reviewed `scripts/deploy-release.py`. The dedicated SSH key accepts only
`deploy/verify <commit SHA> <archive SHA256>` or `probe`; no shell or forwarding.
The receiver checksum-checks and bounds archives, rejects private files and links,
checks the frontend SHA/architecture, waits for work affected by the changed services, restarts only changed
services, and restores previous service configuration on a failed health check.
Changes to this privileged receiver require operator installation; normal pushes
never overwrite it. Native PostgreSQL/schema changes also require operator review.

The optional **CI**, **Desktop helper validation** and **Deploy production**
GitHub workflows run only with **Run workflow**. They can still be used when
GitHub billing is available, but are not required for the native release path.
Manual GitHub CI runs the web, native worker, browser science and submission
checks; the desktop matrix is separate. Dependency downloads are cached and jobs
have time limits. Do not enable automatic push/PR jobs without an explicit request.

- Pushes, pull requests and completed CI runs never start deployments automatically.
- Actions → **Deploy production** → **Run workflow** → `verify_only` validates
  packaging/SSH without changing services. Manual runs require successful CI for
  the current main revision. Older commits are ignored once newer main exists.
- Deployments serialize and wait up to 30 minutes for work belonging to services
  being restarted. Web-only changes wait for uploads and AAVSO submissions, not
  worker reductions or plate solves. Worker changes wait for uploads, queued or
  running reductions and plate solves; submission changes wait for submissions.
  A reduction running in a browser is not waited for while EXOTIC computes, since
  it needs nothing from the server and reports its progress again after the
  restart, nor once it has not checked in for two minutes. One saving its results
  is waited for.
  This service-aware behavior requires explicit operator review and installation
  of the updated receiver; a normal application release does not install it.
- While a deployment waits, and through the restart, the receiver asks for no new
  work: it writes the time its request lapses to `runtime/work/.draining` and
  renews it every 20 seconds. The worker then refuses new imports, inspections,
  runs, refits and input restores with "The site is updating", the site refuses
  uploads and archive imports the same way, and auto mode begins no further
  observation. Work already running finishes. The receiver removes the file when
  it is done or gives up; a receiver that dies stops being obeyed within two
  minutes. A job database the worker is writing counts as busy, not as a failure.
  A browser tab loaded before this behavior shipped keeps starting browser runs
  until it is reloaded.
- Restarting the submission service ends active human verification screens. Verified
  cookie sessions can be restored; completed submission outcomes are kept privately
  under `runtime/submission-cache/submission-outcomes`. Reopening observations
  reconciles those outcomes into the existing job and attempt records.
- `/opt/exoplanet-world-releases/current` identifies the live commit; `previous`
  identifies its rollback predecessor. Schema rollback is not automatic.

GitHub secrets remain `DEPLOY_SSH_PRIVATE_KEY` and `DEPLOY_SSH_KNOWN_HOSTS`; variables
remain `DEPLOY_HOST` and `DEPLOY_USER`. API/email/session secrets stay on the server.

## Storage retention

After a healthy deployment and daily via `exoplanet-world-maintenance.timer`, keep
the three newest source/frontend releases plus any older current/previous or
service-referenced release needed for a safe rollback. Retain only their dependency
environments and Chromium versions. Stale incoming deployment folders expire after
24 hours. The maintenance script takes the deployment lock and never deletes
original runtime observations/results, database files, private configuration or migration backups.
The worker separately prunes regenerable preview caches, completed reduction
staging files, and FITS inputs after confirmed AAVSO submission; see [storage retention](storage-retention.md).

System journals are capped at 200 MB persistent/50 MB runtime, with seven-day
retention. GitHub frontend artifacts expire after three days. pip/uv installation
caches are disabled. Deployments refuse to start below 1 GiB free space. Unsubmitted
observations and saved scientific results are not auto-expired; FITS inputs of
confirmed submitted observations expire under the worker retention policy. Inspect disk with `df -h /`.

## Zero-downtime web restarts

Every release restarts `exoplanet-world-web`, and until 3 November 2026 the
port was closed for the few seconds between the old process exiting and the
new one listening, which Cloudflare showed as a 502. The fix is systemd socket
activation. `scripts/package-native-web.mjs` prepends `scripts/socket-prelude.cjs`
to the standalone `server.js`: when systemd passes a listening socket
(`LISTEN_FDS`, `LISTEN_PID`), the server accepts on file descriptor 3 instead
of binding `PORT`; without those variables it behaves as before, so the same
package runs with or without the socket unit. `scripts/test-socket-prelude.mjs`
covers both paths.

The operator installs the socket once (root-owned, outside the release path):

```ini
# /etc/systemd/system/exoplanet-world-web.socket
[Socket]
ListenStream=127.0.0.1:3000
Backlog=1024
NoDelay=true
[Install]
WantedBy=sockets.target

# /etc/systemd/system/exoplanet-world-web.service.d/socket.conf
[Unit]
Requires=exoplanet-world-web.socket
After=exoplanet-world-web.socket
```

Switching on needs one last stop, because the running server owns the port:
`systemctl daemon-reload && systemctl stop exoplanet-world-web && systemctl
enable --now exoplanet-world-web.socket && systemctl start exoplanet-world-web`.
From then on the receiver's `systemctl restart exoplanet-world-web` leaves the
socket open: connections queue in the kernel backlog during the restart and are
served by the new process, so a release costs a pause of a few seconds instead
of refused connections. Only releases that carry the prelude may run under the
socket; an older `server.js` would try to bind port 3000, fail with
`EADDRINUSE`, and the service would not start. The worker on port 8001 is not
socket-activated: the web layer's calls to it fail for a few seconds while it
restarts, which the UI reports per request rather than as a dead site.
