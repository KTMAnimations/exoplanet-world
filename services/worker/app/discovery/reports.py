"""Scientific figures and flux vetting delegated to published astronomy packages.

This module composes their public APIs; it does not implement a chart renderer or
claim that flux-only vetting establishes the source of a transit.
"""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import logging
from pathlib import Path

import numpy as np

from .vetting_policy import apply as apply_monitoring_policy

METHODS = {
    "search": "https://docs.astropy.org/en/stable/timeseries/bls.html",
    "lightcurves": "https://lightkurve.github.io/lightkurve/tutorials/3-science-examples/exoplanets-identifying-transiting-planet-signals.html",
    "vetting": "https://arxiv.org/abs/2509.10619",
    "vetting_code": "https://github.com/mkunimoto/LEO-Vetter",
}
VETTING_VERSION = 4


def json_numbers(value):
    if isinstance(value, dict):
        return {str(k): json_numbers(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_numbers(v) for v in value]
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, float, np.number)):
        return float(value) if np.isfinite(value) else None
    return value


class AccessedMetrics(dict):
    """NaN comparisons in upstream thresholds must never silently become a pass."""
    def __init__(self, metrics):
        super().__init__(metrics)
        self.missing = set()

    def __getitem__(self, key):
        value = super().get(key, np.nan)
        if value is None or not np.isfinite(value):
            self.missing.add(key)
            return np.nan
        return value


def threshold_audit(metrics):
    from leo_vetter import thresholds as rules
    tests = ["weak", "invalid_transits", "bad_shape", "non_unique", "chases", "dmm", "single_event", "bad_fit", "sinusoidal",
             "unphysical_duration", "asymmetric", "chi", "data_gapped", "odd_even", "vshaped", "large", "secondary"]
    results = []
    for name in tests:
        tracked = AccessedMetrics(metrics)
        flag, message = getattr(rules, name)(tracked, rules._default_thresholds)
        results.append({"test": name, "description": message.removeprefix("FA: ").removeprefix("FP: "),
                        "status": "concern" if flag else "not_evaluated" if tracked.missing else "clear",
                        "missing_metrics": sorted(tracked.missing)})
    return results, dict(rules._default_thresholds)


def stellar_inputs(star):
    from leo_vetter.stellar import quadratic_ldc
    required = ("teff", "logg", "radius", "mass")
    if any(star.get(k) is None or not np.isfinite(star[k]) for k in required):
        return None
    if min(star["teff"], star["radius"], star["mass"]) <= 0:
        return None
    u1, u2 = quadratic_ldc(star["teff"], star["logg"], star.get("metallicity") or 0.)
    return {"Teff": star["teff"], "rad": star["radius"], "mass": star["mass"], "rho": star["mass"] / star["radius"]**3,
            "e_Teff": star.get("teff_error") or np.nan, "e_rad": star.get("radius_error") or np.nan,
            "e_mass": star.get("mass_error") or np.nan, "u1": float(u1), "u2": float(u2)}


def photometry_only_metrics(tlc):
    """The stellar-independent subset of LEO's compute_flux_metrics, unchanged.

    Do not invent mass, density or limb darkening to force a physical-model fit.
    """
    from leo_vetter import fits, oddeven, individual, modshift
    tlc.get_SES_MES()
    fits.linear(tlc)
    fits.trapezoid(tlc)
    fits.half_trapezoid(tlc, "left")
    fits.half_trapezoid(tlc, "right")
    fits.sweet(tlc)
    oddeven.box(tlc)
    oddeven.trapezoid(tlc)
    individual.transit_events(tlc)
    individual.recompute_MES(tlc)
    modshift.uniqueness(tlc)
    checks, thresholds = threshold_audit(tlc.metrics)
    for check in checks:
        # Missing transit fits can look like failed fits in upstream NaN rules;
        # missing stellar inputs also prevent the planetary-secondary exemption.
        if check["test"] in {"bad_fit", "unphysical_duration", "vshaped", "large", "secondary"}:
            check["status"] = "not_evaluated"
        if check["test"] == "invalid_transits":
            # The unavailable model cut cannot increase the remaining event
            # count, but it can change MES. Only the count can reject here.
            check["status"] = "concern" if tlc.metrics.get("new_N_transit", np.nan) < thresholds["N_transit"] else "not_evaluated"
            check["missing_metrics"].append("individual_transit_model_chi2")
    return checks, thresholds


