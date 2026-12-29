"""Shared-exposure comparisons on synthetic catalog and pixel extractions."""

from dataclasses import replace
import json

import numpy as np
import pytest

from app.roman.models import LightCurve, Source
from app.roman.paired_photometry import compare_photometry

T0 = 2461350.0
SOURCE = Source("0000300123456789", 268.3, -29.4, {"detector": 6})
DIP = {
    "kind": "single_dip",
    "epoch": T0,
    "duration_hours": 2.0,
    "time_system": "BJD_TDB",
    "source_id": SOURCE.source_id,
    "band": "F146",
}


def _curve(hours, values, *, image=False, sigma=0.001, mask=None, extra=None):
    counts = 2300.0 if image else 105000.0
    n = len(hours)
    return LightCurve(
        SOURCE,
        T0 + np.array(hours) / 24,
        np.asarray(values) * counts,
        np.full(n, sigma * counts),
        np.repeat("F146", n),
        np.full(n, 60.0),
        np.zeros(n, np.uint32) if mask is None else mask,
        "BJD_TDB",
        metadata={"flux_unit": "DN/s" if image else "nJy", "hidden": "do-not-export"},
        exposure_id=np.array([f"obs-{i:05}" for i in range(n)]),
        extras=extra or {},
    )


def _dip(image_depth=0.025, image_err=0.001):
    hours = np.arange(-39, 40) / 5 + 0.01
    inside = abs(hours) < 1.0
    before = 1 + 0.0005 * hours
    catalog = _curve(hours, before - 0.025 * inside)
    image = _curve(hours, before - image_depth * inside, image=True, sigma=image_err)
    return catalog, image, inside


def _compare(catalog, image, signal=DIP):
    result = compare_photometry(catalog, image, signal)
    dumped = json.dumps(result, allow_nan=False)
    assert "do-not-export" not in dumped
    assert len(dumped) < 10000
    assert not result["provenance"]["independent_confirmation"]
    return result


def test_distinct_linear_flux_scales_and_common_times_preserve_depth():
    a, b, inside = _dip()
    result = _compare(a, b)
    assert result["status"] == "consistent"
    assert result["shared_count"] == result["paired_count"] == len(inside)
    assert result["in_count"] == inside.sum() and result["baseline_count"] > 10
    assert result["catalog_depth"] == pytest.approx(0.025)
    assert result["image_depth"] == pytest.approx(0.025)
    assert result["metrics"]["pearson_r"] == pytest.approx(1.0)
    assert result["metrics"]["normalized_rms_difference"] < 1e-12
    assert result["metrics"]["catalog_min_leave_one_out_snr"] > 3
    assert len(result["provenance"]["paired_ids_sha256"]) == 64
    assert len(result["provenance"]["example_exposure_ids"]) <= 4
    assert any("units differ" in text for text in result["flags"])


def test_difference_measurements_require_their_reference():
    a, b, _ = _dip()
    raw = b.flux - 2300
    diff = replace(b, flux_kind="difference", flux=raw)
    assert _compare(a, diff)["status"] == "incompatible"
    result = _compare(a, replace(diff, reference_flux=np.full(len(raw), 2300.0)))
    assert result["status"] == "consistent"


def test_weak_or_absent_image_depth_is_only_discrepant_with_enough_precision():
    a, b, _ = _dip(image_depth=0.0)
    result = _compare(a, b)
    assert result["status"] == "discrepant"
    assert result["metrics"]["depth_difference_over_error_sum"] > 3
    assert abs(result["image_snr"]) < 0.01
    assert _compare(a, replace(b, error=b.error * 80))["status"] == "inconclusive"


