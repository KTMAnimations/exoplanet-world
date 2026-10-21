# Recent MicroObservatory observations

**New reduction** opens the original NASA-first request card. **Request from
NASA** opens the official checkout in a normal new tab and prepares this tab for
ZIP upload when the user returns. **I have a ZIP or report** goes straight to upload.
NASA checkout's separate request limits are unchanged.

The secondary **Access public archive directly** button opens
`/observations/new/archive`. Signed-in users can search recent observations by
target or telescope, filter by local observing night, and import original FITS
directly. Back to request data and browser Back return to the NASA request card.

The NASA request card also lists the signed-in account's submitted observations
from this site. NASA assigns the checkout dataset, so the external checkout
cannot be filtered by our history. Archive rows match original science filenames
against the account's latest 1,000 runs, including older NASA ZIPs with `MOBS_`
prefixes and gzip packaging. Matching requires the same telescope. A full set
match is distinguished from overlapping frames; changed listing IDs and added
frames do not hide previous work. Links open the existing reduction, submitted
matches take priority, and intentional reimports remain allowed. Matching does
not block other observers and does not query submissions made outside this site.
Private source filenames are read server-side after querying owned jobs and are
not included in either public gallery data or history API responses.

The source is the [official MicroObservatory image directory](https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php?SortBy=Date&SortPos=DESC&SearchFor=ExoPlanets&Type=Object&SortRange=30),
using its ExoPlanets listing, which also includes calibration exposures. The
directory retains images for about four weeks. The worker caches the listing
for five minutes. It does not use third-party nightly summaries as data sources.

Each selectable observation contains every currently listed science frame with
the same target, telescope, site, camera, exposure and filter in one local
observing night. Night boundaries are local noon, using America/Phoenix for AZ
and America/New_York for MA, so midnight does not split a sequence. The displayed
date names the evening starting that night; exposure times are displayed in UT.
Unsupported sites are omitted. Matching dark candidates must have the same
night, telescope, site, camera and exposure. Pixel geometry, detector metadata
and calibration compatibility still receive the existing FITS-based checks.
No darks from another night or exposure are substituted. Missing darks are shown.
Neither this grouping nor weather establishes complete transit coverage or
usable data; all imports require the existing frame review and star selection.

Imports and inspection of uploaded ZIPs/reports share two background I/O threads,
independently of the EXOTIC reduction executor. New uploads and inspection retries
can reach frame review while a reduction is running. The public API requires an
authenticated account and same-origin POST; it accepts only a server-selected
snapshot ID. The worker fixes the HTTPS source
hosts and paths, verifies TLS, rejects redirects, caps the directory at 16 MiB,
each FITS at 32 MiB, the total at the lower configured upload/unpacked limit,
and the file count below the existing ZIP entry limit. The import queue rejects
new imports when five worker jobs are active or queued. Low free storage stops
downloads; existing observations are never removed to make room.

The immutable selected manifest is saved as `microobservatory-source.json` in
the job's private work directory. Files are downloaded with bounded timeouts
and one retry for transport/HTTP failures. FITS structure and timestamp, target, telescope,
camera, exposure and filter headers must agree with the directory. One failed
file fails the import; frames are never silently skipped. The temporary ZIP is
removed on failure/cancellation. Retrying uses the same saved snapshot; an
expired public file requires choosing another observation. A completed ZIP is
reused on inspection retries.

Original bytes are stored in `microobservatory.zip` under `science/` and `darks/`.
Its `microobservatory-provenance.json` records source URLs, listing/import times,
directory metadata, byte sizes and per-file SHA-256 checksums. Both private source
files stay outside the public artifact allowlist. The worker reads imports from
its existing writable work directory, so no new database migration, privileged
service changes or write access to the web upload directory is required.
Calibration, timing normalization and EXOTIC fitting follow the existing pipeline.

Validation includes parser/grouping fixtures, stale selection and account checks,
failed/invalid/oversized download cleanup, cancellation, retry snapshot retention,
work-directory isolation and real ZIP inspection. A live check on 2026-10-18
imported WASP-52's night of October 17: 78 science FITS plus two darks in 142.7
seconds locally, then identified all 78 frames through the existing inspector.
