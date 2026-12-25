# LCO public imports

New reduction, Access public archive directly, Las Cumbres Observatory. Only anonymous, public BANZAI level-91 imaging is offered. No LCO accounts, proprietary data, spectra or raw calibration reduction.

Metadata comes from the [LCO archive API](https://archive-api.lco.global/frames/).

## Search and listing

- The worker matches the exact normalized target and groups frames by observing night, site, telescope, camera, filter, request and nominal exposure.
- Date filters use DAY_OBS with a wider UTC window so a night is not cut at midnight.
- API count estimates are never trusted. Every page is counted and frame IDs are deduplicated.
- An incomplete night is not importable. **Load full sequence** searches that night, request, camera, filter, site and telescope directly. Multi-camera requests load one camera at a time.
- The browser shows one metadata page at a time. A night that crosses a page boundary needs **Load full sequence**.
- Listings are cached for five minutes, twelve searches at most.
- Only complete streams with at least five science frames appear in the default list.
- Duplicate checks resolve canonical, compact and separator variants of planet names against NASA identities. Host-only searches keep every planet in the system. The dated catalog covers NASA outages of up to 30 days. If an identity or AAVSO lookup fails, import still works after confirmation.

## Bad-data flags

Flags are per account and per dataset (night, target, telescope, camera, exposure, filter, LCO scope). Request-specific flags still block a merged dataset that contains that data. Undo clears one night's flags only. **Show datasets I flagged as bad** lists them.

## Browsing hosts

The host chooser reads a persistent index of public level-91 EXPOSE observations. It matches case-insensitive OBJECT names against NASA's confirmed transiting hosts (`tran_flag=1`) and TESS TOIs. PC/APC TOIs are labelled **TESS candidate**. False positives and false alarms are excluded.

- Catalog: `services/worker/app/lco-hosts.json`. Regenerate with `python3 scripts/refresh-lco-host-catalog.py`. The worker also refreshes NASA metadata daily and keeps the last good snapshot on failure.
- Index state: `lco-host-index.json` under the work root. It holds only public metadata, request usage and alias progress.
- Indexing starts when an authorized user opens the chooser and runs outside the reduction queue. Background requests are capped at 600 a day anonymous, 30,000 authenticated, counted before each call.
- Hosts are rechecked after seven days. Outages retry after five minutes.
- Sources: exact name lookups, samples of recent frames (100 anonymous, 1,000 authenticated, for 15 common prefixes), and date windows walked back to 2013 with a saved cursor.

### API token

Set `EXOPLANET_WORLD_LCO_API_TOKEN_FILE` (path to a file holding only an Observation Portal token) or `EXOPLANET_WORLD_LCO_API_TOKEN` in the worker environment. The file wins. Get the token from your profile on https://observe.lco.global/. Keep it out of the repo and release archives, and make it readable by the worker account only. Restart the worker after changing it. A browser sign-in to LCO does not authenticate the server.

With a token, metadata pages use 1,000 rows. Without one, 100. A rejected or unreadable token is an error and never falls back to anonymous. The token goes only in the Authorization header to the fixed archive API, with redirects off. The index reports only `credential_configured` and the remaining budget. Proprietary frames fetched this way are never put in the shared chooser.

## Import

- The worker re-pages the request's metadata, verifies the full frame set and downloads only server-selected LCO S3 URLs, with no redirects.
- FITS headers must match the requested target, site, telescope, instrument, filter, timestamp and exposure. Missing bias/flat provenance is rejected. No frame is skipped.
- Transport failures, 408, 429 and 5xx retry the current file up to three times.
- Originals (compressed multi-extension files: SCI, BPM, ERR, CAT) are stored once in the private dataset directory. A provenance manifest holds frame, request and proposal IDs and checksums, never signed URLs.
- The directory is published atomically after the whole sequence verifies. Failure or cancellation removes only that import's temporary files. Old ZIP imports still work.
- Resumed imports re-hash every saved original. A checksum sidecar alone never allows reuse.
- Directory membership, sizes and SHA-256 hashes must match the provenance before inspection or reduction.
- There is no 599-frame cap. Image limit is 4096² pixels, so uncropped QHY600 frames do not fit. Review and exclusion payloads take up to 10,000 entries.
- The worker runs one LCO import at a time. It downloads up to four originals in parallel, one HTTP session each, after checking the first image. Each buffered original reserves 1 GiB of free RAM. Low or unknown memory means serial downloads.
- Storage is estimated from measured download sizes: compressed originals, per-frame metadata, 512 MiB scratch, two image-sized solver buffers, plus the free-space reserve (1 GiB by default). RAM, including cgroup limits, is checked against image arrays and EXOTIC's photometry grids, and again before each reduction.
- Never delete observations or results to make space.
- Older workers cannot read the native directory format. Keep this revision or newer when rolling back the web service.

## Calibration and pixels

BANZAI bias, dark and flat records (L1IDBIAS, L1IDDARK, L1IDFLAT) are reported as existing calibration and not applied again. Nonzero BPM pixels become NaN in derived images only. Time, WCS, binning and site come from the science header. Review, screening, comparison suggestions and plate solving all read the same BPM-masked pixels.

Native inputs reach EXOTIC through a child adapter that exposes one PrimaryHDU of masked float64 pixels. Empty placeholder FITS fail closed if the adapter is missing.

The EXOTIC time budget is 30 s per frame plus 30 minutes, with a two-hour minimum. `EXOPLANET_WORLD_JOB_TIMEOUT` overrides it. Report refits keep the two-hour default.

## Filters

The shared catalog maps LCO codes to EXOTIC band names: B, V, R, I, Sloan, Pan-STARRS, Astrodon-Exo, LCO U (325–375 nm), the QHY narrowbands H-Alpha, OIII, SII, and the four MuSCAT narrowbands.

- Standard bands use EXOTIC's registered LCO aliases. U is passed as a custom range, since EXOTIC has no LCO Bessell U.
- QHY narrowbands need a documented QHY camera and telescope. MuSCAT narrowbands need matching site, telescope, camera and channel. Na_D is 586.0–592.2 nm.
- MuSCAT `gp`, `rp`, `ip`, `zs` diffuser identifiers keep their archive identity and use broadband passbands.
- `opaque`, pinholes, Sinistro `CN`, lowercase `v`, legacy `zp` and compound filters have no inferred bounds. The user must pick a standard band or enter measured bounds (200–4000 nm, ascending).
- A custom range that differs from the chosen standard goes to EXOTIC as `Custom`, keeping the filter name in notes.
- A MuSCAT report whose fitted bounds disagree with the documented filter cannot be submitted. Completed, unsubmitted runs offer **Refit with correct filter**. It runs EXOTIC `-pre -ov` on the saved time, flux, error and airmass columns without touching pixels. The refit is staged under `filter-refits`. The original goes to `previous-attempts` and is restored if publication fails. Submitted or pending results cannot be refit. It never submits.

Check the filter inventory against the live API:

    python3 scripts/audit-lco-filters.py
    python3 scripts/audit-lco-filters.py --offline

The snapshot is `services/worker/tests/fixtures/lco-filter-inventory.json`. The live run fails when a new identifier has neither a profile nor a review classification.

## Equipment and submission

LCO results use the normal AAVSO dialog, duplicate check, equipment registration, upload and receipt check. Before dispatch the worker copies the first retained FITS header into private observing metadata.

- Recognized hardware: MuSCAT3/4 at OGG and COJ, Sinistro `faXX` on `1m0`, QHY600/DeltaRho 350 `sqXX` on `0m4` (including cropped modes). Recognition uses the FITS identity and [LCO's archive convention](https://lco.global/documentation/archive-documentation/), with no fixed camera-to-site list.
- Sensor size, pixel scale, binning, gain and read noise are validated. Unknown cameras stop with a setup message. No specs are guessed.
- Pixel pitch and detector geometry come from instrument documents, gain and read noise from the header. Focal length is derived from pitch and scale. MuSCAT's CCDXPIXE/CCDYPIXE are ignored.
- Site and equipment names include the telescope. Labels are cut to AAVSO's 45 characters with a hash suffix, and the full identity goes in notes. Altitude is rounded to whole metres.
- QHY requests under 0.1 s before 2024-07-19 are rejected because LCO documents timing bugs there.
- Timing uses DATE-OBS plus half the exposure. No rolling-shutter correction is applied.
- Receipt checks search the observation dates with a one-day margin and compare the full report. Only reads are retried. Uploads are never replayed, and an uncertain upload is checked first.

Equipment support is checked at inspection, before EXOTIC starts. Offline check, also run during releases:

    python3 scripts/audit-lco-instruments.py --offline
    python3 scripts/audit-lco-instruments.py

The second form compares against the live LCO inventory and status page. The snapshot is `services/worker/tests/fixtures/lco-equipment-inventory.json`.

## Download package

The AAVSO report, light curve and field image come first. LCO runs add `README.txt`, `observing-setup.json`, `equipment.json`, `lco-provenance.json`, `selection.json`, `FinalParams_*.json`, `FinalLightCurve_*.csv`, the final light-curve PDF, `Triangle_*.png` and `manifest.json` (sizes and hashes of every member). Raw FITS, init files, logs and account settings are excluded. Packages rebuild on download without rerunning EXOTIC.

## Limits

- ERR maps are kept but not used as fitting weights.
- A valid import does not mean a measurable transit or a successful fit.
- After submission, FITS cleanup assumes LCO keeps the public originals.

References: [archive policy](https://lco.global/documentation/archive-documentation/), [BANZAI](https://lco.global/documentation/data/BANZAIpipeline/), [instruments](https://lco.global/observatory/instruments/).
