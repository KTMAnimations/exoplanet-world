# CPU and optional GPU search-engine experiment

The production search remains Astropy BLS. On three frozen development curves, TLS 2.0.1 did not provide a CPU speed advantage. These unmodified curves have unknown planet labels, so the experiment cannot establish which engine is more accurate.

| Engine | Median warm CPU seconds | Median warm wall seconds | Execution |
| --- | ---: | ---: | --- |
| Astropy BLS | 0.302 | 0.763 | Complete |
| TLS 2.0.1 approximate `fused-pl` | 0.396 | 1.040 | Complete |
| TLS 2.0.1 exact `fused` | 1.351 | 3.362 | Complete |
| cuvarbase GPU BLS | — | — | Unavailable: no installed CUDA environment |
| CETRA | — | — | Unavailable: no installed CUDA environment |

Hardware: Apple M4 Pro, 48 GiB RAM, macOS ARM64. This computer has no NVIDIA CUDA device. Unrelated work ran concurrently, so wall time is descriptive. Every executed engine received bit-identical prepared time, flux and uncertainty arrays, verified by hash. The first call and two subsequent calls per host are retained separately; the table pools the six subsequent calls. Each engine runs in its own bounded subprocess with single-threaded numerical libraries.

The common period range is 0.5 days to the smaller of 15 days or half the observed baseline. BLS uses its reference period/duration grid and local refinement. TLS uses its own grids, templates and default stellar priors; scores and trial counts are not interchangeable. Both TLS variants choose a different largest peak from BLS on two of the three curves. This is a first-peak kernel comparison, excluding numerical vetting, multiple signals, catalog/network work, source analysis and follow-up.

## Reproduction

Install the worker's pinned science dependencies and optional `transitleastsquares==2.0.1` in an isolated environment. Restore the public FITS identified by the [frozen manifest](../../discovery-implementation-benchmark-2026-10-22/corpus-manifest.json), checking every SHA-256; the benchmark guide describes the `fetch` command.

```sh
python scripts/benchmark-discovery-engines.py \
  --manifest /tmp/restored-corpus/manifest.json \
  --source /path/to/source-snapshot \
  --output /tmp/discovery-engine-comparison \
  --partition development --limit 3 --repeats 3 --timeout 180
```

The individual JSON files retain source/input/array hashes, package versions, trial counts, periods and cold/warm timings. `summary.json` is a compact view. The source evolved outside the measured search during implementation; use the recorded hashes to identify an exact rerun, and report a new source identity for later runs.

The optional adapters are implemented but have **not been executed or validated on CUDA hardware**. Their API assumptions follow [cuvarbase's BLS documentation](https://cuvarbase.readthedocs.io/en/latest/bls.html) and [CETRA commit 93aa395](https://github.com/leigh2/cetra/tree/93aa3953a69f690ba9cc0926bafe9c86e37c4280). A CUDA run must include initialization/transfer costs, numerical comparison, recovery and structured-control calibration before any production engine switch. [Astropy BLS](https://docs.astropy.org/en/stable/timeseries/bls.html) and [TLS documentation](https://transitleastsquares.readthedocs.io/en/latest/) describe the CPU algorithms.
