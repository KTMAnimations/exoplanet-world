# Local Roman sensitivity audit

Use this script to test both search branches on a **completed run's measured light curves**. It reads the published revision locally. It never downloads data, submits alerts, writes reviews or updates the input workspace.

## Run an audit

From the repository root with the worker dependencies installed, set `RUN_ID` to the completed run UUID and choose a new output directory outside the workspace.

```sh
.venv/bin/python scripts/roman-sensitivity.py \
  --workspace runtime/roman-pilot --run "$RUN_ID" --revision 1 \
  --sources 12 --seed 1420 --stratify precision \
  --output runtime/roman-sensitivity/my-audit
```

- Omit `--revision` to pin the latest published revision. The script reads `completed.json`, the source inventory, frozen search settings and local NPZ curves. A corrupt, missing or mismatched source file stops the audit. No synthetic background is substituted.
- Omit `--output` for summary JSON on stdout. An output directory receives `summary.json` and `records.json`. Add `--summary-only` to omit the local ledger. The summary includes the run UUID, settings, package versions and input digests. The ledger also contains stable source keys, exact injected parameters, times and compact search results. Treat it as private.
- The script sets common numerical-library thread limits to one. Progress goes to stderr unless `--quiet` is set. Exit code 1 indicates no eligible sources or incomplete experiments. Check the saved failure counts. Invalid input or an unsafe output path gives code 2.
- For Python callers, use `app.roman.sensitivity.run_audit(workspace, run_id, revision=1, config=AuditConfig(...))`. The resulting dictionary contains `summary` and `records`.

## Sample and pairing

The audit scans the full inventory before selecting targets. It ignores the saved candidate ranking. Each target must have usable direct flux or a measured difference reference, positive median flux in each usable filter and at least the larger of 12 and the lens search's minimum point count in the transit search band. Identical timestamps in that band count once. The primary span must be at most one million days. All eligibility exclusions are counted.

The default draws up to 16 distinct eligible sources by seeded random priority. `--stratify precision` divides the roster by the median reported uncertainty relative to the median primary-band flux. Four nearly equal groups receive proportional allocations with randomized rounding and random selection within each group. This retains equal marginal inclusion probabilities. Precision here is a proxy calculated before searching. It does not account for correlated systematics.

Each selected source receives one original search, one control and one injection per scenario. Both search branches use the revision's stored settings and the **current local implementation** throughout. `software.search_code_matches_revision` compares search module hashes against the original provenance when available. The original in this experiment is a fresh search on the unchanged primary measurements. Every branch omits the independent aperture, raw and difference flux channels that did not receive the synthetic event. Masks, uncertainties and timings stay fixed.

Reversing the inventory leaves selection unchanged. For a fixed seed, the injection on a given source and scenario also stays fixed as the sample size or scenario order changes. The ledger stores the injection index as a decimal string. To replay with the same software, pass its integer value, the seed, the saved curve and the scenario to `benchmark_signals.inject` with `background="supplied"`.

## Signals and control

The defaults are `transit`, `transit_shallow`, `short_lens` and `microlensing`. Repeated `--scenario` flags replace the defaults. The original and control always accompany the selected scenarios.

| Scenario | Imposed signal |
| --- | --- |
| `transit`, `transit_shallow` | Circular, limb-darkened orbit with period 1.6–3.4 days and radius ratio 0.084–0.125 or 0.020–0.040. Phase is uniform. Stellar parameters fall back to solar values when unavailable. |
| `transit_diluted`, `transit_sparse` | A 20% flux contribution at radius ratio 0.115, or an ordinary transit on a 6.4–9.8 day orbit. |
| `short_lens`, `microlensing` | Point-lens events with Einstein time 0.06–0.12 or 1.7–2.7 days, impact parameter 0.28–0.62 and 55% source contribution before filter adjustments. |
| `faint_short_lens`, `faint_lens` | Same geometries with log-uniform source fractions of 0.003–0.018 or 0.001–0.005. |
| `binary_dip`, `binary_bump` | Two fixed binary-lens trajectories from the [benchmark](roman-benchmarks.md). These exercise signed anomaly recovery only. |

The shared injector averages five quadrature nodes across each exposure. Lens epochs lie between 42% and 58% of the full elapsed interval, including gaps. The reported ranges describe the actual injected draws. Flux injection leaves measured errors in place and bypasses image extraction, localization, field and catalog vetting.

The negative control permutes contiguous blocks of standardized residuals separately in each filter. It centers valid flux on the filter median, divides by each reported uncertainty, permutes blocks, and restores the uncertainty at each destination timestamp. For `n` valid points the block length is `min(16, max(1, floor(n/4)))`. Blocks preserve local ordering but can span gaps. Numerically unchanged permutations are counted separately and excluded from the control denominator. Original light curves can contain real signals, and permutation changes temporal correlations. **Control alert rates cannot establish a survey false-alarm probability.**

## Read the denominators

For lens injections, inspect `lens_characterization` separately from peak recovery. `timescale_status` counts the supported subset. `classified_timescale` is the share of supported events assigned a provisional duration class. `correct_among_classified` checks that subset against the injected side of the configured threshold. `recovered_within_20_percent` counts supported events with a fitted Einstein time within 20% of truth across **all testable trials**. This last measure includes chance numerical agreement in weak fits. See the [geometry checks](roman-lensing.md#distinguish-an-alert-from-a-crossing-time).

1. `measurement_summary` gives [sampling-only windows and observed scatter](roman-coverage.md) for the selected sources. Its fully bracketed two-hour windows describe hypothetical events across 1,024 phases. Actual injections have their own durations and sampling tests.
2. Each scenario reports `planned`, completion status and `windows`. The `covered` denominator includes successfully injected curves even when the subsequent search fails. A transit requires at least three distinct primary-band midpoints in each of at least three events. A lens requires the configured minimum peak samples inside the full width at half maximum and three measurements on each side, all in one eligible filter.
3. `raw_matches` applies the [benchmark](roman-benchmarks.md) ephemeris rules. A transit needs a period within 0.1%, drift within half a duration across the observed cycles and at least three fitted events. Aliases and single events remain separate. Lens epoch and width matches require a supported candidate or partial lens assessment for recovery credit. An unresolved brightening earns no credit.
4. `paired_outcomes` separates coverage gaps, configured period limits, skipped periodic scans and matching prior alerts from misses. A matching original period, alias, isolated event or lens makes attribution ambiguous. Unrelated original alerts remain visible in `prior_alerts`.
5. `testable_recovery` uses covered, in-range, successfully searched pairs without a coincident prior alert. `quiet_source_recovery` further requires a quiet original. `all_paired_success` includes uncovered experiments in the denominator. For binary lenses, `anomaly_recovery` requires three samples in the anomaly window, a supported recovered lens, the correct residual sign and timing within half an anomaly width.
6. The negative-control summary separately shows the alert rate after a quiet original. Each reported rate includes counts, denominator and nominal Wilson 95% limits. Empty denominators give null rates and intervals. Sources may share exposures. Each scenario uses the same stars. Pooling trials as independent observations would overstate precision.

These results describe the particular roster, cadence, settings and challenge distribution. Population completeness, planet occurrence rates and discovery significance require additional evidence.
