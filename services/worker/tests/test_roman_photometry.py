"""Controlled detector tests. No external files, ephemerides or network."""

from dataclasses import dataclass, field, replace

import numpy as np
import pytest
from astropy.io import fits
from scipy.special import erf

from app.roman.models import Source
from app.roman.photometry import (
    EffectivePSF,
    GaussianPSF,
    Quality,
    build_curves,
    detect_sources,
    extract_frame,
    inject_frame,
    load_frame_photometry,
    localize,
)


@dataclass(frozen=True)
class Detector:
    data: np.ndarray
    err: np.ndarray
    dq: np.ndarray
    shift: tuple = (0, 0)
    unit: str = "DN/s"
    detector: str = "WFI06"
    filter: str = "F146"
    exposure_s: float = 52.0
    mid_mjd_utc: float = 61442.0
    has_barycentric_time: bool = True
    provenance: dict = field(default_factory=dict)

    @property
    def usable(self):
        return self.dq == 0

    def world_to_pixel(self, a, d):
        return (a - 250) * 30000 + self.shift[0], (d + 30) * 30000 + self.shift[1]

    def pixel_to_world(self, x, y):
        return 250 + (x - self.shift[0]) / 30000, -30 + (y - self.shift[1]) / 30000

    def bjd_tdb(self, a, d):
        if not self.has_barycentric_time:
            raise ValueError("Missing observer")
        return self.mid_mjd_utc + 2400000.5 + 0.001 + 0.000001 * (a - 250)


def blank(size=84):
    return Detector(
        np.zeros((size, size)),
        np.ones((size, size)),
        np.zeros((size, size), dtype=np.uint32),
    )


def source(i, x, y, sky=True):
    if not sky:
        return Source(str(i), metadata={"x_px": x, "y_px": y})
    return Source(str(i), 250 + x / 30000, -30 + y / 30000)


def image(shape, x, y, width):
    """Pixel integral independent of the production injection implementation."""
    dy, dx = np.indices(shape)

    def integral(d):
        return (
            erf((d + 0.5) / (np.sqrt(2) * width))
            - erf((d - 0.5) / (np.sqrt(2) * width))
        ) / 2

    return integral(dx - x) * integral(dy - y)


def test_signed_flux_with_close_neighbor_bad_wing_and_sky_gradient():
    f = blank()
    yy, xx = np.indices(f.data.shape)
    data = 10 + xx * 0.2 - yy * 0.11
    xy = [(40.12, 40.7), (41.53, 41.09)]
    stars = [source(i, *c) for i, c in enumerate(xy)]
    for c, amp in zip(xy, [-321, 5400]):
        data += amp * image(data.shape, *c, 0.7)
    data[38, 37] = 1e8
    f.dq[38, 37] = 4
    m = extract_frame(replace(f, data=data), stars, exposure_id="A")
    np.testing.assert_allclose(m.flux, [-321, 5400], atol=1e-5)
    np.testing.assert_allclose(m.rows["gradient_x"], 0.2, atol=1e-8)
    assert np.all(m.valid)
    assert np.all(m.rows["mask_dq"] == 4)
    assert np.all(m.rows["neighbors"] == 1)
    assert np.all(m.rows["covariance_inflation"] > 1)
    assert m.rows["aperture_flux"][0] > 1000
    assert m.rows["blend_fraction"][0] > 0.2
    assert np.all(np.isfinite(m.rows["bjd_tdb"]))


def test_masks_confusion_and_edges_are_explicit():
    f = blank()
    f.dq[20, 20] = 2
    stars = [
        source(i, *p)
        for i, p in enumerate([(20, 20), (42, 43), (42, 43), (0, 5), (120, 15)])
    ]
    m = extract_frame(f, stars, exposure_id="masked")
    assert m.quality[0] & Quality.MASKED_CORE
    assert m.rows["core_dq"][0] == 2
    assert np.all(m.quality[1:3] & Quality.CONFUSED)
    assert np.all(m.quality[3:] & Quality.OUTSIDE)
    assert np.all(np.isnan(m.flux[1:]))
    assert m.summary()["valid_count"] == 0
    assert not np.any(build_curves([m], stars)[0].valid)
    with pytest.raises(ValueError, match="unique"):
        extract_frame(f, stars + stars[:1], exposure_id="a")
    with pytest.raises(ValueError, match="sky coordinates"):
        extract_frame(f, [Source("missing")], exposure_id="b")
    assert detect_sources(f) == []


