# Native production deployment

The canonical source is `KTMAnimations/exoplanet-world`, branch `main`, checked
out at `/Users/kaivaid/exoplanet-world`. `transitbridge` is read-only history.

Push to `main` → CI passes → **Deploy production** downloads the frontend artifact
from that exact successful CI run and sends source + artifact over restricted SSH.
The Oracle host runs native systemd services, not Docker. Next.js is built on an
ARM64 Linux GitHub runner matching the host; the server never installs npm build
dependencies or accumulates container images. Python 3.11 environments are shared
by requirements hash and only installed when dependencies change. AAVSO needs
Chromium only, not a multi-browser Playwright container.

The frontend archive includes the self-hosted browser science runtime. Packaging
keeps Sharp's native glibc build for the CI/production architecture, removes its
unused optional musl/WASM fallbacks, and checks a PNG conversion using the
packaged dependency. This keeps releases within the existing receiver limits.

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

Automatic CI runs the web build/tests, native ARM64 worker tests and Linux
submission tests. Pushes run CI only on `main`; pull requests get their own run,
and newer commits cancel superseded CI runs. Python package downloads are cached
and jobs have explicit time limits. The higher-cost macOS/Windows helper matrix
is manual-only: Actions → **Desktop helper validation** → **Run workflow** before
releasing desktop helper changes. It is independent of the website deployment
gate, so ordinary site edits no longer run both desktop platforms. This reduces
future Actions usage; it does not clear an account billing or budget restriction.

- `[skip deploy]` runs CI without automatically deploying.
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
