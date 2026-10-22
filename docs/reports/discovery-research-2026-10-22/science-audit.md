# Discovery yield: scientific audit and research

Date: 2026-10-22. Code examined: `8ec6740d0a2d901ebcb8da2331fe6c6e148298d6` from `KTMAnimations/exoplanet-world`. This is an analysis, not a production change or a claim that any particular new candidate is a planet. No private runtime data were accessed.

## Main recommendation

Build a staged, calibrated **per-star, multi-sector discovery pipeline**, with a fast broad search and expensive processing restricted to promising or scientifically informative cases. Optimize the number of defensible, genuinely new candidates per compute-hour and reviewer-hour. Merely multiplying the number of single-sector trial peaks will multiply both rediscoveries and impostors.

The best immediate science work is to repair catalog identity matching, test a physically sensible duration grid, and establish realistic recovery/false-alarm measurements. The strongest substantive search extension is detecting signals across sectors from the start, including weak signals that cannot trigger the current follow-up. Source attribution must become an actual stage before the strongest candidate designation. These improvements are compatible with an aggressively optimized search kernel; faster search is valuable because it permits the better search design.

## Findings from our code, including executed checks

### 1. Period-only catalog matching can hide an additional planet

`catalog_policy.py:period_matches` considers a match whenever the detected period lies within 1% of half, equal to, or twice a known period. It never compares epoch. `catalog_class` then treats a matching confirmed-planet report as confirmed, and `followup_eligible` rejects it from further photometry.

I executed the actual pinned module with a synthetic identity example: a known confirmed signal at P=5 days, epoch=2458000, and a distinct candidate at P=10 days, epoch=2458002. The result was `catalog_class=confirmed`, `followup_eligible=false`, even though the predicted events do not overlap. This demonstrates a routing issue; it does not quantify its frequency in real targets.

