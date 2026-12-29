# Roman observations and source matching

Choose `upload` for a table of individual measurements. Choose `archive` or `commissioning` with `--product catalog` for per-exposure WFI detector catalogs. The [command line guide](roman-cli.md) covers installation, search settings, replay and exports. The [archive guide](roman-archive.md) describes public product discovery and downloading.

## Prepare a light curve

Use a UTF-8 CSV with one row per source and exposure. Rows can arrive in any order. This synthetic example shows an excluded measurement and a second band.

```csv
source_id,time,time_system,band,flux,error,exposure_s,quality,exposure_id,flux_unit
001,2461332.45000,BJD_TDB,F146,912.3,2.3,52.4,0,A1,nJy
001,2461332.45100,BJD_TDB,F146,,,52.4,4,A2,nJy
001,2461332.45200,BJD_TDB,F087,784.5,4.1,42,0,A3,nJy
```

Save as `observations.csv` and run from the repository root. Three points exercise the reader. They cannot support a planet detection.

```sh
python scripts/roman.py run upload --curves observations.csv --offline
```

| Required column | Meaning |
| --- | --- |
| `source_id` | Stable identifier. Text preserves leading zeroes. Start with a letter or digit. Letters, digits, spaces, `+`, `-`, `.`, `_` and `:` are accepted. Consecutive dots and path separators are rejected. |
| `time` | Absolute midpoint in days. Remove any documented offset before import. For an offset convention such as JD minus a constant, add that constant back. |
| `time_system` | One of `BJD_TDB`, `MJD_UTC`, `MJD_TDB`, `JD_UTC` or `JD_TDB`. The reader preserves this standard. Relabeling terrestrial data as barycentric introduces timing errors. |
| `band` | Filter name such as `F146`. Keep names consistent across observations. |
| `flux`, `error` | Signed linear flux and matching one-sigma uncertainty. A usable measurement requires finite flux and finite positive error. |
| `exposure_s` | Positive effective integration time in seconds, separate from cadence. |
| `quality` | Decimal integer from 0 through 4294967295. Zero means usable. Other values retain the measurement with its exclusion mask and allow blank flux or error. |

Optional fields give more context.

- `exposure_id` identifies one physical measurement per star. Supply it for all rows of that source or leave the whole column out. It follows the same identifier rules as `source_id`.
- `flux_unit` may be `nJy`, `uJy`, `mJy`, `Jy`, `MJy`, `MJy/sr`, `electrons/s`, `DN/s`, `ADU/s`, `counts/s`, the corresponding integrated counts, `relative`, `normalized`, `dimensionless` or `arbitrary`. Omission means arbitrary linear units. Convert logarithmic magnitudes and their errors before uploading.
- `flux_kind` defaults to `direct`. Use `difference` for signed changes from a reference image. For example, a reference of 1,000 nJy and a measured difference of −20 nJy give 980 nJy. Supply `reference_flux` for every usable difference measurement if available. Without it the lens search can model differences, but a fractional transit depth cannot be recovered. Include relevant reference uncertainty in the supplied error budget and check correlated reference noise separately.
- Add the sky and stellar columns below to support coordinate cross-matching or physical interpretation. Provide consistent values for a source. A target property may be blank on later rows.
- Optional numeric diagnostics are `x_px`, `y_px`, `centroid_dx`, `centroid_dy`, `aperture_flux`, `aperture_error`, `background`, `detector` and `nn_arcsec`. They remain user-supplied measurements.

Each source has one time standard, flux kind and unit. The reader sorts by time, preserves independent bands and collapses identical repeated measurements. An exposure ID reused for a different date or band, conflicting values at the same date and band, or inconsistent source metadata stop the import. Resolve revisions upstream. Combining altered reductions as additional exposures biases significance.

Hosted imports accept the standard CSV only, at most 8 MiB, 250,000 observations and 1,000 sources. Rosters are capped at 256 KiB. CSV records use one physical line, at most 65,536 bytes, 512 columns and 256 characters per field. An additional memory limit applies to expanded identifiers. Web uploads cannot choose file paths, aliases or inferred constants. The command line also accepts local flat Parquet files. Use scalar text or integer identifiers, and text or float64 for dates and sky coordinates. The reader rejects floating-point identifiers and single-precision dates.

