# Research evidence and reproduction

Read the [main report](../discovery-yield-and-throughput-2026-10-22.md) first. This folder contains analysis artifacts only; it is not production application code.

## Evidence inventory

- [science-audit.md](science-audit.md): scientific source audit, primary research, survey strategy and validation design.
- [speed-audit.md](speed-audit.md): scheduler, archive, persistence and concurrency analysis.
- [benchmark-audit.md](benchmark-audit.md) and [benchmark-audit.json](benchmark-audit.json): per-target reanalysis of the committed 24-host experiment.
- [profile.json](profile.json): new three-host numerical/report profiling, full/headless equivalence and lossless cadence-storage tests.
- [metadata-benchmark.json](metadata-benchmark.json): actual pinned functions with synthetic 100/1,000/5,000/10,000-job ledgers.
- [kernel-probes.json](kernel-probes.json): identical-output BLS chunk comparison, duration grid and catalog-attribution reproduction.
- [TLS experiment](tls2/README.md): single-core BLS/TLS2 comparison, raw measurements and logs.
- [provenance.json](provenance.json): pinned scientific source hashes and reproduction-script hashes.
- `*-inputs.json`: public archive URLs, product metadata and exact FITS hashes. `stellar-reference.json`: a public NASA query snapshot for the three profile hosts. This contains stellar properties, not planet ephemerides supplied to detection.

The recorded temporary filesystem paths describe where original experiments ran. They are not production paths. Reproduction scripts here have portable source/output arguments or environment variables; measured JSONs and logs were not rewritten to manufacture new results.

## Environment

Original experiments used the pre-existing `/tmp/exorelay-local-tests/bin/python` unchanged: Python 3.11.15, NumPy 1.26.4, SciPy 1.14.1, Astropy 6.1.7, Lightkurve 2.5.1, LEO-Vetter 1.2.0, Matplotlib 3.9.4, batman-package 2.5.3 and lmfit 1.3.4. Hardware: Apple M4 Pro, 48 GiB memory, macOS 26.3.1 ARM64. The parent profile limits BLAS/OpenMP to one thread. TLS additionally limits Numba to one worker. Other research processes could affect short timing samples.

Use an isolated Python 3.11 environment with these packages for reproduction. Do not alter production dependencies. The report does not claim that these laptop timings predict the native Linux ARM64 server.

## Freeze the same source

Create a new scratch source directory from Git revision `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6`. Use `git archive` from the repository; include `services/worker/app`, `docs/discovery-blind-benchmark.json`, and `docs/discovery-corpus-benchmark.json`. Do not check out over an edited working tree. The source file hashes must match `provenance.json` before treating a rerun as the same experiment.

All commands below use illustrative absolute scratch paths. Substitute real paths, keeping outputs outside the checked-in evidence folder so originals remain available.

```sh
python /path/to/evidence/prepare-inputs.py /tmp/new-discovery-inputs
python /path/to/evidence/profile.py /tmp/pinned-discovery-source /tmp/new-discovery-inputs
python /path/to/evidence/kernel-probe.py /tmp/pinned-discovery-source /tmp/new-discovery-inputs
python /path/to/evidence/metadata-benchmark.py /tmp/pinned-discovery-source /tmp/new-metadata-results.json
python /path/to/evidence/benchmark-audit.py /path/to/exorelay /tmp/new-benchmark-audit.json
```

The metadata experiment creates about 30,000 minimal files in a fresh temporary directory and never uses network access. It does not run the actual application. The profile writes diagnostic figures and CSV/binary comparisons only under the supplied scratch output directory. Its temporary headless implementation is derived from the pinned report function using an AST transformation. It is an experiment, not a maintained implementation proposal. Every numerical vetting field is compared exactly against the full report for each input.

The main profile deliberately excludes catalog calls, survey orchestration, additional-sector measurements and joint fitting. Its stellar properties come from the saved NASA `pscomppars` snapshot rather than TIC. Selected known planets do not represent survey-wide noise, false-positive rates or completeness. The first search includes first-use imports; reporting alternates full/headless modes with two runs each.

For TLS, copy `tls2/benchmark.py` to a new scratch experiment directory. Install only `transitleastsquares==2.0.1` into its adjacent `packages/` with an isolated target install. Its dependencies NumPy, Numba and tqdm must be available in the chosen interpreter. The original experiment used Numba 0.59.1. Set `EXORELAY_RESEARCH_SOURCE` to the pinned source directory and `EXORELAY_RESEARCH_DATA` to the prepared input directory, then run the copied script. Each child has a 120-second timeout. Use a new experiment directory for cold compilation; reused caches change first-call timing. The raw `bls.json`, `tls-fused.json` and `tls-default.json` files contain all repetitions and options.

## How to interpret the numbers

Separate four evidence classes:

1. Deterministic source behavior and executed policy probes.
2. Local measurements on the exact described fixtures, inputs and hardware.
3. External authors' results with their own hardware, comparators and samples.
4. Proposed engineering/scientific targets that remain unmeasured.

No whole-pipeline 10× improvement, new planetary discovery, survey-wide false-positive probability, or production performance was measured here. No existing observations/results were removed, production jobs run, or services changed.
