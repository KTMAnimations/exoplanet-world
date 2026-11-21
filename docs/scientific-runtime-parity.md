# Browser and server numerical reproducibility

Both reduction locations run the complete EXOTIC calculation in the same
hash-verified Python archive and WebAssembly libraries. The server hosts the
engine in Node and mounts its observation files from disk; the browser hosts it
in a dedicated worker on the user's computer. Neither location delegates its
numerical calculations to the other.

The shared boundary covers image calibration, mapping the selected stars to the
first retained frame, EXOTIC registration and photometry, automatic selection of
the comparison star and photometry method, clipping, and the final UltraNest fit.
The original EXOTIC candidate grid and scientific functions are preserved.
Optional native process-pool accelerators are not used inside this runtime.
The ordinary server inspection, queue, cancellation, storage checks, result
validation and publication remain native services.

Previously only the final nested fit used this common runtime. Photometry ran
with native SciPy 1.14.1/Astropy 6.1.7 on the server, versus the Pyodide builds of
SciPy 1.12.0/Astropy 6.0.1 in the browser. Identical final-fit seeds could not
correct different measured light curves. The server now uses the same pinned
compiled libraries for preparation and photometry too. This changes the
numerical runtime for future server reductions; historical results are retained
with their original provenance and are not rewritten.

## Fixed inputs and randomness

- The input FITS bytes, excluded frames, reference frame, selected pixels,
  observing metadata, filter, planet priors and reference models are scientific
  inputs. Comparisons require the same values, not just the same planet name.
- A selected pixel scale takes precedence; otherwise the FITS value is used.
  Opening a solved finder chart no longer overrides a known FITS scale.
- Calibration cache keys include the numerical runtime and dependency versions.
  A native preview cannot supply cached calibration pixels to a WASM reduction.
- Processed calibration groups are stored temporarily as lossless FITS, including
  masks and uncertainties. CCDProc still combines the same images in the same
  order with its original average and 128 MiB combining budget. It reads one
  image at a time instead of retaining the entire calibration group. Original
  CCDData metadata is restored after serialization. Regression fixtures captured
  before this storage change require identical calibrated pixels, master data,
  masks, uncertainties and calibration reports with and without a master bias.
- Browser observation files use disk-backed OPFS storage; the server mounts its
  native filesystem. The storage adapters perform byte I/O only. Original ZIP
  CRC checks and native LCO SHA-256/membership checks remain enforced. Changing
  the storage backend does not change image precision, masks, selected frames,
  timing, candidate searches, fitting settings or scientific dependencies.
- Randomness is upstream EXOTIC's. EXOTIC seeds NumPy before reducing, from its
  "Random Seed" setting or, by default, from the planet name and mid-transit
  time. The final nested fit continues that stream with the original 200,000-call
  budget; nothing reseeds it. A native host's portable fit carries the stream
  into the shared runtime and back. Astroalign's RANSAC keeps its own unseeded
  `default_rng()`, as in upstream EXOTIC; for normal fields its final refinement
  over every matched star usually makes the transform independent of trial order.
  `science_protocol.seeded_registration` seeds it only for run comparisons.
- Liverpool RISE exposures use the target coordinates, validated LT site and
  topocentric exposure midpoints for EXOTIC's geometric airmass calculation.
  RISE runs can copy the telescope state into every header. A combination of
  such runs can contain several distinct values while each individual run is
  still stale. The original archive files retain their telescope metadata.
- For a one-dimensional airmass fit, both hosts export EXOTIC's profiled
  normalization at UltraNest's maximum-likelihood point. For measured flux
  `F`, transit model `T`, airmass `X` and fitted slope `a2`, this is
  `a1 = median(F / (T * exp(a2 * X)))`. The reported standard deviation
  of this derived parameter uses that same expression at each weighted joint
  posterior point. The sampler, its priors and the original likelihood are
  unchanged. Sampling protocol 3 verifies the reconstructed chi-square against
  UltraNest's saved log likelihood. Completed products are checked against
  the full-precision curve and the AAVSO text rounding before submission.
- Both hosts carry astropy-iers-data 0.2026.10.5.1.0.7. Automatic replacement of
  these Earth-orientation tables is disabled inside the shared engine. Updating
  reference tables is an explicit scientific-runtime release. Barycorrpy's
  import-time `download_file(IERS_B_URL)` bypasses Astropy's `auto_download`
  setting, so the packaging adapter explicitly opens the bundled `IERS_B_FILE`
  and preserves the shared age policy. Its private interpolation table no longer
  overwrites Astropy's global IERS cache. Astropy 6.0's offline `IERS_Auto` uses
  only historical B data, so UT1 conversion explicitly selects the bundled A
  table (including final B values and predictions for recent observations).
  EXOTIC can import with no network access; dates outside the bundled coverage
  raise accuracy errors instead of silently extrapolating.
