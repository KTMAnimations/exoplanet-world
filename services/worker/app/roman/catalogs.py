"""Roman candidate cross-identification. A catalog miss cannot establish priority."""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import erfa

from . import catalog_ogle
from .catalog_snapshots import load_snapshot, local_evidence, local_snapshot
from .catalog_sources import GAIA_TABLES, REFERENCES, build_query, number, resolve
from .models import Source, json_safe

__all__ = ["check_catalogs", "load_snapshot"]

_HOST_RADIUS = 0.3
_REPORT_RADIUS = 1.0
_FIELD_RADIUS = 5.0
_CROSS_ID_RADIUS = 0.08
_LENS = {"microlensing", "short_lens"}
_ALIASES = ((1, 1), (2, 1), (1, 2), (3, 1), (1, 3), (4, 1), (1, 4), (3, 2), (2, 3))
_METHOD = {
    "version": 1,
    "host_radius_arcsec": _HOST_RADIUS,
    "report_radius_arcsec": _REPORT_RADIUS,
    "field_radius_arcsec": _FIELD_RADIUS,
    "gaia_virac_association_arcsec": _CROSS_ID_RADIUS,
    "period_ratios": [f"{n}/{d}" for n, d in _ALIASES],
    "period_fraction_floor": 0.0005,
    "period_fraction_cap": 0.005,
    "timing_sigma": 3.0,
    "phase_cap": 0.1,
}


def _time(row: dict) -> tuple[str | None, float | None]:
    system, epoch = row.get("time_system"), number(row.get("epoch"))
    if epoch is None or not system:
        return None, None
    if system.startswith("MJD_"):
        return system[1:], epoch + 2400000.5
    if system == "BJD_TCB":
        a, b = erfa.tcbtdb(epoch, 0.0)
        return "BJD_TDB", float(a + b)
    return system, epoch


def _position(row: dict, year: float | None) -> tuple[float, float, str]:
    """Tangent-vector propagation of mu_alpha*cos(delta) and mu_delta on the unit sphere."""
    ra, dec = float(row["ra_deg"]), float(row["dec_deg"])
    ref = number(row.get("ref_epoch"))
    pmra, pmdec = number(row.get("pmra_masyr")), number(row.get("pmdec_masyr"))
    if year is None or ref is None:
        return ra, dec, "epoch_unspecified"
    if ref == year:
        return ra, dec, "at_epoch"
    if pmra is None or pmdec is None:
        return ra, dec, "motion_unknown"
    a, d = math.radians(ra), math.radians(dec)
    scale = math.radians((year - ref) / 3600000)
    east, north = pmra * scale, pmdec * scale
    parallel = math.cos(d) - north * math.sin(d)
    x = parallel * math.cos(a) - east * math.sin(a)
    y = parallel * math.sin(a) + east * math.cos(a)
    z = math.sin(d) + north * math.cos(d)
    return (
        math.degrees(math.atan2(y, x)) % 360,
        math.degrees(math.atan2(z, math.hypot(x, y))),
        "propagated",
    )


def _locate(row: dict, target: tuple, year: float | None) -> dict:
    ra, dec, motion = _position(row, year)
    r1, d1, r2, d2 = map(math.radians, (ra, dec, *target[:2]))
    # ERFA uses atan2 of the cross product and dot product, also stable for tiny angles.
    separation = math.degrees(erfa.seps(r1, d1, r2, d2)) * 3600
    result = dict(
        row,
        at_ra_deg=ra,
        at_dec_deg=dec,
        position_method=motion,
        separation_arcsec=separation,
    )
    if motion == "propagated" and all(
        row.get(k) is not None
        for k in ("ra_error", "dec_error", "pmra_error", "pmdec_error")
    ):
        # Sum standard errors per axis to bound even unknown coordinate/PM correlation.
        elapsed = abs(year - row["ref_epoch"])
        result["astrometric_error_bound_arcsec"] = (
            math.hypot(
                row["ra_error"] + elapsed * row["pmra_error"],
                row["dec_error"] + elapsed * row["pmdec_error"],
            )
            / 1000
        )
    return result