def test_injection_conserves_flux_and_excludes_off_detector_light():
    f = blank()
    g = inject_frame(f, x=31.37, y=21.99, flux=3.5, sigma_px=0.8)
    np.testing.assert_allclose(
        g.data, 3.5 * image(f.data.shape, 31.37, 21.99, 0.8), atol=1e-13
    )
    assert f.data.sum() == 0
    assert g.data.sum() == pytest.approx(3.5)
    edge = inject_frame(f, x=-0.5, y=21.87, flux=-7.0)
    assert edge.data.sum() == pytest.approx(-3.5)
    with pytest.raises(ValueError):
        inject_frame(f, x=20, y=20, flux=1, sigma_px=0)


def test_cache_identity_partial_time_and_observer_provenance(tmp_path):
    f = blank()
    f = inject_frame(f, x=40.2, y=42.8, flux=1000)
    f = replace(
        f,
        provenance={
            "warnings": ["Ice-flat caution."],
            "crds_context": "roman_test",
            "timing": {"ephemeris": {"midpoint_position_km": [1.2e8, 2e7, 3e6]}},
        },
    )
    stars = [source("00359190441232315977", 40.2, 42.8), source("B", 60, 25)]
    path = tmp_path / "t1.cache"
    m = extract_frame(f, stars, exposure_id="T1", save_to=path)
    disk = load_frame_photometry(path)
    assert disk.summary() == m.summary()
    assert disk.source_ids.tolist() == [s.source_id for s in stars]
    np.testing.assert_array_equal(disk.stamps, m.stamps)
    assert load_frame_photometry(path, keep_stamps=False).stamps is None
    c = build_curves([path], stars)[0]
    assert c.time_system == "BJD_TDB"
    assert c.extras["observer_y_km"].tolist() == [2e7]
    assert "Ice-flat caution." in c.metadata["warnings"]
    g = replace(f, has_barycentric_time=False, mid_mjd_utc=61441, provenance={})
    earlier = extract_frame(g, stars[::-1], exposure_id="T0", keep_stamps=False)
    c = build_curves([path, earlier], stars)[0]
    assert c.time_system == "MJD_UTC"
    assert c.time.tolist() == [61441, 61442] and c.exposure_id.tolist() == ["T0", "T1"]
    assert "observer_x_km" not in c.extras
    np.testing.assert_allclose(c.flux, 1000, rtol=1e-8)
    assert (
        localize([path, earlier], stars[0].source_id, ["T1"])["status"] == "unresolved"
    )
    with pytest.raises(ValueError, match="disjoint"):
        localize([path], stars[0].source_id, ["T1"], ["T1"])
    with pytest.raises(ValueError, match="Repeated"):
        build_curves([path, path], stars)
    with pytest.raises(ValueError, match="units"):
        build_curves([path, replace(earlier, unit="other")], stars)
    with pytest.raises(ValueError, match="coordinates"):
        build_curves([path], [replace(stars[0], ra_deg=20.0)])


def test_stdpsf_interpolation_detector_validation_and_hash(tmp_path):
    raw = np.zeros((4, 101, 101), dtype=np.float32)
    raw[:, 50, 50] = [0.31, 0.35, 0.33, 0.37]
    hdu = fits.PrimaryHDU(raw)
    hdu.header.update(
        NXPSFS=2, NYPSFS=2, IPSFX01=0, IPSFX02=4088, JPSFY01=0, JPSFY02=4088
    )
    hdu.header.add_comment("THE PSF INFO COMES FROM CAR-138 G146_WFI06")
    path = tmp_path / "response.fits"
    hdu.writeto(path)
    model = EffectivePSF.from_stdpsf(path, detector="WFI06", band="F146")
    assert model.evaluate(np.array([0.0]), np.array([0.0]), 2044, 2044)[
        0
    ] == pytest.approx(0.34)
    assert len(model.provenance["sha256"]) == 64
    with pytest.raises(ValueError, match="Detector or filter"):
        EffectivePSF.from_stdpsf(path, detector="WFI05", band="F146")
    with pytest.raises(ValueError, match="Detector or filter"):
        inject_frame(replace(blank(), filter="F158"), x=20, y=20, flux=1000, psf=model)


