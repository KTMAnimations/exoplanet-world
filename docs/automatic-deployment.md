# Native production deployment

Source is `KTMAnimations/exoplanet-world`, branch `main`. Production is native systemd services and PostgreSQL on Linux ARM64.

Pushing starts nothing. Releases go through `scripts/manual-release.py`. GitHub Actions and a green GitHub CI run are not required. Run the relevant checks locally and fix failures first.

The operator host builds committed `origin/main` in a temporary workspace, and the existing receiver verifies and activates the archive. Local edits are excluded. The builder never reads the production environment or application tree. Node dependencies are cached by Node major version and lockfile hash in the operator's `~/.cache/exoplanet-world-native-build`; the two newest are kept. Verified build outputs and the Next.js cache persist separately. Python 3.11 environments are shared by requirements hash.

## Release quick start

Push `main` first. The command builds `origin/main`, so unpushed commits and local edits are not released.

On the release laptop the operator connection is in `runtime/native-release-operator.json` (ignored by Git; `host` and the path of the SSH key as `identity`). Read it. Never commit it or the key. From the repository root:

```sh
EXOPLANET_RELEASE_HOST="$(python3 -c 'import json; print(json.load(open("runtime/native-release-operator.json"))["host"])')"
EXOPLANET_RELEASE_IDENTITY="$(python3 -c 'import json; print(json.load(open("runtime/native-release-operator.json"))["identity"])')"
# One coordinator serializes requests on this laptop and coalesces completed work.
python3 scripts/manual-release.py release --host "$EXOPLANET_RELEASE_HOST" \
  --identity "$EXOPLANET_RELEASE_IDENTITY"
```

`release` runs build, verify and deploy against the same archive and rebuilds on the latest revision if main advances. Concurrent requests share a coordinator lock; a waiting request checks the live SHA and health and reuses a finished deployment. Do not start another release pipeline while the coordinator runs.

For staged review, run `build --output ARCHIVE`, `verify --archive ARCHIVE` and `deploy --archive ARCHIVE`. They keep the latest-main check. Archives are shared by SHA between callers. Verify and deploy use the archive already on the operator host when it matches the checksum, and upload the local copy otherwise.

After deploying, check the release and services:

```sh
ssh -i "$EXOPLANET_RELEASE_IDENTITY" -o IdentitiesOnly=yes -o BatchMode=yes \
  -o StrictHostKeyChecking=yes -o ConnectTimeout=15 "$EXOPLANET_RELEASE_HOST" \
  'sudo -n readlink /opt/exoplanet-world-releases/current; sudo -n systemctl show exoplanet-world-web exoplanet-world-worker exoplanet-world-submission -p ActiveState -p SubState -p WorkingDirectory'
curl --fail --silent --show-error https://exoplanet.world/api/health
```

Confirm the live SHA matches the build and test the changed behavior. The receiver restarts only changed services, so an unchanged service can still point at an older release directory.

Without the local operator file, pass an authorized connection explicitly:

```sh
python3 scripts/manual-release.py build --host OPERATOR@HOST \
  --identity /path/to/operator-key --output /tmp/exoplanet-release.tar.gz
python3 scripts/manual-release.py verify --host OPERATOR@HOST \
  --identity /path/to/operator-key --archive /tmp/exoplanet-release.tar.gz
python3 scripts/manual-release.py deploy --host OPERATOR@HOST \
  --identity /path/to/operator-key --archive /tmp/exoplanet-release.tar.gz
```

## Build host requirements

- Native Linux ARM64 with Node 22 or 24, npm and Python.
- Noninteractive sudo to `/usr/local/sbin/exoplanet-world-deploy`.
- At least 3 GiB free before a build. Builds run unprivileged at reduced CPU priority. SSH host checking stays on.
- An archive is stale once `main` advances. Build again.

The commands run the production build and a packaged Sharp smoke check, not the full test suites. They also run the offline LCO instrument inventory check (shared worker and submission definitions against public FITS hardware expectations).

The host has two disks: the system disk (releases, toolchain, build cache) and a data disk at `/opt/exoplanet-world/runtime`. The 3 GiB check measures the system disk. If a release reports too little space, run `df -h / /opt/exoplanet-world/runtime` before deleting anything. Runtime data does not fill the system disk, and the build cache can live on either disk.

Caches: four completed archives and two versions of each build-stage cache are kept. These are disposable build files, never runtime data. Science bundles and the bytecode index are cached by source hash with file manifests. Browser JavaScript rebuilds for each revision. The first build primes the caches.

## What the archive contains

