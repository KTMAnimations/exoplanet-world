# Roman result evidence

Export one result to preserve its measurements, models, review notes and plots together. Use the run export separately for the full search ledger, input manifest and selection context. A source can have multiple signals or a failed search. Keep the run ID, result ID and revision together.

## Obtain a bundle

From the repository root with the worker environment activated, use the IDs from [the Roman command line](roman-cli.md).

```sh
python scripts/roman.py inspect "$run_id" "$result_id" --pretty
python scripts/roman.py plot "$run_id" "$result_id" --kind overview -o overview.png
python scripts/roman.py export "$run_id" "$result_id" -o result.zip
python scripts/roman.py export "$run_id" -o ledger.zip
```

The result page also provides plots and a ZIP export. The bundle is private. It can contain a reviewer's notes, target coordinates, catalog rows and other observational data. Check access permissions, data rights and authorship before sharing any part of it.

To verify an exposure check, compare the original full run ZIP's SHA-256 with `manifest.json` → `audit.sensitivity.baseline.bundle_sha256` in the check's export. The same exporter and compression library produce identical ZIP bytes for unchanged content, regardless of download time, time zone or file timestamps. Keep the original ZIP. Later archive polls, review edits, a newer revision or a change in export or compression algorithms can change the digest even when the fitted measurements agree.

## Review a result

Start with `report.md`. A dash in a table indicates an unavailable estimate. The input screen accepts zero quality flags, finite flux and finite, positive uncertainties and exposure durations. Search-specific rules can exclude more samples. A failed model replay is labeled and the overview falls back to input photometry. A null or failed search has no submission draft. Check its diagnostics and coverage before interpreting the absence of a detection.

| Plot | What to check |
| --- | --- |
| `overview.png` | Native-cadence measurements and any fitted model. For a periodic dip, inspect the folded profile and event depths. For a lens, inspect fit residuals. For a null search, review the raw bands separately. |
| `events.png` | Compare odd and even cycles on the same scale, then look at the full orbital phase for a secondary eclipse. A single dip has only an event profile and residuals. |
| `residuals.png` | Check whether lensing residuals recur across passbands. The zoom uses the strongest reported anomaly or the fitted event center. Binary and parallax curves, when available, show alternative fits. |
| `pixels.png` | Compare the reference, signed event difference and difference divided by the pixel uncertainty. The cross marks the expected target center. A ring marks the fitted offset when measured. Axes use detector pixels. |
| `history.png` | Inspect the accepted VIRAC2 Ks measurements, their night groups and any available period folds. A nearby catalog star can be a different source. |
| `ogle.png` | Compare the Roman measurements with an OGLE-IV eclipse template for a possible blend. Examine timing offsets from the saved VizieR ephemeris and errors when predicting omitted Roman visits. |
| `field.png` | Compare the target with the stored host association, possible counterparts, nearby stars and any measured position of the changing light. Both panels have north up and east left. |

The field map uses positions at the comparison epoch where proper motion is available. `field.csv` lists spherical offsets from the target in arcseconds and the method used for each position. Some records describe the same star. The optional Roman marker is a relative measurement. Marker sizes do not represent physical sizes or errors.

When `context.localization.stamp_kind` is `variation`, the pixel figure compares the brighter and fainter parts of the fitted profile. Read `variation.diagnostics` for the effect of masking the peak pixel and omitting individual image pairs. These tests locate a [partial brightness change](roman-partial-localization.md). They do not supply a missing baseline. For the sampling window across all targets, inspect `coverage.json` in the [search export](roman-coverage.md).

The plots use Matplotlib with a noninteractive canvas. Phase bins use inverse-variance weights and assume independent errors. The transit and lensing plots show observed flux minus the model, divided by the effective error. The shaded residual region spans ±1σ. A normalized residual does not account for every source of covariance. Raw overviews and lens residuals show at most three bands. Inspect the machine-readable arrays for the full data.

Absolute times and predictions remain in the stated input system. The time-axis offset is subtracted for display only. Check that the exposure midpoint, observer position and barycentric correction are appropriate before scheduling new observations. Treat predictions with missing uncertainty, unresolved timing, ambiguous periods or few events as provisional. The pipeline tests previously frozen ephemerides on later measurements separately from fitting a revised ephemeris.

