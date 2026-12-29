# Roman WFI image and timing checks

The [worker reader](../services/worker/app/roman/wfi.py) accepts local, self-contained Roman WFI imaging exposures in calibrated Level 2 ASDF files. Use the archive downloader to obtain a public `_cal.asdf` product and record its byte digest. A single image provides positions and fluxes for one exposure. A candidate search requires repeated measurements.

## Read an exposure

Run from `services/worker` in the worker environment. Supply an actual product path. For a downloaded product, also call `frame.validate_product(product)` with the matching `app.roman.archive.Product` before photometry.

```python
from app.roman.wfi import read_frame

with read_frame(path) as frame:
    ra, dec = frame.pixel_to_world(2044.0, 2044.0)
    x, y = frame.world_to_pixel(ra, dec)
    print(frame.filter, frame.detector, frame.unit, frame.exposure_s)
    print(frame.provenance["quality"], frame.provenance["warnings"])
    if frame.has_barycentric_time:
        print("BJD_TDB", frame.bjd_tdb(ra, dec))
    else:
        print("MJD_UTC", frame.mid_mjd_utc)
```

ASDF reads the tagged Roman model, GWCS and time objects with schema validation enabled. The reader requests block checksums where present and loads only the necessary planes. It closes the file before returning the frame. Release references to arrays when moving to the next image. One full 4,088 × 4,088 frame holds about 207 MiB in its science, error, DQ and Boolean mask arrays. Compressed decoding and downstream work require additional memory.

The reader checks the telescope, instrument, detector, filter, product class, exposure type, calibration steps, effective exposure duration and array shapes. It rejects truncated exposures, suspect engineering metadata and explicit exposure problems. A commissioning `?` problem code is recorded as unknown. The archive check additionally verifies image identity, size, calibration revision, context, exposure times and spacecraft state when supplied.

