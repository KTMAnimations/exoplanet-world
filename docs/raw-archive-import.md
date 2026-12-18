# Raw-frame archive imports (ESO)

Open **New reduction → Access public archive directly → ESO SPECULOOS**. The tab
lists a saved index of public sequences of known
transiting-planet hosts and TESS candidates (the shared NASA host catalogue in
`lco_host_catalog.py`), with the same filters, ranking, bad-data flags,
duplicate checks and auto mode as the Liverpool Telescope tab.

Unlike LCO and Liverpool, ESO serves raw frames. An import therefore
stores the science frames together with bias, dark and flat frames from the same
telescope and night, in `dataset/science`, `dataset/bias`, `dataset/darks` and
`dataset/flats`. The shared CCDProc calibration applies them before EXOTIC, in the
worker and in the browser alike. `archive_providers.py` and
`src/lib/archive-providers.ts` describe each archive's directory layout,
filenames and whether its frames are already calibrated.

A calibration session builds the night's bias, dark-rate and flat masters once
and reuses them for every frame (`CalibrationSession.masters`); a frame then costs
about 0.3 s instead of rebuilding seven-frame stacks each time. Results are
byte-identical to rebuilding them.

## Selection and early rejection

A sequence is listed only when its archive label resolves to a catalogue host;
white dwarfs, survey fields, supernovae, variable stars, spectra and infrared
frames are never indexed. Each listing row is screened as early as the archive
allows, so unusable data is refused before any download:

| Check | Where | Result |
|---|---|---|
| Fewer than 10 frames | index | not importable |
| Filter without a verified passband (ESO `I+z`) | index | not importable, reason shown |
| Missing bias, dark or flat frames for the night | background screening, then again at import | not importable, reason shown |
| Frame list changed since listing | import | refused; search again |
| Header disagrees with the listing (instrument, time, exposure, filter, target) | each downloaded frame | import fails, nothing published |
| Mixed detector geometry | import | import fails, nothing published |

The web route ranks rows like Liverpool's: predicted transit coverage first
(`archiveTiming`), then observing conditions (`rawArchiveQuality`: fewer than 50
frames, airmass above 2 or 2.5, seeing above 2.5″), then newest. Rows with no
predicted transit, a sequence far shorter than the transit, or only a stellar
eclipse are left out of the list; auto mode takes only rows with a predicted
transit.

## ESO SPECULOOS-South

- Index: one ESO TAP query (`dbo.raw`, `instrument LIKE 'SPECULOOS%'`, public
  science frames) rebuilds the whole index daily, in about 8 seconds. Sequences
  are grouped by telescope, host, filter, exposure and night, where the night is
  the UTC date 16 hours earlier.
- Calibration: programme 60.A-9009 publishes bias, dark and twilight flat frames
  for each telescope. An import takes at most seven of each: biases and
  same-filter flats nearest the sequence midpoint, darks from the same night with
  the nearest exposure. The index screens each sequence once with one TAP query.
- Frames: ESO serves Unix-compressed `.fits.Z`. The worker decompresses each with
  `gzip -dc`, removes overscan rows 1–20 and 2069–2088 (FITS rows), shifts
  `CRPIX2` by −20, records `RAWSEC`, and stores lossless RICE `.fits.fz`. Pixel
  values are unchanged. Column 1 is kept: it responds to light and the flat
  corrects it. ESO asks for at most five concurrent downloads; `eso.DOWNLOADS`
  enforces that across imports.
- Submission: site and Sloan g′, r′, i′, z′ passbands come from
  `eso_metadata.py`; gain 1.04 e⁻/ADU and read noise 6.2 e⁻ are the published
  values (Delrez et al. 2018; Murray et al. 2020), since the headers carry
  neither. AAVSO equipment is one record per telescope and filter. Each report's
  observing notes carry ESO's required acknowledgement with the programme ID.