Fix: retain “possible period/harmonic association” separately from “same event train.” Compare event times over the observed window, duration and timing uncertainties, and spatial source. A stale or missing epoch should lead to ambiguous attribution, not confident equivalence. Near-resonant companions require explicit fixtures. Also cross-match detections on nearby stars to find contamination. Ephemeris matching is established for identifying contaminated candidates; see [Coughlin et al. 2014](https://arxiv.org/abs/1401.1240).

Code: [catalog_policy.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/catalog_policy.py).

### 2. The actual default duration grid is only 1, 2, 3 and 4.2 hours

The code starts with `[1,2,3,4.5,6]` hours but clips every duration against `period_min*0.35`. At `period_min=0.5d`, both 4.5h and 6h become 4.2h; `np.unique` removes the duplicate. I reproduced that arithmetic. The one-hour lower limit can also be a poor template for brief transits of small stars. This is sensitivity loss through a mismatched template, not proof that such planets are completely undetectable.

Use period bands or per-period duration bounds, with broad stellar-density uncertainty and eccentric/grazing margins. Avoid excluding planets merely because the catalog density is uncertain. Keep a broad fallback for missing metadata. The QLP implementation uses density-informed duration ranges and a period-dependent search; those are useful precedents, not thresholds to import blindly. [QLP GPU transit-search methods](https://arxiv.org/html/2302.01293v1).

### 3. Extending the current grid naively to years is computationally poor

The current frequency step is `2*min(duration)/span**2`. Holding the 0.5–15d period range fixed, its trial count grows approximately as the square of the elapsed baseline, even when long gaps contain no observations. Arithmetic from the current formula gives approximately 17,362 trials at 27.4d, 69,672 at 54.8d, 3,090,821 at 365d, and 27,817,381 at 1095d. The latter are hypothetical calculations; existing 120-day and 220,000-trial guards would stop such searches.

Do not simply lift those guards. Benchmark a period/duration grid based on permissible transit phase drift and stellar density. Ofir derives physically motivated sampling that avoids substantial redundant work; its published large speedup is relative to its own standard-BLS comparison, not to our current Astropy implementation. [Ofir 2014](https://arxiv.org/abs/1307.7330).

Code for grid and duration findings: [science.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/science.py#L185).

### 4. Current follow-up cannot recover planets never detected in one sector

The main survey submits one star/sector search. Additional sectors and joint fits are seeded by the resulting period and its nearby aliases. A coherent shallow signal below the single-sector threshold has no route into that joint fit. The joint fit is valuable for timing and alias resolution, but is not a broad multi-sector detection pass.

Build a host-level light-curve index and an initial combined-sector search. Normalize and detrend independently by sector/gap, retain correct errors and masks, then search consistent transit ephemerides over the combined timeline. Keep per-sector/event diagnostics and a chronological holdout where feasible. Under independent equal-noise observations SNR grows approximately with the square root of useful transit count; red noise, gaps, variability, and dilution can invalidate a naive scaling. This is motivation to test combined data, not a discovery-yield forecast.

Code: [survey.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/survey.py#L309), [followup.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/followup.py), [joint.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/joint.py).

### 5. Multiple-planet handling needs a second consistency pass

The search masks preceding signals and tries at most three peaks. LEO vetting also masks only preceding candidates. Thus the first signal is tested with all later-detected signals still in the data. A later companion can influence secondary/uniqueness tests and baseline fits. The repo already documents interference in TOI-270. Do not waive those tests globally.

After an initial candidate set exists, refit a common baseline with all credible transit windows masked, then rerun each signal's tests with the other candidates handled explicitly. Keep before/after checks and avoid treating an untrustworthy nuisance peak as permission to erase inconvenient data. A residual-search branch for known hosts should use catalog ephemerides with bounded timing uncertainty; the existing optional fixed ±0.2d mask is not an adequate universal duration model. Increase the three-peak cap only for justified branches; unconditional extra peaks increase compute and false alarms.

Code: [reports.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/reports.py#L160). A related precedent is [SHERLOCK's multidetrend and additional-planet search](https://academic.oup.com/mnras/article/532/4/4752/7718804).

### 6. Pixel code exists, but it is not robust automatic source attribution

The repository has a manually requested 9×9 TESScut diagnostic. It averages in/out-of-transit pixels and takes a centroid of positive differences above 3 sigma. Its own output says there is no formal centroid uncertainty or background-source probability. It is not integrated into automatic survey promotion, and is not equivalent to complete LEO pixel vetting.

Implement source verification for survivors: Gaia positions propagated to the observation epoch, aperture and neighbor flux accounting, reliable difference-image/PRF localization with uncertainty, per-sector consistency, nearby-star ephemeris matching, and tests for scattered light/background changes. Low-quality or low-SNR images should be unresolved rather than passed. An on-target difference image still cannot rule out an unresolved eclipsing companion.

Use established LEO pixel machinery where appropriate instead of extending an uncalibrated centroid rule. The [LEO-Vetter paper](https://arxiv.org/abs/2509.10619) includes both flux and pixel tests; its reported performance belongs to its specific simulations and sample, not our flux-only wrapper. [Upstream implementation](https://github.com/mkunimoto/LEO-Vetter). [Our pixels.py](https://github.com/KTMAnimations/exoplanet-world/blob/8ec6740d0a2d901ebcb8da2331fe6c6e148298d6/services/worker/app/discovery/pixels.py).

## Search strategy and the real competitive landscape

Multi-sector TESS searches already exist. QLP searches combined-sector curves on GPUs. RAVEN's 2026 analysis covered over 2.2 million stars at 0.5–16d, newly validated 118 planets including 31 new detections, and supplied about 1,000 new candidate signals. It demonstrates remaining discoveries and serious existing coverage. [RAVEN 2026](https://arxiv.org/abs/2603.22597).

The 2026 T16 survey reached T=16 and reported 10,091 new candidates, including a separately RV-confirmed new hot Jupiter. The candidate count is not a confirmed-planet count. [T16 2026](https://arxiv.org/abs/2604.18579).

Therefore “not in TOI/CTOI” is particularly insufficient for novelty now. Add published RAVEN, T16, LEO and other search tables plus full available TCE/DV provenance to a versioned cross-match index. Search literature for survivors; keep known unvalidated detections as scientifically useful follow-up opportunities with correct attribution. Do not exclude an entire host because it already has a planet.

Recommended experiment cohorts, ordered by practical promise rather than claimed untouched territory:

1. **Nearby small dwarfs with many high-quality sectors**, where combined coverage offers a measurable improvement over one-sector detection and achievable follow-up. Stratify noise and activity, and exclude or separately handle severe contamination. This is a proposed prioritization, not a literature-derived yield guarantee.
2. **Known multi-planet or single-planet hosts with remaining usable coverage**, after robust model/mask handling. Better source knowledge and deeper coverage can make additional signals tractable. Validate any multiplicity-based probability adjustment rather than applying a blanket boost.
3. **Fresh or substantially expanded archival coverage**: schedule stars when new data changes their combined detection sensitivity, not merely once per star/sector forever. Preserve versioned results and separate improved searches from rechecks.
4. **Crowded/fainter targets using a better extraction** only when the science case supports the extra cost. TGLC uses Gaia-informed deblending and offers archive light curves and a public extraction tool; evaluate it against our current fixed SPOC→TESS-SPOC→QLP preference. Different extractions of the same pixels are robustness tests, not independent observations. [TGLC](https://arxiv.org/abs/2301.03704).

Ultra-short-period (<0.5d), single/duo-transit, and strongly variable-star searches are worthwhile separate programs with different false-positive and follow-up burdens. They should not be first implemented by blindly widening the same brute-force grid. A small team gains more from a well-defined, testable cohort than trying to search every conceivable signal simultaneously.

## Detection engines worth benchmarking now

These published numbers are **external results**, not measured speedups of Exorelay. Compare identical inputs, period/duration scope, recovery, false alarms, hardware and cold/warm startup costs.

| Engine | Evidence and relevance | Recommended role |
|---|---|---|
| Astropy BLS with a better grid | Existing correct baseline; isolates scheduling/grid gains without changing statistic | Required baseline and regression oracle |
| TLS 2.0.1 | PyPI queried on 2026-10-22 reports version 2.0.1, Python≥3.9. Current upstream FAQ claims 30–60× warm speedups over TLS1 via cached compiled kernels and persistent workers; its `fused` backend is described as reproducing the original statistic to floating-point tolerance | Highest-priority CPU comparison; pin release and verify exact versus approximate backend |
| cuvarbase BLS | QLP measured ~40× over its old VARTOOLS baseline, while searching more frequencies; GPU runs averaged 1.9–4.2s/star in that experiment | Mature survey precedent for dedicated NVIDIA GPU screening; recover native-cadence statistics afterward |
| CETRA | 2025 peer-reviewed GPU transit-template search; authors report better low-SNR recovery and very large high-cadence speedups, chiefly on synthetic white-noise comparisons | Promising sensitivity/throughput challenger for a dedicated CUDA worker; require real-noise tests |
| GTLS | July2026 preprint reports138s versus3289s reference TLS on a3000d synthetic light curve with an RTX4090 | Secondary research challenger; do not compare to TLS2 without rerunning |
| fBLS | Fast-folding BLS shares computations across nearby trial periods | Candidate for a focused dense/short-period branch, not assumed a drop-in irregular multi-sector solution |

Sources: [TLS FAQ](https://github.com/hippke/tls/blob/master/docs/source/FAQ.rst), [TLS package release](https://pypi.org/project/transitleastsquares/), [TLS original paper](https://arxiv.org/abs/1901.02015), [QLP GPU paper](https://arxiv.org/html/2302.01293v1), [CETRA paper](https://arxiv.org/abs/2503.20875), [CETRA source](https://github.com/leigh2/cetra), [GTLS](https://arxiv.org/abs/2607.00348), [fBLS](https://doi.org/10.1093/mnras/stac960).

A new kernel should not inherit the old threshold by name alone. Search statistics, template grids, oversampling and detrending all change the number and distribution of opportunities for spurious peaks. Search speed also does not equal end-to-end speed if download, plotting or nonlinear vetting dominates.

## Detrending and noise treatment

The current fixed two-day Savitzky–Golay trend is a reasonable baseline, but the repo's half-day-window experiment already showed that a universal shorter window is not uniformly better. Compare a compact, predeclared family: current baseline; robust biweight with transit-duration-aware windows; a variability-aware method for active stars. Wotan's benchmark found different preferred methods for shallow planets and highly variable young stars. Its recovery percentages are sample-specific. [Wotan paper](https://arxiv.org/abs/1906.00966), [implementation](https://github.com/hippke/wotan).

A sensible efficient design uses one inexpensive trend for the broad pass and a few predeclared alternatives for marginal/coherent signals. Selecting whichever detrending produces the strongest peak increases the false-alarm opportunity, so the full selection procedure must be included in injection/control tests. Keep native cadences for vetting, short transit shapes, and exposure integration; choose screening bins by the shortest transit you intend to preserve. Test QUALITY bitmask policy instead of assuming either all nonzero flags must be removed or all can be retained.

Correlated noise requires event-level consistency and calibrated red-noise-aware statistics. The present depth/formal-error ratio is not a false-alarm probability. Bootstrap/blocked controls and inverted light curves can help characterize false alarms, but each has limitations; simple point shuffling destroys correlations. Use real instrumental/variable-star controls alongside synthetic injections, not in place of them.

## The experiment needed before claiming better discovery odds

Freeze the pipeline and choose hosts before looking at results. Keep all sectors of a host in one partition; also reserve separate cameras/sectors/time intervals to expose systematic leakage. Maintain three distinct tests:

1. Blind known-planet recovery, split by period, depth/radius, magnitude, contamination, variability, cadence, multiplicity and sector coverage. Record raw detection, correct period/alias, post-vetting survival, source attribution and validation as separate endpoints. The strict0.1% period criterion can be failed by a useful initial signal; report timing agreement and final joint fits without rewriting the original score.
2. Transit injections into real survey-population curves **before our detrending and selection**, including weak/subthreshold-per-sector signals. Vary duration, impact parameter, multiplicity and timing; include uncertainty in stellar properties. This estimates conditional detection completeness, not upstream pixel-extraction completeness unless injections occur before extraction.
3. Real labelled eclipsing binaries, variables, known false alarms, and structured noise controls. Measure the number of false survivors per1000 or10000 searched stars, plus reviewer load; a tiny clean negative sample does not establish survey reliability.

Use held-out hosts for choosing the final model. Hold out later observations when testing original predictions; after they are included in a joint fit they are no longer a fresh independent validation set. A threshold chosen after inspecting the control failures needs a new validation sample.

Success criterion should be a Pareto improvement: higher recovered-and-vetted injection yield at a controlled false-survivor rate and lower wall-clock/storage cost, with uncertainty intervals. Hardware speedups alone do not satisfy the scientific criterion.

## Validation and follow-up

For the small set of compelling new candidates, run a physical transit model and source-aware false-positive analysis. TRICERATOPS explicitly models nearby contaminant stars and can incorporate high-resolution imaging. Its published FPP<0.015 and NFPP<0.001 thresholds are method-specific criteria, not universal certificates. Evaluate convergence, assumptions, unresolved companions, stellar parameters, contamination and uncertainty in the actual candidate. [TRICERATOPS paper](https://arxiv.org/abs/2002.00691), [official documentation](https://triceratops.readthedocs.io/en/latest/index.html).

Prioritize follow-up by expected information gain: source localization with higher spatial resolution, multicolour/ground-based transit recovery, high-resolution imaging, or spectroscopy depending on the remaining alternatives and target brightness. Make predicted transit times and uncertainty usable by observers. Statistical validation and dynamical/mass confirmation are distinct outcomes. A system should keep “interesting signal,” “unresolved candidate,” “source-attributed candidate,” “statistically validated” and “confirmed” evidence separate.

## Proposed implementation order

1. Fix catalog identity matching and duration-grid behavior; add the narrowly targeted science regressions above. Instrument stage timings and build the frozen experiment cohort.
2. Separate fast numerical screening from report rendering and expensive follow-up; preserve audit evidence and make a host-level shared data index. Prototype improved grids and TLS2 on existing CPU hardware.
3. Add broad initial multi-sector searches for a deliberately selected cohort, with robust multi-planet baseline/vetting and calibrated statistics. Compare a GPU engine only on the same frozen cases.
4. Automatically perform strong source-attribution checks on survivors; add source-aware validation and follow-up planning for a much smaller set.
5. Expand target count only after the measured candidate yield, false-survivor burden, retention costs and throughput support expansion. An all-sky pass should not outrun the ability to audit its best results.

The order is a recommendation based on the code and literature. Discovery gains and end-to-end speedup remain to be measured on the actual intended survey population.