def test_empirical_response_is_measured_and_detected_with_subpixel_precision():
    rng = np.random.default_rng(987)
    f = blank(190)
    xy = np.array(
        [(x, y) for x in np.arange(12, 183, 14) for y in np.arange(12, 183, 14)]
    )
    xy = xy + rng.uniform(-0.49, 0.49, xy.shape)
    stars = [source(i, *pos) for i, pos in enumerate(xy)]
    for x, y in xy:
        f = inject_frame(f, x=x, y=y, flux=4200, sigma_px=0.79)
    f = replace(f, data=f.data + rng.normal(0, 1, f.data.shape))
    m = extract_frame(f, stars, exposure_id="dense")
    assert m.provenance["psf"]["model"] == "empirical_epsf"
    assert abs(m.provenance["psf"]["sigma_px"] - 0.79) < 0.005
    assert m.valid.sum() == len(stars)
    np.testing.assert_allclose(m.flux, 4200, rtol=0.005)
    recovered = detect_sources(f, limit=200)
    assert len(recovered) == len(stars)
    measured = [f.world_to_pixel(s.ra_deg, s.dec_deg) for s in recovered]
    distances = np.linalg.norm(xy[:, None] - np.array(measured)[None], axis=-1)
    assert np.max(np.min(distances, axis=1)) < 0.015


def test_registration_corrects_offset_without_moving_fixed_sources():
    f = blank()
    xy = [(x + 0.3, y + 0.1) for x in (11, 26, 43, 68) for y in (12, 32, 49, 67)]
    stars = [source(i, x, y) for i, (x, y) in enumerate(xy)]
    for x, y in xy:
        f = inject_frame(f, x=x + 0.39, y=y - 0.28, flux=2000)
    stars.append(source(50, 50, 60, sky=False))
    m = extract_frame(f, stars, exposure_id="shift")
    assert m.provenance["astrometry"]["mode"] == "translation"
    np.testing.assert_allclose(m.x[:-1], np.array(xy)[:, 0] + 0.39, atol=1e-4)
    np.testing.assert_allclose(m.y[:-1], np.array(xy)[:, 1] - 0.28, atol=1e-4)
    assert m.x[-1] == 50 and m.y[-1] == 60
    np.testing.assert_allclose(m.flux[:-1], 2000, atol=1e-2)