For a targeted [binary-lens fit](roman-lensing.md#how-much-support-does-the-mass-ratio-have), check the competing solutions and BIC improvements, residual windows, sensitivity to the most influential epoch and alternate mass ratios. A positive ΔBIC favors the binary in these comparisons. For a trial mass ratio a negative Δχ² means the trial improved the fit. A trial value remains in the report for reproducibility. Missing parallax evidence, a failed numerical check or residual structure can prevent its interpretation even when the binary improved the overall fit.

## Review earlier variability

If an earlier catalog query supplied a VIRAC2 epoch snapshot, use the history plot to inspect the possible counterpart. This command reads the existing result without repeating a catalog request.

```sh
python scripts/roman.py plot "$run_id" "$result_id" --kind history -o history.png
```

The upper plot shows individual accepted Ks measurements and the same weighted groups used for the period search. Groups use noon-to-noon intervals on the original MJD scale. Brighter measurements appear higher. Error bars refer to the grouped magnitudes. Orange points in the lower panels are inverse-variance means of the groups in 12 phase bins and appear only with at least 36 groups. The raw measurements and group errors remain in the bundle.

The first fold, when available, uses the strongest historical peak. A second fold uses the published period of the nearest eclipsing binary among the historical period matches. If there is no such match, the plot can compare the nearest cataloged eclipsing binary with a usable period. Check `history_plot.comparison.period_match` in `metadata.json` to distinguish these cases. A comparison alone does not establish period agreement. The accepted rows are still shown in time order when neither period is available. A missing, truncated or inconsistent snapshot cannot produce a history plot.

Every fold sets phase zero at the first accepted VIRAC2 MJD. This arbitrary origin carries no eclipse timing information. The history plot never uses a Roman epoch, a published binary ephemeris zero point or an assumed clock conversion. Do not extrapolate phase to another survey. Check angular separation, unresolved neighbors, period aliases and the sampling window before associating the periodic source with the Roman target. The false-alarm estimate concerns the grouped historical measurements only.

## Check a possible OGLE blend

For an eligible nearby OGLE-IV eclipsing binary, the comparison tests whether its optical variability could contribute to the measured Roman flux. The OGLE light curve comes from the [OGLE-IV Galactic bulge collection](https://ogle.astrouw.edu.pl/cont/4_main/var/ogleiv/ecl_blg/). Credit [Soszyński et al. (2016), Acta Astron. 66, 405](https://acta.astrouw.edu.pl/Vol66/n4/a_66_4_1.html). After the comparison, read the saved plot without a new archive request.

```sh
python scripts/roman.py plot "$run_id" "$result_id" --kind ogle -o ogle.png
```

The `catalog` model uses the period and primary eclipse epoch in the saved VizieR match (`J/AcA/66/405/ecl`). Other releases may give a revised ephemeris. The I-band template uses OGLE data through 2015. Where coverage allows, forecasts of later OGLE seasons test the published timing and several models of timing drift. The selection uses only optical timing errors. The calculation treats OGLE HJD as heliocentric UTC and converts Roman BJD_TDB approximately. The phase offset is held fixed across the Roman window.

The upper curves join predictions at the actual Roman exposures. Each template has a fitted flux offset and nonnegative scale in the Roman filter. The residuals are observed minus predicted flux as a percentage of the Roman median. When available, compare the template with constant, linear and quadratic trends in Roman flux. Each test withholds an entire visit while fitting the other visits. A smaller RMS error indicates closer predictions on these data. Correlation alone cannot identify the varying star or establish significance. Check crowding, color differences, timing changes and independent localization.

The archive retains the optical source URL, its SHA-256 digest (`sha256`), the digest of the catalog results (`catalog_sha256`), the selected model and limitations in `context.ogle` when available. It excludes individual OGLE measurements. Replay redraws the stored comparison. To repeat the timing analysis, obtain the original optical file and verify its digest. An insufficient comparison records its reason without generating a plot.

## Review other stars in the field

The automated assessment lists the disposition, supporting reasons, applied checks and suggested observations. It remains separate from the recorded human review. A nearby known variable or ephemeris match is flagged in the report and internal draft.

Paired photometry compares catalog and image reductions of the same calibrated WFI exposures. Check how many shared exposures produced usable pairs and how many cover the event and its baseline. Signed fractional excursions are positive in the event direction and negative in the opposite direction. The report gives parts per million. The full metrics and provenance reside in `context.paired_photometry`. The reductions reuse the same photons, so even strong agreement cannot independently confirm the event.

Shared-exposure comparisons test the reference stars during each event or anomaly and at the target's peak exposure. Residuals are scaled to local noise and directed toward the target excursion. Agreement is the fraction of comparison stars changing in that direction. Shared calibration errors can invalidate independence assumptions in the nominal sign-tail statistic.

The ephemeris comparison reports nearby and more distant sources with coincident windows, period ratios, aligned exposure counts and timing offsets. Check the tested sample, missing coverage, any limits on the comparison set and the recorded flags. A review flag does not reject a signal automatically. An inconclusive or clean comparison cannot exclude blended light or detector effects.

## Verify and replay

Use a new directory and a bundle from a trusted source. Inspect the included scripts before running them. To check file sizes and SHA-256 digests, use Python 3.11 or later. This step uses only the standard library.

```sh
python -m zipfile -e result.zip evidence
cd evidence
python replay.py --verify-only
```

The manifest covers every other file in the original ZIP. Keep the outer ZIP checksum separately. A matching manifest detects file changes relative to the saved manifest. It cannot authenticate a sender who controls both the files and their checksums.

For an independent redraw, install the recorded NumPy and Matplotlib versions in an isolated environment or reuse a compatible installation. After dependency installation the replay runs offline.

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python replay.py --out redrawn
.venv/bin/python replay.py --out print --dpi 300
```

The replay reconstructs plots from the archived arrays. It leaves existing figures intact. Use `--dpi` from 96 to 600 for a different resolution. Fonts and other platform differences can change PNG bytes. A fresh search requires the matching pipeline revision, search configuration and input data. Re-run the saved long-format light curve using the [upload command](roman-cli.md) with the recorded settings. To check photometric extraction, use the original archive products and calibration metadata from the run. An exported light curve alone cannot reproduce those pixels.

## Repeat a follow-up measurement

A separately supplied light curve or a later run revision stays in its own files. Its time system and source ID must match the original. The follow-up export includes the measurements before masking so a reviewer can independently check which exposures were eligible. A tagged synthetic follow-up is labeled separately. Any hash of the uploaded file in `context.follow_up` refers to the original upload. The regenerated CSV can differ in formatting.

For a periodic transit or a lensing event, use the matching worker revision to test the frozen signal against the later light curve. A lens forecast requires consistent flux scales and passbands. Run this example from the repository root with the worker environment activated and the extracted files in `evidence/`.

```sh
PYTHONPATH=services/worker python - <<'PY'
import json
from pathlib import Path
from app.roman.files import load_curve
from app.roman.microlens_forecast import check_lens_prediction
from app.roman.transit import check_predictions

folder = Path("evidence")
record = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
later = load_curve(folder / "follow-up.npz")
saved = record["context"]["follow_up"]
if saved.get("model"):
    repeat = check_lens_prediction(later, record["signal"], model=saved["model"])
    fields = ("status", "points", "chi2", "reduced_chi2", "delta_chi2_vs_baseline")
else:
    repeat = check_predictions(later, record["signal"])
    fields = ("status", "event_count", "depth", "depth_err", "snr", "contrast_sigma")
for field in fields:
    print(field, "saved", saved.get(field), "recomputed", repeat.get(field))
PY
```

## File contract

The schema identifier is `roman-evidence-v1`. All CSV and JSON files use UTF-8. Load NumPy archives with `allow_pickle=False`.

| Files | Contents |
| --- | --- |
| `metadata.json` | Source, curve metadata, time and flux conventions, signal or null, extra-column mapping and available context. Context can include configuration, provenance, diagnostics, catalog snapshots, localization, follow-up results and review. |
| `curve.npz`, `input.csv` | All input rows including rejected measurements. Times are absolute days and exposures are seconds. The NPZ also retains the validity mask and auxiliary vectors. `extra_columns` maps safe field names to original auxiliary names. |
| `follow-up.npz`, `follow-up.csv` | Optional later measurements for an independent test. Both measurement NPZ files include a UTF-8 JSON header containing source metadata, the time system, flux convention and auxiliary column names. |
| `analysis.npz`, `analysis.csv` | Samples and model values when replay succeeds. `index` maps each row to a zero-based row of `curve.npz`. Transit flux and error are detrended fractions around unity. Lens flux follows `signal.flux_kind` and may include a measured reference level. |
| `events.csv`, `predictions.csv`, `aliases.csv`, `anomalies.csv`, `bands.csv` | Optional measurements and tests. Numerical transit depths in these tables are fractions. The report gives parts per million. |
| `eclipse-limits.csv` | Conditional [secondary and parity limits](roman-eclipse-limits.md). The scope separates original and later measurements using the original period and epoch. Fields ending in `_ppm` are in parts per million. A missing numerical bound gives no exclusion. |
| `follow_up_events.csv`, `frozen_predictions.csv` | Optional predictions tested on separate observations and outcomes for prior revisions. |
| `pixels.npz` | Optional reference, difference, uncertainty and, when supplied, the localization template. Positive differences denote a dip during dimming searches and a brightening during lens searches. |
| `history.npz`, `history.csv`, `history-groups.csv` | Optional accepted VIRAC2 Ks epochs and group arrays. Fields include `time_mjd`, `mag`, `error_mag` and, when available, `measured_phase` and `binary_phase`. NPZ group vectors have the prefix `grouped_`. See `history_plot` for the phase origin and periods. |
| `history-peaks.csv`, `history-aliases.csv`, `history-known_period_matches.csv`, `history-nearby_records.csv` | Historical search clues and comparison objects when present. The full original epoch snapshot is preserved in `context.historical.snapshot`. |
| `ogle-samples.csv` | Roman BJD_TDB sample times, exposure and visit identifiers when available, exposure seconds and median-normalized flux, uncertainty, selected prediction and saved VizieR prediction. |
| `ogle-seasons.csv`, `ogle-backtests.csv` | OGLE seasonal summaries with median HJD, primary phase and offsets in minutes, plus absolute timing errors for each held-out season and method. |
| `ogle-models.csv` | Timing shifts in cycles and minutes, median forecast errors in minutes, Pearson correlation, fitted flux scales and offsets, and RMS errors as fractions of the Roman median. |
| `field-exposures.csv`, `field-ephemerides.csv` | Optional comparison-star measurements and neighboring signal matches. The exposure table separates `window_` and `target_peak_` measurements. See `context.field_vetting` for scope, flags and limitations. |
| `checks.csv`, `matches.csv`, `neighbors.csv` | Optional catalog coverage, possible identifications and nearby objects. Replayable catalog snapshots are retained in `metadata.json` when supplied. |
| `versions.json`, `requirements.txt`, `replay.py`, `report_plot.py`, `LICENSE` | Recorded dependencies, pinned plotting packages, offline verifier, plotting code and project license for the helpers. |

CSV files use blank cells for unavailable numeric values. Formula-like text receives a leading apostrophe for spreadsheet safety. Preserve exact strings, invalid measurements and data types using the JSON and NPZ files when reanalyzing such inputs.

## Scientific limits and submission

The signal statistic does not measure the probability that a planet is present. A resampling p-value, when available, applies only to its specified null procedure and has finite trial resolution. Inspect contamination, alias periods, stellar variability, matched catalog ephemerides, calibration artifacts and independent photometry. Lens timescale alone does not determine mass. Compare lens geometries, finite-source effects, binary-source models and alternative variability before interpreting an anomaly. Parallax depends on the supplied observer trajectory. An incomplete query or a catalog miss cannot establish novelty.

Synthetic and injected measurements are tests. Commissioning results require independent calibration and timing checks. Imported data require confirmation of provenance and time system. The optional `submission-draft.md` is a starting point for a human reviewer. No report function contacts a publication venue, submits a discovery or sends an alert. Before any external communication, verify the current [Roman acknowledgement guidance](https://roman-docs.stsci.edu/roman-acknowledgements-and-citation-guidelines), the relevant venue's rules and the [NASA Exoplanet Archive inclusion criteria](https://exoplanetarchive.ipac.caltech.edu/docs/exoplanet_criteria.html).