def _observation_year(signal: dict, supplied: float | None) -> float | None:
    if supplied is not None:
        if not 1800 <= supplied <= 2200:
            raise ValueError("Expected a Julian observation year")
        return float(supplied)
    _, epoch = _time(signal)
    if epoch is None:
        return None
    year = 2000 + (epoch - 2451545.0) / 365.25
    return year if 1800 <= year <= 2200 else None


def _timing_checks(signal, row, reference, period, rate, width):
    """Inspect independently timed events, excluding model centers and unmeasured windows."""
    measured = 0
    discrepant = []
    worst = 0
    for event in signal.get("events") or []:
        timing = event.get("timing") or {}
        if timing.get("status") != "measured" or timing.get("epoch") is None:
            continue
        _, observed = _time(
            dict(time_system=signal["time_system"], epoch=timing["epoch"])
        )
        dt = observed - reference
        cycle = round(dt / period)
        residual = abs(math.remainder(dt, period))
        measured += 1
        worst = max(worst, residual)
        error = max(
            timing.get("err_minus_minutes") or 0, timing.get("err_plus_minutes") or 0
        )
        predicted_error = math.hypot(
            error / 1440,
            (row.get("epoch_err_days") or 0) * rate,
            cycle * (row.get("period_err_days") or 0) * rate,
        )
        if residual > max(2 / 1440, 0.25 * width, 3 * predicted_error):
            discrepant.append(event.get("cycle"))
    return dict(
        measured_epochs=measured,
        discrepant_cycles=discrepant,
        maximum_residual_days=worst if measured else None,
    )


def _compare(signal: dict, row: dict) -> tuple[str, dict]:
    """Compare one independent report. Keep numeric evidence even for contradictory periods."""
    sc, t = _time(signal)
    rc, t0 = _time(row)
    rate = 1 - erfa.ELB if row.get("time_system") == "BJD_TCB" else 1.0
    comparable = sc is not None and sc == rc and sc in {"BJD_TDB", "JD_UTC", "JD_TDB"}
    metrics = {"comparable_times": comparable}
    lens = signal["kind"] in _LENS
    reported_lens = (
        row["classification"] in ("microlensing", "microlensing_anomaly")
        or row.get("method") == "Microlensing"
    )
    if lens and row["classification"] in (
        "variable",
        "eclipsing_binary",
        "false_positive",
    ):
        return "variable_alternative", metrics
    if lens != reported_lens:
        return "different_phenomenon", metrics
    timing = signal
    if lens and row["classification"] == "microlensing_anomaly":
        anomalies = [
            e for e in signal.get("anomalies") or [] if e.get("epoch") is not None
        ]
        if not anomalies or not comparable:
            return "anomaly_unresolved", metrics
        epochs = [
            (_time(dict(time_system=signal["time_system"], epoch=e["epoch"]))[1], e)
            for e in anomalies
        ]
        t, timing = min(epochs, key=lambda pair: abs(pair[0] - t0))
        metrics.update(anomaly_epoch=timing["epoch"])
    timing_error = math.hypot(
        timing.get("epoch_err_days") or 0, (row.get("epoch_err_days") or 0) * rate
    )
    width = (timing.get("duration_hours") or row.get("duration_hours") or 0) / 24
    if lens:
        if not comparable:
            return "position_only", metrics
        residual = abs(t - t0)
        tolerance = max(10 / 1440, 3 * timing_error, min(0.5, width * 0.05))
        metrics.update(epoch_residual_days=residual, epoch_tolerance_days=tolerance)
        if residual > tolerance:
            return "different_event", metrics
        if row["classification"] == "microlensing_anomaly" or tolerance > 0.5:
            return "possible_event", metrics
        return "same_event", metrics

    p, q = number(signal.get("period_days")), (row.get("period_days") or 0) * rate
    if not q or q < 0:
        return "position_only", metrics
    numerator, denominator = 1, 1
    if p:
        numerator, denominator = min(
            _ALIASES, key=lambda f: abs(math.log(p / q * f[1] / f[0]))
        )
        ratio = numerator / denominator
        residual = abs(p - q * ratio) / (q * ratio)
        fraction_error = math.hypot(
            (signal.get("period_err_days") or 0) / p,
            (row.get("period_err_days") or 0) * rate / q,
        )
        limit = min(
            _METHOD["period_fraction_cap"],
            max(_METHOD["period_fraction_floor"], 3 * fraction_error),
        )
        metrics.update(
            period_ratio=f"{numerator}/{denominator}",
            period_residual_fraction=residual,
            period_tolerance_fraction=limit,
            period_uncertainty_fraction=fraction_error,
        )
        if residual > limit:
            return "different_period", metrics
    if not comparable:
        return "period_only" if p else "position_only", metrics
    # For a P_obs/P_cat = n/d alias the two grids can coincide every n catalog
    # cycles if the epochs agree modulo P_cat/d. This is a lead, never confirmation.
    step = q / denominator
    elapsed = t - t0
    cycles = round(elapsed / step) / denominator
    residual = abs(math.remainder(elapsed, step))
    projected = math.hypot(
        timing_error, cycles * (row.get("period_err_days") or 0) * rate
    )
    tolerance = max(2 / 1440, 0.25 * width, 3 * projected)
    cap = step * _METHOD["phase_cap"]
    metrics.update(
        catalog_cycles=cycles,
        epoch_residual_days=residual,
        projected_sigma_days=projected,
        epoch_tolerance_days=min(tolerance, cap),
        epoch_window_excessive=tolerance > cap,
    )
    if tolerance > cap:
        return "phase_unconstrained", metrics
    if residual > tolerance:
        return "different_phase", metrics
    if not p:
        return "single_epoch", metrics
    if (numerator, denominator) != (1, 1):
        return "harmonic", metrics
    if 3 * fraction_error > _METHOD["period_fraction_cap"]:
        return "period_uncertain", metrics
    if cycles and row.get("period_err_days") is None:
        return "unquantified_drift", metrics
    metrics["event_timing"] = _timing_checks(signal, row, t0, q, rate, width)
    if metrics["event_timing"]["discrepant_cycles"]:
        return "event_timing_conflict", metrics
    if fraction_error and metrics["period_residual_fraction"] > 5 * fraction_error:
        return "period_tension", metrics
    return "same_ephemeris", metrics