def test_sigma_model_can_be_given_explicitly():
    f = inject_frame(blank(), x=33.25, y=38.45, flux=5000, sigma_px=0.93)
    m = extract_frame(
        f,
        [source("star", 33.25, 38.45)],
        exposure_id="p",
        psf=GaussianPSF(0.93, {"model": "fixed"}),
    )
    assert m.flux[0] == pytest.approx(5000)


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ("transit", "consistent"),
        ("neighbor", "off_target"),
        ("brightening", "consistent"),
        ("blank", "unresolved"),
    ],
)
def test_dithered_difference_locates_signed_events(tmp_path, event, expected):
    rng = np.random.default_rng(424)
    xy = [
        (40.21, 41.04),
        (42.71, 39.74),
        (15.5, 15.7),
        (28.1, 18.2),
        (62.8, 14.7),
        (50.3, 64.9),
        (14.7, 65.2),
        (70.1, 66.6),
        (69.3, 44.2),
    ]
    stars = [source(f"star-{i}", x, y) for i, (x, y) in enumerate(xy)]
    files, inside = [], set()
    for t in range(10):
        scale = 1 + 0.03 * np.sin(3 * t)
        dx, dy = rng.uniform(-0.49, 0.49, size=2)
        f = replace(blank(), mid_mjd_utc=61442 + t / 120, shift=(dx, dy))
        yy, xx = np.indices(f.data.shape)
        data = 15.0 + xx * 0.005 + yy * 0.01
        width = rng.uniform(0.64, 0.74)
        flux = np.array(
            [5000.0, 2600.0, 1890.0, 1700.0, 3500.0, 4200.0, 2300.0, 3000.0, 3300.0]
        )
        exposure_id = f"E{t}"
        if 3 <= t <= 6:
            inside.add(exposure_id)
            if event == "transit":
                flux[0] -= 280
            if event == "brightening":
                flux[0] += 280
            if event == "neighbor":
                flux[1] -= 280
        for amp, (x, y) in zip(flux, xy):
            data += amp * scale * image(f.data.shape, x + dx, y + dy, width)
        data += rng.normal(0, 1, size=f.data.shape)
        path = tmp_path / f"{t}.npz"
        extract_frame(
            replace(f, data=data),
            stars if t % 2 == 0 else stars[::-1],
            exposure_id=exposure_id,
            save_to=path,
        )
        files.append(path)
    curve = build_curves(files, [stars[0]])[0]
    assert np.all(curve.valid)
    assert np.all(curve.extras["comparison_count"] >= 4)
    on = np.isin(curve.exposure_id, list(inside))
    depth = 1 - np.median(curve.flux[on]) / np.median(curve.flux[~on])
    assert depth == pytest.approx(
        {"transit": 0.056, "brightening": -0.056}.get(event, 0), abs=0.004
    )
    result = localize(
        files,
        stars[0].source_id,
        inside,
        brightening=event == "brightening",
        save_to=tmp_path / "difference.npz",
    )
    assert result["status"] == expected
    assert result["pair_count"] == 4
    assert len({pair[1] for pair in result["pairs"]}) == 4
    with np.load(tmp_path / "difference.npz", allow_pickle=False) as pixels:
        assert (
            pixels["difference"].shape
            == pixels["reference"].shape
            == pixels["error"].shape
        )
        assert np.sum(np.isfinite(pixels["difference"])) > 40
    if expected == "consistent":
        assert result["offset_px"] < 0.2
    elif expected == "off_target":
        wrong_sign = localize(files, stars[0].source_id, inside, brightening=True)
        assert wrong_sign["status"] == "unresolved"
        assert wrong_sign["opposite_sign"]["status"] == "off_target"
        assert not wrong_sign["opposite_sign"]["brightening"]
        assert result["nearest_neighbor_id"] == "star-1"
        assert result["sky"]["ra_deg"] == pytest.approx(
            stars[1].ra_deg, abs=0.2 / 30000, rel=0
        )
        assert result["sky"]["dec_deg"] == pytest.approx(
            stars[1].dec_deg, abs=0.2 / 30000, rel=0
        )
        assert result["dx_px"] == pytest.approx(2.5, abs=0.2)
        assert result["dy_px"] == pytest.approx(-1.3, abs=0.2)


def test_single_science_target_comparisons_do_not_leak_into_result():
    from app.roman.photometry import select_comparisons

    xy = [(x + 0.1, y + 0.3) for x in (11, 28, 45, 64) for y in (11, 28, 45, 64)]
    f = blank()
    for i, (x, y) in enumerate(xy):
        f = inject_frame(f, x=x, y=y, flux=3000 - i * 100)
    target = source("one", *xy[0])
    comparisons = select_comparisons(f, [target], limit=10)
    assert len(comparisons) == 10
    for star in comparisons:
        x, y = f.world_to_pixel(star.ra_deg, star.dec_deg)
        assert np.hypot(x - xy[0][0], y - xy[0][1]) > 6
    measurements = []
    for j, scale in enumerate([1.0, 1.2, 0.9, 1.0]):
        g = replace(f, data=f.data * scale, mid_mjd_utc=f.mid_mjd_utc + j * 0.001)
        if j == 1:
            g = inject_frame(g, x=xy[0][0], y=xy[0][1], flux=-300 * scale)
        measurements.append(
            extract_frame(g, [target, *comparisons], exposure_id=str(j))
        )
    (only,) = build_curves(measurements, [target])
    np.testing.assert_allclose(only.flux, [3000, 2700, 3000, 3000], rtol=1e-6)
    np.testing.assert_allclose(
        only.extras["difference_flux"], [0, -300, 0, 0], atol=1e-4
    )
    assert only.metadata["uncorrected_exposures"] == 0


