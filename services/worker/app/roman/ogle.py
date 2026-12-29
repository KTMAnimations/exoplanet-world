"""Optical-only phase forecasts for a published OGLE-IV bulge eclipsing binary.

The optical series never enters the Roman search. Select a timing model on
earlier OGLE seasons, then fit only a nonnegative scale and offset on Roman
flux. Keep the catalog clock, other forecasts and omitted-visit controls.
"""

from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path
import re
import time

import numpy as np
import requests
from scipy.optimize import minimize_scalar

from .config import utc_string
from .files import digest, temporary
from .models import LightCurve, json_safe

_NAME = re.compile(r"OGLE-BLG-ECL-[0-9]{6}")
_VISIT = re.compile(r"(r[0-9]{19})_[0-9]{4}_wfi(?:0[1-9]|1[0-8])_f[0-9]{3}", re.I)
_BASE = "https://www.astrouw.edu.pl/ogle/ogle4/OCVS/blg/ecl/"
_BYTES = 4 * 1024**2
_MAX_ROWS = 100_000
_MAX_SAMPLES = 4096
_CITATIONS = [
    "Soszyński et al. (2016), Acta Astronomica 66, 405. OGLE Collection of Variable Stars, Galactic bulge eclipsing and ellipsoidal binaries.",
    "https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/66/405",
    _BASE + "README",
]
_LIMITATIONS = [
    "A nearby binary or a blend can mimic a Roman signal. This test does not establish which star changed.",
    "The catalog clock uses the saved VizieR ephemeris. Check the current OGLE data files for revisions.",
    "OGLE HJD is treated as heliocentric UTC. The time conversion is approximate. Eclipse timing can change between seasons.",
    "The optical template has a free offset and nonnegative scale in the Roman filter. Color, crowding and different eclipse depths can change its shape.",
    "Correlations share the same Roman epochs. A high correlation or a shift in optical phase is not a detection significance or evidence of a companion.",
]


def candidate(catalogs: dict | None, signal: dict | None):
    """Only a unique, close, parameterized OGLE bulge EB from the saved cone."""
    if (
        not signal
        or signal.get("time_system") != "BJD_TDB"
        or not (signal.get("primary_band") or signal.get("band"))
    ):
        return None
    nearby = []
    for m in (catalogs or {}).get("matches", []):
        if (
            m.get("catalog") != "OGLE bulge"
            or m.get("classification") != "eclipsing_binary"
        ):
            continue
        dist = m.get("separation_arcsec")
        if type(dist) in (int, float) and 0 <= dist <= 1:
            nearby.append(m)
    if len(nearby) != 1:
        return None
    m = nearby[0]
    if (
        m.get("table") != "J/AcA/66/405/ident"
        or m.get("check_status") != "ok"
        or m.get("parameter_status") != "ok"
        or m.get("parameter_table") != "J/AcA/66/405/ecl"
        or m.get("epoch_definition") != "primary eclipse"
        or m.get("time_system") != "HJD"
        or not isinstance(m.get("name"), str)
        or not _NAME.fullmatch(m["name"])
    ):
        return None
    for field, lo, hi in [
        ("period_days", 0.01, 10_000),
        ("epoch", 2400000, 2500000),
        ("ra_deg", 0.0, 360.0),
        ("dec_deg", -90.0, 90.0),
    ]:
        val = m.get(field)
        if type(val) not in (int, float) or not lo <= val <= hi:
            return None
    return m


def _download(url):
    """Accept only the specified data file. Do not follow a response to another host."""
    start = time.monotonic()
    try:
        with requests.get(
            url,
            stream=True,
            allow_redirects=False,
            timeout=(6, 25),
            headers={
                "User-Agent": "ExoplanetWorld-Roman/1.0 (public OGLE-IV photometry)"
            },
        ) as response:
            if response.status_code != 200:
                raise ValueError(
                    "The public OGLE-IV light curve is unavailable. Try again later."
                )
            data = bytearray()
            for block in response.iter_content(64 * 1024):
                if len(data) + len(block) > _BYTES:
                    raise ValueError("The OGLE-IV measurement file exceeds 4 MiB.")
                if time.monotonic() - start > 45:
                    raise ValueError("The OGLE-IV measurement request timed out.")
                data.extend(block)
    except requests.RequestException:
        raise ValueError(
            "The OGLE-IV measurement request failed. Try again later."
        ) from None
    return bytes(data)


