# Investigation archive checks

Investigations from `investigation-4` on check public archives within 2.5′ of the
star. Code: `services/worker/app/discovery/archive_checks.py`.

| Check | Source |
| --- | --- |
| Nearby stars | Gaia DR3 `gaia_source` (3′ cone, cached 30 days); target RUWE |
| Variable stars | VSX `B/vsx`, ASAS-SN `II/366`, ZTF `J/ApJS/249/18`, Gaia DR3 `vari_eclipsing_binary` |
| ZTF photometry | IRSA ZTF light-curve API, g and r |
| Rubin photometry | RSP TAP `dp2`, needs `RSP_TOKEN` |
| LCO frames | LCO archive `frames/?covers=POINT(ra dec)`, public BANZAI frames |

Responses are saved in `archive-evidence/` with URL, query and SHA-256, and the result
in `archive-checks.json`; both are exported. ZTF keeps only the light curves it used,
plus the full response's hash. A failed service marks only its own check
unavailable; a retry reuses completed checks.

`investigation-5` adds scientific evidence states, bounded BJD_TDB follow-up
windows and durable stage checkpoints. Derived checks are reused only with
matching inputs and a fresh per-stage timestamp. New timing, depth, coordinates,
policy or credential availability invalidates affected checks. Partial catalog
failures and truncated inventories remain retryable. Completed photometry is
saved before subsequent network requests.

## Rules

- **Possible source:** a total eclipse of the star would produce the TESS depth,
  `depth × 10^(0.4 ΔRP) ≤ 1`. Stars without G_RP use G − 1.
- **Target:** Gaia's DR2→DR3 neighbourhood table, else the only DR3 source within 2″
  with G_RP within 1 mag of Tmag. Several sources within 2″ are reported as a blend.
- **Timing:** a TESS joint fit if one exists, else published errors with zero
  covariance. `σ² = σ_epoch² + 2n·cov + n²σ_period²`. A point is used only if
  3σ < half the duration. ZTF HJD + 69.184 s; Rubin MJD TAI and LCO UTC are converted
  to BJD_TDB with astropy.
- **Depth:** equal-night in-transit means against the out-of-transit median.
  Complete exposures must fit inside the timing-guarded transit or baseline
  window. Error uses the larger of robust baseline scatter and measured
  between-night scatter, divided by √nights. From `archive-checks-3`, propagated
  reported photometric errors supply a floor for the equal-night mean and median
  baseline. ZTF magnitude errors are converted to relative-flux errors; Rubin
  uses native flux errors. Invalid errors are excluded, and a zero empirical
  error cannot clear a contaminant. These conditional Gaussian error floors do
  not calibrate shared night/field systematics. Invalid timing covariance remains
  unknown; it cannot be clamped to perfect timing.

- **Verdicts:** eclipse if depth ≥ 5σ and ≥ ¼ of the depth needed; cleared if
  depth + 3σ < ½ of the depth needed; otherwise inconclusive.
- **Period match:** within 0.2% of 1/3, 1/2, 1, 2 or 3 times the period. A VSX EP
  entry at the same period means a known planet.
- **LCO:** frames whose exposure overlaps a predicted transit, grouped by night and
  instrument. Up to 10 pages, cached 1 day.

`investigation-8` reassesses previously ready or incomplete investigations under
this uncertainty policy. Original reports and source-photon evidence remain
available; unchanged source-image checks can be reused.

A concern or an incomplete nearby-source/variable-catalog assessment blocks
"Ready for review". Binary-host evidence also requires an explicit companion
assessment. These thresholds are conventions,
not a calibrated false-positive probability.

Rubin archive photometry in an investigation requires a private investigation
owned by the configured authorized Rubin account. Shared survey evidence never
receives that account's restricted photometry. The local scientific adapter can
still perform authorized private research. A missing coadd Object triggers a
bounded Source-table inventory, with association, quality and forced-photometry
coverage explicitly unresolved; Source detection counts are not a transit test.

## Limits

ZTF covers dec > −31° and saturates near 12.5 mag. Rubin covers DP2 fields only and
saturates near 16 mag. ASAS-SN is used through its catalog only, because its 8″
pixels blend neighbours. Gaia does not resolve companions closer than about 0.5–1″.

## Tests

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_archive_checks.py
node --experimental-strip-types --test scripts/test-investigation-archive.mjs
```
