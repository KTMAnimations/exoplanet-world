# Local helper

Runs EXOTIC reductions on your own computer for observations too big for the browser. Originals stay in a private data folder. Progress and finished reports, plots and diagnostics sync to exoplanet.world over outbound HTTPS. AAVSO sign-in and submission stay on the website. For the no-install option use **Local** on the website (see browser-execution.md in the repository).

## Start

1. Install Python 3.11 (the launcher refuses other versions).
2. Download the helper from Settings, Local computers on the website. Extract the ZIP somewhere writable.
3. Windows: double-click `run-local.bat`. macOS and Linux: run `python3.11 launch.py` in the folder (`run-local.command` also works on macOS).
4. First launch creates a Python environment and installs pinned dependencies, so it needs internet. A C/C++ toolchain may be needed (Xcode Command Line Tools, Visual C++ Build Tools, or your distro compiler).
5. Open `http://127.0.0.1:8765/`. Choose **Connect account**, sign in on the website and approve the connection code (valid ten minutes).
6. Pick a ZIP or report, or import from MicroObservatory or LCO. Review frames, select stars and start EXOTIC. Then use **Review and submit on the website**.

Keep the helper running and the computer awake. Closing the browser tab does not stop a reduction. Stopping the helper does: restart it and rerun, since fits cannot resume.

## Options

    python3.11 launch.py --help

- `--port N`: default 8765, range 1024 to 65535. Reconnect the computer after changing it.
- `--data-root PATH`: private data folder.
- `--server URL`: default `https://exoplanet.world`.
- `--no-browser`, `--no-install`
- `--astap`, `--astap-catalog`, `--solve-field`, `--astrometry-index`: paths to installed plate-solving engines and catalogs.

Default data folder: `~/Library/Application Support/Exoplanet World` (macOS), `%LOCALAPPDATA%/exoplanet-world` (Windows), `~/.local/share/exoplanet-world` (Linux). Keep it when updating the helper. The environment lives in `.venv` inside the extracted folder.

The final fit runs the same WebAssembly UltraNest runtime as the browser. The helper downloads it from the website with checksum verification, and uses Node 22 or 24 if installed, otherwise a private pinned Node. No PostgreSQL or server credentials are needed. An Astrometry.net API key entered in settings stays local.

## Connections and data

- Connections expire after 90 days and can be revoked in website settings. Revoking keeps local data.
- Reconnecting the same account recovers sync through a per-observation recovery key.
- Network loss keeps local results and retries sync.
- Deleting a website run does not delete local originals. A tombstone stops the helper recreating it.
- Archive duplicate warnings are reviewed locally. The website repeats its duplicate checks at submission.

## Security

The helper listens on IPv4 loopback only, rejects unknown Host and Origin headers, uses a SameSite Strict HttpOnly session and allows no CORS. Device tokens are stored in owner-only files, and PostgreSQL holds their hashes. Results are bound to user, device, observation, attempt, source digest, EXOTIC version and worker source digest. Stale attempts, revoked connections and submitted observations cannot be overwritten. ZIP members, types, sizes and hashes are checked before publication, and raw FITS and pickle files are refused.

## Operators and development

Enable with `EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED=true` after applying the additive migration `docs/migrations/local-execution.sql`. Nothing runs at startup. `npm run build:local` (part of `npm run build`) writes `.local-build/exoplanet-world-local` and the download ZIP. Only application sources and static assets are packaged. Release follows `docs/automatic-deployment.md`.

Run a built helper against a dev server:

    python3.11 .local-build/exoplanet-world-local/launch.py --no-install \
      --server http://localhost:3000 --data-root /tmp/exoplanet-local-dev

Needs a Python 3.11 environment with the worker requirements and `httpx==0.28.1`. Tests: `scripts/test-local-execution.mjs`.
