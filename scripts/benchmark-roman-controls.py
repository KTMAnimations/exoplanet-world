#!/usr/bin/env python3
"""Replay published Kepler and ground-based microlensing photometry.

Default operation is offline. See docs/roman-controls.md for the reference
sources, time conventions and why this small sample cannot predict Roman yield.
"""

from __future__ import annotations

import argparse
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
from pathlib import Path
import platform
import sys
from tempfile import TemporaryDirectory

import numpy as np
from astropy.constants import c
from astropy.coordinates import SkyCoord, get_body_barycentric
from astropy.io import fits
from astropy.time import Time

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "services" / "worker"
sys.path.insert(0, str(WORKER))

from app.roman.lensing import LensConfig, fit_lens, search_lensing  # noqa: E402
from app.roman.models import LightCurve, Source, json_safe  # noqa: E402
from app.roman.transit import TransitConfig, check_predictions, search_transits  # noqa: E402

# Frozen comparisons, used only after searches. Kepler cumulative KOI table,
# (planet, period in days, central BKJD, hours, ppm). No half-period credit.
KOIS = {
    11446443: [("1 b", 2.470613377, 122.763305, 1.74319, 14230.9)],
    6922244: [("8 b", 3.522498429, 121.1194228, 3.19843, 9145.7)],
    11904151: [
        ("10 b", 0.837491225, 131.574858, 1.796, 190.4),
        ("10 c", 45.29422297, 138.678725, 6.83, 477.1),
    ],
    8644288: [
        ("18 b", 3.504691252, 133.511941, 1.9811, 315.1),
        ("18 c", 7.641567589, 135.407564, 3.41018, 2269.7),
        ("18 d", 14.85890852, 128.154869, 3.5252, 3269),
    ],
    4852528: [
        ("80 b", 7.053527145, 176.474146, 2.3982, 1480.1),
        ("80 c", 9.521644639, 177.484839, 2.3569, 1491.3),
        ("80 d", 3.072146607, 134.030017, 1.8732, 539),
        ("80 e", 4.645382149, 134.58939, 2.0271, 565.5),
        ("80 f", 0.986785834, 133.171292, 1.1879, 450),
    ],
}
ECLIPSING = 10661783
QUIET = 12069424
KEPLER_QUARTERS = ("2009166043257", "2009259160929")
# (epoch, t_E, q, separation, anomaly windows) for static binary comparisons.
# The 2012 literature epochs below are heliocentric.
LENS_REFERENCE = {
    "OGLE-2005-BLG-390": (2453582.731, 11.03, 7.6e-5, 1.610, [(2453591.5, 2453593.5)]),
    "OGLE-2012-BLG-0406": (
        2456141.63,
        62.37,
        0.00533,
        1.346,
        [(2456110, 2456114), (2456119, 2456123)],
    ),
}
LENS_PRODUCTS = {
    "OGLE-2005-BLG-390": (
        "0300031",
        {
            1: "Danish-I",
            2: "Faulkes-R",
            3: "MOA-IR",
            4: "OGLE-I",
            5: "Perth-I",
            6: "Canopus-I",
        },
    ),
    "OGLE-2012-BLG-0406": ("0302518", {9: "OGLE-I"}),
}