def test_stable_digest_ending_in_zero_byte_and_phase_correction():
    from app.roman.photometry_cache import ROW_DTYPE, FramePhotometry, source_identity

    rng = np.random.default_rng(4321)
    n = 600
    stars = [
        source(f"field-{i}", x, y)
        for i, (x, y) in enumerate(rng.uniform(10, 4078, (n, 2)))
    ]
    # S32 scalars strip trailing NULs. A digest must survive that edge case.
    special = next(
        s
        for i in range(3000)
        if (s := source(f"hash-{i}", 40, 41)) and source_identity(s)[-1] == 0
    )
    stars[0] = special
    rows = np.zeros(n, dtype=ROW_DTYPE)
    rows["identity"] = [source_identity(s) for s in stars]
    rows["bjd_tdb"] = np.nan
    rows["error"] = 2.0
    f = blank()
    x0, y0 = np.array([f.world_to_pixel(s.ra_deg, s.dec_deg) for s in stars]).T
    frames = []
    for i in range(12):
        shift = i / 12
        rows["x"] = x0 + shift
        rows["y"] = y0 + 0.2 * shift
        rows["flux"] = 2000 * (1 + 0.03 * np.cos(2 * np.pi * rows["x"])) + rng.normal(
            0, 2, n
        )
        if i == 4:
            rows["flux"][0] *= 0.90
        frames.append(
            FramePhotometry(
                str(i),
                "WFI06",
                "F146",
                "DN/s",
                50,
                61442 + i / 120,
                np.array([s.source_id for s in stars]),
                rows.copy(),
                {},
            )
        )
    lightcurves = build_curves(frames, stars[:10])
    for c in lightcurves:
        assert c.metadata["spatial_correction_exposures"] >= 9
        assert np.std(np.delete(c.flux, 4)) < 10
    c = lightcurves[0]
    assert 1 - c.flux[4] / np.median(c.flux) == pytest.approx(0.10, abs=0.005)


def test_roll_changes_and_different_filters_never_form_difference_pairs():
    f = inject_frame(blank(), x=40.5, y=40.5, flux=1000)
    s = source("A", 40.5, 40.5)
    m = extract_frame(f, [s], exposure_id="start")
    other_roll = m.sky.copy()
    other_roll[:, 2:] *= -1
    rotated = replace(m, exposure_id="rotated", sky=other_roll)
    different_band = replace(m, exposure_id="red", filter="F184")
    result = localize([m, rotated, different_band], s.source_id, ["start"])
    assert result["pair_count"] == 0 and result["status"] == "unresolved"


def test_proper_motion_uses_cosine_declination_and_rejects_missing_component():
    f = replace(blank(), mid_mjd_utc=51544.5 + 26.0 * 365.25)
    m = {"pmra_masyr": 100.0, "pmdec_masyr": -50.0, "ref_epoch": 2025.0}
    s = replace(source("moving", 45, 42), metadata=m)
    measured = extract_frame(f, [s], exposure_id="proper-motion")
    delta_x = 0.1 / np.cos(np.deg2rad(s.dec_deg)) * 30000 / 3600
    assert measured.x[0] == pytest.approx(45 + delta_x, abs=1e-5)
    assert measured.y[0] == pytest.approx(42 - 0.05 * 30000 / 3600, abs=1e-5)
    with pytest.raises(ValueError, match="both components"):
        extract_frame(
            f, [replace(s, metadata={"pmra_masyr": 100.0})], exposure_id="invalid"
        )


def test_information_loss_when_wings_are_masked():
    f = inject_frame(blank(), x=30.45, y=40.42, flux=3200)
    f.dq[40, 31] = 1
    f.dq[41, 30] = 1
    f.dq[41, 31] = 1
    m = extract_frame(f, [source("A", 30.45, 40.42)], exposure_id="missing")
    assert m.quality[0] & Quality.MASKED_CORE
    assert m.rows["core_dq"][0] == 0
    assert m.rows["information_fraction"][0] < 0.6
    assert np.isnan(m.rows["aperture_flux"][0])


def test_blind_pair_recovery_and_uncatalogued_neighbor_removal():
    f = blank()
    target, companion = (38.15, 40.13), (41.2, 39.17)
    data = (
        30.0
        + 20000 * image(f.data.shape, *target, 0.7)
        + 5000 * image(f.data.shape, *companion, 0.7)
    )
    g = replace(f, data=data)
    stars = detect_sources(g)
    positions = np.asarray([g.world_to_pixel(s.ra_deg, s.dec_deg) for s in stars])
    assert len(stars) == 2
    np.testing.assert_allclose(positions, [target, companion], atol=0.01)
    m = extract_frame(g, [source("A", *target)], exposure_id="blend")
    assert m.rows["neighbors"][0] == 1
    assert m.flux[0] == pytest.approx(20000, rel=1e-5)