def _assess(signal: dict, row: dict, host: dict, target_motion: str) -> dict:
    relation, metrics = _compare(signal, row)
    sep = row["separation_arcsec"]
    quality = "context"
    if relation in ("same_event", "same_ephemeris"):
        quality = "possible"
        if (
            sep <= _HOST_RADIUS
            and host["status"] != "ambiguous"
            and not row.get("controversial")
            and target_motion != "motion_unknown"
            and row["check_status"] == "ok"
            and row["position_method"] != "motion_unknown"
            and not host.get("astrometry_uncertain")
            and not row.get("linked_position_uncertain")
        ):
            quality = "strong"
    elif relation in (
        "period_only",
        "period_uncertain",
        "period_tension",
        "event_timing_conflict",
        "harmonic",
        "phase_unconstrained",
        "single_epoch",
        "possible_event",
        "unquantified_drift",
    ):
        quality = "possible"
    elif sep <= _REPORT_RADIUS and relation in (
        "position_only",
        "anomaly_unresolved",
        "different_phase",
        "variable_alternative",
    ):
        quality = "possible"
    # A different phase at a distant epoch can reflect timing errors or TTVs.
    return dict(
        row,
        relation=relation,
        evidence=quality,
        comparison=metrics,
        epoch=row.get("epoch"),
        period_days=row.get("period_days"),
        time_system=row.get("time_system"),
    )


def _near_vvv(position: tuple) -> bool:
    """Approximate original VVV footprint with a one-degree edge allowance."""
    longitude, latitude = erfa.icrs2g(*map(math.radians, position[:2]))
    lon, lat = math.remainder(math.degrees(longitude), 360), math.degrees(latitude)
    return (abs(lon) <= 11 and -11 <= lat <= 6) or (-66 <= lon <= -9 and abs(lat) <= 3)


