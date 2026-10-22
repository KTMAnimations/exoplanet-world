# Exact aperture-mask reuse

The implementation in `services/worker/app/exotic_aperture_cache.py` is enabled
by default inside the reduction's isolated photometry workers. Serial fallback
calls retain the original EXOTIC kernel. The quality checks and benchmark in
this audit run locally; they do not exercise a production job.

EXOTIC 4.3.1 evaluates 20 aperture radii and 19 background-annulus choices for
each star/frame. Its `aperPhot` reconstructs the same exact Photutils aperture
mask for each annulus. The candidate retains one geometry entry per worker,
keyed by the complete subpixel position and radius. Photutils still extracts
pixels from the current image on every call. The original background estimator,
fractional weights, pixel subtraction, multiplication and sum execute unchanged.
It does not use the upstream alternative of subtracting an area-scaled background
after summing raw flux, which can change floating-point rounding.

## Quality checks

`services/worker/tests/test_exotic_aperture_cache.py` compares the installed,
pinned EXOTIC bodies and the candidate at these boundaries:

- Exact mask weights, bounding boxes and cutouts at integer/subpixel positions,
  image edges, outside images and across changes in image shape.
- All background calls and their returned level, scatter and pixel count.
- Every flux/background value in complete 20-by-19 grids, with changing images,
  NaN/Inf pixels, noncontiguous arrays and several input dtypes.
- The default worker initializer constructs only 20 masks for all 380 trials,
  and the actual two-process adapter matches original values across frames
  without a test initializer or opt-in.
- Native least-squares trial fits, their uncertainties, residuals and selected
  trial on a synthetic transit sequence, with the same random seed.
- Input immutability, NumPy error behavior, warnings and random state.

The comparisons require matching shapes, dtypes and raw bytes. The tests retain
the baseline's existing edge/invalid-pixel behavior; they do not certify that
behavior as scientifically correct. The final nested-sampling posterior was not
rerun as part of this evaluation. Its code/settings are unchanged, and the tested
photometry passed to downstream fitting is identical.

## Local benchmark

Run locally:

```sh
python3 scripts/benchmark-exotic-apertures.py --repeat 7 --output output/exotic-aperture-audit/benchmark.json PATH_TO_SAMPLE_FITS...
```

The recorded run uses six real images spread across the official
[EXOTIC HAT-P-32 b sample night](https://github.com/rzellem/EXOTIC_sampledata/tree/main/HatP32Dec202017),
the three stars in upstream's sample initialization, and the complete grid:
6,840 measurements per repetition. It uses EXOTIC 4.3.1, NumPy 1.26.4,
SciPy 1.14.1 and Photutils 2.0.2, matching the project's scientific dependency pins.
After warm-up, original/candidate order alternates across seven repetitions.

Median single-process aperture/background time was **2.483 seconds original**
and **2.258 seconds with reuse**: **9.06% less time** for that measured work.
Flux and background bytes match on every repetition. This excludes image
downloads, preparation, alignment, process communication, candidate selection
and posterior fitting; it is not a production or full-reduction speed estimate,
and it does not measure a real LCO dataset.

The ignored `output/exotic-aperture-audit/` directory retains the input source
URLs/Git blob identifiers and detailed timing JSON. No observed FITS or private
runtime data are committed.

## Validation

The initial local checks passed: 707 worker tests, 401 frontend tests, repository
ESLint and TypeScript. The worker suite used the existing local scientific
environment with the versions above; no packages were installed on the server.
The nine reuse-specific tests cover the boundaries listed above. An earlier
broad run hit an unrelated LCO browsing test failure; it passed in isolation and
the subsequent complete suite passed. Both logs are retained with the audit.

Enabling the default worker passed all 721 worker tests in an isolated checkout,
including the nine reuse-specific tests. A separate focused run passed 37 tests
for aperture reuse, parallel photometry, centroids and downstream fitting. The
standalone reduction-launcher import also initialized reuse successfully. Full
grids and downstream trial fits remained byte-identical to the original kernel.
The first broad run hit a plate-solver cancellation timing failure; it passed
alone and in the isolated complete suite. Logs are retained in the ignored
`output/exotic-aperture-enable/` directory. No production scientific runs are
used for validation.
