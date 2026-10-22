# Pixel source controls — 2026-10-22

**Population source calibration has not passed.** The event-bootstrap centroid covariance fails to cover deterministic image-moment/PRF bias, even for strong injections. A new independent inverse-variance source-template diagnostic correctly identifies all 40 strong injected sources across these two stars, but this small development experiment does not validate a population source classifier. Every result remains unresolved for source/planet validation.

## Inputs and reproducibility

The experiment uses official S1 SPOC target-pixel files, quality-zero cadences, the central 9×9 stamp, and explicit 30-minute averaging. Raw files are retained under `/tmp/exorelay-pixel-calibration` and are reproducible from the linked official downloads. Permanent case data, summaries, templates and manifests are in [the pixel evidence directory](discovery-implementation-2026-10-22/pixels/README.md). No detector full-frame images were downloaded.

| Input | TESS magnitude | Raw bytes | SHA-256 |
|---|---:|---:|---|
| pi Men, TIC 261136679 |5.1054|93,352,320|`0145804d17a98f4b1ca5bf60028c2fcff49a108a984ae494ba1b9fced3445423`|
| WASP-46, TIC 231663901 |12.4069|49,184,640|`70782b5f265c0c43a95ed7e4f5ff9e987314597597bda7b671a9e591bca7efd7`|

Sources: [pi Men SPOC TPF](https://stpubdata.s3.amazonaws.com/tess/public/tid/s0001/0000/0002/6113/6679/tess2018206045859-s0001-0000000261136679-0120-s_tp.fits), [WASP-46 SPOC TPF](https://stpubdata.s3.amazonaws.com/tess/public/tid/s0001/0000/0002/3166/3901/tess2018206045859-s0001-0000000231663901-0120-s_tp.fits).

```sh
PYTHONPATH=services/worker python scripts/benchmark-discovery-pixels.py \
  --fits /tmp/exorelay-pixel-calibration/wasp46-s1-tpf.fits \
  --output /tmp/pixel-control-rerun --trials 20 --bin-minutes 30 \
  --injection-model empirical --seed 4417
```

Repeat with the pi Men input. The CLI records raw/source hashes, input crop, cadence binning, injected ephemerides, depth, template, bootstrap seeds, every case and summary. The per-pixel stellar template and noise are retained as NPZ. Output data include original centroid evidence plus the independent template fit; no original source threshold is relaxed.

## Failed initial experiment and its cause

The initial Gaussian injection experiment on pi Men had median centroid errors of 2.261 pixels for on-target and 3.540 pixels for displaced-source injections. Its event-bootstrap 3σ ellipse covered 11/20 and 0/20 true injection positions, respectively. All 60 cases remained unresolved.

Inspection revealed two problems with that experiment: pi Men is heavily saturated, with bleed columns around 105,000 electrons/s/pixel; Gaussian amplitudes had been scaled by the stamp's median background noise rather than noise at the injected bright source. The nominal SNR consequently overstated source SNR. Its arbitrary injection point [4.1,4.2] was also distinct from the actual target WCS position [4.143,2.838] in the cropped stamp. The run remains retained at `results/`; it is not discarded or reclassified as a successful calibration.

## Predeclared weak/strong empirical-template experiment

The subsequent experiment retains real pixel noise and fixes depths at 200, 1000, 5000 and 20000 ppm, five ephemerides per depth per source position. On-target injection dims the background-subtracted local stellar image at its actual WCS position. Off-target injection first adds a positive companion baseline and its shot noise, then dims that source 2 pixels away. Its template is explicitly a tapered empirical stellar image, with unresolved-blend and saturation limitations, rather than a measured spacecraft PRF. Unaltered data at the same trial ephemerides provide 20 null controls per star.

| Star and source | Median centroid error at 5000 ppm | At 20000 ppm |
|---|---:|---:|
| WASP-46, on target |0.223 px|0.121 px|
| WASP-46, displaced |0.147 px|0.133 px|
| pi Men, on target |0.359 px|0.353 px|
| pi Men, displaced |0.355 px|0.351 px|

The weak cases often lack shifted-phase control support. Strong cases localize spatially, but their very small event-bootstrap covariance fails to include the repeatable 0.1–0.35 pixel image-moment/PRF bias. Adding an arbitrary uncertainty floor or relaxing a threshold would conceal this failure, so neither was done.

## Independent source-template evidence

The implemented diagnostic fits up to eight catalogued positions simultaneously with nonnegative source amplitudes, a background plane, and inverse pixel variance. It chooses a fixed elliptical-Gaussian shape from a declared grid using the out-of-event mean image. The difference-image fit and event bootstrap then retain that template and the catalog positions. It saves single-source χ² comparisons, simultaneous amplitudes, conditional covariance and bootstrap dominance; it never produces a planetary probability or source-validation pass.

With the same raw images, ephemerides and injections, the preferred template source was correct for all 20 strong cases on each star: 10 on-target and 10 displaced cases at 5000/20000 ppm. On WASP-46 it was correct for 8/10 on-target weak cases and 5/10 displaced weak cases; one 1000 ppm displaced case had shifted-phase support but incorrectly favored the target. One of 20 unaltered null cases per star also passed the local phase-tail ≤0.05 screen. These observed failure modes rule out promoting this screen to calibrated validation.

Runtime for 60 cases increased from 10.39 s to 13.11 s on WASP-46 and 9.45 s to 12.65 s on pi Men after adding the independent template fits. Timings share a busy machine with other benchmarks and are descriptive, not isolated throughput claims.

The original empirical runs are retained in `wasp46-empirical/` and `pi-men-empirical/`; paired runs with template diagnostics are in `wasp46-template-fit/` and `pi-men-template-fit/`, permanently retained in [the pixel evidence directory](discovery-implementation-2026-10-22/pixels/README.md) and also available under `/tmp/exorelay-pixel-calibration`. These are development cases sharing two noise realizations, not independent held-out stars. Calibrated thresholds require a broader independent corpus spanning crowding, saturation, cameras, sectors, pointing behavior, real eclipsing binaries and real PRF/WCS uncertainty.