def _associate_infrared(stars: list[dict]) -> list[dict]:
    """Count a unique Gaia/VIRAC2 pair once, with both measurements preserved."""
    gaia = [s for s in stars if s["catalog"] in ("Gaia DR3", "Gaia DR4")]
    infrared = [s for s in stars if s["catalog"] == "ESO VIRAC2"]
    links = {}
    for optical in gaia:
        for ir in infrared:
            if (
                abs(optical["separation_arcsec"] - ir["separation_arcsec"])
                > _CROSS_ID_RADIUS
            ):
                continue
            angles = [
                math.radians(s[k])
                for s in (optical, ir)
                for k in ("at_ra_deg", "at_dec_deg")
            ]
            sep = math.degrees(erfa.seps(*angles)) * 3600
            if sep <= _CROSS_ID_RADIUS:
                links.setdefault(optical["name"], []).append((ir, sep))
                links.setdefault(ir["name"], []).append((optical, sep))
    joined = set()
    for optical in gaia:
        options = links.get(optical["name"], [])
        if len(options) != 1:
            continue
        ir, sep = options[0]
        if len(links[ir["name"]]) != 1:
            continue
        if any(
            s["position_method"] != "propagated" or s["check_status"] != "ok"
            for s in (optical, ir)
        ):
            continue
        if any(
            abs(optical[axis + "_masyr"] - ir[axis + "_masyr"])
            > max(
                3,
                5
                * math.hypot(
                    optical.get(axis + "_error", 0), ir.get(axis + "_error", 0)
                ),
            )
            for axis in ("pmra", "pmdec")
        ):
            continue
        optical["virac2_counterpart"] = dict(ir, crossmatch_separation_arcsec=sep)
        joined.add(ir["name"])
    return [s for s in stars if s["catalog"] != "ESO VIRAC2" or s["name"] not in joined]


def _field(
    source: Source, signal: dict, stars: list, flags: list[str]
) -> tuple[dict, list]:
    stars = _associate_infrared(stars)
    stars.sort(key=lambda row: row["separation_arcsec"])
    close = [row for row in stars if row["separation_arcsec"] <= _HOST_RADIUS]
    host = {"status": "unresolved", "candidate_count": len(close)}
    if len(close) == 1:
        star = close[0]
        host.update(status="candidate", **star)
        if (star.get("ruwe") or 0) > 1.4:
            flags.append(
                "Elevated host RUWE. Review the astrometry and possible multiplicity."
            )
        if star.get("suspected_sb2"):
            flags.append(
                "Gaia detected double spectral lines. Review possible binarity."
            )
        if (star.get("multi_peak_percent") or 0) >= 10:
            flags.append("Multiple peaks in Gaia images suggest a possible blend.")
        if star.get("variable_flag") in ("VARIABLE", "POSSIBLE") or star.get(
            "variable_class"
        ):
            flags.append("Check the host's reported variability against the signal.")
        if star["position_method"] == "motion_unknown":
            flags.append("The candidate host lacks a complete proper motion.")
        if 3 * star.get("astrometric_error_bound_arcsec", 0) >= _HOST_RADIUS:
            flags.append(
                "The propagated positional uncertainty is large compared with the host radius."
            )
        host["astrometry_uncertain"] = (
            star["position_method"] == "motion_unknown"
            or 3 * star.get("astrometric_error_bound_arcsec", 0) >= _HOST_RADIUS
        )
    elif len(close) > 1:
        host["status"] = "ambiguous"
        flags.append(
            "Several catalog sources are within the host radius. Inspect difference images."
        )
    else:
        flags.append("No unique catalog host was resolved.")
    if (
        source.metadata.get("radius_solar")
        and signal["kind"] not in _LENS
        and signal.get("depth")
    ):
        # A geometric scale for inspection, ignoring dilution, limb darkening and impact parameter.
        radius = number(source.metadata["radius_solar"])
        if radius is not None and radius > 0 and 0 < signal["depth"] <= 1:
            host["assumed_radius_solar"] = radius
            host["opaque_radius_rjup_if_unblended"] = (
                radius * (695700 / 71492) * math.sqrt(signal["depth"])
            )
            if host["opaque_radius_rjup_if_unblended"] > 2:
                flags.append(
                    "The undiluted depth implies a large occulting radius. Check the host radius and binarity."
                )
    neighbors = []
    target_mag = number(source.metadata.get("f146_mag"))
    for star in stars:
        if len(close) == 1 and star is close[0]:
            continue
        item = dict(star, max_blend_depth=None, could_mimic=None)
        if (
            target_mag is not None
            and star.get("f146_mag") is not None
            and signal.get("band") == "F146"
            and signal.get("depth")
            and signal["kind"] not in _LENS
        ):
            delta = max(-100.0, min(100.0, star["f146_mag"] - target_mag))
            maximum = 1 / (1 + 10 ** (0.4 * delta))
            item.update(
                max_blend_depth=maximum,
                could_mimic=maximum
                >= signal["depth"] - 3 * (signal.get("depth_err") or 0),
            )
        neighbors.append(item)
    if neighbors:
        flags.append(
            "Check nearby stars in the Roman aperture. Other bands do not determine F146 dilution."
        )
    if any(star["could_mimic"] for star in neighbors):
        flags.append(
            "At least one fully blended F146 neighbor could reproduce the measured dip."
        )
    if any(
        star.get("variable_flag") == "VARIABLE" or star.get("variable_class")
        for star in neighbors
    ):
        flags.append("Reported nearby variability could contaminate the light curve.")
    return host, neighbors