def _read(raw):
    if not raw or len(raw) > _BYTES or len(raw.splitlines()) > _MAX_ROWS:
        raise ValueError("Invalid OGLE-IV measurement count or file size.")
    try:
        if any(len(row.split()) != 3 for row in raw.splitlines() if row.strip()):
            raise ValueError
        data = np.loadtxt(io.BytesIO(raw), ndmin=2, comments=None)
        if not data.size or data.shape[1] != 3 or len(data) > _MAX_ROWS:
            raise ValueError
        t, m, e = data.T
        if not np.isfinite(data).all() or np.any((t < 2455000) | (t > 2500000)):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError(
            "Expected full HJD, I magnitude and magnitude uncertainty from OGLE-IV."
        ) from None
    order = np.lexsort((m, e, t))
    valid = order[(e[order] > 0) & (e[order] < 0.2) & (m[order] > 0) & (m[order] < 40)]
    keep = valid[np.unique(t[valid], return_index=True)[1]]
    return len(t), t[keep], m[keep], e[keep]


def _get(name, cache_dir, online):
    if not _NAME.fullmatch(name):
        raise ValueError("Unknown OGLE binary.")
    url = _BASE + f"phot_ogle4/I/{name}.dat"
    path = cache_dir / "ogle-iv" / f"{name}.dat"
    if online:
        data = _download(url)
        rows = _read(data)
        if not len(rows[1]):
            raise ValueError("No usable OGLE-IV I-band measurements.")
        with temporary(path, sync=True) as stream:
            stream.write(data)
    else:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > _BYTES:
            raise ValueError("Offline OGLE-IV photometry is missing or exceeds 4 MiB.")
        data = path.read_bytes()
        rows = _read(data)
    return url, hashlib.sha256(data).hexdigest(), rows


def _heliocentric(bjd, ra_deg, dec_deg):
    # To first order HJD = BJD - n.dot(barycentric position of Sun)/c.
    from astropy import units as u
    from astropy.constants import c
    from astropy.coordinates import SkyCoord, get_body_barycentric
    from astropy.time import Time
    from astropy.utils import iers

    target = SkyCoord(ra_deg, dec_deg, unit="deg")
    with iers.conf.set_temp("auto_download", False):
        times = Time(bjd, format="jd", scale="tdb")
        sun = get_body_barycentric("sun", times, ephemeris="builtin")
        return times.utc.jd - (sun.dot(target.cartesian) / c).to_value(u.day)


def _profile(phase, mags):
    """Median OGLE-IV profile. Do not interpolate across empty phases."""
    for n in (128, 64, 32):
        index = np.floor(phase * n).astype(int) % n
        support = np.bincount(index, minlength=n)
        if support.min() < 8:
            continue
        centers = (np.arange(n) + 0.5) / n
        levels = np.array([np.median(mags[index == i]) for i in range(n)])
        if np.ptp(levels) < 1.0e-6:
            return None

        def profile(phases):
            return np.interp(phases, centers, levels, period=1.0)

        return profile, float(np.median(levels)), n, int(support.min())
    return None


