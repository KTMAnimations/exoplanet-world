# Bounded TLS2 versus current BLS experiment

Executed 2026-10-22 on Apple M4 Pro, macOS26.3.1 arm64, Python3.11.15, NumPy1.26.4, Numba0.59.1. Every engine used one CPU worker and single-thread BLAS/OpenMP settings. No GPU was involved.

The existing `/tmp/exorelay-local-tests` environment was used unchanged. TLS2.0.1 alone was installed with `uv pip install --no-deps --target /tmp/exorelay-tls2-experiment/packages transitleastsquares==2.0.1`. It requires NumPy, Numba and tqdm, already available. Separate task-local Numba and Matplotlib caches were used.

Input: the previously downloaded TIC261136679 sector1 SPOC FITS. SHA256 `1eecffff3afa7e8c4ad763b6907e62447bacf339968292d86be45acd9bf1d609`. The pinned Exorelay source was `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6` in the parent investigation snapshot. Its actual `load_curve`, two-day `detrend`, `search_cadences` and weighted five-minute `bin_series` functions were called. This produced18,264 native retained measurements and7,442 search bins over27.8801054days. All three engines consumed byte-identical time/flux/error arrays, SHA256 `15d518c1e133758cff39b22dddd9ac4af68b9b4d4188853b80f28ea2301cfab0`.

Search interval:0.5–13.9400527days. No catalog period or epoch was supplied. TLS used generic default solar-density/limb-darkening assumptions, not target-specific fitted parameters.

| Engine | First search call | Warm median,3 calls | Period trials | Recovered period |
|---|---:|---:|---:|---:|
| Current Astropy BLS peak search |0.343s|0.340s|17,988 plus1,001 refinement|6.2677721d|
| TLS2 exact `fused` |6.102s|0.958s|2,553|6.2668610d|
| TLS2 default approximate `fused-pl` |5.132s|0.335s|2,553|6.2668610d|

Both TLS runs started with fresh empty Numba caches. Their first-call costs therefore include JIT compilation/warmup plus searching. Warm repetitions reuse compiled kernels in the same process. The exact fused backend was approximately2.8times slower than BLS here. The approximate default was essentially tied with BLS; the1.5% measured advantage is too small to call a meaningful speed improvement from this test.

The BLS comparator reproduces only the first broad peak search and1001-point local refinement, using current duration grid and oversampling. It deliberately excludes baseline refitting, native-cadence vetting, plotting, catalogs and additional-sector follow-up. TLS `.power()` also calculates its final fit/statistics. These are different algorithms: BLS maximizes a box-depth SNR on its existing grid; TLS uses a physical transit template, density-based grid and its own SDE. Scores and depths are not directly comparable. In particular TLS's `depth` output is normalized flux at the transit bottom whereas the BLS `depth` is a decrement.

The TLS exact and approximate backends recovered the same period and duration here, with slightly different template depth/SDE. Both are consistent with the known pi Men c transit to the project's broad initial recovery criterion, but this single positive control says nothing about overall sensitivity, false-positive rate or long-baseline performance.

Startup caveat: the first BLS child took21.57s total because importing Lightkurve initialized an empty Matplotlib font cache. Its log explicitly records that operation; preprocessing/import time must not be interpreted as BLS compute cost. Later children reused that common font cache. Their total child wall times are therefore not a fair end-to-end engine comparison. Per-call search timings in the table are separately measured. TLS issued a default-grid warning during its tiny compilation warmup; its actual search used2,553 periods across the requested range.

Reproduction: `/tmp/exorelay-local-tests/bin/python /tmp/exorelay-tls2-experiment/benchmark.py`. Each child has a120-second process timeout; all finished normally. The script records whether the Numba cache was empty at start. A second invocation uses existing caches and its first call is consequently not compilation-cold; copy the experiment to a fresh directory to preserve these original results and repeat a cold run. The data and pinned source paths are explicit in the script.

Conclusion: TLS2 is available and technically usable on this CPU environment. This single-sector example provides no evidence that replacing the current Astropy search with TLS2 would deliver a massive speedup. TLS2 remains worth a larger sensitivity and multi-sector benchmark; rendering/startup/staging improvements or a different long-baseline engine can have greater end-to-end impact.

Portable reproduction: the saved benchmark.py uses EXORELAY_RESEARCH_SOURCE and EXORELAY_RESEARCH_DATA. Copy it to a fresh scratch directory before running; install TLS into that directory’s packages/ with --no-deps. See ../README.md. Original timings and logs above remain unchanged.
