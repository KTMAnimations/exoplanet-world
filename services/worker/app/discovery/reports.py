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
VETTING_VERSION = 2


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


def build_reports(directory: Path, result: dict):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import astropy.units as u
    from astropy.time import Time
    import lightkurve as lk
    from lightkurve.periodogram import BoxLeastSquaresPeriodogram
    from leo_vetter.main import TCELightCurve
    from leo_vetter.plots import plot_summary

    tic = result["tic"]
    data = np.genfromtxt(directory / f"curve-{tic}.csv", delimiter=",", names=True)
    t, flux, error = data["time_btjd"], data["detrended_normalized"], data["flux_error"]
    lc = lk.LightCurve(time=Time(t + 2457000, format="jd", scale="tdb"), flux=flux, flux_err=error, label=f"TIC {tic}")
    result["software"] = {name: version(name) for name in ("astropy", "lightkurve", "leo-vetter", "matplotlib", "batman-package", "numpy", "scipy", "lmfit")}
    result["methods"] = METHODS
    result["vetting_version"] = VETTING_VERSION
    result["figures"] = []
    # Keep the exact wrapper code used for this result, including old results
    # after a deployment. Upstream package versions are recorded above.
    source_dir = directory / "source" / "app" / "discovery"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir.parent / "__init__.py").touch()
    for source in Path(__file__).parent.glob("*.py"):
        (source_dir / source.name).write_bytes(source.read_bytes())
    result["source_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source_dir.glob("*.py")}

    def save(fig, suffix, label, package):
        name = f"figure-{tic}-{suffix}.png"
        fig.savefig(directory / name, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return {"file": name, "label": label, "package": package, "sha256": hashlib.sha256((directory / name).read_bytes()).hexdigest()}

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
            pg.plot(ax=ax, view="period", ylabel="BLS depth SNR (not a false-alarm probability)")
            result["figures"].append(save(fig, "periodogram", "Period search", "Lightkurve BoxLeastSquaresPeriodogram.plot; peak-preserving display sampling"))
        for candidate in result["candidates"]:
            rank = candidate["rank"]
            folded = lc.fold(period=candidate["period_days"] * u.day, epoch_time=Time(candidate["epoch_bjd_tdb"], format="jd", scale="tdb"))
            fig, ax = plt.subplots(figsize=(10, 4))
            folded.scatter(ax=ax, s=3, color="0.6", alpha=.4, label="Individual measurements")
            folded.bin(time_bin_size=max(candidate["duration_hours"] / 15, 1 / 60) * u.hour).errorbar(ax=ax, color="black", marker="o", linestyle="none", label="Binned measurements")
            half = min(candidate["period_days"] / 2, candidate["duration_hours"] / 8)
            ax.set_xlim(-half, half)
            ax.set_xlabel("Time from predicted transit (days)")
            ax.set_ylabel("Relative brightness")
            ax.set_title(f"TIC {tic} · signal {rank} · P = {candidate['period_days']:.6f} days")
            ax.legend(loc="best")
            candidate["figures"] = [save(fig, f"fold-{rank}", "Transits aligned by the detected period", "Lightkurve FoldedLightCurve.scatter / bin / errorbar")]
            candidate["vetting"] = {"status": "not_evaluated", "reason": "Awaiting flux vetting", "pixel_status": "not_evaluated", "validation_status": "not_evaluated"}
            try:
                use = data["included_in_search"] == 1
                for previous in result["candidates"][:rank - 1]:
                    from .science import phase
                    use &= np.abs(phase(t, previous["period_days"], previous["epoch_btjd"])) >= previous["duration_hours"] / 24 * .8
                tlc = TCELightCurve(int(tic), t[use], data["raw_normalized"][use], flux[use], error[use], candidate["period_days"], candidate["epoch_btjd"], candidate["duration_hours"] / 24, planetno=rank)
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
                    apply_monitoring_policy(candidate["vetting"])
                    continue
                tlc.compute_flux_metrics(star, verbose=False)
                checks, thresholds = threshold_audit(tlc.metrics)
                state = "concern" if any(c["status"] == "concern" for c in checks) else "not_evaluated" if any(c["status"] == "not_evaluated" for c in checks) else "clear"
                candidate["vetting"] = {"status": state, "checks": checks, "thresholds": thresholds, "metrics": json_numbers(tlc.metrics),
                    "stellar_inputs": json_numbers(star), "stellar_source": "MAST TIC", "limb_darkening": "LEO-Vetter / Claret 2017, nearest grid point; solar metallicity if TIC metallicity missing",
                    "pixel_status": "not_evaluated", "validation_status": "not_evaluated", "reason": "LEO-Vetter default flux thresholds; pixel vetting and statistical validation remain outstanding"}
                apply_monitoring_policy(candidate["vetting"])
                try:
                    plot_summary(tlc, star)
                    candidate["figures"].append(save(plt.gcf(), f"vetting-{rank}", "LEO-Vetter diagnostic report", "LEO-Vetter plot_summary"))
                except Exception:
                    logging.exception("LEO report rendering failed for %s.%s", tic, rank)
                    plt.close("all")
                    candidate["vetting"]["plot_error"] = "The LEO-Vetter report could not render. Metrics are available in the evidence."
            except Exception:
                logging.exception("LEO flux vetting failed for %s.%s", tic, rank)
                candidate["vetting"]["reason"] = "LEO-Vetter could not evaluate this signal. Review is incomplete."
                plt.close("all")