def candidate_lightcurve(data, candidate, candidates, lane_signals=None, companions=None):
    from .leo_ses import DiscoveryLightCurve as TCELightCurve
    from .science import candidate_mask
    from .timing_refinement import mask_origin
    origin = mask_origin(candidate, candidates)
    lane = candidate.get('analysis_lane')
    candidates = [c for c in candidates if c.get('analysis_lane') == lane and not c.get('timing_refinement')]
    all_signals = candidate.get('_mask_all', True) and lane != 'baseline'
    if companions is not None:
        masked = candidate_mask(data['time_btjd'], [candidate, *companions], exclude_rank=candidate['rank'])
    elif lane == 'enhanced' and lane_signals:
        masked = candidate_mask(data['time_btjd'], lane_signals, exclude_rank=candidate['lane_rank'])
    elif all_signals:
        masked = candidate_mask(data['time_btjd'], candidates, exclude_rank=origin)
    else:
        # Exact reference policy includes every previous peak, even a weak one.
        masked = candidate_mask(data['time_btjd'], [c for c in candidates if c['rank'] < origin])
    use = (data["included_in_search"] == 1) & ~masked
    duration = (candidate['timing_refinement']['duration_days'] if candidate.get('timing_refinement')
                else candidate['duration_hours'] / 24)
    return TCELightCurve(int(candidate["_tic"]), data["time_btjd"][use], data["raw_normalized"][use],
                        data["detrended_normalized"][use], data["flux_error"][use], candidate["period_days"],
                        candidate["epoch_btjd"], duration, planetno=candidate["rank"])


def lane_data(directory, result, candidate, fallback):
    from .cadence import read_table
    review = candidate.get('covariance_review', {})
    vetted = candidate.get('vetting', {}).get('photometry_policy', {}).get('file')
    if review.get('origin') == 'covariance' and vetted:
        if vetted != f"curve-{result['tic']}-covariance-vetted-{candidate['rank']:g}.npz":
            raise ValueError('Inconsistent covariance vetting photometry lineage.')
        return read_table(directory / vetted)
    dedicated = review.get('photometry_file') if review.get('origin') == 'covariance' else None
    if dedicated:
        if dedicated != f"curve-{result['tic']}-covariance.npz":
            raise ValueError('Inconsistent covariance photometry lineage.')
        return read_table(directory / dedicated)
    lane = photometry_lane(candidate)
    if lane is None:
        return fallback
    if lane not in {'baseline', 'enhanced'}:
        raise ValueError('Unsupported candidate analysis lane.')
    return read_table(directory / f"curve-{result['tic']}-{lane}.npz")


def photometry_lane(candidate):
    review = candidate.get('covariance_review', {})
    return (review.get('photometry_lane') if review.get('origin') == 'covariance' and review.get('photometry_lane')
            else candidate.get('analysis_lane'))


COVARIANCE_PHOTOMETRY_VERSION = 'transit-protected-covariance-2'


def covariance_companions(result, candidate, sectors):
    """Only clear native companions measured on the same reference photons.

    Competing covariance fits are proposals, not independently established
    companions. Related periods and other phases at the target period remain
    visible to secondary/odd-even checks. Keeping a questionable overlap is
    preferable to erasing the evidence for an eclipsing binary.
    """
    from .science import credible_companion
    from .timing_refinement import selected_candidates
    references = set(result.get('reference_covered_sectors', []))
    companions = []
    for other in selected_candidates(result['candidates']):
        if (other['rank'] == candidate['rank'] or other.get('covariance_review', {}).get('origin') == 'covariance'
                or other.get('vetting', {}).get('status') != 'clear' or not credible_companion(other)):
            continue
        scope = (references if other.get('analysis_lane') == 'baseline' else
                 {p['sector'] for p in result.get('products', [])} if other.get('analysis_lane') is None else set())
        if scope != set(sectors):
            continue
        ratio = max(other['period_days'], candidate['period_days']) / min(other['period_days'], candidate['period_days'])
        if abs(ratio - round(ratio)) <= .01 * ratio:
            continue
        companions.append(other)
    return companions


