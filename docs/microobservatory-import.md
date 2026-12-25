# MicroObservatory imports

New reduction opens the NASA request card. **Request from NASA** opens the official checkout in a new tab and prepares this tab for ZIP upload. **I have a ZIP or report** goes straight to upload.

**Access public archive directly** opens `/observations/new/archive`. Signed-in users search recent observations by target or telescope, filter by local night and import original FITS.

The request card also lists the account's submitted observations. Archive rows match original science filenames against the account's latest 1,000 runs (including old `MOBS_` prefixes and gzip packaging) on the same telescope. Full-set matches are told apart from overlaps. Reimports stay allowed. Source filenames are read server-side and never appear in gallery or history responses.

## Source

The [official image directory](https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php?SortBy=Date&SortPos=DESC&SearchFor=ExoPlanets&Type=Object&SortRange=30), ExoPlanets listing. It includes calibration exposures and keeps images for about four weeks. The worker caches the listing for five minutes.

## Grouping

An observation is every listed science frame with the same target, telescope, site, camera, exposure and filter in one local night. Nights end at local noon (America/Phoenix for AZ, America/New_York for MA). The date shown is the evening the night starts. Exposure times show in UT. Unsupported sites are omitted.

Darks must match night, telescope, site, camera and exposure. No other darks are substituted, and missing ones are shown. Grouping does not establish transit coverage.

## Import

- API: signed-in account, same-origin POST, server-selected snapshot ID only.
- The worker uses fixed HTTPS hosts and paths, verifies TLS, rejects redirects and caps the directory at 16 MiB, each FITS at 32 MiB and the total at the lower of the configured upload and unpacked limits.
- Uploads and inspection share two background I/O threads, separate from the EXOTIC executor. The queue rejects new imports when five worker jobs are active or queued. Low free storage stops downloads. Nothing is deleted to make room.
- The selected manifest is saved as `microobservatory-source.json` in the job's private work directory. Downloads use bounded timeouts and one retry.
- Headers (timestamp, target, telescope, camera, exposure, filter) must match the directory. One failed file fails the import. The temporary ZIP is removed on failure or cancellation.
- Retry reuses the saved snapshot. An expired public file means choosing another observation. A finished ZIP is reused on inspection retries.
- Output is `microobservatory.zip` with `science/` and `darks/`, plus `microobservatory-provenance.json` (URLs, times, sizes, SHA-256). Neither file is public.
- Calibration, timing and EXOTIC fitting follow the normal pipeline.