@pytest.mark.parametrize(
    "problem",
    [
        "separation",
        "id",
        "wrong_signal",
        "wrong_signal_time",
        "wrong_clock",
        "magnitude",
        "no_position",
        "no_exposure_ids",
        "duplicate",
        "disjoint",
        "detector",
        "band",
        "integration",
        "wrong_midpoint",
        "wrong_utc",
        "invalid_epoch",
        "missing_period",
        "same_reduction",
    ],
)
def test_incompatible_associations_and_timing(problem):
    a, b, _ = _dip()
    s = DIP.copy()
    if problem == "separation":
        b = replace(b, source=replace(SOURCE, ra_deg=SOURCE.ra_deg + 0.1 / 3600))
    elif problem == "id":
        b = replace(b, source=replace(SOURCE, source_id="another"))
    elif problem == "wrong_signal":
        s["source_id"] = "other"
    elif problem == "wrong_signal_time":
        s["time_system"] = "MJD_UTC"
    elif problem == "wrong_clock":
        b = replace(b, time_system="JD_TDB")
    elif problem == "magnitude":
        b = replace(b, metadata={"flux_unit": "ABmag"})
    elif problem == "no_position":
        b = replace(b, source=Source(SOURCE.source_id))
    elif problem == "no_exposure_ids":
        b = replace(b, exposure_id=None)
    elif problem == "duplicate":
        ids = b.exposure_id.copy()
        ids[1] = ids[0]
        b = replace(b, exposure_id=ids)
    elif problem == "disjoint":
        b = replace(b, exposure_id=np.char.add("elsewhere-", b.exposure_id))
    elif problem == "detector":
        b = replace(b, extras={"detector": np.full(len(b.time), 5)})
    elif problem == "band":
        b = replace(b, band=np.repeat("F184", len(b.time)))
    elif problem == "integration":
        b = replace(b, exposure_s=2 * b.exposure_s)
    elif problem == "wrong_midpoint":
        b = replace(b, time=b.time + 1 / 86400)
    elif problem == "wrong_utc":
        a = replace(a, extras={"mjd_utc": a.time - 2400000.5})
        b = replace(b, extras={"mid_mjd_utc": b.time - 2400000.5 + 5 / 86400})
    elif problem == "invalid_epoch":
        s["epoch"] = np.nan
    elif problem == "missing_period":
        s["kind"] = "transit"
    elif problem == "same_reduction":
        b = a
    result = _compare(a, b, s)
    assert result["status"] == "incompatible" and result["reason"]
    assert result["image_depth"] is None and result["catalog_depth"] is None


def test_ra_wrap_and_time_rounding_are_not_false_mismatches():
    a, b, _ = _dip()
    a = replace(a, source=replace(SOURCE, ra_deg=0.000001))
    b = replace(
        b, source=replace(SOURCE, ra_deg=359.999999), time=b.time + 0.01 / 86400
    )
    result = _compare(a, b)
    assert result["status"] == "consistent"
    assert result["metrics"]["separation_arcsec"] < 0.01
    assert result["metrics"]["max_time_delta_s"] == pytest.approx(0.01, abs=0.0001)


def test_only_simultaneously_valid_exposures_contribute():
    a, b, inside = _dip()
    n = len(inside)
    a.quality[:5] = 1
    b.quality[-7:] = 16
    b = b.subset(np.arange(3, n))
    result = _compare(a, b)
    assert result["status"] == "consistent"
    assert result["shared_count"] == n - 3 and result["paired_count"] == n - 12
    assert result["metrics"]["catalog_only_count"] == 3
    all_bad = replace(a, quality=np.ones(n, dtype=np.uint32))
    assert _compare(all_bad, b)["status"] == "inconclusive"


def test_unsupported_events_do_not_acquire_a_depth_through_a_gap():
    a, b, inside = _dip()
    event_gap = replace(b, quality=inside.astype(np.uint32))
    result = _compare(a, event_gap)
    assert result["status"] == "inconclusive" and result["in_count"] == 0
    assert result["catalog_depth"] is None
    covering = replace(b, quality=(~inside).astype(np.uint32))
    result = _compare(a, covering)
    assert result["baseline_count"] == 0 and result["image_depth"] is None
    one_side = replace(b, quality=(b.time < T0 - 0.05).astype(np.uint32))
    result = _compare(a, one_side)
    assert result["status"] == "inconclusive" and result["image_depth"] is None