def _public(
    catalogs: list[str],
    position: dict,
    target: tuple,
    cache_dir,
    online,
    provided,
    now,
    timeout_s,
    refresh,
    use_ogle,
):
    def request(query):
        return resolve(
            query,
            cache_dir=cache_dir,
            online=online,
            replay=provided.get(query.catalog),
            now=now,
            timeout_s=timeout_s,
            refresh=refresh,
        )

    def lookup(name):
        center = target
        if name.startswith("Gaia "):
            center = _position(position, 2017.5 if name == "Gaia DR4" else 2016.0)
        if name == "ESO VIRAC2":
            center = _position(position, 2014.0)
        return request(build_query(name, *center[:2]))

    def ogle():
        if not use_ogle:
            return []
        index = request(catalog_ogle.field_query(*target[:2]))
        entries = index[0]["rows"] if index[0] else []
        query = catalog_ogle.period_query(entries, *target[:2])
        if query is None and catalog_ogle.PARAMETERS in provided:
            raise ValueError("OGLE parameters require their matching position snapshot")
        return [index, request(query)] if query else [index]

    if online:
        # Keep at most one in-flight query per archive.
        with ThreadPoolExecutor(max_workers=3) as executor:
            pending = executor.submit(lookup, "Gaia DR4")
            virac = executor.submit(lookup, "ESO VIRAC2") if _near_vvv(target) else None
            variables = executor.submit(ogle)
            main = [lookup(name) for name in catalogs]
            dr4 = pending.result()
            supplemental = ([virac.result()] if virac else []) + variables.result()
    else:
        main = [lookup(name) for name in catalogs]
        dr4 = lookup("Gaia DR4")
        supplemental = ([lookup("ESO VIRAC2")] if _near_vvv(target) else []) + ogle()
    # DR3 shares its VizieR endpoint with the OGLE queries.
    return (
        main + [dr4] + ([lookup("Gaia DR3")] if dr4[0] is None else []) + supplemental
    )


