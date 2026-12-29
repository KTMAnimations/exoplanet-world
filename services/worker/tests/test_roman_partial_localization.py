"""Checks for conditional variability localization without an unlensed state."""

from dataclasses import replace
import json
import os
from pathlib import Path

import numpy as np
import pytest
from scipy.special import erf

from app.roman.lens_physics import fwhm_days
from app.roman.models import Source
from app.roman.partial_localization import localize_change
from app.roman.photometry import build_curves, localize
from app.roman.photometry_cache import (
    FramePhotometry,
    RADIUS,
    ROW_DTYPE,
    SIDE,
    STAMP_DTYPE,
    source_identity,
)

T0 = 2461350.0
U0 = 0.9
TE = 2.0 / 24
TARGET = Source("target", 256.8, -30.1)
NEIGHBOR = Source("neighbor", 256.8001, -30.10004)
SIGNAL = {
    "source_id": TARGET.source_id,
    "kind": "microlensing",
    "band": "F146",
    "time_system": "BJD_TDB",
    "epoch": T0,
    "stage": "partial",
    "u0": U0,
    "t_e_days": TE,
    "duration_hours": 24 * fwhm_days(TE, U0),
}


def _profile(x, y, width):
    def integral(d):
        return 0.5 * (
            erf((d + 0.5) / (width * np.sqrt(2)))
            - erf((d - 0.5) / (width * np.sqrt(2)))
        )

    yy, xx = np.indices((SIDE, SIDE)) - RADIUS
    return integral(xx - x) * integral(yy - y)


def _series(mode="on_target", *, seed=402):
    """Simulate independent pixel-integrated stars in dithered detector stamps."""
    rng = np.random.default_rng(seed)
    sources = [TARGET, NEIGHBOR] + [
        Source(f"control-{i}", 250 + i / 100, -30.0) for i in range(8)
    ]
    frames = []
    for i, hours in enumerate(np.linspace(-0.7, 2.7, 18)):
        width = rng.uniform(0.61, 0.8)
        dx, dy = rng.uniform(-0.42, 0.42, size=2)
        psf = _profile(dx, dy, width)
        neighbor = _profile(dx + 2.55, dy - 1.1, width)
        u = np.hypot(U0, hours / (TE * 24))
        increase = 4000 * ((u * u + 2) / (u * np.sqrt(u * u + 4)) - 1)
        target_flux = 4700.0 + (increase if mode == "on_target" else 0.0)
        if mode == "outlier" and i == 3:
            target_flux += 10000
        neighbor_flux = 2900.0 + (increase if mode == "off_target" else 0.0)
        sky = 120.0
        scale = 1 + 0.04 * np.sin(i)
        rows = np.zeros(len(sources), ROW_DTYPE)
        rows["identity"] = [source_identity(source) for source in sources]
        rows["x"] = 34.0 + dx + np.arange(len(sources)) * 14
        rows["y"] = 55.0 + dy
        rows["x"][1] = rows["x"][0] + 2.55
        rows["y"][1] = rows["y"][0] - 1.1
        rows["bjd_tdb"] = T0 + hours / 24
        rows["background"] = sky
        rows["flux"] = 2100
        rows["flux"][:2] = target_flux, neighbor_flux
        rows["flux"] *= scale
        rows["error"] = 5.0
        rows["nearest_px"] = 10
        rows["nearest_px"][:2] = np.hypot(2.55, -1.1)
        rows["information_fraction"] = 0.99
        stamps = np.zeros((len(rows), SIDE, SIDE), STAMP_DTYPE)
        stamps["psf"][:] = psf
        stamps["err"][:] = 1.0
        stamps["data"][0] = (
            sky
            + scale * (target_flux * psf + neighbor_flux * neighbor)
            + rng.normal(size=psf.shape)
        )
        stamps["err"][0, 0, 0] = np.nan
        stamps["data"][0, 0, 0] = 1e9
        rows["masked_fraction"][0] = 1 / SIDE**2
        if mode == "masked":
            stamps["err"][0, 2:-2, 2:-2] = np.nan
        frames.append(
            FramePhotometry(
                f"visit-{i:02}",
                "WFI06",
                "F146",
                "DN/s",
                60.0,
                T0 - 2400000.5 + hours / 24,
                np.array([source.source_id for source in sources]),
                rows,
                {},
                stamps,
                np.tile(
                    [TARGET.ra_deg, TARGET.dec_deg, 0.11, 0.0, 0.0, 0.11],
                    (len(rows), 1),
                ),
            )
        )
    return frames, build_curves(frames, [TARGET])[0]


def _check(frames, curve, signal=SIGNAL, **kwargs):
    result = localize_change(frames, curve, signal, **kwargs)
    json.dumps(result, allow_nan=False)
    assert result["conditional"] and not result["independent_detection"]
    assert not result["baseline_measured"]
    assert any("baseline" in warning for warning in result["warnings"])
    return result


