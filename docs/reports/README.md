# Research evidence archive

The 150 historical research and audit files formerly in this directory are
preserved unchanged in the annotated tag `research-evidence-2026-10-23`, at
commit `82a973bbc6f1ff090607f8d18e16055141e46c7a`. Their contents were checked
byte for byte before removing 14.2 MiB of generated artifacts from the active
checkout. The archived source snapshots, manifests, measurements and plots
remain together, so their internal links and reproduction scripts still work.

| Evidence | Frozen files |
| --- | --- |
| Discovery research, profiling and engine experiments | [Research bundle](https://github.com/KTMAnimations/exoplanet-world/tree/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-research-2026-10-22) |
| Discovery implementation, scheduling, pixels and multiple sectors | [Implementation report and bundle](https://github.com/KTMAnimations/exoplanet-world/tree/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-implementation-2026-10-22) |
| Paired injection/control experiments and throughput measurements | [Benchmark report and bundle](https://github.com/KTMAnimations/exoplanet-world/tree/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-implementation-benchmark-2026-10-22) |
| Discovery yield and throughput research | [Report](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-yield-and-throughput-2026-10-22.md) |
| Pixel calibration controls and unresolved scientific limits | [Report](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-pixel-controls-2026-10-22.md) |
| Multiple-sector development smoke test | [Report](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-multisector-smoke-2026-10-22.md) |
| Reduction reliability investigation | [Report](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/run-reliability-2026-10-23.md) |
| Exact transit-model cache performance measurements | [Measurements](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/transit-model-performance-2026-10-23.json) |

The same frozen revision preserves these retired tools and supporting reports
that were previously kept elsewhere in the checkout:

| Historical material | Frozen files |
| --- | --- |
| Experimental first-peak engine comparison and synthetic scheduler profiler | [Engine tool](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/scripts/benchmark-discovery-engines.py), [scheduler tool](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/scripts/benchmark-discovery-scheduler.py) |
| Browser/server execution, reduction replay and investigation recovery audits | [Execution audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/execution-parity-audit.md), [reduction audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reduction-pipeline-audit.md), [investigation audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/investigation-pipeline-audit.md) |
| Homepage design research and the October 8 submission follow-up | [Design research](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/landing-page-research.md), [submission audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/submission-audit-2026-10-08.md) |
| Exact aperture-cache measurements | [Aperture audit](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/exotic-aperture-audit.md) |
| Original Discovery regression measurements | [Blind benchmark](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/discovery-blind-benchmark.json), [corpus benchmark](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/discovery-corpus-benchmark.json) |
| Plate-solving timings and coordinate gates | [Before preflight](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/plate-solving-benchmark-before-preflight.json), [after preflight](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/plate-solving-benchmark.json) |

To inspect or reproduce the evidence without replacing current application files,
open an isolated worktree from the frozen tag:

```sh
git fetch origin tag research-evidence-2026-10-23
git worktree add --detach ../exoplanet-world-research refs/tags/research-evidence-2026-10-23
```

The complete reports are then under `../exoplanet-world-research/docs/reports/`.
Follow each archived report's pinned inputs, source versions, dependencies and
experimental limits when reproducing a result. Archive links identify historical
measurements; they do not certify the current release or establish planet validity.

New generated benchmark output belongs under the ignored `output/` directory.
Preserve future frozen evidence in a separate versioned archive before linking to
it from maintained documentation. This directory keeps only the archive index.