# Hashes of the original archive files. Reject mismatches before parsing.
SHA256 = {
    "UID_0300031_PLC_001.tbl": "022f43767a32aeba21d1b8e4132822b30e82b5d999326dd16d4c2026ebff6e7a",
    "UID_0300031_PLC_002.tbl": "a06cd40fd3f062edcabc208c1f427466f8687d580db05b17f9d980adfa152582",
    "UID_0300031_PLC_003.tbl": "da038ce6e5263fbfbe9f12f4803a8d5e187f775eb1280d8fdf7df081912de8a0",
    "UID_0300031_PLC_004.tbl": "f5dfb1fe918c72e963fa82e3bc799e18485ca48832cbb4d73df6d05fcf42b0ad",
    "UID_0300031_PLC_005.tbl": "2ef61567b8b58239a8221013829058b4afc31c5843a05fb68100098ae9d3ab38",
    "UID_0300031_PLC_006.tbl": "f18cf37635ab200031f088ea69966419caace802f4064b25c3b55df790b59644",
    "UID_0302518_PLC_009.tbl": "1b9e988dd4f399a063b15713be51f01c174099aceeaadda3e7b23595ee4729bb",
    "kplr004852528-2009166043257_llc.fits": "5ad0fb008bd1518f4da54519bd9c5d2e105264e82b5c597fa4a8b4f3b16cbf12",
    "kplr004852528-2009259160929_llc.fits": "2a1c5628cb33ee041455760bdb9aab4620576e936ebb2aa388edf2ebdb1be087",
    "kplr006922244-2009166043257_llc.fits": "5bc32df02be34ddacb6d95d5e2d0689623bae753f0d989639deeb4c1e5db61ed",
    "kplr006922244-2009259160929_llc.fits": "28d2473a7dd0ccd135162d292436bd36a14f2c7763c6123bfd5c3b6200a86413",
    "kplr008644288-2009166043257_llc.fits": "8a18326a450144a56422b730929f37d7d5fe6f9c93a3cd281075c6ce24310127",
    "kplr008644288-2009259160929_llc.fits": "1ee452b1185ff055d3fd56dd240e24076ea89c3d3cc7d87a1734d59e91be6dc7",
    "kplr010661783-2009166043257_llc.fits": "5bd7d93be983927db47325dbc7bfad89a493ba296fff241a28ad79dd795c96ac",
    "kplr010661783-2009259160929_llc.fits": "810ff7ba65ec29f0172f84e3e8b28ca1c60d7fcfdd697a59fc193a290d1d93d6",
    "kplr011446443-2009166043257_llc.fits": "10bfca91bdd928deda2e638de7a27cdc940b879452408a96b5be6146944639e9",
    "kplr011446443-2009259160929_llc.fits": "6d41c0b2a8784c922789c5ceb53258b795d7b220c6026ff514d86c81dde65e83",
    "kplr011904151-2009166043257_llc.fits": "a47542bd31fa92111f280a29885f6fbe860f0956012b442f780ca6d2cc3a19c6",
    "kplr011904151-2009259160929_llc.fits": "1c944c1735a13739a7e3098bbd02ce021e6c3a529257f6c0c79252208a865ea1",
    "kplr012069424-2009166043257_llc.fits": "031d35bb1b34d774a7402ebc0fb15d20daa9ef499a14307e5336b1f3cdfb710a",
    "kplr012069424-2009259160929_llc.fits": "ffbda879c946dcf79a4c890cc33291b5a3fc906f35bb2d1bc4c9f981aa29fb20",
}


