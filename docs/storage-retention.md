# Storage retention

Server source files expire after **24 hours without use**, including ready uploads,
failed/cancelled runs, unfinished archive downloads and completed reductions.
Opening an observation and actual interaction renew this period; background status
polling does not. Imports, reductions, frame preparation and image aids protect
their own inputs until they finish. Maintenance runs every five minutes and also
checks an observation before opening it. Browser-only files remain on the user's
device and do not occupy server storage.

Expiry retains the observation in its owner's list, along with selection/review
settings, exclusions, WCS, fitted outputs, submission packages, receipts and
database records. Opening an expired archive observation shows **Get data again**,
which downloads its saved archive selection under the same observation ID. Custom
uploads show a drop zone for the original ZIP or TXT report. The original SHA256
and size must match before saved selections can be reused. Restored public images
are checked against retained per-frame checksums and frame identities. A failed
restore keeps recovery available; retrying renews the source retention period.

The worker snapshots review/WCS state and verified LCO observing setup before
removing input directories. It keeps public archive manifests and provenance.
The web service removes only `input.zip` and `input.txt` from its separately owned
storage, under the same database row lock used to claim a restore. An uploading
claim cannot be overwritten by status polling. No observations or result files
are deleted by this policy, and it does not apply to discovery evidence.

An AAVSO receipt
is not a raw observation backup: this application sends the final TXT report and a small set
of PNG plots, not the FITS sequence or complete EXOTIC outputs.

After a completed reduction has a confirmed AAVSO receipt, the web service queues
FITS retention cleanup through the authenticated worker endpoint. The idle-only
maintenance pass removes FITS (including compressed FITS) from the dataset and
staged/calibration input directories, and removes the original input ZIP. This
applies to archive imports and user uploads. The worker removes its own extracted
inputs; the web service removes uploaded ZIPs from its separately owned storage.
It leaves outputs, plots, reports,
provenance, settings and receipts intact. A durable per-job retention record
allows busy workers to defer cleanup and interrupted cleanup to retry. Existing
submitted jobs are queued when reconciled, and can be backfilled with the same
endpoint after reviewing their saved receipts. Pending, uncertain and failed
submissions never authorize early deletion. All server inputs remain subject to
the independent 24-hour inactivity policy above.

LCO imports keep completed, checksum-verified FITS privately in the observation's
download staging directory across failures and worker restarts. Retry the same
observation to reuse them. Each retry rechecks the public archive and validates
the saved files before publishing the complete dataset. Downloads have per-file
time limits; a progressing sequence is not stopped after twenty minutes.
After 24 hours without use, unfinished imports expire as well. Deleting the
observation also removes its unfinished import files.

The original FITS are no longer available for rerunning submitted observations;
download them from their source or upload them again if needed. Removing an
AAVSO record still returns the saved result to My reductions for resubmission or
manual deletion. LCO hardware metadata is saved before input cleanup so this
does not require the expired images.

Generated storage is bounded separately:

- `science-input` contains private calibrated copies with midpoint timestamps.
  After a successful reduction and persisted results it is removed; a new
  reduction stages it again from the retained dataset and settings. Other states
  and observations missing their original science frames are preserved.
- `preview-calibration` holds content-addressed calibration data and compressed
  display overviews. Overviews are keyed by source file identity, pixel view and
  display size; full-resolution FITS are never duplicated for LCO playback.
  Every five minutes, while
  reductions, previews, frame preparation and image aids are idle, the worker
  evicts the oldest inactive caches to a 2 GiB budget, or after seven days.
  Observations accessed within an hour, running/queued jobs, unknown jobs and
  symlinked paths are protected. Active caches can exceed the budget temporarily.
  Missing pixels are regenerated and checked against saved calibration metadata;
  frame screening is rebuilt without changing original files or selections.
- `EXOPLANET_WORLD_PREVIEW_CACHE_BYTES` adjusts that budget. `EXOPLANET_WORLD_MIN_FREE_BYTES`
  defaults to 1 GiB: uploads and expensive processing stop before consuming this
  reserve. Streaming uploads, FITS extraction/calibration/staging and the EXOTIC
  child process also check headroom. This is admission control, not a substitute
  for adequate capacity or storage alerts.
- The authenticated worker `POST /storage/cleanup` runs the same idle-only pass
  on demand and reports removed generated bytes. Background cleanup logs its
  summary. It does not accept arbitrary paths. Original FITS are removed only
  by the 24-hour input expiry pass or for completed jobs with an authenticated,
  saved submission receipt marker.

The separate hourly `exoplanet-world-build-cache.timer` removes only
`/var/lib/sonist-deploy/source/target`, a rebuildable Rust build directory. It uses
Sonist's existing deployment lock, skips active compilers and mapped/executing
build files, and waits an hour after the newest build file. The installed
`/opt/sonist/bin/sonist`, rollback binaries, source, models and runtime data are
outside its allowlist. Run `scripts/clean-build-cache.py` without `--apply` for a
dry run. Subsequent Sonist builds rebuild their discarded cache.

Install the two build-cache systemd units from a successfully deployed committed
release into `/etc/systemd/system`, run `systemctl daemon-reload`, then
`systemctl enable --now exoplanet-world-build-cache.timer`. This operator-reviewed
maintenance installation does not change the deployment receiver or database.
The worker's cache maintenance starts automatically with the deployed worker.

Release/environment/browser pruning and journal limits remain managed by the
existing deployment maintenance timer. Confirmed-submission cleanup requires the
application's saved receipt, not a target-name match or an ambiguous upload
outcome. The inactivity policy bounds pending source storage independently.
