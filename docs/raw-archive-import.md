# ESO and NOIRLab imports

New reduction, Access public archive directly, ESO SPECULOOS or NOIRLab. Each tab lists a saved index of public sequences of known transiting-planet hosts and TESS candidates (`lco_host_catalog.py`), with the same filters, ranking, bad-data flags, duplicate checks and auto mode as the Liverpool tab.

Both archives serve raw frames. An import stores science frames plus bias, dark and flat frames from the same telescope and night under `dataset/science`, `dataset/bias`, `dataset/darks` and `dataset/flats`. CCDProc applies them before EXOTIC, in the worker and the browser. Directory layout, filenames and calibration state per archive are in `archive_providers.py` and `src/lib/archive-providers.ts`.

`CalibrationSession.masters` builds the night's masters once and reuses them for every frame.

## Selection

ESO lists a sequence only when its label resolves to a catalog host. NOIRLab lists sequences pointed within 0.1° of one. White dwarfs, survey fields, supernovae, variable stars, spectra and infrared frames are never indexed.

Rows are refused before any download when:

- there are fewer than 10 frames
- frames are labelled as calibration (NOIRLab `dflatI`), checked again at import
- the filter has no verified passband (ESO `I+z`)
- the night lacks bias or dark (ESO), or bias or flat (NOIRLab) frames

Import fails and publishes nothing when the frame list changed since listing, a header disagrees with the listing (instrument, time, exposure, filter, target), or detector geometry is mixed.

Ranking: predicted transit coverage (`archiveTiming`), then conditions (`rawArchiveQuality`: under 50 frames, airmass above 2 or 2.5, seeing above 2.5″), then newest. Rows with no predicted transit, a sequence far shorter than the transit, or only a stellar eclipse are dropped. Auto mode takes only rows with a predicted transit.

## ESO SPECULOOS-South

- One TAP query (`dbo.raw`, `instrument LIKE 'SPECULOOS%'`, public science frames) rebuilds the index daily in about 8 s. Sequences group by telescope, host, filter, exposure and night, where the night is the UTC date 16 hours earlier.
- Programme 60.A-9009 publishes the calibration frames. An import takes at most seven of each: biases and same-filter flats nearest the sequence midpoint, darks from the same night with the nearest exposure.
- Files arrive as `.fits.Z`. The worker runs `gzip -dc`, removes overscan rows 1–20 and 2069–2088, shifts `CRPIX2` by −20, records `RAWSEC` and stores lossless RICE `.fits.fz`. Pixel values are unchanged. `eso.DOWNLOADS` caps concurrent downloads at five across imports, as ESO asks.
- `eso_metadata.py` holds the site and Sloan g′ r′ i′ z′ passbands. Gain 1.04 e⁻/ADU and read noise 6.2 e⁻ are published values (Delrez et al. 2018; Murray et al. 2020) because the headers have neither. AAVSO equipment is one record per telescope and filter. Observing notes carry ESO's acknowledgement with the programme ID.

## NOIRLab

`noirlab.py`, `noirlab_recent.py` and `noirlab_metadata.py` support the CTIO 0.9 m Tek2K (single and dual amplifier windows and four-amplifier readouts), CTIO 1.0 m Y4KCam (2x2 and 1x1) and SOAR SOI (563, 567 and 568 columns per amplifier). Search results use indexed detector fields. Import verifies each original FITS header, trims overscan and joins the light-sensitive regions without resampling. Each file records the transform. Unknown layouts remain blocked.

The 2014-02-12 HATS-74 A flats show a dark lower-right quadrant and an abnormal lower-left readout. Only amplifiers 21 and 22 are used, including for calibration. The target stayed inside that region in all 74 exposures when matched to Gaia. The crop is restricted to the verified set of archive files by its sequence digest. A different field or a changed exposure list needs a new check.

The index is `$WORK_ROOT/noirlab-index.json`. It searches positions from `archive_host_positions.py`, skips hosts north of +40°, uses at most 3,000 archive requests a day and rechecks each host and night every 30 days. The index rechecks blocked layouts first and reuses verified SOI headers when the sequence is unchanged. A single read timeout defers the affected night or header. Consecutive timeouts and archive outages pause the index for an hour.

SOI exposures sometimes keep the same target label after a slew. For groups of at least ten frames the importer excludes known pointings more than 0.2° from the median only when a majority of measured pointings agree. It blocks ambiguous fields. Combined sequences still require at least ten retained exposures.

Biases and flats must match the same night and readout. For dual-amplifier Tek2K windows the importer prefers a complete set of colour-balanced flats from the same filter wheel position. For single-amplifier Tek2K windows, calibration masks zero-response pixels even when subtracting the average bias leaves a small positive rounding error.

Selecting a run checks its night and detector headers against the archive. If a response stalls before its headers arrive, the worker can retry that lookup twice within an 80-second window shared by the selection. Background searches and rate limits keep their normal backoff.

The worker can import two NOIRLab observations at once, sharing up to four simultaneous frame requests. Other archives use separate import slots. Each account can have one active or queued download across all archives. Verified frames are saved as they finish so a retry can reuse them, even if an earlier frame timed out. The published observation keeps the original frame order.

With enough memory, the next transfer can start while the worker converts a frame. At most two frames are converted at once. The worker checks science pixels during lossless verification or while reading a saved frame on retry. Inspection reuses warnings and up to 100,000 header cards per import for unchanged files. Replaced files go through the full integrity and image checks.

Labels often do not name the target ("pointing", "test", "pluto"). The index finds sequences by position. When the label resolves to no host, import takes the catalog host nearest the median pointing (within 0.1°) and stores it as `NLHOST` on the science frames. Review uses it to find the planet.

Old files have no FITS checksums and the archive md5 no longer matches, so a download must match the archive's file size. Some archive files have the expected size but contain rows that cannot be decoded. A damaged science frame is dropped only if a second download returns identical bytes. Dropped frames are listed under `damaged` in `noirlab-source.json` and the provenance, and the observing notes give the count. More than one in ten damaged science frames stops the import. Unusable calibration files are recorded separately. At least half of each selected calibration set must pass or the importer needs a verified replacement set.
