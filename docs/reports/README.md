# Research archive

Historical research and audit files that used to live here are in the annotated tag `research-evidence-2026-10-23` (commit `82a973bbc6f1ff090607f8d18e16055141e46c7a`). They are unchanged, so their internal links and scripts still work. This directory keeps only this index.

Contents of the tag:

- `docs/reports/`: Discovery research, implementation and benchmark bundles, yield and throughput, pixel controls, multi-sector smoke test, reduction reliability, transit-model performance measurements.
- `scripts/benchmark-discovery-engines.py`, `scripts/benchmark-discovery-scheduler.py`: retired benchmark tools.
- `docs/`: execution parity, reduction pipeline and investigation pipeline audits, landing page research, the October 8 submission audit, the aperture-cache audit, Discovery blind and corpus benchmarks, plate-solving benchmarks.

Browse at `https://github.com/KTMAnimations/exoplanet-world/tree/research-evidence-2026-10-23`, or check it out in a separate worktree:

```sh
git fetch origin tag research-evidence-2026-10-23
git worktree add --detach ../exoplanet-world-research refs/tags/research-evidence-2026-10-23
```

Reproduce a result with the inputs, versions and dependencies pinned in that report. These are historical measurements, not a check of the current release or proof that a planet is real.

Write new benchmark output to the ignored `output/` directory.