def test_one_exposure_cannot_establish_an_event_or_correlation():
    a, b, inside = _dip()
    a.flux[:] = 105000
    b.flux[:] = 2300
    k = np.flatnonzero(inside)[3]
    a.flux[k] *= 0.88
    b.flux[k] *= 0.88
    result = _compare(a, b)
    assert result["status"] == "inconclusive"
    assert result["metrics"]["correlation_single_point_sensitive"]
    assert result["metrics"]["most_influential_exposure"] == a.exposure_id[k]
    assert result["metrics"]["catalog_min_leave_one_out_snr"] < 1


def test_blend_and_position_diagnostics_constrain_attribution():
    a, b, inside = _dip()
    a = replace(a, extras={"nn_arcsec": np.full(len(inside), 0.19)})
    b = replace(
        b,
        extras={
            "nearest_px": np.full(len(inside), 1.5),
            "blend_fraction": np.full(len(inside), 0.4),
            "core_dq": 4 * inside,
        },
    )
    result = _compare(a, b)
    assert result["status"] == "inconclusive"
    assert any("blended" in flag for flag in result["flags"])
    assert result["metrics"]["image_flagged_cores"] == inside.sum()
    a = replace(
        a, extras={"x_px": np.zeros(len(inside)), "y_px": np.zeros(len(inside))}
    )
    b = replace(b, extras={"x_px": np.ones(len(inside)), "y_px": np.ones(len(inside))})
    assert _compare(a, b)["status"] == "inconclusive"


def test_periodic_signal_requires_repeated_controlled_windows():
    hours = np.tile(np.arange(-25, 26) / 4 + 0.04, 3)
    t = hours + np.repeat([0, 24, 72], 51)
    f = 1 - 0.013 * (abs(hours) < 1)
    a, b = _curve(t, f), _curve(t, f, image=True)
    s = {**DIP, "kind": "transit", "period_days": 1.0}
    result = _compare(a, b, s)
    assert result["status"] == "consistent"
    assert result["metrics"]["supported_events"] == 3
    assert result["image_depth"] == pytest.approx(0.013)
    result = _compare(a, b.subset(t < 10), s)
    assert (
        result["status"] == "inconclusive"
        and result["metrics"]["supported_events"] == 1
    )


def test_frozen_lens_geometry_and_partial_peak():
    hours = np.arange(-120, 121) / 10
    u = np.hypot(0.5, hours / 1.0)
    magnification = (u * u + 2) / (u * np.sqrt(u * u + 4))
    f = 1 + 0.3 * (magnification - 1)
    a, b = _curve(hours, f), _curve(hours, f, image=True)
    s = {
        **DIP,
        "kind": "microlensing",
        "u0": 0.5,
        "t_e_days": 1.0 / 24,
        "duration_hours": 1.2,
    }
    result = _compare(a, b, s)
    assert result["status"] == "consistent" and result["image_depth"] > 0.15
    assert result["metrics"]["lens_shape"]["image"]["snr"] > 5
    result = _compare(a, b.subset(abs(hours) < 0.55), s)
    assert result["status"] == "inconclusive"
    assert result["in_count"] == result["paired_count"]
    assert result["catalog_depth"] is None and result["image_depth"] is None
    assert result["metrics"]["lens_shape"]["normalization"] == "sampled_range"


def test_unphysical_lens_geometry_does_not_gain_support_from_two_reductions():
    from app.roman.lens_physics import single_excess

    hours = np.arange(-100, 101) / 5
    epoch = 1 / 24
    shape = single_excess(hours / 24, 60 / 86400, 8, epoch)
    flux = 1 + 0.35 * shape / shape.max()
    a, b = _curve(hours, flux), _curve(hours, flux, image=True)
    signal = {
        **DIP,
        "kind": "short_lens",
        "duration_hours": 10,
        "u0": 8.0,
        "t_e_days": epoch,
    }
    result = _compare(a, b, signal)
    assert result["status"] == "inconclusive"
    assert result["baseline_count"] == 0
    assert result["catalog_depth"] is None
    fit = result["metrics"]["lens_shape"]
    assert fit["geometry_tension"]
    assert fit["max_unblended_fractional_change"] < 0.001
    assert fit["catalog"]["fractional_change"] > 0.3
    assert fit["image"]["snr"] > 10
    assert any("unblended" in warning for warning in result["flags"])
    for key, value in (("rho", -1), ("t_e_days", 0), ("u0", float("nan"))):
        assert _compare(a, b, {**signal, key: value})["status"] == "incompatible"