def vet_covariance_hypothesis(directory, result, candidate):
    """A fresh complete assessment with this hypothesis's transits protected.

    The reference search's old baseline may not have masked a newly found dip.
    Refit from retained corrected flux, without changing the original hypothesis
    or its frozen review score. Preserve the exact newly vetted photon table.
    """
    from .cadence import read_curve, write_table
    from .science import candidate_mask, detrend, search_cadences, vet_signal
    data = lane_data(directory, result, candidate, None)
    if data is None:
        data = read_curve(directory, result['tic'])
    corrected = data['corrected_normalized']
    raw_error = data['flux_error'] * corrected / data['detrended_normalized']
    companions = covariance_companions(result, candidate, np.unique(data['sector']))
    mask = candidate_mask(data['time_btjd'], [candidate, *companions])
    trend = detrend(data['time_btjd'], corrected, data['sector'], 2., mask)
    prepared = data.copy()
    prepared['detrended_normalized'] = corrected / trend
    prepared['flux_error'] = raw_error / trend
    prepared['included_in_search'] = search_cadences(prepared['detrended_normalized'])
    lightcurve = vet_candidate(prepared, candidate, result, companions=companions)
    measured = vet_signal(prepared['time_btjd'], prepared['detrended_normalized'], prepared['flux_error'],
                          prepared['sector'], candidate['period_days'], candidate['epoch_btjd'],
                          candidate['duration_hours'] / 24, result['known'])
    filename = f"curve-{result['tic']}-covariance-vetted-{candidate['rank']:g}.npz"
    policy = {'version': COVARIANCE_PHOTOMETRY_VERSION, 'file': filename, 'trend_days': 2.,
              'transit_mask': 'Selected timing plus clear native companions measured on the same photons. Competing covariance proposals, phase alternatives and periods within 1% of integer ratios stay visible. Original corrected flux and error scale.',
              'companion_ranks': [c['rank'] for c in companions],
              'scope': 'Complete LEO assessment at the selected covariance timing, not a new detection or planet validation'}
    columns = list(prepared.dtype.names)
    evidence = write_table(directory / filename, columns, np.column_stack([prepared[k] for k in columns]), policy)
    candidate['vetting'].update(photometry_policy={**policy, 'sha256': evidence['sha256']},
                               sector_measurements=measured.get('sectors', []))
    return lightcurve


def vet_candidate(data, candidate, result, *, companions=None):
    candidate["vetting"] = {"status": "not_evaluated", "reason": "Awaiting flux vetting",
                            "pixel_status": "not_evaluated", "validation_status": "not_evaluated"}
    try:
        options = {} if companions is None else {'companions': companions}
        tlc = candidate_lightcurve(data, {**candidate, "_tic": result["tic"]}, result["candidates"],
                                  result.get('analysis_lanes', {}).get('enhanced', {}).get('signals'), **options)
        star = stellar_inputs(result.get("star", {}))
        if star is None:
            checks, thresholds = photometry_only_metrics(tlc)
            candidate["vetting"] = {
                "status": "concern" if any(c["status"] == "concern" for c in checks) else "not_evaluated",
                "reason": "Stellar properties missing; available light-curve checks completed.",
                "missing_stellar": [k for k in ("teff", "logg", "radius", "mass") if result.get("star", {}).get(k) is None],
                "checks": checks, "thresholds": thresholds, "metrics": json_numbers(tlc.metrics),
                "flux_scope": "LEO-Vetter photometry-only metrics; physical transit fit and stellar-dependent tests not evaluated",
                "pixel_status": "not_evaluated", "validation_status": "not_evaluated",
            }
        else:
            tlc.compute_flux_metrics(star, verbose=False)
            checks, thresholds = threshold_audit(tlc.metrics)
            state = "concern" if any(c["status"] == "concern" for c in checks) else "not_evaluated" if any(c["status"] == "not_evaluated" for c in checks) else "clear"
            candidate["vetting"] = {"status": state, "checks": checks, "thresholds": thresholds, "metrics": json_numbers(tlc.metrics),
                "stellar_inputs": json_numbers(star), "stellar_source": result.get("stellar_source", "MAST TIC"),
                "limb_darkening": "LEO-Vetter / Claret 2017, nearest grid point; solar metallicity if TIC metallicity missing",
                "pixel_status": "not_evaluated", "validation_status": "not_evaluated",
                "reason": "LEO-Vetter default flux thresholds; pixel vetting and statistical validation remain outstanding"}
        candidate["vetting"]["ses_mes_execution"] = getattr(tlc, 'ses_mes_execution', 'LEO-Vetter upstream')
        apply_monitoring_policy(candidate["vetting"])
        return tlc
    except Exception:
        logging.exception("LEO flux vetting failed for %s.%s", result["tic"], candidate["rank"])
        candidate["vetting"]["reason"] = "LEO-Vetter could not evaluate this signal. Review is incomplete."
        return None