def archive_file(cache: Path, name: str, download: bool):
    path = cache / name
    if not path.is_file():
        if not download:
            raise FileNotFoundError(
                f"{path} missing. Run with --download to populate the cache."
            )
        import requests

        if name.endswith(".fits"):
            kic = name[4:13]
            url = (
                "https://mast.stsci.edu/api/v0.1/Download/file?uri="
                f"mast:Kepler/url/missions/kepler/lightcurves/{kic[:4]}/{kic}/{name}"
            )
        else:
            uid = name.split("_")[1]
            url = (
                "https://exoplanetarchive.ipac.caltech.edu/data/ExoData/"
                f"{uid[:4]}/{uid}/data/{name}"
            )
        with requests.get(url, timeout=(15, 90), stream=True) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > 2 * 1024**2:
                    raise ValueError(f"Unexpectedly large response for {name}.")
        if hashlib.sha256(data).hexdigest() != SHA256[name]:
            raise ValueError(
                f"Archive file changed for {name}. Review before updating its hash."
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as staging:
            temp = Path(staging) / name
            temp.write_bytes(data)
            temp.replace(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA256[name]:
        raise ValueError(f"Unexpected cache checksum for {name}.")
    return path


def kepler(kic, quarter, fetch, flux_column="PDCSAP_FLUX"):
    name = f"kplr{kic:09d}-{KEPLER_QUARTERS[quarter - 1]}_llc.fits"
    with fits.open(fetch(name), memmap=False) as hdus:
        info, header, table = hdus[0].header, hdus[1].header, hdus[1].data
        if (
            info["KEPLERID"],
            info["QUARTER"],
            header["TIMESYS"],
            header["TIMEREF"],
            header["TIMEUNIT"],
            header["TIMEPIXR"],
        ) != (kic, quarter, "TDB", "SOLARSYSTEM", "d", 0.5):
            raise ValueError(f"Unexpected target, quarter or time reference for {name}")
        use = np.isfinite(table["TIME"])
        count = int(use.sum())
        # A boxcar spanning the long cadence approximates the train of coadds.
        return LightCurve(
            Source(f"KIC {kic}"),
            table["TIME"][use] + header["BJDREFI"] + header["BJDREFF"],
            table[flux_column][use],
            table[flux_column + "_ERR"][use],
            np.full(count, "Kepler"),
            np.full(count, header["TIMEDEL"] * 86400),
            table["SAP_QUALITY"][use],
            "BJD_TDB",
            metadata={
                "missing_timestamps": len(table) - count,
                "file": name,
                "flux_column": flux_column,
            },
        )


def geocentric_jd(hjd):
    """Invert the published heliocentric correction at the OGLE-2012 source."""
    source = SkyCoord("17h53m18.17s", "-30d28m16.2s")
    jd = np.asarray(hjd)
    for _ in range(2):
        t = Time(jd, format="jd", scale="utc")
        vector = get_body_barycentric(
            "earth", t, ephemeris="builtin"
        ) - get_body_barycentric("sun", t, ephemeris="builtin")
        jd = np.asarray(hjd) - (vector.dot(source.cartesian) / c).to_value("day")
    return jd


def ground(event, fetch, exposure_s):
    uid, sites = LENS_PRODUCTS[event]
    segments, band = [], []
    for index, site in sites.items():
        path = fetch(f"UID_{uid}_PLC_{index:03d}.tbl")
        days, mag, err = np.loadtxt(path, comments=["|", "\\"], unpack=True)
        if uid == "0302518":
            days = geocentric_jd(days)
        flux = 10 ** (-0.4 * (mag - np.median(mag)))
        segments.append((days, flux, flux * err * np.log(10) / 2.5))
        band.extend([site] * len(days))
    time, flux, error = np.concatenate(segments, axis=1)
    return LightCurve(
        Source(event),
        time,
        flux,
        error,
        np.array(band),
        np.full(len(time), exposure_s),
        np.zeros(len(time), dtype=np.uint32),
        "JD_UTC",
        metadata={
            "clock_assumption": "Archive Julian dates assumed based on UTC. 2012 HJD inverted to geocentric.",
            "integration_assumption_s": exposure_s,
            "integration_note": "No per-point exposure in these tables. Model approximation only.",
        },
    )


def pick(row, *keys):
    return {key: row.get(key) for key in keys}


def compare_kepler(kic, fetch, first_days, flux_column):
    curve = kepler(kic, 1, fetch, flux_column)
    if first_days is not None:
        curve = curve.subset((curve.time - curve.time.min()) < first_days)
    candidates = search_transits(curve)
    lenses = search_lensing(curve)
    held_out = kepler(kic, 2, fetch, flux_column)
    if held_out.time.min() <= curve.time.max():
        raise ValueError("The Kepler quarters overlap.")
    signals = []
    for rank, signal in enumerate(candidates["signals"], start=1):
        row = pick(
            signal,
            "kind",
            "epoch",
            "period_days",
            "duration_hours",
            "snr",
            "depth",
            "event_count",
            "flags",
        )
        row.update(
            rank=rank, **pick(signal["vetting"], "odd_even_sigma", "secondary_snr")
        )
        if signal["kind"] == "transit":
            check = check_predictions(held_out, signal)
            row["q2_fixed_window"] = pick(
                check,
                "status",
                "reason",
                "snr",
                "event_count",
                "depth",
                "contrast_sigma",
                "flags",
            )
        signals.append(row)
    reference = {}
    config = TransitConfig()
    for planet, period, bkjd, hours, ppm in KOIS.get(kic, ()):
        ref = {
            "period_days": period,
            "bkjd": bkjd,
            "hours": hours,
            "depth_ppm": ppm,
            "in_period_range": config.min_period_days
            <= period
            <= config.max_period_days,
            "periodic_rank": None,
            "single_dip_ranks": [],
        }
        for row in signals:
            offset = math.remainder(row["epoch"] - (2454833 + bkjd), period) * 24
            if abs(offset) > hours / 2:
                continue
            if row["kind"] == "single_dip":
                ref["single_dip_ranks"].append(row["rank"])
            elif (
                ref["periodic_rank"] is None
                and abs(row["period_days"] / period - 1) <= 0.002
            ):
                ref.update(
                    periodic_rank=row["rank"],
                    phase_offset_min=60 * offset,
                    relative_period_error=row["period_days"] / period - 1,
                    fitted_depth_ppm=row["depth"] * 1e6,
                    holdout_snr=row["q2_fixed_window"]["snr"],
                )
        reference["Kepler-" + planet] = ref
    return {
        "source_id": curve.source_id,
        "usable_q1": int(curve.valid.sum()),
        "usable_q2": int(held_out.valid.sum()),
        "q1": curve.metadata,
        "q2": held_out.metadata,
        "signals": signals,
        "reference": reference,
        "transit_reason": candidates["diagnostics"].get("reason"),
        "lens_triggers": [
            pick(s, "epoch", "stage", "snr", "duration_hours", "flags")
            for s in lenses["signals"]
        ],
        "lens_reason": lenses["diagnostics"].get("reason"),
    }


def compare_lens(event, fetch, exposure_s, deep):
    curve = ground(event, fetch, exposure_s)
    screened = search_lensing(curve)
    # No known epochs, mass ratios or other starting values are provided.
    fits_to_run = {"standard": LensConfig()}
    if deep:
        fits_to_run["expanded"] = LensConfig(
            binary_starts=12, binary_grid_points=4096, binary_max_nfev=150
        )
    fits = {}
    if screened["signals"]:
        for label, config in fits_to_run.items():
            result = fit_lens(curve, config=config)
            fitted = next(iter(result["signals"]), {})
            binary = fitted.get("binary_lens", {})
            fits[label] = {
                "config": config,
                "status": binary.get("status"),
                "reason": binary.get("reason") or result["diagnostics"].get("reason"),
                "flags": fitted.get("flags", []),
                "coverage": pick(
                    binary,
                    "comparison_points",
                    "grid_evaluations",
                    "starts",
                    "competing_geometries",
                    "global_minimum_established",
                ),
                "best": pick(
                    binary.get("best") or {},
                    "epoch",
                    "u0",
                    "t_e_days",
                    "s",
                    "q",
                    "alpha_rad",
                    "rho",
                    "delta_bic",
                    "delta_bic_vs_two_source",
                    "reduced_chi2",
                    "converged",
                    "at_bound",
                ),
            }
    t0, t_e, q, s, windows = LENS_REFERENCE[event]
    if event == "OGLE-2012-BLG-0406":
        t0 = float(geocentric_jd(t0))
        windows = geocentric_jd(windows).tolist()
    for fit in fits.values():
        if fit["best"]["q"]:
            fit["q_ratio"] = fit["best"]["q"] / q
            fit["s_ratio"] = fit["best"]["s"] / s
    signal = next(iter(screened["signals"]), {})
    anomalies = signal.get("anomalies", [])
    return {
        "source_id": event,
        "usable": int(curve.valid.sum()),
        "metadata": curve.metadata,
        "reference": {
            "epoch_jd": t0,
            "t_e_days": t_e,
            "s": s,
            "q": q,
            "anomaly_windows_jd": windows,
        },
        "trigger": pick(
            signal, "kind", "epoch", "t_e_days", "snr", "flags", "anomalies"
        ),
        "lens_reason": screened["diagnostics"].get("reason"),
        "windows_with_positive_residual": sum(
            any(a["sign"] == "positive" and lo <= a["epoch"] <= hi for a in anomalies)
            for lo, hi in windows
        ),
        "binary_fits": fits,
    }


def regression_failures(kepler_rows, lens_rows):
    """Loose development checks for these fixtures, never acceptance tests for planets."""
    for row in kepler_rows:
        sid = row["source_id"]
        if row["lens_triggers"]:
            yield f"{sid} triggered the lens search."
        if sid == f"KIC {QUIET}" and row["signals"]:
            yield f"{sid} triggered the transit search."
        if sid == f"KIC {ECLIPSING}" and row["signals"]:
            first = row["signals"][0]
            if max(abs(first["odd_even_sigma"] or 0), first["secondary_snr"] or 0) < 5:
                yield f"{sid} lacks a strong odd/even or secondary eclipse diagnostic."
        for name, ref in row["reference"].items():
            if name in {"Kepler-1 b", "Kepler-8 b", "Kepler-10 b"}:
                if ref["periodic_rank"] is None or (ref.get("holdout_snr") or 0) < 5:
                    yield f"{name} missed the period or the Q2 prediction check."
    for row in lens_rows:
        sid = row["source_id"]
        if not row["windows_with_positive_residual"]:
            yield f"{sid} missed the reported anomaly windows."
        for label, fit in row["binary_fits"].items():
            if not (
                0.5 <= fit.get("q_ratio", 0) <= 2
                and 0.85 <= fit.get("s_ratio", 0) <= 1.15
            ):
                yield f"{sid} {label} fit missing or outside coarse mass ratio and separation tolerances."


def source_hashes(group):
    src = WORKER / "app" / "roman"
    sources = [Path(__file__), src / "models.py", *sorted(src.glob("lens*.py"))]
    if group != "microlensing":
        sources.extend(sorted(src.glob("transit*.py")))
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cache", type=Path, default=ROOT / "runtime" / "roman-controls"
    )
    parser.add_argument(
        "--download", action="store_true", help="Fetch missing pinned archive files."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit nonzero on coarse regression failures.",
    )
    parser.add_argument(
        "--group", choices=("all", "kepler", "microlensing"), default="all"
    )
    parser.add_argument(
        "--first-days",
        type=float,
        help="Use only the first N days of Kepler Q1 for detection. Q2 stays separate.",
    )
    parser.add_argument(
        "--sap",
        action="store_true",
        help="Use unconditioned simple aperture photometry in both Kepler quarters.",
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Also rerun the binary fits with a larger grid and more starts.",
    )
    parser.add_argument(
        "--ground-exposure-s",
        type=float,
        default=1.0,
        help="Model integration width for the ground controls only, default 1 s approximates instantaneous.",
    )
    args = parser.parse_args()
    if not 0 < args.ground_exposure_s <= 600:
        parser.error("Use a ground integration width between 0 and 600 s.")
    if args.sap and args.group == "microlensing":
        parser.error("--sap requires Kepler data.")
    if args.first_days is not None and (
        not 0 < args.first_days <= 34 or args.group == "microlensing"
    ):
        parser.error(
            "--first-days requires Kepler data and a window greater than 0 and at most 34 days."
        )
    code = source_hashes(args.group)
    used = {}

    def fetch(name):
        path = archive_file(args.cache, name, args.download)
        used[name] = SHA256[name]
        return path

    kepler_rows = []
    lens_rows = []
    if args.group != "microlensing":
        kepler_rows = [
            compare_kepler(
                kic, fetch, args.first_days, "SAP_FLUX" if args.sap else "PDCSAP_FLUX"
            )
            for kic in (*KOIS, ECLIPSING, QUIET)
        ]
    if args.group != "kepler":
        lens_rows = [
            compare_lens(event, fetch, args.ground_exposure_s, args.deep)
            for event in LENS_PRODUCTS
        ]
    packages = {}
    for name in ("numpy", "scipy", "astropy", "batman-package", "VBMicrolensing"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    ref = [
        koi
        for row in kepler_rows
        for koi in row["reference"].values()
        if koi["in_period_range"]
    ]
    recovered = [koi for koi in ref if koi["periodic_rank"] is not None]
    failures = list(regression_failures(kepler_rows, lens_rows))
    if source_hashes(args.group) != code:
        failures.append(
            "Source files changed during the run. Repeat for a consistent result."
        )
    report = {
        "protocol": "published-controls-v1",
        "scope": "Selected published non-Roman systems. Regression examples only. No population inference.",
        "python": platform.python_version(),
        "packages": packages,
        "code_sha256": code,
        "input_sha256": used,
        "kepler_first_days": args.first_days,
        "regression_failures": failures,
        "summary": {
            "in_range_planets": len(ref),
            "periodic_matches": len(recovered),
            "matches_with_q2_snr_at_least_5": sum(
                (r.get("holdout_snr") or 0) >= 5 for r in recovered
            ),
            "kepler_stars": len(kepler_rows),
            "kepler_lens_triggers": sum(len(r["lens_triggers"]) for r in kepler_rows),
            "lens_events": len(lens_rows),
            "lens_triggers": sum(r["trigger"]["kind"] is not None for r in lens_rows),
        },
        "kepler": kepler_rows,
        "microlensing": lens_rows,
    }
    print(json.dumps(json_safe(report), allow_nan=False, indent=2))
    if args.check and failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