def _phase_shift(phase, mags, err, profile):
    """Robust optical shift with a free annual zero point and a 0.035 mag floor."""
    if len(phase) < 150 or len(np.unique(np.floor(phase * 16))) < 12:
        return None
    scale = np.hypot(err, 0.035)

    def score(shift):
        residual = mags - profile(phase - shift)
        z = (residual - np.median(residual)) / scale
        return np.mean(np.sqrt(1 + z * z) - 1)

    grid = np.linspace(-0.23, 0.23, 231)
    scores = np.array([score(g) for g in grid])
    i = int(np.argmin(scores))
    if not 0 < i < len(grid) - 1:
        return None
    fit = minimize_scalar(
        score,
        method="bounded",
        bounds=(grid[i - 1], grid[i + 1]),
        options={"xatol": 1.0e-6},
    )
    if not fit.success or not math.isfinite(fit.x):
        return None
    return float(fit.x)


def _forecasts(time_hjd, seasons):
    forecasts = {"catalog": 0.0}
    if len(seasons) < 6:
        return forecasts
    for method, degree, points in [
        ("linear", 1, seasons),
        ("quadratic", 2, seasons),
        ("recent_linear", 1, seasons[-4:]),
    ]:
        t = [p["median_hjd"] for p in points]
        y = [p["primary_phase"] for p in points]
        value = float(np.polynomial.Polynomial.fit(t, y, degree)(time_hjd))
        if abs(value) < 0.23:
            forecasts[method] = value
    return forecasts


def _clock(t, mags, err, epoch, period, anchor):
    """Select clocks only on withheld OGLE years. Never use Roman flux for selection."""
    from astropy.time import Time

    year = np.floor(Time(t, format="jd", scale="utc").decimalyear).astype(int)
    phase = ((t - epoch) / period) % 1.0
    train = year <= 2015
    template = _profile(phase[train], mags[train])
    if template is None:
        return None
    profile, zero, bins, support = template
    seasons = []
    for y in np.unique(year):
        keep = year == y
        shift = _phase_shift(phase[keep], mags[keep], err[keep], profile)
        if shift is not None:
            seasons.append(
                {
                    "year": int(y),
                    "n": int(keep.sum()),
                    "median_hjd": float(np.median(t[keep])),
                    "primary_phase": shift,
                    "offset_minutes": shift * period * 1440,
                }
            )
    backtests = []
    for season in seasons:
        prior = [s for s in seasons if s["year"] <= season["year"] - 2]
        if len(prior) < 6 or season["year"] < 2017:
            continue
        predictions = _forecasts(season["median_hjd"], prior)
        errors = {
            k: abs(v - season["primary_phase"]) * period * 1440
            for k, v in predictions.items()
        }
        backtests.append(
            {
                "year": season["year"],
                "last_training_year": prior[-1]["year"],
                "absolute_error_minutes": errors,
            }
        )
    forecasts = {"catalog": 0.0}
    if len(backtests) >= 3 and 0 <= anchor - seasons[-1]["median_hjd"] <= 365.25 * 5:
        forecasts = _forecasts(anchor, seasons)
    # Restrict forecasts to a shared set of backtests. A tie keeps the simpler clock.
    forecasts = {
        k: v
        for k, v in forecasts.items()
        if all(k in s["absolute_error_minutes"] for s in backtests)
    }
    scores = {
        k: float(np.median([s["absolute_error_minutes"][k] for s in backtests]))
        if backtests
        else None
        for k in forecasts
    }
    choice = min(scores, key=scores.get) if len(scores) > 1 else "catalog"
    return (
        profile,
        zero,
        forecasts,
        scores,
        {
            "template_bins": bins,
            "minimum_bin_support": support,
            "seasons": seasons,
            "backtests": backtests,
            "selected_model": choice,
        },
    )


def _fit(x, y, keep):
    # Reference flux and dilution differ across filters. Never shift Roman times.
    a, b = x[keep], y[keep]
    dx = a - a.mean()
    norm = dx @ dx
    slope = max(0.0, float(dx @ (b - b.mean()) / norm)) if norm > 1.0e-20 else 0.0
    return slope * x + (b.mean() - slope * a.mean()), slope


def _rms(residual):
    return float(np.sqrt(np.mean(residual**2)))


