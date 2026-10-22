# Pixel source evidence

**Calibration has not passed.** [Analysis and interpretation](../../discovery-pixel-controls-2026-10-22.md) describe the retained failed initial experiment, explicit fixes to the injection experiment and independent conditional source-template diagnostics.

- `results/`: initial Gaussian injections into the saturated pi Men field, including the failed covariance coverage.
- `wasp46-empirical/` and `pi-men-empirical/`: fixed depth-stratified empirical injections and unaltered null controls with the original centroid method.
- `wasp46-template-fit/` and `pi-men-template-fit/`: same input files, seed, ephemerides and depths; independent inverse-variance source-template evidence added. Original centroid outputs remain unchanged.
- `*-input.json`: exact public input URLs, sizes and hashes. Download those files to reproduce; large FITS files are not duplicated into Git.
- `source-manifest.json`: code hashes and case-artifact hashes. The final benchmark script adds aggregate template counts/source hashes; the numerical model source was unchanged after the saved paired runs.

Run from the repository root using the project's science dependencies:

```sh
PYTHONPATH=services/worker python scripts/benchmark-discovery-pixels.py \
  --fits /path/to/wasp46-s1-tpf.fits --output /tmp/wasp46-pixels \
  --trials 20 --bin-minutes 30 --injection-model empirical --seed 4417
```

Repeat with pi Men. Use `--injection-model gaussian` for the original limited experiment. Each arm retains every case as JSONL, its summary, and empirical injection templates where applicable. Reused noise from two stars does not constitute independent population calibration or a planetary false-positive probability.
