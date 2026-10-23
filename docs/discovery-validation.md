# Source attribution and optional physical validation

The source worker retains TESScut FITS, Gaia query CSV, per-event difference images, event bootstrap samples, shifted-phase controls and the candidate's original search-lane light curve. Difference localization remains **unresolved** for planetary validation. A local centroid error ellipse does not include WCS errors, PRF mismatch, unresolved stars or a population false-positive rate. TIC Gaia DR2 identifiers are never compared as if they were Gaia DR3 identifiers; an explicit DR3 identity or a retained, bidirectionally unique official DR2/DR3 neighborhood association is required to label a DR3 neighbor as the target. Missing, split or merged associations stay unresolved. The matched DR3 position is propagated with its proper motion to the sector epoch before projecting into pixels.

The automatic `batman` fit estimates a circular transit shape with exposure integration and per-sector offsets. Its covariance is conditional on the supplied stellar properties and model assumptions. It does not calculate false-positive probability or confirm a planet.

An independent inverse-variance template diagnostic fits nonnegative amplitudes at the target and Gaia-neighbor positions. A declared elliptical-Gaussian shape grid is fitted to the out-of-event image with a background plane; that shape and those positions remain fixed for the difference-image fit and event bootstrap. Single-source and simultaneous-source fits, conditional amplitude covariance and bootstrap dominance are retained. These are conditional diagnostics, not a calibrated TESS PRF or a source validation decision. The original centroid and its failed calibration tests remain visible. See [the archived pixel control results](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/reports/discovery-pixel-controls-2026-10-22.md).

## Optional TRICERATOPS engine

`app.discovery.validation.source_aware_validation` implements the [published TRICERATOPS model](https://doi.org/10.3847/1538-3881/abc6af) using its [official API](https://github.com/stevengiacalone/triceratops). The optional dependency is pinned in `services/worker/requirements-validation.txt`. It is not installed by the normal application requirements. Resolve and validate its dependencies in an isolated science environment before enabling it; the current implementation tests its API contract with a deterministic test engine, not an observed planetary FPP.

Set `DISCOVERY_TRICERATOPS_CONFIG` to a local JSON configuration for **one specific target**. Missing or mismatched evidence produces an explicit unresolved result with a requirements list. Example schema (replace every example input with verified target-specific evidence):

```json
{
  "enabled": true,
  "target_tic": "123456789",
  "prior_mode": "published",
  "trilegal_file": "/absolute/path/background.csv",
  "trilegal_sha256": "sha256-of-the-exact-background-file",
  "trilegal_sky_region": {
    "coordinate_frame": "ICRS",
    "ra_degrees": 100.0,
    "dec_degrees": 20.0,
    "radius_degrees": 0.1
  },
  "source_completeness_reviewed": true,
  "repeats": 3,
  "draws": 1000000,
  "seeds": [817, 8736, 16655]
}
```

Only mark source completeness reviewed after reconciling the retained Gaia/TIC sources, DR2/DR3 identity, unresolved-source constraints and imaging evidence. If a high-resolution contrast curve exists, also provide `contrast_curve_file`, `contrast_curve_sha256` and `contrast_filter`. Absence of such a curve never implies that undetected companions have been excluded.

The engine requires physical CCD extraction apertures for each sector actually present in that candidate's lane data, a complete Gaia query, an appropriate retained background-star simulation and a known common exposure time. Mixed-cadence fits remain unresolved because this adapter cannot express independent integration kernels. The TRILEGAL sky region must contain the target and explicitly declare ICRS coordinates. A configuration for a different TIC cannot silently apply to every survey star.

Verified background and contrast files are copied into the job's `validation-*` artifacts with SHA-256 hashes. The adapter retains its phase-bin data, source table, every Monte Carlo replicate, every scenario table and the mean and scatter of FPP/NFPP. It uses fractional transit depth, no dropped scenarios, no internal process fanout and the maximum phase-bin uncertainty as the conservative scalar uncertainty required by this API. The network-bearing constructor occupies a shared archive-request slot. The source process imposes the overall resource budget.

An engine result is `computed_for_review` with `validated: false`. Scientific review must assess priors, Monte Carlo convergence, catalog/source completeness, unresolved companions, correlated light-curve noise and model misspecification. A threshold alone never promotes a candidate to confirmed.

## Reproducible pixel injection controls

Run the fixed pixel experiment on a retained TDB TESScut or SPOC target-pixel FITS file. Larger stamps are cropped to their central 9×9 pixels:

```sh
PYTHONPATH=services/worker python scripts/benchmark-discovery-pixels.py \
  --fits /absolute/path/cutout.fits --output /tmp/pixel-calibration --trials 20 \
  --bin-minutes 30 --injection-model empirical
```

It retains each on-target injection, displaced-source injection and unchanged-data null-control result as JSONL, plus aggregate centroid error, error-ellipse coverage, source-screen outcome and shifted-phase-tail counts. The source file and FITS hashes are recorded. Empirical mode uses the retained, background-subtracted local stellar image at its WCS position, with declared spatial taper, fixed depths of 200/1000/5000/20000 ppm, and a displaced companion baseline plus shot noise. Gaussian mode preserves the original deliberately limited experiment. Neither is a measured deblended TESS PRF. One reused host/sector does not establish population calibration; this experiment is an engineering check and must be expanded across independent stars, crowding, pointing systematics, cameras and sectors before calibrated source thresholds are enabled.