def _visits(names):
    if names is None:
        return None
    parsed = [_VISIT.fullmatch(str(name)) for name in names]
    if not all(parsed) or len(set(names)) != len(names):
        return None
    return np.array([v.group(1) for v in parsed])


def _omitted(hours, y, visits, curves):
    """All exposures belonging to a visit are withheld together."""
    if visits is None or not 3 <= len(np.unique(visits)) <= 256:
        return {}
    names = ("constant", "linear", "quadratic")
    errors = {
        name: np.empty_like(y) for name in (*names, *("template_" + k for k in curves))
    }
    x = (hours - hours.mean()) / np.ptp(hours)
    matrix = np.stack((x**0, x, x * x), axis=1)
    for visit in np.unique(visits):
        test = visits == visit
        keep = ~test
        if keep.sum() < 5:
            return {}
        for cols, name in enumerate(names, 1):
            design = matrix[keep, :cols]
            if np.linalg.cond(design) > 1.0e8:
                errors.pop(name, None)
                continue
            if name in errors:
                coef = np.linalg.lstsq(design, y[keep], rcond=None)[0]
                errors[name][test] = y[test] - matrix[test, :cols] @ coef
        for method, template in curves.items():
            prediction, _ = _fit(template, y, keep)
            errors["template_" + method][test] = y[test] - prediction[test]
    return {k: _rms(v) for k, v in errors.items()}


def _samples(curve, band):
    ix = np.flatnonzero(
        (curve.band == band) & curve.valid & np.isfinite(curve.direct_flux)
    )
    # One measurement per timestamp, keeping the smallest formal error.
    ix = ix[np.lexsort((curve.error[ix], curve.time[ix]))]
    ix = ix[np.unique(curve.time[ix], return_index=True)[1]]
    count = len(ix)
    if count > _MAX_SAMPLES:
        ix = ix[np.linspace(0, count - 1, _MAX_SAMPLES, dtype=int)]
    return ix, count


