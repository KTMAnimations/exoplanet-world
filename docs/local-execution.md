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
   LCO needs only the connected account; there is no separate access code.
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

## Checks

The helper uses outbound HTTPS only. Normal release packaging includes the
client and the website controls. Relevant checks are `scripts/test-local-execution.mjs`
and the local-helper suites.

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