def build_reports(directory: Path, result: dict, *, render=True, vet=True, data=None, ranks=None):
    """Numerical vetting and optional figures, with no numerical rerun for rendering.

    Production searches use render=False. Offline legacy replot scripts keep the
    full-report default. render=True, vet=False uses the saved metrics verbatim.
    ``ranks`` limits the candidate figures to those signals.
    """
    from .cadence import read_curve
    from .evidence import snapshot_source
    if data is None:
        data = read_curve(directory, result["tic"])
    if vet:
        result["software"] = {name: version(name) for name in ("astropy", "lightkurve", "leo-vetter", "matplotlib", "batman-package", "numpy", "scipy", "lmfit", "celerite2")}
        result["methods"] = METHODS
        result["vetting_version"] = VETTING_VERSION
        snapshot_source(directory, result)
    lightcurves = {}
    prepared = {}
    for candidate in result["candidates"]:
        if vet:
            if candidate.get('covariance_review', {}).get('origin') == 'covariance':
                lightcurves[candidate['rank']] = vet_covariance_hypothesis(directory, result, candidate)
            else:
                lane = photometry_lane(candidate)
                if lane not in prepared:
                    prepared[lane] = lane_data(directory, result, candidate, data)
                lightcurves[candidate["rank"]] = vet_candidate(prepared[lane], candidate, result)
        candidate.setdefault("figures", [])
    if vet:
        from .timing_refinement import append_refinements
        lightcurves.update(append_refinements(result, prepared))
    result.setdefault("figures", [])
    if not render:
        result["figure_state"] = "deferred"
        return
    render_figures(directory, result, data, lightcurves, ranks)


