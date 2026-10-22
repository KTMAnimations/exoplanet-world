# Multi-sector integration and real-noise injection check — 2026-10-22

The actual Discovery orchestration searched TOI-270 sectors 3–5 together, retained its original sector-3 reference results, measured a held-out sector 30, refined joint ephemerides and regenerated figures without changing numerical vetting. The combined search recovered all three known planets with clear numerical vetting. This is a one-system development integration check, not a population completeness estimate or a new discovery.

Permanent inputs, scripts, every injection case, numerical outputs, exact source snapshot and hashes are in [the evidence directory](discovery-implementation-2026-10-22/multisector/README.md).

## Native-system integration

Four actual SPOC light curves were downloaded from the official public TESS S3 mirror. Their exact URLs and SHA-256 hashes are retained in `inputs.json`. The initial job requested sector 3; the production combined-search path expanded to available sectors 3–5. It retained 44,553 quality-selected cadences, independently detrended each sector and searched 0.5–15 days. The original reference search used sector 3 only. No sectors were omitted by the grid budget in this case.

The smoke test runs `process.main`, production numerical LEO vetting, NPZ persistence, `followup.check_other_sectors`, `joint.add_joint_report`, lazy report rendering and joint-figure replay. Only external product discovery/download adapters and stellar metadata were replaced with the saved real inputs. All known-signal catalogs were blinded, including the later TCE check. No planet period or epoch was supplied to the native search. This check does not test live queue scheduling, network throughput or catalog classification.

| Rank | Analysis data | Period (days) | Measured SNR | Measured events | Numerical vetting |
|---|---|---:|---:|---:|---|
| 1 | Original sector-3 reference | 5.661904 | 20.04 | 2 | Concern |
| 2 | Original sector-3 reference | 5.689696 | 20.26 | 2 | Not evaluated |
| 3 | Original sector-3 reference | 3.361718 | 8.72 | 6 | Clear |
| 4 | Combined sectors 3–5 | 5.659682 | 47.47 | 11 | Clear |
| 5 | Combined sectors 3–5 | 11.380373 | 35.84 | 6 | Clear |
| 6 | Combined sectors 3–5 | 3.360660 | 14.03 | 17 | Clear |

Ranks 4–6 match the known TOI-270 c, d and b periods, respectively. The six records include competing ephemerides from separate analyses; they do not represent six planets. The original reference evidence and flags remain preserved. In particular, retaining the original sector-3 concern does not prevent the separately measured combined c signal from showing stronger evidence.

The held-out sector-30 pass completed normally. Joint fits used sectors 3, 4, 5 and 30, with four results marked refined and one ambiguous. The original rank-2 alias preferred the doubled period near 11.38 days; a precise fit is therefore not, by itself, a resolution of signal identity. The duplicate b analysis also retained an ambiguous fit. These uncertainties were kept in the result.

The joint-data loader also has focused regression tests for a reference seed sector omitted from a bounded combined window: it restores that seed's saved cadences without duplicating sectors. Companion exclusion uses supported signals and protects the target's own transit windows, so an overlapping alias cannot erase all target events. Overlapping events remain potentially blended evidence.

All 19 requested figures were produced from the saved numerical evidence. Numerical vetting metrics before and after lazy rendering were exactly equal as serialized JSON. The retained examples include [the combined c fold](discovery-implementation-2026-10-22/multisector/figure-259377017-fold-4.png), [the combined d fold](discovery-implementation-2026-10-22/multisector/figure-259377017-fold-5.png) and [the joint d fit](discovery-implementation-2026-10-22/multisector/figure-259377017-joint-5.png).

| Stage | Elapsed time |
|---|---:|
| Initial orchestration, search and numerical vetting | 19.83 s |
| Fixed-ephemeris held-out measurement | 0.17 s |
| Joint refinement | 18.54 s |
| Lazy rendering | 10.72 s |

These are single measurements on a busy Apple M4 Pro laptop with numerical libraries limited to one thread. They exclude input downloads and are integration timings, not a paired throughput speedup claim.

## Predeclared injections into real residual noise

A separate experiment fixed its plan before execution: a 7.131-day, two-hour trapezoid at a fixed epoch, depths of 0, 200, 400 and 800 ppm, and four analysis arms (each of sectors 3, 4 and 5 separately, and all three combined). Each transit was injected multiplicatively into both raw and corrected flux before this pipeline's detrending. The three native planets were explicitly masked using saved NASA reference ephemerides. This is a known-system residual experiment; it is distinct from the catalog-blinded native smoke above.

Strict recovery required a primary result within 0.1% of the injected period, an epoch within one hour modulo the true period, measured SNR at least 7 and at least two measured events. All 16 planned cases were retained; no thresholds were tuned after seeing them.

| Injected depth | Sector 3 | Sector 4 | Sector 5 | Combined |
|---|---|---|---|---|
| 200 ppm | Not recovered | Not recovered | Not recovered | Not recovered |
| 400 ppm | Not recovered | Not recovered | Not recovered | Not recovered |
| 800 ppm | Not recovered | Not recovered | Not recovered | Recovered |

At 800 ppm, the combined result had period 7.128885 days (0.02965% error), epoch error 0.0934 hours, SNR 9.78 and seven events. Sector 4 alone had a nearby peak with SNR 7.39, three events and a good epoch, but its period error was 0.2783%, outside the predeclared 0.1% criterion. **This demonstrates better strict period recovery with combined coverage, not a signal below the SNR threshold in every separate sector.**

The zero-depth arms still produced other peaks, including maximum SNR 13.89 in sector 4 and 8.36 in the combined arm. Those controls show why a high detection statistic is insufficient to establish a planet. The 16 searches took 58.82 seconds in total on the same busy host.

One host, one injected period and reused correlated noise cannot establish completeness, false-alarm rates or population calibration. These are flux-level injections after upstream SPOC correction; they do not measure extraction completeness. The larger paired host corpus remains the appropriate source for broader acceptance claims.

## Live Gaia identity verification

The implemented adapter successfully queried the official ESA `gaiadr3.dr2_neighbourhood` table in both directions for TOI-270. Both queries returned exactly one association between DR2 and DR3 source ID `4781196115469953024`. The production DR3 cone query also returned 55 neighboring sources. Raw CSV responses, query text and response hashes are retained in `live-gaia-identity.json` and `live-gaia-neighbors.json`.

Cross-release identity is established through the unique official association, not by assuming that identical-looking DR2 and DR3 IDs refer to the same source or by taking the closest neighbor. One-to-many matches and network failure are covered by tests and remain unresolved. This successful live lookup verifies adapter integration; it does not validate a difference-image localization or exclude unresolved companions.

## Scientific limits retained

The combined search refits a common per-sector baseline with identified event windows protected, while supported companion masks preserve the target's own events. This is not a simultaneous physical fit to every planet plus every stellar/instrumental nuisance component. Original reference metrics remain intentionally available, including old false concerns; the implementation does not automatically choose whichever analysis has the most favorable flags.

The [pixel controls](discovery-pixel-controls-2026-10-22.md) did **not** pass population source calibration. The independent template diagnostic improves strong-source discrimination in its small development sample, but every source-validation result remains unresolved. The optional TRICERATOPS adapter has tested input/provenance contracts and explicit prerequisite checks; this smoke did not run a real astrophysical false-positive probability calculation. Neither a clear light-curve screen nor a refined joint period is a validated planet.
