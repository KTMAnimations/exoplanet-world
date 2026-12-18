# Storage retention

Server source files expire after **six hours without use**, including ready uploads,
failed/cancelled runs and unfinished archive downloads. A **completed reduction**
releases its source files after **one hour without use**: only a repeat reduction
needs them, and submission, refits and results do not. A report uploaded for a refit
stays for 24 hours.
Opening an observation and actual interaction renew this period; background status
polling does not. Imports, reductions, frame preparation and image aids protect
their own inputs until they finish. Maintenance runs every five minutes and also
checks an observation before opening it. Browser-only files remain on the user's
device and do not occupy server storage.

Browser executions keep original frames in the site's private browser storage for
review, plate solving and reduction on that device. When the account shows a
confirmed AAVSO receipt for a completed browser result, the dashboard removes that
observation's originals from the browser. An observation open in another tab is
released after that tab closes. The account's saved result, the browser's outputs,
review snapshot and settings stay; TXT reports used for refits are kept. Frame
review then needs the observation again, as on the server.

## Deleting an observation

Deleting is something a person asks for; retention never does it. The worker renames
the observation's folder into `.deleting/` in the work root, which is immediate and
takes it out of reach under its id, and one background thread removes the files
(`services/worker/app/removal.py`). The delete request no longer holds the worker's
job lock while gigabytes are unlinked, so one deletion does not hold up the next.
Disk space comes back when the background removal finishes, not when the request
returns. The holding folder's name is not an observation id, so retention, input
expiry and the listings skip it. Folders a restart leaves there are removed at the
next startup.

In the page a deleted observation leaves the lists at once and each deletion runs by
itself. If the account refuses one, its row comes back with the reason.

## Account allowance

An account whose observations **not yet reduced** hold more than **3 GB** of source
files on the server cannot bring more data to it: archive imports, ZIP uploads and
**Get data again** answer 409 with `storageLimit: true` until the account reduces or
deletes an observation, or its sources expire. Completed reductions and browser-held
observations do not count, and TXT reports are always accepted. The check runs before
anything is downloaded, so one dataset larger than the allowance can still be imported
by an account under it. Auto mode keeps a refused pick waiting and tries again as its
queue reduces what the account holds. `EXOPLANET_WORLD_SOURCE_LIMIT_BYTES` on the web
service changes the allowance.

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
the independent inactivity policy above.

LCO imports keep completed, checksum-verified FITS privately in the observation's
download staging directory across failures and worker restarts. Retry the same
observation to reuse them. Each retry rechecks the public archive and validates
the saved files before publishing the complete dataset. Downloads have per-file
time limits; a progressing sequence is not stopped after twenty minutes.
After six hours without use, unfinished imports expire as well. Deleting the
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
  by the input expiry pass or for completed jobs with an authenticated,
  saved submission receipt marker.

The worker's cache maintenance starts automatically with the deployed worker.

Release/environment/browser pruning and journal limits remain managed by the
existing deployment maintenance timer. Confirmed-submission cleanup requires the
application's saved receipt, not a target-name match or an ambiguous upload
outcome. The inactivity policy bounds pending source storage independently.