def render_figures(directory, result, data, lightcurves=None, ranks=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import astropy.units as u
    from astropy.time import Time
    import lightkurve as lk
    from lightkurve.periodogram import BoxLeastSquaresPeriodogram
    from leo_vetter.plots import plot_summary

    lightcurves = lightcurves or {}
    tic = result["tic"]
    t, flux, error = data["time_btjd"], data["detrended_normalized"], data["flux_error"]
    lc = lk.LightCurve(time=Time(t + 2457000, format="jd", scale="tdb"), flux=flux, flux_err=error, label=f"TIC {tic}")
    result["figures"] = []
    def save(fig, suffix, label, package):
        name = f"figure-{tic}-{suffix}.png"
        fig.savefig(directory / name, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return {"file": name, "label": label, "package": package, "sha256": hashlib.sha256((directory / name).read_bytes()).hexdigest()}
    try:
        with plt.style.context(lk.MPLSTYLE):
            fig, axes = plt.subplots(2, 1, figsize=(11, 5), sharex=True)
            corrected = lk.LightCurve(time=lc.time, flux=data["corrected_normalized"], label="Archive corrected flux")
            corrected.scatter(ax=axes[0], s=2, color="black")
            lc.scatter(ax=axes[1], s=2, color="black", label="Detrended flux")
            axes[0].set_xlabel("")
            axes[0].set_ylabel("Relative brightness")
            axes[1].set_ylabel("Relative brightness")
            axes[1].set_xlabel("Time (BJD, TDB)")
            result["figures"].append(save(fig, "lightcurve", "Brightness over time", "Lightkurve LightCurve.scatter"))
            powers = np.asarray(result.get("periodogram", []))
            if len(powers):
                pg = BoxLeastSquaresPeriodogram(frequency=1 / powers[:, 0] / u.day, power=powers[:, 1] * u.dimensionless_unscaled, default_view="period", label=f"TIC {tic}")
                fig, ax = plt.subplots(figsize=(10, 3))
                sampled = bool(result.get('browser_contribution') and not result['browser_contribution'].get('full_native_audit'))
                plot_options = {'linestyle': 'none', 'marker': '.'} if sampled else {}
                pg.plot(ax=ax, view="period", ylabel="BLS depth SNR", **plot_options)
                ax.set_title('Verified period samples\nGaps do not exclude signals · SNR is not a false-alarm probability' if sampled else
                             'Period search · SNR is not a false-alarm probability', fontsize=11)
                result["figures"].append(save(fig, "periodogram", "Verified period samples" if sampled else "Period search", "Lightkurve BoxLeastSquaresPeriodogram.plot; native verification samples" if sampled else "Lightkurve BoxLeastSquaresPeriodogram.plot; peak-preserving display sampling"))
            for candidate in result["candidates"]:
                rank = candidate["rank"]
                if ranks is not None and rank not in ranks:
                    continue
                input_data = lane_data(directory, result, candidate, data)
                candidate_lc = lk.LightCurve(time=Time(input_data['time_btjd'] + 2457000, format='jd', scale='tdb'),
                                             flux=input_data['detrended_normalized'], flux_err=input_data['flux_error'], label=f'TIC {tic}')
                folded = candidate_lc.fold(period=candidate["period_days"] * u.day, epoch_time=Time(candidate["epoch_bjd_tdb"], format="jd", scale="tdb"))
                fig, ax = plt.subplots(figsize=(10, 4))
                folded.scatter(ax=ax, s=3, color="0.6", alpha=.4, label="Individual measurements")
                folded.bin(time_bin_size=max(candidate["duration_hours"] / 15, 1 / 60) * u.hour).errorbar(ax=ax, color="black", marker="o", linestyle="none", label="Binned measurements")
                half = min(candidate["period_days"] / 2, candidate["duration_hours"] / 8)
                ax.set_xlim(-half, half)
                ax.set_xlabel("Time from predicted transit (days)")
                ax.set_ylabel("Relative brightness")
                ax.set_title(f"TIC {tic} · signal {rank} · P = {candidate['period_days']:.6f} days")
                ax.legend(loc="best")
                candidate["figures"] = [save(fig, f"fold-{rank}", "Measurements aligned by the published ephemeris" if result.get('candidate_source') else "Transits aligned by the detected period", "Lightkurve FoldedLightCurve.scatter / bin / errorbar")]
                metrics = candidate.get("vetting", {}).get("metrics")
                inputs = candidate.get("vetting", {}).get("stellar_inputs")
                if not metrics or not inputs:
                    continue
                try:
                    tlc = lightcurves.get(rank)
                    if tlc is None:
                        tlc = candidate_lightcurve(input_data, {**candidate, "_tic": tic, '_mask_all': result.get('vetting_version', 2) >= 3}, result["candidates"],
                                                  result.get('analysis_lanes', {}).get('enhanced', {}).get('signals'))
                        tlc.metrics = {k: np.nan if v is None else v for k, v in metrics.items()}
                    star = {k: np.nan if v is None else v for k, v in inputs.items()}
                    plot_summary(tlc, star)
                    candidate["figures"].append(save(plt.gcf(), f"vetting-{rank}", "LEO-Vetter diagnostic report", "LEO-Vetter plot_summary"))
                except Exception:
                    logging.exception("LEO report rendering failed for %s.%s", tic, rank)
                    candidate["figure_error"] = "The diagnostic figure could not render. Saved numerical metrics are unchanged."
            result["figure_state"] = "ready"
    finally:
        plt.close("all")