def check_ogle(
    curve: LightCurve, signal: dict, catalogs: dict, *, cache_dir: Path, online: bool
) -> dict:
    if type(online) is not bool:
        raise ValueError("Specify whether to request the public optical measurements.")
    m = candidate(catalogs, signal)
    if (
        not m
        or curve.source.ra_deg is None
        or curve.time_system != "BJD_TDB"
        or (curve.flux_kind == "difference" and curve.reference_flux is None)
    ):
        raise ValueError(
            "The OGLE comparison needs absolute flux, BJD TDB and one nearby cataloged bulge eclipsing binary."
        )
    band = signal.get("primary_band") or signal["band"]
    epoch, period = m["epoch"], m["period_days"]
    ix, count = _samples(curve, band)
    out = {
        "status": "insufficient",
        "name": m["name"],
        "period_days": period,
        "epoch_hjd": epoch,
        "checked_at": utc_string(),
        "catalog_sha256": digest(catalogs),
        "separation_arcsec": m["separation_arcsec"],
        "band": band,
        "ogle_band": "I",
        "observations": len(ix),
        "available_observations": count,
        "citations": list(_CITATIONS),
        "limitations": list(_LIMITATIONS),
        "online": online,
    }

    def stop(reason):
        return json_safe({**out, "reason": reason})

    if count < 12:
        return stop(
            "At least 12 distinct usable Roman times in the detection filter are needed."
        )
    t = curve.time[ix]
    if t[0] < 2457388.5 or t[-1] > 2488069.5:
        return stop(
            "Use BJD TDB observations between 2016 and 2099, after the OGLE profile seasons."
        )
    if count > _MAX_SAMPLES:
        out["limitations"].append(
            "The comparison uses 4,096 evenly indexed usable observations."
        )
    raw = curve.direct_flux[ix]
    baseline = float(np.median(raw))
    if baseline <= 0 or not math.isfinite(baseline):
        return stop("The Roman median flux must be positive.")
    flux = raw / baseline
    err = curve.error[ix] / baseline
    if (
        not np.isfinite(flux).all()
        or not np.isfinite(err).all()
        or np.ptp(flux) < 1.0e-10
        or max(np.max(abs(flux)), np.max(err)) > 1.0e8
    ):
        return stop(
            "A finite, varying Roman flux series with usable errors is required."
        )
    hjd = _heliocentric(t, m["ra_deg"], m["dec_deg"])
    anchor = float(np.median(hjd))
    url, sha, (n, optical, mag, e) = _get(m["name"], cache_dir, online)
    # Even if a public series is extended later, use no epochs contemporaneous with or after the trial.
    ahead = optical < np.min(hjd - curve.exposure_s[ix] / 172800.0)
    optical, mag, e = optical[ahead], mag[ahead], e[ahead]
    out.update(url=url, sha256=sha, rows=n, used=len(optical), anchor_hjd=anchor)
    if len(optical) < 256:
        return stop("Insufficient earlier OGLE-IV photometry for an eclipse template.")
    out.update(first_hjd=float(optical.min()), last_hjd=float(optical.max()))
    clock = _clock(optical, mag, e, epoch, period, anchor)
    if clock is None:
        return stop(
            "The 2010–2015 OGLE-IV observations do not support a complete eclipse profile."
        )
    profile, zero, forecasts, scores, history = clock
    out.update(history)
    out["limitations"].append(
        "The phase forecast is fixed at the median Roman time. Drift within this Roman window is not modeled."
    )
    if len(forecasts) == 1:
        out["limitations"].append(
            "Only the published catalog phase is used. There is no supported optical timing extrapolation."
        )
    nodes, weights = np.polynomial.legendre.leggauss(5)
    phase = (
        hjd[:, None] + curve.exposure_s[ix, None] * nodes / 172800.0 - epoch
    ) / period
    templates = {
        k: (10.0 ** (-0.4 * (profile(phase - shift) - zero))) @ (weights / 2)
        for k, shift in forecasts.items()
    }
    names = curve.exposure_id[ix] if curve.exposure_id is not None else None
    visits = _visits(names)
    omitted = _omitted((t - t[0]) * 24, flux, visits, templates)
    if not omitted:
        out["limitations"].append(
            "Omitted-visit comparisons require 3–256 identified WFI visits and at least five remaining samples per fit."
        )
    selected = history["selected_model"]
    if np.ptp(templates[selected]) < 1.0e-8:
        return stop("The predicted profile is flat over the measured times.")
    models = []
    predictions = {}
    for method, x in templates.items():
        prediction, slope = _fit(x, flux, np.ones(len(x), bool))
        predictions[method] = prediction
        models.append(
            {
                "method": method,
                "phase_shift": forecasts[method],
                "offset_minutes": forecasts[method] * period * 1440,
                "median_backtest_error_minutes": scores[method],
                "pearson": float(np.corrcoef(flux, x)[0, 1])
                if np.ptp(x) >= 1.0e-8
                else None,
                "omitted_visit_rms_fraction": omitted.get("template_" + method),
                "template_rms_fraction": _rms(flux - prediction),
                "scale": slope,
                "intercept": float(prediction[0] - slope * x[0]),
            }
        )
    samples = [
        {
            "time": t[i],
            "observed": flux[i],
            "error": err[i],
            "predicted": predictions[selected][i],
            "catalog_prediction": predictions["catalog"][i],
            "exposure_id": str(names[i]) if names is not None else None,
            "exposure_s": curve.exposure_s[row],
            "visit": str(visits[i]) if visits is not None else None,
        }
        for i, row in enumerate(ix)
    ]
    out.update(
        status="compared",
        samples=samples,
        models=models,
        visits=len(np.unique(visits)) if visits is not None else 0,
        roman_median_flux=baseline,
        constant_omitted_rms_fraction=omitted.get("constant"),
        linear_omitted_rms_fraction=omitted.get("linear"),
        quadratic_omitted_rms_fraction=omitted.get("quadratic"),
    )
    return json_safe(out)