The arrays retain their original calibrated signal scale. The reader promotes the standard half-precision total error to float32. A completed `photom` step supplies a conversion factor. Only a completed `flux` step indicates that pixels were scaled to MJy/sr. The other accepted, explicitly unscaled states use DN/s. An ambiguous scaling state fails the read. The [RAD image schema](https://github.com/spacetelescope/rad/blob/1.2.1/src/rad/resources/schemas/wfi_image-2.2.0.yaml) and [calibration step definitions](https://rad.readthedocs.io/en/latest/generated/schemas/meta/l2_cal_step-2.0.0.html) describe these fields.

## Pixel selection

All modes require finite data, positive finite total error and zero secondary DQ flags where that plane exists. The primary mask always excludes `DO_NOT_USE` and all unknown flags. The [STScI guidance](https://roman-docs.stsci.edu/data-handbook/wfi-data-levels-and-products/data-quality-information) and [Roman flag definitions](https://github.com/spacetelescope/roman_datamodels/blob/1.2.0/src/roman_datamodels/dqflags.py) explain why the full bit pattern matters.

| Image reader option | Allowed primary DQ values | Interpretation |
| --- | --- | --- |
| Default | 0 | Strict quality screen |
| `allow_recovered_jumps=True` | 0, 4 | Also retain slopes carrying only a detected jump |
| `allow_partial_ramps=True` | 0, 2, 4, 6 | Also retain slopes with saturation, alone or with a detected jump |

A recovered ramp can bias a depth or mimic variability. Inspect the original flags, sensitivity to masking, independent photometry and difference-image position before interpreting any signal. If strict masking leaves no usable epochs, report that limitation. The image mask applies to individual pixels. A source catalog can aggregate flags across a whole segment.

Commissioning pointing oscillations generated excess jump flags. The `roman_0104.pmap` ice-flat normalization also introduced time-dependent throughput errors. Keep calibration context and flat references with each exposure. Check field-star residuals when exposures span a calibration change. See [STScI’s exposure-level known issues](https://roman-docs.stsci.edu/roman-news-hub/known-issues/known-issues-for-wfi-exposure-level-data-products).

## Uniform ramp sensitivity check

For commissioning exposures with excess jump detections, [STScI recommends testing an alternative slope](https://roman-docs.stsci.edu/roman-news-hub/known-issues/known-issues-for-wfi-exposure-level-data-products). The [Level 2 data dictionary](https://roman-docs.stsci.edu/data-handbook/wfi-data-levels-and-products) defines `dumo` as the signed difference between the uniform and optimal fits. The reader sums `data + dumo` in float32 at every pixel. A zero difference preserves a valid rate. Nonfinite science, difference or sum values stay unusable. Missing, malformed or entirely unusable planes fail the read. An all-zero difference over usable pixels generates a warning.

```python
with read_frame(path, use_uniform_ramps=True, allow_recovered_jumps=True) as frame:
    print(frame.provenance["ramp"], frame.provenance["quality"])
```

The `uniform` policy uses this combination. Setting only `use_uniform_ramps=True` in Python keeps the strict DQ screen. The [romancal 1.2.0 uniform fit](https://github.com/spacetelescope/romancal/blob/1.2.0/romancal/ramp_fitting/ramp_fit_step.py#L517-L573) includes reads affected by jumps and saturation. Genuine cosmic rays can therefore bias a uniform slope. Uniform mode rejects `allow_partial_ramps=True` and always excludes saturated pixels. A finite difference alone cannot recover a missing optimal slope.

Uniform mode requires a native DN/s exposure. The [flat-field step](https://github.com/spacetelescope/romancal/blob/1.2.0/romancal/flatfield/flat_field.py#L85-L88) corrects both arrays, while the [flux step](https://github.com/spacetelescope/romancal/blob/1.2.0/romancal/flux/flux_step.py#L91-L115) rescales `data` and `err` and leaves `dumo` untouched. A flux-scaled file therefore has ambiguous units for this sum.

**The original optimal-fit error is only a weighting proxy for uniform rates.** The product supplies no separate uniform-fit variance. The reader preserves `err` and marks `provenance["ramp"]["error_is_proxy"]`. Compare event depths, positions and empirical scatter under identical DQ cuts using both fits. Both estimates use the same detector reads. A repeat in both reductions does not constitute independent confirmation.

The 35 program 1054 images in the WFI06 F146 rehearsal all carried float16 DUMO arrays in DN/s. Among pixels with primary DQ 0 or 4, finite science and finite positive errors, 67 differences were exactly zero. Conversely, 6,074,858 pixels across those images had finite differences but nonfinite science rates. In the first image the archived rate at (2044, 2044) was 71.883316 DN/s and the signed offset was −0.582520 DN/s, giving 71.300797 DN/s. This checks the arithmetic and mask behavior. It does not establish a gain in photometric precision.

### Paired commissioning comparison

We measured the same 35 public F146 images and the same 1,000 stars with `recovered` and `uniform`. Both accepted 32,770 common positive measurements with finite positive errors. Among 983 stars with at least 12 common measurements and eight successive pairs separated by at most 30 minutes, median adjacent scatter was 17,106 ppm using optimal rates and 6,825 ppm using uniform rates. The metric is 1.4826 times the median absolute deviation of successive differences divided by √2 and by the star's median flux. Uniform rates gave lower scatter for 964 stars. Of 26,715 common pairs, 1,982 and 324 respectively changed by more than 5% of the median flux.

This is one field selected within a narrow magnitude range and a particular commissioning calibration. Genuine variability can contribute to these differences. Both fits flagged the same two variable sources. To reproduce the comparison, use two commissioning image runs with 1,000 stars, the same manifest and roster, and the two ramp policies. Compare only measurements passing both quality masks. Keep the raw input digests. Reassess this choice for every new calibration, detector and field.

## Coordinates and clock

The zero-based GWCS methods take `(x, y)` in pixels or `(ra, dec)` in ICRS degrees. Access image arrays as `[y, x]`. The detector test checks the GWCS extent, axis units, a broad WFI scale range of 0.08–0.15 arcsec/pixel, and the native forward/inverse residual at nine positions. One additional forward/inverse evaluation removes small local errors in the approximate inverse distortion polynomial. Detector-external targets return nonfinite pixel coordinates. Good round trips establish internal consistency. Inspect astrometric residuals against independent stars to verify absolute positions.

[ExposureTiming](../services/worker/app/roman/wfi_timing.py) computes the UTC midpoint using the actual elapsed interval, including leap seconds. The effective exposure in seconds remains a separate quantity for modeling integrations. Both are defined in the [RAD exposure metadata](https://rad.readthedocs.io/en/latest/generated/schemas/meta/exposure-2.0.0.html).

For each ICRS unit direction `n`, the worker evaluates the following expression with positions in km, speeds in km/s and elapsed time in SI seconds.

```text
r_mid = r_ephem + v_ephem * (midpoint - epoch)
BJD_TDB = JD_TDB(midpoint) + dot(r_mid, n) / (299792.458 * 86400)
```

The [Roman ephemeris](https://rad.readthedocs.io/en/latest/generated/schemas/meta/ephemeris-2.0.0.html) already supplies a barycentric state at an MJD UTC epoch. The worker uses [Astropy time scales](https://docs.astropy.org/en/stable/time/index.html) and uses the built-in Earth trajectory only to detect gross unit, frame or epoch errors. It never fills missing detector positions with Earth's orbit. Conservative pipeline checks require a recognized state, at most 300 seconds of linear propagation, a separation of 10,000–5,000,000 km from Earth and an Earth-relative speed below 5 km/s. Predicted orbits carry an explicit warning. Unusable states leave UTC available and make `bjd_tdb` raise an error. Keep a single time system across a light curve.

This is a distant-source geometric light-time estimate at the interval midpoint. It omits per-pixel readout timing, signal-dependent ramp weights, finite source distance, spacecraft-specific relativistic clock terms and gravitational propagation delays. The WFI [readout sequence](https://roman-docs.stsci.edu/roman-instruments/the-wide-field-instrument/observing-with-the-wfi/wfi-multiaccum-ma-tables) makes subsecond interpretations especially sensitive to the timestamp convention. Recheck precision-sensitive events against definitive mission timing products.

## Reproduce the commissioning roster

The source is Sean Terry, Jay Anderson and collaborators, [The Roman GBTDS Commissioning Catalog v0.1](https://doi.org/10.5281/zenodo.24993197), released under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The [catalog paper](https://arxiv.org/abs/2612.19240) describes this preliminary release. The rehearsal CSV is a filtered, sampled and reformatted subset of `CAT.F146.parquet`. It adds the zero-based file index, retains the catalog's one-based detector positions and rounds the output columns. The index identifies a row within this release only.

Download the original Parquet file from the linked Zenodo record. From the repository root, use a new output filename.

```sh
python scripts/benchmark-roman-roster.py /path/to/CAT.F146.parquet --out roster_unsaturated.csv
```

The [sampling script](../scripts/benchmark-roman-roster.py) verifies a SHA-256 digest over the header, final 65,536 bytes and compressed column chunks it reads. The original rehearsal used byte ranges. This check covers those inputs only. To independently verify a full download, compare its checksum with the one published in Zenodo.

The selection covers field 3, WFI06, with 17.9 ≤ F146 AB < 18.4, `sat == 0`, 0 ≤ `q` < 0.1, one-based x and y strictly between 21 and 4,068, and no other F146 < 19 catalog entry within six pixels on that detector. The neighbor test includes saturated and poor-fit neighbors. It leaves 4,817 eligible entries. NumPy's default random generator with seed 1420 samples 100 distinct stars in each of ten 0.05 magnitude bins. The output is sorted by file index. Its SHA-256 is `a0c608f011763736285b29dc291a83c8bfe8878d115081503ffbcbf2b5c2efc5`.

The magnitude interval was chosen after checking commissioning catalog coverage. Brighter stars often had saturated pixels and fainter stars were frequently missing from the exposure catalogs. For the 35 WFI06 F146 catalogs in the December 29, 2026 rehearsal, allowing recovered jump flags yielded 25,143 usable measurements across 1,000 targets. The median was 28 epochs, with 940 targets reaching at least 10. Requiring every aggregated image flag to be zero left just 10 measurements across the entire roster. This pilot measures data availability under specific quality rules. Its magnitude selection and the commissioning conditions prevent extrapolation to survey completeness or planet occurrence.

## Replay a real image check

The optional regression uses [this public WFI06 exposure](https://mast.stsci.edu/search/roman_wfi/api/v0.1/retrieve_product?product_name=r0105402002001002003_0001_wfi06_f146_cal.asdf) from program 1054. The tested 225,431,412-byte revision has SHA-256 `5201fc6d77d1006559f0ea4facbed7999330305484e7ca6e60ee0729d2ae0785`. Place the corresponding [source catalog](https://mast.stsci.edu/search/roman_wfi/api/v0.1/retrieve_product?product_name=r0105402002001002003_0001_wfi06_f146_cat.parquet) beside it to check the image/catalog coordinate convention. Reprocessing may change the fixture. Verify the new revision before updating expectations.

```sh
cd services/worker
ROMAN_TEST_TERRY_PARQUET=/path/to/CAT.F146.parquet \
ROMAN_TEST_WFI06_ASDF=/path/to/r0105402002001002003_0001_wfi06_f146_cal.asdf \
  python -m pytest -q tests/test_roman_wfi.py
```

Either environment variable can be omitted to skip its corresponding real-file regression. No tests download data.

This revision contained 13,616,667 strictly usable pixels. Its UTC midpoint was MJD 61312.843456302086. The definitive state was propagated by 34.6245 s. The projected delay varied by about 1.41 s across the detector. At pixel (2044, 2044) the estimated BJD_TDB was 2461313.34351979. The GWCS inverse reproduced all 26,360 finite catalog PSF positions to within 0.000001 pixel, a check against the same mapping used to produce the catalog.