@pytest.mark.parametrize(
    "mode, status",
    [
        ("on_target", "consistent"),
        ("off_target", "off_target"),
        ("flat", "unresolved"),
        ("outlier", "unresolved"),
        ("masked", "unresolved"),
    ],
)
def test_native_images_and_control_scenes(tmp_path, mode, status):
    frames, c = _series(mode)
    path = tmp_path / "variation.npz"
    result = _check(frames, c, save_to=path)
    assert result["status"] == status, result
    assert result["selection"]["reference_count"] == 0
    assert result["bright_count"] == result["faint_count"] == 6
    if status == "unresolved":
        return
    assert result["pair_count"] == 6 and result["diagnostics"]["supporting_pairs"] >= 5
    assert len({e for pair in result["pairs"] for e in pair}) == 12
    assert result["selection"]["contrast_over_peak_excess"] > 0.2
    assert result["diagnostics"]["leave_one_pair_out"]["same_status"] == 6
    assert result["diagnostics"]["unmasked_peak_pairs"] == 6
    assert result["diagnostics"]["without_peak_pixel"]["status"] == status
    assert result["reference_role"] == "predicted_fainter_state"
    assert result["diagnostics"]["min_information_fraction"] == pytest.approx(0.99)
    assert result["sky"]["offset_arcsec"] == pytest.approx(result["offset_px"] * 0.11)
    with np.load(path, allow_pickle=False) as stamp:
        assert np.isfinite(stamp["difference"]).sum() > 30
        assert stamp["difference"].shape == (SIDE, SIDE)
    primary = localize(
        frames, TARGET.source_id, c.exposure_id.tolist(), [], brightening=True
    )
    assert primary["status"] == "unresolved"
    if mode == "off_target":
        assert result["nearest_neighbor_id"] == NEIGHBOR.source_id
        assert [result["dx_px"], result["dy_px"]] == pytest.approx(
            [2.55, -1.1], abs=0.22
        )
    else:
        assert result["offset_px"] < 0.15


def test_selection_uses_only_model_order_and_saved_timestamps(tmp_path):
    frames, c = _series()
    changed = replace(c, flux=c.flux[::-1] * -2.0)
    baseline = _check(frames, c)
    paths = []
    for frame in frames:
        path = tmp_path / f"{frame.exposure_id}.npz"
        frame.save(path)
        paths.append(path)
    altered = _check(paths, changed)
    assert altered["pairs"] == baseline["pairs"]
    assert altered["offset_px"] == pytest.approx(baseline["offset_px"])
    assert altered["status"] == "consistent"
    phase = {e: abs(t - T0) for e, t in zip(c.exposure_id, c.time)}
    for bright, faint in altered["pairs"]:
        assert phase[bright] < phase[faint]


@pytest.mark.parametrize(
    "mode",
    [
        "transit",
        "peaked",
        "missing_geometry",
        "no_contrast",
        "reference",
        "gap",
        "small",
        "duplicate",
        "wrong_source",
        "wrong_time",
        "wrong_band",
        "wrong_identity",
        "missing_exposure",
        "overlap",
        "no_stamps",
        "too_few_pairs",
        "negative_source",
    ],
)
def test_missing_coverage_metadata_and_verification_fail_closed(tmp_path, mode):
    frames, c = _series()
    s = SIGNAL.copy()
    if mode == "transit":
        s["kind"] = "single_dip"
    elif mode == "peaked":
        s["stage"] = "peaked"
    elif mode == "missing_geometry":
        s.pop("u0")
    elif mode == "no_contrast":
        s.update(t_e_days=30, duration_hours=300)
    elif mode == "reference":
        s["epoch"] -= 1
    elif mode == "gap":
        s.update(epoch=T0 - 1.0 / 24, duration_hours=0.3)
    elif mode == "small":
        c = c.subset(slice(0, 11))
    elif mode == "duplicate":
        c.exposure_id[1] = c.exposure_id[0]
    elif mode == "wrong_source":
        s["source_id"] = "other"
    elif mode == "wrong_time":
        c = replace(c, time=c.time + 5 / 86400)
    elif mode == "wrong_band":
        s["band"] = "F184"
    elif mode == "wrong_identity":
        c = replace(c, source=replace(c.source, ra_deg=250.02))
    elif mode == "missing_exposure":
        frames = frames[:-1]
    elif mode == "overlap":
        c.time[1] = c.time[0]
    elif mode == "no_stamps":
        frames = [replace(f, stamps=None) for f in frames]
    elif mode == "too_few_pairs":
        frames = [
            replace(f, stamps=None) if i >= 14 else f for i, f in enumerate(frames)
        ]
    elif mode == "negative_source":
        s["single_lens"] = {"bands": {"F146": {"source_flux": -1}}}
    out = tmp_path / "variation.npz"
    result = _check(frames, c, s, save_to=out)
    assert result["status"] == "unresolved" and result["reason"]
    if mode != "too_few_pairs":
        assert not out.exists()
    if mode == "gap":
        assert result["selection"]["near_count"] == 0
    if mode == "no_contrast":
        assert result["selection"]["gap_over_peak_excess"] < 0.05