## Supply a target list

The first three fields are required. Use ICRS degrees with `0 ≤ ra_deg < 360` and `−90 ≤ dec_deg ≤ 90`. An example roster with optional stellar data and proper motion follows.

```csv
source_id,ra_deg,dec_deg,f146_mag,radius_solar,mass_solar,ref_epoch,pmra_masyr,pmdec_masyr
star-001,268.252373401,-29.290431554,17.9,0.93,0.88,2016.0,-1.4,-3.1
star-002,268.270943213,-29.259880638,,,,,,
```

Use an AB magnitude in F146, a positive mass and radius in solar units, and a Julian year for `ref_epoch`. For motion correction include both proper motions in milliarcseconds per year. `pmra_masyr` means μ<sub>α</sub> cos δ. Catalog association propagates the two tangent-plane components to each exposure. It assumes linear proper motion and omits parallax and radial perspective acceleration. Without motion, supply coordinates at the observation epoch. A stale position can move outside the matching radius.

The [bundled rehearsal table and its source attribution](roman-wfi.md) describe a subset of the commissioning catalog. This subset uses `F146_zero_based_file_index` as the text ID, `ra_icrs_deg` and `dec_icrs_deg` as sky position, and `F146_AB` as the reference magnitude. Its original one-based reference positions are retained separately. WFI detector positions from `x_psf` and `y_psf` use zero-based coordinates. A single catalog's segmentation label is local to that image.

## Map a local survey table

The [IPAC MSOS photometry description](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-photometry-pipelines) distinguishes individual light curve measurements from the fiducial source list and time-averaged periodic products. Use the individual measurements for short events. Check the delivered schema, row type, time reference, units, sign convention and flag meanings against the release documentation.

The following command demonstrates **illustrative column names** for a flat, unaveraged table. It assumes the producer explicitly specifies absolute BJD in TDB, nJy, F146, direct fluxes, effective integration seconds and zero for good data. It makes no assumption about the eventual MSOS file layout.

```sh
python scripts/roman.py run upload --curves measurements.parquet --offline \
  --mapping '{"source_id":"object_key","time":"midpoint","flux":"psf","error":"sigma","quality":"mask","exposure_s":"integration_s"}' \
  --defaults '{"time_system":"BJD_TDB","flux_unit":"nJy","band":"F146"}'
```

`--mapping` maps standard fields to input names. `--defaults` supplies verifiable constants for absent columns. Neither transforms the data. Defaults cannot replace a present column, a timestamp, a flux measurement or its uncertainty. Check recorded `ignored_columns` after a mapped import. For nested arrays, multiple alternative measurements per exposure or different quality conventions, first produce a documented, flat selection with one measurement per source and exposure. Preserve the original inputs for replay.

## Inspect WFI catalog photometry