def test_analytic_single_exposure_deletions_match_brute_force():
    from app.roman.paired_photometry import _contrast

    rng = np.random.default_rng(421)
    t = np.linspace(-2, 2, 25)
    design = np.column_stack([np.ones(len(t)), t, -(abs(t) < 0.6).astype(float)])
    errors = rng.uniform(0.001, 0.002, len(t))
    flux = design @ np.array([1, -0.001, 0.03]) + rng.normal(0, 0.0002, len(t))
    estimate = _contrast(flux, errors, design)
    for i in range(len(t)):
        keep = np.arange(len(t)) != i
        other = _contrast(flux[keep], errors[keep], design[keep])
        assert estimate.deleted[i] == pytest.approx(other.depth, abs=1e-12)
        assert estimate.deleted_error[i] == pytest.approx(other.error, abs=1e-12)


def test_multifilter_comparison_requires_a_frozen_filter_and_ignores_other_bands():
    a, b, inside = _dip()
    other = np.arange(len(inside)) % 2 == 1
    a.band[other] = b.band[other] = "F184"
    b.flux[other] *= 0.1
    result = _compare(a, b)
    assert result["status"] == "consistent"
    assert result["paired_count"] == np.count_nonzero(~other)
    assert result["image_depth"] == pytest.approx(0.025)
    assert _compare(a, b, {**DIP, "band": None})["status"] == "incompatible"


def test_serialized_columns_and_missing_pair_identity():
    a, b, _ = _dip()
    n = len(a.time)
    flags = np.repeat("0", n)
    result = _compare(a, replace(b, extras={"core_dq": flags}))
    assert result["metrics"]["image_flagged_cores"] == 0
    assert result["provenance"]["same_photons"] is True
    result = _compare(
        a, replace(b, extras={"x_px": flags, "nearest_px": np.repeat("unknown", n)})
    )
    assert result["status"] == "incompatible"
    result = _compare(a, replace(b, exposure_id=None))
    assert result["provenance"]["same_photons"] is None


def test_proper_motion_must_agree_at_observation_epoch():
    a, b, _ = _dip()
    year = 2000 + (T0 - 2451545) / 365.25
    meta = {"pmra_masyr": 0, "pmdec_masyr": 500, "ref_epoch": year - 10}
    a = replace(a, source=replace(SOURCE, metadata=meta))
    assert _compare(a, b)["status"] == "incompatible"
    moved = replace(SOURCE, dec_deg=SOURCE.dec_deg + 5 / 3600)
    assert _compare(a, replace(b, source=moved))["status"] == "consistent"


def test_exposure_averaging_accounts_for_partially_covered_dips():
    # A 20-minute integration centered 55 minutes from the event center
    # contains 15 minutes inside a two-hour box.
    minutes = np.array(
        [-390, -300, -210, -160, -55, -25, 0, 25, 55, 160, 210, 300, 390]
    )
    occupancy = np.clip((70 - abs(minutes)) / 20, 0.0, 1.0)
    flux = 1 - 0.04 * occupancy
    a, b = (_curve(minutes / 60, flux, image=flag) for flag in (False, True))
    integration = np.full(len(minutes), 1200.0)
    result = _compare(
        replace(a, exposure_s=integration), replace(b, exposure_s=integration)
    )
    assert result["status"] == "consistent"
    assert result["in_count"] == 5 and result["baseline_count"] == 8
    assert result["catalog_depth"] == pytest.approx(0.04, abs=1e-8)


def test_absolute_mjd_dates_work_without_implicit_epoch_conversion():
    a, b, _ = _dip()
    a, b = (
        replace(curve, time_system="MJD_UTC", time=curve.time - 2400000.5)
        for curve in (a, b)
    )
    signal = {**DIP, "time_system": "MJD_UTC"}
    assert _compare(a, b, signal)["status"] == "incompatible"
    signal["epoch"] -= 2400000.5
    assert _compare(a, b, signal)["status"] == "consistent"
