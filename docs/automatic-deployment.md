# Native production deployment

The canonical source is `KTMAnimations/exoplanet-world`, branch `main`, checked
out at `/Users/kaivaid/exoplanet-world`. `transitbridge` is read-only history.

GitHub workflows are manual-only. Pushing code does not start a build, test job or
deployment. The normal release path uses `scripts/manual-release.py`, with no
GitHub Actions jobs or successful GitHub CI run required. This is the current
operator-approved release path, including when Actions billing is unavailable.
Run the relevant checks locally and fix test failures before releasing. Do not
wait for a GitHub check or request another CI-bypass approval for an already
authorized deployment. Do not use Docker. The operator's Linux ARM64 host builds an
archive of committed `origin/main` in a temporary workspace, then the existing
deployment receiver verifies and activates the release. Local edits are excluded.
Node dependencies are shared by Node major version and package/lockfile hash under
the unprivileged operator's `~/.cache/exoplanet-world-native-build`; temporary source/build trees
are removed afterward. Only the two newest dependency caches are retained.
The builder never loads the production environment or uses its application tree.
Git source archives and packaged frontends omit `docs/reports`, which contains
offline benchmark evidence retained in the repository rather than runtime inputs.
They also omit service test programs and `scripts/test-*`; run these checks
from the Git checkout before release. Runtime sources, build scripts and the
instrument inventory fixture used by the release audit remain.
The Oracle application remains native systemd/PostgreSQL. Python 3.11 service
environments remain shared by requirements hash. No privileged receiver updates
or database changes are performed by the manual release command.

## Agent quick start

Work in `/Users/kaivaid/exoplanet-world`. Run the relevant local checks, commit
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
EXOPLANET_RELEASE_ARCHIVE="/tmp/exoplanet-release-$(git rev-parse --short HEAD)-$(date +%s).tar.gz"

python3 scripts/manual-release.py build --host "$EXOPLANET_RELEASE_HOST" \
  --identity "$EXOPLANET_RELEASE_IDENTITY" --output "$EXOPLANET_RELEASE_ARCHIVE"
python3 scripts/manual-release.py verify --host "$EXOPLANET_RELEASE_HOST" \
  --identity "$EXOPLANET_RELEASE_IDENTITY" --archive "$EXOPLANET_RELEASE_ARCHIVE"
python3 scripts/manual-release.py deploy --host "$EXOPLANET_RELEASE_HOST" \
  --identity "$EXOPLANET_RELEASE_IDENTITY" --archive "$EXOPLANET_RELEASE_ARCHIVE"
```

Run these commands in order and stop on any failure. `verify` reviews the archive
without changing services; `deploy` activates that same archive through the
installed receiver. No GitHub workflow needs to run. If `main` advances, choose
a fresh archive filename and build the new revision. The receiver can wait up to
30 minutes for active work; do not interrupt observations to force deployment.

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

The frontend archive includes the self-hosted browser science runtime. Packaging
omits the separate browser build-input wheels from the production source tree;
their verified compiled code is already included in the frontend's Python bundle.
The wheels remain in Git and in the isolated build workspace. Packaging
keeps Sharp's native glibc build for the build/production architecture, removes its
unused optional musl/WASM fallbacks, and checks a PNG conversion using the
packaged dependency. This keeps releases within the existing receiver limits.
Historical Discovery reports and benchmark evidence stay in Git but are excluded
from source/release archives by the committed `.gitattributes` export rule; they
are not application runtime inputs. Deployment instructions and runtime source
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

## Deployment controls

The SSH receiver is root-owned `/usr/local/sbin/exoplanet-world-deploy`, installed
from reviewed `scripts/deploy-release.py`. The dedicated SSH key accepts only
`deploy/verify <commit SHA> <archive SHA256>` or `probe`; no shell or forwarding.
The receiver checksum-checks and bounds archives, rejects private files and links,
checks the frontend SHA/architecture, waits for idle work, restarts only changed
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
- Deployments serialize and wait up to 30 minutes for uploads, reductions, plate
  solves and submissions. The idle check isn't a maintenance lock; a request
  arriving in the restart window may need retrying.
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

## One-time migration / recovery

Operator-only `scripts/install-native-host.py prepare` installs Python/PostgreSQL
alongside the live site. Disable the Deploy production workflow during setup,
install the reviewed native receiver, and create root-only
`/etc/exoplanet-world/migration-pending`. While that marker exists, CI deployments
stage native artifacts/dependencies but do not replace live Docker services.

After the staged CI commit exists, run `install-native-host.py cutover <SHA>` as
root. It requires idle work, stops ingress, backs up PostgreSQL/runtime/private
configuration, restores to native PostgreSQL, compares every table's row counts
and content hashes, preserves reference caches and file paths, and checks the
native app on staging port 3001 plus a real Chromium launch before switching the
web service to 3000. Failure restores Docker services and preserves backups.

Only after reviewing successful live checks, run `retire-docker`. It refuses
unrelated containers/volumes, backs up all old app volumes, removes the stopped
containers/images/engine data and uninstalls Docker/containerd. Retired data remains
recoverable in `/opt/exoplanet-world-backups/native-migration-*`; these private
backups are deliberately outside automatic retention. Re-enable Deploy production
and verify a subsequent native deployment. Do not manually deploy dirty source.

The five inactive `news-scraper_*` volumes are outside this project's normal
cleanup scope. `retire-docker --include-news-scraper` is an explicit operator
approval to archive those exact known volumes before retiring the engine. Unknown
containers/volumes still block retirement. Reinstalling/migrating that old project
later requires restoring its archived volume data.
