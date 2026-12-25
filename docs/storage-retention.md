# Storage retention

Retention never deletes observations, results, receipts or database records. It removes inputs and regenerable caches.

## Source files

- Server source files expire after 6 hours without use. This covers ready uploads, failed or cancelled runs and unfinished downloads.
- After a completed reduction they expire after 1 hour. Only a repeat reduction needs them.
- A report uploaded for a refit stays 24 hours.
- Opening an observation and real interaction renew the period. Status polling does not. Running imports, reductions, frame preparation and image aids protect their inputs.
- Maintenance runs every 5 minutes and checks an observation before opening it.

An expired observation stays in its owner's list with selections, exclusions, WCS, fitted outputs, packages, receipts and database rows. Opening an expired archive observation offers **Get data again**, which re-downloads the saved selection under the same ID. Custom uploads ask for the original ZIP or TXT; its SHA256 and size must match. Restored frames are checked against saved per-frame checksums. A failed restore stays recoverable, and a retry renews retention.

Before removing inputs the worker snapshots review and WCS state and the verified LCO observing setup, and keeps archive manifests. The web service removes only `input.zip` and `input.txt` from its own storage, under the database row lock used to claim a restore.

## After AAVSO receipt

After a completed reduction has a confirmed AAVSO receipt, the web service asks the worker (authenticated endpoint) to clean up. The idle-only pass removes FITS, including compressed FITS, from dataset, staged and calibration directories, plus the input ZIP. Outputs, plots, reports, provenance, settings and receipts stay. A per-job record lets a busy worker defer and an interrupted pass retry. Pending, uncertain and failed submissions never trigger it. Submitted observations cannot be rerun from FITS; download or upload them again.

AAVSO receives the TXT report and a few PNG plots, not the FITS.

Browser observations keep frames in the site's private browser storage. When the account shows a confirmed receipt, the dashboard removes the originals from the browser (after any other tab with it open closes). Saved result, outputs, review snapshot, settings and TXT reports stay.

## LCO imports

Verified FITS stay in the observation's download staging across failures and restarts, so retrying the same observation reuses them. Each retry rechecks the archive and validates saved files. Downloads have per-file time limits. Unfinished imports expire after 6 hours; deleting the observation removes them.

## Deleting an observation

Only a person's request deletes. The worker renames the folder into `.deleting/` in the work root, which is immediate, and a background thread removes the files (`services/worker/app/removal.py`). Space returns when that finishes. The folder name is not an observation id, so retention and listings skip it. Leftovers are removed at startup. In the page the row disappears at once and returns with a reason if the account refuses.

## Account allowance

An account whose unreduced observations hold more than 3 GB of server source files cannot bring more data: archive imports, ZIP uploads and **Get data again** return 409 with `storageLimit: true` until it reduces or deletes something, or sources expire. Completed reductions and browser-held observations do not count. TXT reports are always accepted. The check runs before downloading, so one dataset larger than the allowance can still be imported. Auto mode retries a refused pick as its queue drains. `EXOPLANET_WORLD_SOURCE_LIMIT_BYTES` on the web service changes the limit.

## Generated storage

- `science-input` holds calibrated copies. It is removed after a successful reduction and restaged on the next one.
- `preview-calibration` holds calibration data and compressed display overviews, keyed by source file identity, pixel view and display size. While idle, every 5 minutes the worker evicts the oldest inactive caches down to 2 GiB, or after 7 days. Observations used within an hour, running or queued jobs, unknown jobs and symlinks are protected. Evicted pixels are regenerated.
- `EXOPLANET_WORLD_PREVIEW_CACHE_BYTES` sets the cache budget. `EXOPLANET_WORLD_MIN_FREE_BYTES` (default 1 GiB) stops uploads and heavy processing before they use the reserve.
- `POST /storage/cleanup` on the worker (authenticated) runs the idle-only pass on demand and reports removed bytes. It takes no paths.
- Completed observations with a confirmed receipt are compacted by the worker when idle: the whole `output/` tree goes into a private `results.zip`, SHA-256 verified, then loose copies are removed. Plots and artifact URLs read zip members directly. A package, refit or new reduction restores the files, which stay loose for an hour. Per-job `results-storage.json` records sizes. Public downloads still apply the allowlist.

Release, environment and browser pruning, and journal limits belong to the deployment maintenance timer; see [automatic deployment](automatic-deployment.md#storage-and-maintenance).