The worker reads MAST Level 4 `_cat.parquet` products for individual Level 2 WFI images. It checks the Roman model, instrument, coordinate frame, product identity, exposure interval, effective duration, calibration and units. It expects `ImageSourceCatalogModel`, ICRS PSF positions and PSF flux with uncertainty in nJy. An unsupported schema stops extraction. The [Roman product guide](https://roman-docs.stsci.edu/data-handbook/wfi-data-levels-and-products) describes the product families.

1. A supplied roster fixes the sky search. Automatic selection instead uses isolated, point-like detections with positive PSF flux and S/N of at least ten in the first frame. It favors well-fit sources in the middle half of the flux distribution to reduce saturation and threshold bias. Freeze the returned roster for updates. New transients without a counterpart on that first frame require another reference list or an image search.
2. A spherical search requires a unique counterpart within 0.08 arcsec in both directions. The audit separates missing and ambiguous matches. Missing rows retain their timestamp with excluded flux. Closely blended sources can still be unresolved.
3. Timing uses the archive's UTC interval midpoint and validated spacecraft position and velocity for a source-dependent BJD in TDB. This omits pixel-dependent readout and ramp weighting. A missing or invalid state anywhere in a set makes **every** timestamp in that set MJD UTC. The audit records the reason. Midpoint BCRS position in km is retained for validated time series.
4. Each filter, detector and pointing has its own ensemble of up to 384 comparison stars separated from the science list. Detector centers within 60 arcsec of a field's first center share a pointing for this purpose. Inspect the audit for fields with no matching targets. Independent stellar medians and common exposure offsets are estimated in log flux. At least 12 comparisons and three supported exposures are required. If the whole group lacks support, the reader retains uncorrected measurements and a warning. When an otherwise calibrated group loses support on an exposure, that exposure is masked.
5. With at least five supported exposures and 80 comparison stars, the worker tests one sinusoid per detector axis for intra-pixel sensitivity. It fits disjoint halves of the reference stars and requires improvement in both held-out halves and at least 10% lower combined median absolute error. At least three exposures must pass. Only passing exposures receive the correction. This model uses reference stars and positions, leaving science-target flux out of the fit.
6. Corrected flux is `raw_flux / ensemble_scale`. The propagated error combines rescaled catalog uncertainty, the uncertainty of the calibration and an empirical excess scatter term from comparison stars above their nominal noise. The last two terms are approximate. Comparison-star scatter cannot fully describe target-specific crowding, red noise or covariance between exposures.

Review `raw_flux`, `raw_error`, `pixel_phase_scale`, `ensemble_scale`, `ensemble_scale_error`, `ensemble_excess_scatter` and `ensemble_references`. The 0.2 arcsec aperture values in `aperture_flux` and `aperture_error` remain raw catalog diagnostics. `background` is in nJy per square arcsecond. Check `separation_arcsec`, `east_arcsec`, `north_arcsec`, `nn_arcsec`, `psf_gof`, `psf_cfit`, `is_extended` and the original flags before prioritizing a signal.

### Exclusion bits

These are pipeline mask bits. Original `image_flags`, `image_flags2`, `warning_flags` and `psf_flags` remain separate. The [romancal 1.2 source catalog implementation](https://github.com/spacetelescope/romancal/blob/1.2.0/romancal/source_catalog/_source_catalog.py) combines DQ across a segmentation region, so a flag can arise away from the PSF center.

| Bit value | Exclusion |
| ---: | --- |
| 1 | No counterpart inside the sky tolerance |
| 2 | Ambiguous match or shared counterpart |
| 4 | Nonzero PSF fit flags |
| 8 | Segment DQ other than a lone `JUMP_DET`, including saturation, or nonzero secondary DQ |
| 16 | Centroid warning or invalid fitted position |
| 32 | Invalid PSF flux or uncertainty |
| 64 | Exposure engineering, truncation or data problem |
| 128 | Insufficient references in an otherwise calibrated series |

A lone jump bit is accepted by default when other checks pass. This does not prove recovery. Compare with `allow_recovered_jumps=False` in the Python reader and inspect the Level 2 pixels. The [WFI known issues](https://roman-docs.stsci.edu/roman-news-hub/known-issues/known-issues-for-wfi-exposure-level-data-products) cover excess jump flagging and time-dependent flat-field effects. The [commissioning notes](https://roman-docs.stsci.edu/roman-news-hub/roman-commissioning-datasets/high-cadence-time-series-datasets) describe pointing, focus and dither limitations on the short CAR-910.2 time series.

## Reuse and audit

The Python interface is available from `services/worker` with the project environment active.

```python
from pathlib import Path
from app.roman.ingest import iter_curves, merge_curves, read_sources, catalog_curves

audit = {}
for curve in iter_curves(Path("observations.csv"), audit=audit, progress=print):
    print(curve.source_id, curve.time_system, int(curve.valid.sum()))
print(audit)
```

- `iter_curves` uses a temporary SQLite index so unsorted rows need only one source in memory at a time. Consume the iterator fully and check `audit["complete"]`. Review input SHA-256, columns, defaults, source counts, duplicates and usable rows.
- `merge_curves([previous, additional])` combines compatible observations of one source with the same identity, coordinates, time system, flux convention and units. It refuses contradictory overlaps. For revised reductions or a changed ensemble baseline, recompute from raw measurements.
- `catalog_curves([(product, path), ...], read_sources("stars.csv"), audit=audit)` accepts validated archive product pairs. Alternatively pass just the products with `load_product(product)`, optional `release_product(product, path)` and a private `cache_dir`. The latter mode opens one uncached product at a time and releases it even on processing failure. A `cancel` callback can raise between products.
- A checkpoint stores raw aligned measurements and comparison stars. The key includes product revision, target astrometry, comparison list and extraction settings. A refresh recalibrates the requested epochs as a set. Keep the original archive receipts and byte digests for independent verification. A checkpoint alone cannot reproduce pixel-level evidence.
- Catalog audit fields include the product revisions and byte hashes, exposure metadata, match counts, quality exclusions (bits can overlap), correction scales, validation ratios and warnings. The `rows` count includes absent or excluded measurements. Use `usable` and the actual observing window when evaluating search completeness.

### Rolling catalog windows

The first exposure in each pointing fixes its sky center. The first exposure with at least 12 suitable comparison stars fixes the ordered comparison positions. A run keeps both under `matched/fields` in checksummed JSON. The field identity includes program, detector, filter, target IDs and astrometry, extraction version, association radius and quality settings. Each record retains the datasets, revisions and byte hashes that established the pointing center and comparison list. Early exposures with too few eligible comparisons retain their original exclusions. Losing the first exposure from a later window leaves the reference positions intact.

Only raw aligned measurements are cached. Each window recomputes reference baselines, zero points, phase corrections, uncertainty estimates and final quality masks from its own exposures. A changed product revision invalidates that exposure. An updated reference product in the selection also invalidates its saved field. The reader rebuilds damaged internal registries from validated measurements. A changed roster or quality policy selects a different registry. Compare `cache_hits`, `restored_fields` and `invalidated_fields` in the ingestion audit.

The full run ZIP carries the frozen roster and comparison fields under `replay` in `manifest.json`. Use the original source limit when [replaying a run from the command line](roman-cli.md). For independent Python replay, retain the exact original target roster and the `comparison_fields` list in the ingestion audit. With the worker environment active, this reconstructs a window from the current raw files even when it no longer includes the original reference exposure.

```python
from app.roman.ingest import catalog_curves

curves = catalog_curves(
    product_path_pairs,
    frozen_target_roster,
    comparison_fields=original_ingestion_audit["comparison_fields"],
)
```

An explicit replay verifies field checksums, roster identity, settings, coordinates, coverage and available origin revisions. Incompatible records stop replay. A new search with no supplied roster discovers targets from its own first frame. For rolling searches the application preserves this target list. Callers using the Python interface directly can pass `[curve.source for curve in curves]` into the next window.

### Commissioning check

On December 29, 2026, the 35 available program 1054 WFI06 F146 detector catalogs were processed against the bundled 1,000-star roster with SHA-256 `a0c608f011763736285b29dc291a83c8bfe8878d115081503ffbcbf2b5c2efc5`. Of 35,000 possible measurements, 29,920 matched uniquely, 5,080 were missing and 25,143 passed quality checks. A total of 918 stars had at least 12 usable points. All exposures had validated barycentric timing. Nineteen passed the independent pixel-phase test. Requiring every segment DQ bit to be clear reduced the usable count to **10 across the entire roster**. The results depend strongly on the jump policy. An unknown exposure problem code (`?`) is recorded in the audit.

Among targets with at least 20 usable samples, the median robust scatter declined from 2.82% to 2.25%. The metric was 100 times the median over stars of 1.4826 times the median absolute deviation of log flux. Shifting a 30-exposure window forward by five exposures reused all 25 overlapping measurements per target and loaded five new catalogs. Repeating that window gave identical measurement arrays. This is a check on a short commissioning sequence. It gives no survey completeness, false-positive rate or planet confirmation. Test recovery and controls on the relevant observations using the [benchmark guide](roman-benchmarks.md).
