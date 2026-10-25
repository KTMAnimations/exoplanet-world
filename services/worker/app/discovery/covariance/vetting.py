"""Whole fixed-covariance physical and event diagnostics on research photons.

Conditional statistics use fitted nuisance parameters and search-selected shapes;
they are not field false-alarm probabilities or planet probabilities.
"""

import time
import numpy as np
from scipy.optimize import minimize
from scipy.stats import chi2
import batman
from app.discovery.reports import stellar_inputs


class JointLikelihood:
    def __init__(self, t, y, gp, engine):
        self.t = t
        self.y = y
        self.gp = gp
        self.engine = engine
        self.a1 = gp.apply_inverse(np.ones(len(t)))
        self.a11 = float(self.a1.sum())
        ay = gp.apply_inverse(y)
        self.r = ay - self.a1 * ay.sum() / self.a11

    def inv(self, m):
        a = self.gp.apply_inverse(m)
        if a.ndim == 1:
            return a - self.a1 * a.sum() / self.a11
        return a - self.a1[:, None] * a.sum(axis=0) / self.a11

    def fixed(self, m):
        am = self.inv(m)
        q = -float(m @ self.r)
        f = float(m @ am)
        return {
            "gain": 2 * q - f,
            "snr": q / np.sqrt(f) if f > 0 else 0.0,
            "q": q,
            "f": f,
            "am": am,
        }

    def fit_planet(self, seed, star, *, maxiter=250):
        inputs = stellar_inputs(star)
        if inputs is None:
            return {
                "state": "unavailable",
                "reason": "Measured stellar inputs unavailable",
            }, None
        p, ep, d = (
            seed["period_days"],
            seed["epoch_btjd"] - self.origin,
            seed["duration_hours"] / 24,
        )
        span = np.ptp(self.t)
        r0 = np.sqrt(max(1e-7, seed.get("depth") or 1e-4))
        a0 = max(1.2, p / (np.pi * d) * 0.87)
        params = batman.TransitParams()
        params.t0 = ep
        params.per = p
        params.rp = min(0.49, r0)
        params.a = a0
        params.inc = np.degrees(np.arccos(0.3 / a0))
        params.ecc = 0.0
        params.w = 90.0
        params.u = [inputs["u1"], inputs["u2"]]
        params.limb_dark = "quadratic"
        model = batman.TransitModel(
            params,
            self.t,
            supersample_factor=3,
            exp_time=getattr(self, "exposure_days", 5 / 1440),
        )

        def decode(v):
            pp = p * (1 + v[0] * d / span)
            ee = ep + v[1] * d
            rp = np.exp(v[2])
            axis = np.exp(v[3])
            impact = (1 + rp) * v[4]
            return pp, ee, rp, axis, impact

        def template(v):
            pp, ee, rp, axis, impact = decode(v)
            if axis <= 1 + rp or impact >= axis:
                return None
            params.per = pp
            params.t0 = ee
            params.rp = rp
            params.a = axis
            params.inc = np.degrees(np.arccos(impact / axis))
            m = 1 - model.light_curve(params)
            return m if np.isfinite(m).all() and m.max() > 0 else None

        def objective(v):
            m = template(v)
            if m is None:
                return 1e100
            return -0.5 * self.fixed(m)["gain"]

        scale = d / span
        period_bounds = (
            max(-2.0, (0.5 / p - 1) / scale),
            min(2.0, (15.0 / p - 1) / scale),
        )
        bounds = [
            period_bounds,
            (-1, 1),
            (np.log(1e-4), np.log(0.5)),
            (np.log(max(1.001, a0 / 5)), np.log(max(5.0, a0 * 5))),
            (0.0, 0.999),
        ]
        start = time.process_time()
        trials = []
        for fraction in [0.2, 0.8]:
            initial = np.array([0.0, 0.0, np.log(min(0.49, r0)), np.log(a0), fraction])
            trial = minimize(
                objective,
                initial,
                method="L-BFGS-B",
                bounds=bounds,
                options={"maxiter": maxiter, "ftol": 1e-10, "maxls": 30},
            )
            trials.append(trial)
        fit = min(trials, key=lambda f: f.fun)
        m = template(fit.x)
        if m is None:
            return {"state": "failed", "reason": "Physical model unavailable"}, None
        stat = self.fixed(m)
        pp, ee, rp, axis, impact = decode(fit.x)
        inc = np.arccos(impact / axis)
        argument = np.sqrt(max(0.0, (1 + rp) ** 2 - impact**2)) / (axis * np.sin(inc))
        duration = pp / np.pi * np.arcsin(min(1.0, argument))
        return {
            "state": "fit",
            "optimizer_success": bool(fit.success),
            "optimizer_message": str(fit.message),
            "period_days": float(pp),
            "epoch_btjd": float(ee + self.origin),
            "duration_hours": float(duration * 24),
            "radius_ratio": float(rp),
            "a_over_rstar": float(axis),
            "impact_parameter": float(impact),
            "planet_radius_earth": float(rp * star["radius"] * 109.076),
            "fixed_covariance_snr": float(stat["snr"]),
            "delta_chi2_fit": float(stat["gain"]),
            "delta_bic_null_minus_planet": float(
                stat["gain"] - 5 * np.log(len(self.t))
            ),
            "amplitude_scale_check": float(stat["q"] / stat["f"]),
            "fit_cpu_seconds": time.process_time() - start,
            "radius_uncertainty": "Not marginalized; point estimate only",
            "hyperparameters": "Fixed at blind null fit; no calibrated planet probability",
        }, m

    def event_tests(self, m, fit):
        p, ep = fit["period_days"], fit["epoch_btjd"] - self.origin
        cycles = np.rint((self.t - ep) / p).astype(int)
        inside = m > max(m.max() * 1e-6, 1e-12)
        good = []
        for cycle in np.unique(cycles[inside]):
            if np.sum(inside & (cycles == cycle)) >= 2:
                good.append(cycle)
        if len(good) < 2:
            return {"state": "insufficient_events", "events": len(good)}
        h = np.column_stack([np.where(cycles == cycle, m, 0.0) for cycle in good])
        ah = self.inv(h)
        f = h.T @ ah
        f = (f + f.T) / 2
        qs = -h.T @ self.r
        condition = float(np.linalg.cond(f))
        if not np.isfinite(condition) or condition > 1e12:
            return {
                "state": "unavailable",
                "events": len(good),
                "reason": "Singular or ill-conditioned event information",
                "fisher_condition_number": condition,
            }
        cov = np.linalg.inv(f)
        depths = cov @ qs
        common = float(qs.sum() / f.sum())
        delta = max(0.0, float(qs @ depths - qs.sum() ** 2 / f.sum()))
        odd = np.asarray(good) % 2 == 1
        design = np.column_stack([h[:, odd].sum(axis=1), h[:, ~odd].sum(axis=1)])
        f2 = design.T @ self.inv(design)
        if odd.all() or (~odd).all():
            odd_sigma = None
        else:
            c2 = np.linalg.inv(f2)
            d2 = c2 @ (-design.T @ self.r)
            odd_sigma = abs(float(d2[0] - d2[1])) / np.sqrt(
                c2[0, 0] + c2[1, 1] - 2 * c2[0, 1]
            )
        return {
            "state": "evaluated",
            "events": len(good),
            "common_amplitude_scale": common,
            "free_event_amplitude_scales": depths.tolist(),
            "event_amplitude_errors": np.sqrt(np.diag(cov)).tolist(),
            "event_consistency_delta_chi2": delta,
            "event_consistency_p_conditional_fixed_covariance": float(
                chi2.sf(delta, len(good) - 1)
            ),
            "odd_even_sigma_full_covariance": float(odd_sigma)
            if odd_sigma is not None
            else None,
            "fisher_condition_number": float(np.linalg.cond(f)),
        }

    def phase_tests(self, m, fit):
        pp, ep, primary_d = (
            fit["period_days"],
            fit["epoch_btjd"] - self.origin,
            fit["duration_hours"] / 24,
        )
        stat = self.fixed(m)
        crossprefix = np.r_[0.0, np.cumsum(stat["am"])]
        phases = np.linspace(0, 1, 192, endpoint=False)
        durations = np.unique(
            np.r_[np.array([0.5, 1, 2, 3, 4.5, 6, 8, 12]) / 24, primary_d]
        )
        best = None
        half = None
        proposals = []
        for frac in phases:
            epoch = ep + frac * pp
            distance = min(frac, 1 - frac) * pp
            for d in durations:
                if d >= pp * 0.35 or distance < 0.75 * (d + primary_d):
                    continue
                centers = (
                    epoch
                    + np.arange(
                        -int(np.ptp(self.t) / pp) - 3, int(np.ptp(self.t) / pp) + 3
                    )
                    * pp
                )
                lo = np.searchsorted(self.t, centers - d / 2)
                hi = np.searchsorted(self.t, centers + d / 2)
                valid = hi - lo >= 2
                lo, hi = lo[valid], hi[valid]
                if len(lo) < 2:
                    continue
                cross = float(np.sum(crossprefix[hi] - crossprefix[lo]))
                proposals.append((float(frac), float(d), lo, hi, cross))
        scores = self.engine.unions([(r[2], r[3]) for r in proposals])
        for (frac, d, lo, hi, cross), s in zip(proposals, scores):
            num = s["numerator"] - cross * stat["q"] / stat["f"]
            den = s["denominator"] - cross**2 / stat["f"]
            if den <= 0:
                continue
            score = num / np.sqrt(den)
            trial = {
                "phase": float(frac),
                "duration_hours": float(d * 24),
                "snr_conditional_primary": float(score),
                "depth": float(num / den),
                "depth_fraction_of_primary": float(num / den / max(m.max(), 1e-12)),
            }
            if best is None or score > best["snr_conditional_primary"]:
                best = trial
            if abs(frac - 0.5) < 1e-9 and (
                half is None or score > half["snr_conditional_primary"]
            ):
                half = trial
        return {
            "max_other_phase": best,
            "phase_half": half,
            "phase_trials": len(phases),
            "duration_trials": len(durations),
            "scope": "Secondary diagnostic conditions on the primary amplitude with the same full covariance; significance is not a look-elsewhere-corrected FAP",
        }