- The server mounts a persistent Astropy download cache and Matplotlib font
  cache in `science-runtime/reference-files`. This avoids downloading the same
  JPL ephemerides and rebuilding the font index for each interpreter. The cache
  contains upstream bytes; it does not replace numerical functions or reuse
  fitted observation data. PHOENIX retains its separate supervised model cache.
- The native CLI delegates before importing its unused native scientific
  libraries, avoiding a second dependency-tree load before starting WASM.
- NASA and PHOENIX remain external scientific inputs. Their responses must match
  when comparing runs. A new catalogue publication or edited setting can
  legitimately change a later reduction.

`science-protocol.json` records the full-engine protocol, archive hash,
dependency versions and configuration hashes. `sampling-protocol.json`
additionally fingerprints the actual final-fit arrays, priors, parameter order
and the random state each fit starts from. EXOTIC's log records its seed. A server source/runtime mismatch fails before a
calculation starts; it never silently falls back to native numerical libraries.
Configuration hashes include private workspace paths and observing notes, so
they are provenance records, not a cross-location equality test.

## Comparison with upstream EXOTIC

On 2026-10-25, a MicroObservatory WASP-50 b observation (78 frames, Cecilia,
2026-10-24) was reduced three ways from the same calibrated EXOTIC inputs and
star selection, all with EXOTIC's own seed 2080643720:

| Run | Mid-transit (BJD_TDB) | Rp/R* | Depth | Inclination |
| --- | --- | --- | --- | --- |
| Unmodified EXOTIC 4.3.1, native libraries | 2461337.863 ± 0.022 | 0.13 ± 0.018 | 1.70 ± 0.47 % | 84.84 ± 1.74 |
| This pipeline's wrappers, native libraries | 2461337.863 ± 0.022 | 0.13 ± 0.018 | 1.70 ± 0.47 % | 84.84 ± 1.74 |
| Production engine (WebAssembly) | 2461337.863 ± 0.025 | 0.13 ± 0.019 | 1.68 ± 0.49 % | 84.84 ± 1.73 |

With native libraries the wrappers' PSF data, normalized and final light curves
and final parameters were byte-identical to unmodified EXOTIC; the AAVSO report
differed only in its notes. The WebAssembly engine's SciPy 1.12/Astropy 6.0
builds reproduced every centroid and the normalized light curve at EXOTIC's
written precision; fitted PSF amplitudes and widths differed by about 1e-4
relative, and the nested fit then sampled differently, moving values by under
0.05 sigma. Upstream EXOTIC was verified against its installed package record.

## Validation

Build the browser assets, then run:

```sh
python scripts/test-science-parity.py --output /tmp/parity-chromium --browser chromium --disk
python scripts/test-science-parity.py --output /tmp/parity-webkit --browser webkit --disk
python scripts/test-science-startup.py --browser chromium
python scripts/test-science-startup.py --browser webkit
```

The script independently runs the production server entry point and real
browser worker on identical synthetic FITS, including calibration frames and a
frame exclusion. Public scientific responses are cached once for both runs.
It requires exact equality of all calibrated pixel arrays, saved PSF arrays,
selected photometry, final-fit input hashes, numeric light-curve files and final
parameters/uncertainties. Plot pixels, timestamps and execution-location notes
are not numerical equality criteria.

The disk filesystem tests additionally exercise exact binary read/write,
memory-mapped files, ZIP64/wide offsets, interrupted transactions and storage
failures. Real OPFS tests measure interpreter/storage memory while processing
1 GiB, then terminate and reopen a worker to verify recovery. These validate
storage semantics separately from the scientific comparison; passing a storage
test alone is not evidence of numerical or physical accuracy.

For private observational data, `--archive PATH --selection PATH --prepare-only`
compares every retained calibrated image and target/comparison PSF and aperture
measurements in the first, 32nd and 67th retained frames. Keep private inputs and
outputs outside Git. This complements the full synthetic reduction without
changing or republishing an existing observation.

The startup check blocks all scientific network requests while importing EXOTIC,
compares the browser/server IERS table hashes and Earth-location timing
calculations, and checks that a second fresh server interpreter reuses the exact
reference bytes cached by the first. Transport tests exercise bounded retries
and preserve the upstream host and connection error in failure messages.

Exact agreement is a reproducibility check. It does not by itself establish
physical accuracy, remove correlated noise, or justify smaller uncertainties.
The independent native EXOTIC/aperture audits and tests against known geometry
remain relevant when changing scientific algorithms or dependencies.