def check_catalogs(
    source: Source,
    signal: dict,
    *,
    cache_dir: Path | None = None,
    online: bool = False,
    snapshots: Sequence[dict] = (),
    observed_jyear: float | None = None,
    timeout_s: float = 12.0,
    refresh: bool = False,
    include_ogle: bool = True,
) -> dict:
    """Run only for shortlisted signals. Online mode discloses the target position.

    Matching describes correspondence with a report, including false positives.
    It cannot determine authorship, priority, physical association or validation.
    """
    if signal.get("kind") not in _LENS | {"transit", "single_dip"}:
        raise ValueError("Unsupported Roman signal kind")
    period = number(signal.get("period_days"))
    if period is not None and period <= 0:
        raise ValueError("A supplied signal period must be positive")
    if (
        any(type(option) is not bool for option in (online, refresh, include_ogle))
        or not 0 < timeout_s <= 60
    ):
        raise ValueError(
            "Expected boolean online and refresh, and timeout_s in (0, 60]"
        )
    now = datetime.now(timezone.utc)
    flags, checks, evidence = [], [], []
    result = dict(
        status="missing_coordinates",
        coverage="none",
        matches=[],
        neighbors=[],
        host={"status": "unresolved", "candidate_count": 0},
        flags=flags,
        checks=checks,
        snapshots=evidence,
        references=[],
        compared_signal=json_safe(
            {
                k: signal.get(k)
                for k in (
                    "kind",
                    "time_system",
                    "epoch",
                    "period_days",
                    "epoch_err_days",
                    "period_err_days",
                    "duration_hours",
                    "band",
                    "t_e_days",
                )
            }
        ),
        method=_METHOD,
        checked_at=now.isoformat(),
        scope="Configured cones and supplied snapshots only. Review independent literature and alerts.",
    )
    if source.ra_deg is None or source.dec_deg is None:
        flags.append("ICRS coordinates are required for catalog checks.")
        return json_safe(result)
    year = _observation_year(signal, observed_jyear)
    position = dict(source.metadata, ra_deg=source.ra_deg, dec_deg=source.dec_deg)
    target = _position(position, year)
    match_year = year
    if target[2] == "motion_unknown":
        # Newly measured WFI positions have a known reference exposure but
        # usually no proper motion. Compare exactly at that exposure's epoch.
        match_year = number(position["ref_epoch"])
        if abs(match_year - year) <= 1:
            target = (*target[:2], "at_reference_epoch")
        flags.append(
            "Catalog positions were compared at the target's coordinate epoch."
        )
    center = [target[0], target[1], match_year]
    result["target"] = dict(
        ra_deg=target[0],
        dec_deg=target[1],
        observed_jyear=year,
        comparison_jyear=match_year,
        position_method=target[2],
    )
    if year is None:
        flags.append(
            "Observation epoch unavailable. Catalog positions have not been propagated."
        )
    elif target[2] == "motion_unknown":
        flags.append(
            "Target motion is unknown between coordinate epoch and observation."
        )
    elif target[2] == "epoch_unspecified":
        flags.append(
            "Target coordinates are assumed to apply at the observation epoch."
        )

    lens = signal["kind"] in _LENS
    catalogs = ["NASA PS", "NASA TOI", "NASA ML" if lens else "NASA K2"]
    provided = {}
    for bundle in snapshots:
        if (
            not isinstance(bundle, dict)
            or "catalog" not in bundle
            or bundle["catalog"] in provided
        ):
            raise ValueError("Supply one snapshot per named catalog")
        provided[bundle["catalog"]] = bundle
    use_ogle = include_ogle and catalog_ogle.in_bulge(*target[:2])
    accepted = (
        catalogs
        + ["Gaia DR3", "Gaia DR4"]
        + (["ESO VIRAC2"] if _near_vvv(target) else [])
        + (list(catalog_ogle.PUBLIC) if use_ogle else [])
    )
    public = set(REFERENCES) | catalog_ogle.PUBLIC
    if set(provided).intersection(public).difference(accepted):
        raise ValueError("Snapshot belongs to a different search kind")
    reports, stars, gaia_by_name = [], [], {}
    for snapshot, check in _public(
        catalogs,
        position,
        target,
        cache_dir,
        online,
        provided,
        now,
        timeout_s,
        refresh,
        use_ogle,
    ):
        checks.append(check)
        if snapshot:
            evidence.append(snapshot)
    for name, bundle in provided.items():
        if name in public:
            continue
        local = local_snapshot(bundle)
        selected = [
            row
            for row in local["rows"]
            if _locate(row, target, match_year)["separation_arcsec"] <= _FIELD_RADIUS
        ]
        cutout, check = local_evidence(local, selected, center, now)
        checks.append(check)
        evidence.append(cutout)

    statuses = {check["catalog"]: check["status"] for check in checks}
    parameters = {
        r["name"]: r
        for snapshot in evidence
        if snapshot["catalog"] == catalog_ogle.PARAMETERS
        for r in snapshot["rows"]
    }
    for snapshot in evidence:
        name = snapshot["catalog"]
        if name == catalog_ogle.PARAMETERS:
            continue
        for entry in snapshot["rows"]:
            row = dict(
                _locate(entry, target, match_year),
                catalog=name,
                check_status=statuses[name],
            )
            if name == catalog_ogle.INDEX and row["name"] in parameters:
                row.update(parameters[row["name"]])
                row["parameter_status"] = statuses[catalog_ogle.PARAMETERS]
            if row["classification"] == "star":
                if name in ("Gaia DR3", "Gaia DR4"):
                    gaia_by_name[row["name"]] = row
                if row["separation_arcsec"] <= _FIELD_RADIUS:
                    stars.append(row)
            else:
                reports.append(row)
    host, neighbors = _field(source, signal, stars, flags)
    matches = []
    for row in reports:
        # Prefer a same-release Gaia identity to a position of unspecified epoch.
        linked = gaia_by_name.get(row.get("gaia_dr4_id")) or gaia_by_name.get(
            row.get("gaia_dr3_id")
        )
        if linked:
            row.update(
                raw_separation_arcsec=row["separation_arcsec"],
                position_method="gaia_identifier",
                position_source=linked["name"],
                at_ra_deg=linked["at_ra_deg"],
                at_dec_deg=linked["at_dec_deg"],
                separation_arcsec=linked["separation_arcsec"],
                linked_position_uncertain=linked["position_method"] == "motion_unknown"
                or linked["check_status"] != "ok"
                or 3 * linked.get("astrometric_error_bound_arcsec", 0) >= _HOST_RADIUS,
            )
        if row["separation_arcsec"] <= _FIELD_RADIUS:
            matches.append(_assess(signal, row, host, target[2]))
    strengths = {"strong": 0, "possible": 1, "context": 2}
    matches.sort(
        key=lambda row: (
            strengths[row["evidence"]],
            row["separation_arcsec"],
            row["name"],
        )
    )
    if any(
        row["classification"] in ("eclipsing_binary", "false_positive", "variable")
        for row in matches
    ):
        flags.append("Inspect nearby binary, variable or false-positive reports.")
    for row in matches:
        if (
            row["relation"] == "variable_alternative"
            and row["separation_arcsec"] <= _REPORT_RADIUS
        ):
            flags.append(
                f"{row['name']} is a possible variable-star explanation for the brightening."
            )
    if any(
        row["evidence"] != "context" and row["separation_arcsec"] > _HOST_RADIUS
        for row in matches
    ):
        flags.append(
            "A related report is offset from the target. Verify the variable source on the pixels."
        )
    if any(
        row["relation"]
        in (
            "period_only",
            "different_phase",
            "phase_unconstrained",
            "unquantified_drift",
            "event_timing_conflict",
            "period_tension",
        )
        for row in matches
    ):
        flags.append(
            "Check the published time system, phase drift and timing variations before identifying a repeat."
        )
    if lens:
        flags.append(
            "Check current survey alerts separately. A reported lens event can have an unreported anomaly."
        )
    if "Gaia DR3" in statuses and statuses["Gaia DR3"] == "ok":
        flags.append(
            "DR3 supplies fallback astrometry only. The Gaia DR4 event checks are unavailable."
        )
    if any(value in ("stale", "undated") for value in statuses.values()):
        flags.append(
            "Some catalog evidence is stale or undated. Refresh it before review."
        )
    if "refresh_failed" in statuses.values():
        flags.append(
            "A fresh catalog request failed. Earlier cached evidence is shown."
        )
    complete = (
        all(value == "ok" for value in statuses.values())
        and year is not None
        and target[2] != "motion_unknown"
    )
    coverage = "complete" if complete else "partial" if evidence else "none"
    if coverage != "complete":
        flags.append(
            "Catalog coverage is incomplete. Missing matches cannot rule out previous reports."
        )
    status = "no_match_in_checked_catalogs" if complete else "incomplete"
    if matches and matches[0]["evidence"] != "context":
        status = "matched" if matches[0]["evidence"] == "strong" else "possible_match"
    references = [
        REFERENCES[key] for key in statuses if key in REFERENCES
    ] + GAIA_TABLES
    if use_ogle:
        references.extend(catalog_ogle.REFERENCES)
    if "ESO VIRAC2" in statuses:
        references.extend(
            [
                "https://doi.org/10.18727/archive/68",
                "https://doi.org/10.1093/mnras/stae2797",
            ]
        )
    references.extend(
        [
            "https://exoplanetarchive.ipac.caltech.edu/docs/acknowledge.html",
            "https://www.cosmos.esa.int/web/gaia/credits",
            "https://scixplorer.org/",
            "https://exofop.ipac.caltech.edu/",
        ]
    )
    if lens:
        references.extend(
            [
                "https://ogle.astrouw.edu.pl/ogle4/ews/ews.html",
                "https://kmtnet.kasi.re.kr/ulens/",
            ]
        )
    result.update(
        status=status,
        coverage=coverage,
        host=host,
        neighbors=neighbors,
        matches=matches,
        references=references,
    )
    return json_safe(result)