- Omitted: `docs/reports`, service test programs, `scripts/test-*`, other worker test fixtures, offline benchmark scripts and the browser build-input wheels. Run tests from the Git checkout. Runtime sources, build scripts and the LCO inventory fixtures stay.
- Frontend: duplicate `public/` assets are dropped only after every file matches `.native/web/public/` by SHA-256. Sharp keeps only the native glibc build, with a PNG conversion check.
- Scientific runtime libraries ship Brotli-compressed with their original pinned checksums. The runtime API serves Brotli or uncompressed bytes, and existing `.gz` URLs still return gzip. Build logs show archive size and headroom against the receiver's 100 MiB limit. Check: `node --experimental-strip-types --test scripts/test-science-runtime-asset.mjs`.
- Historical reports live in a pinned tag; see [reports/README.md](reports/README.md).

## Services and private state

- `exoplanet-world-web`: Next standalone server, loopback 3000.
- `exoplanet-world-worker`: EXOTIC and FastAPI, loopback 8001.
- `exoplanet-world-submission`: AAVSO and FastAPI, loopback 8002.
- `postgresql@17-main`: loopback 5432.
- The Cloudflare tunnel forwards to port 3000.

Service accounts are unprivileged and source and dependencies are root-owned. systemd limits writes to each service's runtime directories (`deploy/systemd/`). Private settings are in `/opt/exoplanet-world/.env` and root-only files under `/etc/exoplanet-world`. Database files are under `/var/lib/postgresql/17/main`. Uploads, results and the EXOTIC reference cache are in `/opt/exoplanet-world/runtime`. `/data` and `/work` are compatibility symlinks. Never commit private settings or runtime data, and keep them out of release archives.

## Deployment receiver

The receiver is root-owned `/usr/local/sbin/exoplanet-world-deploy`, installed from reviewed `scripts/deploy-release.py`. Its SSH key accepts only `deploy` or `verify <commit SHA> <archive SHA256>`, or `probe`. No shell, no forwarding. It checks and bounds archives, rejects private files and links, checks frontend SHA and architecture, restarts only changed services and restores the previous service configuration if the health check fails.

Receiver changes, privileged installs, database or schema changes and emergency recovery need operator review. A normal push or release never overwrites the receiver or touches the database. Schema rollback is not automatic.

The receiver waits up to 30 minutes for work in the services it will restart:

- Web changes wait for uploads and AAVSO submissions.
- Worker changes wait for uploads and queued or running reductions and plate solves.
- Submission changes wait for submissions.
- A browser-side reduction is not waited for while EXOTIC computes, or once it has not checked in for 2 minutes. One saving results is.

While it waits and restarts, the receiver writes its expiry time to `runtime/work/.draining` and renews it every 20 seconds. The worker then refuses new imports, inspections, runs, refits and restores with "The site is updating". The site refuses uploads and archive imports, and auto mode starts nothing. Running work finishes. The receiver removes the file at the end or when it gives up, and a dead receiver stops being obeyed within 2 minutes. A job database being written counts as busy. A tab loaded before this shipped keeps starting browser runs until reloaded.

Restarting the submission service ends active verification screens. Verified cookies are restored, and finished outcomes stay under `runtime/submission-cache/submission-outcomes` and are reconciled into job records when reopened.

`/opt/exoplanet-world-releases/current` is the live commit and `previous` its rollback.

## Storage and maintenance

`exoplanet-world-maintenance.timer` runs daily and after a healthy deploy. It keeps the three newest releases plus any current, previous or service-referenced release, their dependency environments and Chromium versions. Stale incoming folders expire after 24 hours. It holds the deployment lock and never deletes runtime observations or results, database files, private settings or migration backups. Journals are capped at 200 MB persistent and 50 MB runtime, with 7-day retention. pip and uv caches are off. Deploys refuse to start below 1 GiB free. Worker-side retention is in [storage retention](storage-retention.md).

## Zero-downtime web restarts

`scripts/package-native-web.mjs` prepends `scripts/socket-prelude.cjs` to the standalone `server.js`. When systemd passes a socket (`LISTEN_FDS`, `LISTEN_PID`) the server accepts on file descriptor 3 instead of binding `PORT`. Without them it binds normally. `scripts/test-socket-prelude.mjs` covers both.

The operator installs the socket once:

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

Switch over with one stop, because the running server holds the port:

```sh
systemctl daemon-reload && systemctl stop exoplanet-world-web && systemctl enable --now exoplanet-world-web.socket && systemctl start exoplanet-world-web
```

After that, restarts leave the socket open and connections queue for a few seconds. Only releases that carry the prelude can run under the socket; an older `server.js` fails with `EADDRINUSE`. The worker on 8001 is not socket-activated, so web calls to it fail briefly during its restart.

## GitHub workflows

**CI**, **Desktop helper validation** and **Deploy production** run only from Actions with **Run workflow**. Do not enable automatic push or PR jobs unless asked. **Deploy production** needs a successful manual CI run for the current `main`, and `verify_only` checks packaging and SSH without changing services. Secrets: `DEPLOY_SSH_PRIVATE_KEY`, `DEPLOY_SSH_KNOWN_HOSTS`; variables: `DEPLOY_HOST`, `DEPLOY_USER`. API, email and session secrets stay on the server. None of this applies to `scripts/manual-release.py`.
