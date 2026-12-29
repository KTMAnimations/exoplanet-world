# Comparing Roman catalog and image photometry

This check asks whether an excursion measured in the catalog survives a second extraction of the **same exposures**. The two reductions share photons, detector artifacts, pointing errors and some calibration errors. Even perfect agreement cannot independently confirm a planet. The image search can find a different signal. The comparison always uses the original catalog event parameters.

## Running the comparison

From the worker package, pass two `LightCurve` instances and a saved signal dictionary to `app.roman.paired_photometry.compare_photometry`. To replay a local comparison between two completed run revisions, choose the source ID and the original result ID explicitly.

```python
from pathlib import Path
from app.roman.files import load_curve, read, source_key, source_path
from app.roman.paired_photometry import compare_photometry


def replay(catalog_revision, image_revision, source_id, result_id):
    key = source_key(source_id)
    catalog = source_path(Path(catalog_revision), key)
    image = source_path(Path(image_revision), key)
    results = read(catalog.with_suffix(".json"))["results"]
    signal = next(row["signal"] for row in results if row["summary"]["id"] == result_id)
    return compare_photometry(
        load_curve(catalog.with_suffix(".npz")),
        load_curve(image.with_suffix(".npz")),
        signal,
    )
```

A revision is the directory containing `sources/` and `manifest.json`. The comparison returns a JSON-safe dictionary with a status, reason, flags, counts, fractional depths, individual signal-to-noise ratios, metrics and provenance. Missing estimates are null. The paired image workflow also attaches the run IDs, result IDs, selection fingerprints and frozen signal digest. The comparison stores a digest of the ordered paired identifiers and at most four examples. It omits full light curves and arbitrary source metadata.

## Interpreting a result

| Status | Interpretation |
| --- | --- |
| `incompatible` | Source, exposure, clock, measurement, or event metadata prevent the comparison. Correct the inputs before assessing an event. |
| `inconclusive` | The data lack adequate coverage, precision, stability or source attribution, or the proposed lens geometry fails a physical consistency check. Read the reason and flags. |
| `discrepant` | At least one reduction resolves the proposed direction and the amplitudes differ materially even after deleting each exposure in turn. Inspect masking, blending and calibration. |
| `consistent` | Both reductions resolve the frozen excursion, and the difference falls below the discrepancy threshold. Review the host association, image localization, nuisance trends and independent follow-up before making a scientific claim. |

### Which data contribute

- `shared_count` counts the intersection of exact, unique exposure IDs. A timestamp match alone is insufficient. The target IDs must agree, and positions must agree within 0.08 arcsec at both ends of the selected time span after propagating supplied proper motions. The filter must match for every common ID. The event chooses one filter when several are available. Recorded detector numbers must agree.
- Both curves must use the same absolute time convention. Midpoints must agree to 0.5 seconds, including separately recorded UTC midpoints where available. Valid exposures must agree in integration length to 0.05 seconds. Distinct exposures cannot reuse one midpoint in the selected filter.
- `paired_count` counts selected exposures with valid flux, uncertainty, integration time and quality in both extractions. Each reduction uses its own paired median for normalization. Linear fluxes such as nJy and DN/s can be compared fractionally. A signed difference needs a measured reference flux. Magnitudes must be converted upstream. Unspecified units trigger a warning.
- Pearson and Spearman coefficients, fractional RMS difference and median absolute difference describe the simultaneous measurements. The diagnostic removes every observation in turn and reports the largest change in Pearson correlation. A change exceeding 0.35 or a singular deletion raises a warning. Common trends can yield high correlation without establishing an event.
- Inspect flagged image cores, close neighbors, modeled blending and catalog-to-image position offsets. A median offset above 0.5 pixel blocks host attribution. A maximum modeled blend fraction of at least 0.30 blocks a consistent verdict. A smaller fraction or missing diagnostics cannot rule out an unresolved blend.

### Fixed-window measurement

`in_count` counts integrations with at least half their exposure within the frozen window. Periodic transits use the nearest predicted crossing. The statistics never shift the epoch, change the duration or optimize a period.

For a dip of duration D, controls begin 0.75 D from the center plus half an integration, and extend to 4 D. For lensing, D is the full width at half maximum. Controls begin at twice the larger of D and the Einstein crossing time plus half an integration, and extend to the larger of 6 D and five Einstein crossing times. Without a crossing time the lens controls use D alone. `baseline_count` counts eligible controls near sampled events. Each fitted crossing still needs two controls before and two after the event. A gap or a single observed wing can leave both depths unmeasured.

Each reduction gets a local weighted fit with an intercept, slope and signed event coefficient. Dip fits use exposure overlap. Lens fits use an indicator for the bright window, so the measured excess describes a window average. The event coefficient divided by the fitted center baseline is positive for the proposed direction. Error propagation includes covariance with that baseline. Quoted errors have a floor of one quarter of the local median error. Excess robust residual scatter inflates uncertainty. Supported crossings combine by inverse variance with an additional allowance for disagreement across crossings.

A verdict requires at least three supported event points and, for periodic transits, two supported crossings. A resolved signal needs a ratio of amplitude to error of at least three and at least two after any single-exposure deletion. Analytic deletions update the coefficients and covariance while holding the noise floor and scatter inflation fixed. A discrepancy uses the absolute depth difference divided by the **sum** of the two standard errors, with the same three and two thresholds. The sum bounds the standard error for unknown covariance between reductions. These screening rules do not calibrate false-alarm probabilities, account for every form of serial correlation, or adjust for the original signal search. Never sum the two detection significances.

### Lens geometry

When the frozen impact parameter and Einstein time are present, `metrics.lens_shape` compares the exposure-averaged point-lens shape over the observed range, including a finite source radius when supplied. This descriptive fit can survive a missing baseline. A constant plus a scaled profile measures the fractional change relative to the lowest modeled flux **within the sample**. Only a separately supported event window can populate the top-level depth.

For sampled magnifications A, the largest fractional change allowed by a constant nonnegative blend is `(max(A) - min(A)) / min(A)`. If the fitted change less three standard errors exceeds this bound in either extraction, `geometry_tension` is true. Reconsider the geometry, calibration or variability model. This test applies to the frozen single-lens model and does not rule out other geometries.

## Validation

In a 35-exposure F146 pilot, all 1,000 source pairs had matching identifiers, positions and recorded times. The median number of simultaneously usable exposures was 28. For 24 sources there were none. An intentionally out-of-window test yielded no event support in all 1,000 pairs. This checks association and missing-data handling only.

The pilot illustrates why correlation, depth and physical interpretation are separate. For source 2442625, 23 paired points spanned 5.20 hours and all fell inside the proposed 9.59-hour event. Pearson correlation was 0.9943 and the RMS fractional difference was 1.27%. Neither reduction supplied a paired local baseline. The sampled profile implied changes of about 45% and 43%, while the proposed geometry allowed only 0.0132% even without blending. The result was inconclusive, both depths were null and the lens geometry warning was raised. This is a processing check, with no planet classification.

Run the synthetic regression suite from the repository root with the worker environment installed.

```sh
cd services/worker
../../.venv/bin/python -m pytest -q tests/test_roman_paired.py
```