def test_structured_sky_aperture_preserves_target_and_rejects_close_blend():
    rng = np.random.default_rng(6699)
    positions = [
        (19.2, 21.3),
        (41.3, 22.2),
        (43.25, 22.0),
        (65.1, 21.4),
        (18.8, 60.1),
        (41.6, 59.8),
        (65.4, 60.6),
    ]
    stars = [source(i, *pos) for i, pos in enumerate(positions)]
    frames = []
    for j in range(7):
        f = blank()
        data = 200 + rng.normal(0, 9.0, size=f.data.shape)
        for k, (x, y) in enumerate(positions):
            counts = 75000 * (0.95 if j == 3 and k == 0 else 1.0)
            data += counts * image(data.shape, x, y, 0.7)
        f = replace(f, data=data, mid_mjd_utc=f.mid_mjd_utc + j / 100)
        frames.append(
            extract_frame(f, stars, exposure_id=str(j), psf=GaussianPSF(0.7, {}))
        )
    curves = build_curves(frames, stars)
    primary = curves[0]
    assert primary.extras["scene_aperture_used"].all()
    assert not curves[1].extras["scene_aperture_used"].any()
    assert not curves[2].extras["scene_aperture_used"].any()
    assert 1.0 - primary.flux[3] / np.median(primary.flux) == pytest.approx(
        0.05, abs=0.003
    )
    assert np.all(primary.extras["scene_error"] > 0)
    np.testing.assert_allclose(primary.extras["psf_flux"], [m.flux[0] for m in frames])
    assert np.all(primary.extras["scene_flux"] == primary.extras["raw_flux"])


def test_real_roman_photometry_if_available(tmp_path):
    """An opt-in detector test with the same WFI06 fixture as the reader."""
    import os
    from pathlib import Path

    from app.roman.wfi import read_frame

    filename = os.environ.get("ROMAN_TEST_WFI06_ASDF")
    if not filename:
        pytest.skip("Set ROMAN_TEST_WFI06_ASDF to run the full-detector test.")
    frame = read_frame(Path(filename), allow_recovered_jumps=True)
    stars = detect_sources(frame, limit=48)
    assert len(stars) == 48
    disk = tmp_path / "exposure.npz"
    m = extract_frame(frame, stars, exposure_id="commissioning", save_to=disk)
    assert m.valid.sum() >= 40
    assert np.all((m.rows["core_dq"][m.valid] & 1) == 0)
    assert m.provenance["psf"]["model"] == "empirical_epsf"
    assert m.provenance["astrometry"]["anchors"] >= 20
    assert np.all(np.isfinite(m.sky[m.valid]))
    c = build_curves([disk], stars)[0]
    assert c.time_system == "BJD_TDB"
    assert c.metadata["flux_unit"] == frame.unit
    assert all(f"observer_{axis}_km" in c.extras for axis in "xyz")


def test_quantized_four_pixel_peak_on_a_tile_corner_is_one_source():
    f = inject_frame(blank(320), x=258.5, y=258.5, flux=2200)
    f = replace(f, data=f.data.astype(np.float32))
    stars = detect_sources(f, limit=20)
    assert len(stars) == 1
    assert stars[0].metadata["reference_x_px"] == pytest.approx(258.5)
    m = extract_frame(f, stars, exposure_id="tile")
    assert m.valid[0] and m.rows["neighbors"][0] == 0


def test_independent_blank_stamps_have_unbiased_signed_errors():
    rng = np.random.default_rng(2027)
    f = blank(300)
    center = np.array(
        [(x, y) for x in range(9, 294, 14) for y in range(9, 294, 14)], dtype=float
    )
    center += rng.uniform(-0.45, 0.45, center.shape)
    stars = [source(i, *coords, sky=False) for i, coords in enumerate(center)]
    f = replace(
        f, data=rng.normal(120.0, 2.0, size=f.data.shape), err=np.full_like(f.data, 2.0)
    )
    m = extract_frame(
        f, stars, exposure_id="blank", keep_stamps=False, psf=GaussianPSF(0.7, {})
    )
    assert m.valid.all()
    for value, error in [
        (m.flux, m.error),
        (m.rows["scene_flux"], m.rows["scene_error"]),
    ]:
        normalized = value / error
        assert abs(normalized.mean()) < 0.15
        assert 0.84 < normalized.std() < 1.15
        assert 0.90 < np.mean(abs(normalized) < 2) < 0.995
