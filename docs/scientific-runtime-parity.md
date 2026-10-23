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
- Astroalign's unchanged RANSAC function receives a fixed generator seed
  (20261021). Its previous unseeded `default_rng()` was independent of EXOTIC's
  `np.random.seed` and could change trial order across runs.
- EXOTIC retains its own deterministic preprocessing seed. Each final nested fit
  retains the shared seed 20261021 and original 200,000-call budget.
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
dependency versions, registration seed and configuration hashes.
`sampling-protocol.json` additionally fingerprints the actual final-fit arrays,
priors and parameter order. A server source/runtime mismatch fails before a
calculation starts; it never silently falls back to native numerical libraries.
Configuration hashes include private workspace paths and observing notes, so
they are provenance records, not a cross-location equality test.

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