def test_quality_and_physical_caveats_are_preserved():
    frames, c = _series()
    for frame in frames:
        frame.rows[0]["core_dq"] = 4
    s = {
        **SIGNAL,
        "single_lens": {
            "at_bound": True,
            "bands": {"F146": {"source_flux": 100.0, "blend_flux": -1.0}},
        },
    }
    result = _check(frames, c, s)
    assert result["flagged_cores"] == 12
    assert result["diagnostics"]["flagged_bright_cores"] == 6
    assert result["diagnostics"]["flagged_faint_cores"] == 6
    assert any("negative blended" in msg for msg in result["warnings"])
    assert any("weakly constrained" in msg for msg in result["warnings"])


def test_offline_commissioning_partial_signals():
    from app.roman.files import load_curve, read, source_key, source_path

    folder = os.environ.get("ROMAN_TEST_PARTIAL_REVISION")
    if not folder:
        pytest.skip("Provide the optional offline 35-exposure WFI06 revision.")
    rev = Path(folder)
    files = [
        rev.parent / "measurements" / name
        for name in read(rev / "inventory.json")["measurements"]
    ]
    for source_id, count in (("2442625", 10), ("1956834", 9)):
        path = source_path(rev, source_key(source_id))
        signal = read(path.with_suffix(".json"))["results"][0]["signal"]
        curve = load_curve(path.with_suffix(".npz"))
        result = _check(files, curve, signal)
        assert result["status"] == "consistent"
        assert (
            result["pair_count"] == count
            and result["selection"]["reference_count"] == 0
        )
        assert result["offset_px"] < 0.20 and result["snr"] > 5
        assert result["flagged_cores"] == 2 * count
        assert result["diagnostics"]["core_dq_bits"] == 4
        assert result["diagnostics"]["unmasked_peak_pairs"] < count / 2
        assert result["diagnostics"]["without_peak_pixel"]["status"] == "consistent"
        assert any(
            "retain the fitted peak" in warning for warning in result["warnings"]
        )
        checks = result["diagnostics"]["leave_one_pair_out"]
        assert checks["tested"] == count and checks["conflicting"] == 0
        if source_id == "1956834":
            assert checks["min_snr"] < 5 and checks["same_status"] == 8
            assert any("pair deletions" in text for text in result["warnings"])
        else:
            assert checks["same_status"] == count


def test_mjd_utc_finite_source_shape_and_alternative_clock():
    frames, c = _series()
    mjd = replace(
        c, time=np.array([f.mid_mjd_utc for f in frames]), time_system="MJD_UTC"
    )
    signal = {
        **SIGNAL,
        "epoch": T0 - 2400000.5,
        "time_system": "MJD_UTC",
        "rho": 0.05,
        "kind": "short_lens",
    }
    result = _check(frames, mjd, signal)
    assert result["status"] == "consistent" and result["selection"]["rho"] == 0.05
    assert _check(frames, c, signal)["status"] == "unresolved"


def test_mismatched_throughput_is_detected_and_missing_diagnostics_disclosed():
    frames, c = _series()
    extras = dict(c.extras)
    extras["ensemble_scale"] = np.linspace(0.9, 1.1, len(frames))
    wrong = _check(frames, replace(c, extras=extras))
    assert wrong["status"] == "unresolved"
    assert "calibration" in wrong["reason"]
    no_meta = _check(frames, replace(c, extras={}))
    assert any("missing" in text for text in no_meta["warnings"])


def test_no_duplicate_detector_or_filter_pairs():
    frames, c = _series()
    mixed = [
        replace(f, detector="WFI02") if i >= 12 else f for i, f in enumerate(frames)
    ]
    result = _check(mixed, c)
    assert result["status"] == "unresolved" and result["pair_count"] == 0
    repeated = [*frames, frames[-1]]
    assert _check(repeated, c)["status"] == "unresolved"


def test_subpixel_neighbor_fit_crosses_stamp_boundary_smoothly():
    # One edge of the shifted template crosses the cutout boundary at the
    # integer search position. A discontinuous interpolation mode trapped
    # this fit at (3, -1) despite an apparently small formal error.
    frames, curve = _series("off_target", seed=688)
    result = _check(frames, curve)
    assert result["status"] == "off_target"
    assert [result["dx_px"], result["dy_px"]] == pytest.approx([2.55, -1.1], abs=0.08)
    assert result["reduced_chi2"] < 2
    assert result["diagnostics"]["leave_one_pair_out"]["max_shift_px"] < 0.10
