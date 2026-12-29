"""Synthetic WFI detector tables using the measured Roman metadata layout."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from astropy import units as u
from astropy.coordinates import get_body_barycentric_posvel
from astropy.time import Time

from app.roman.archive import Product
from app.roman.ingest import CatalogQuality as Q
from app.roman.ingest import IngestError, catalog_curves
from app.roman.models import Source
from app.roman.wfi import ExposureTiming


def detector(tmp_path, i, ra, *, meta=None, units=None, orbit=False, **kwargs):
    n = len(ra)
    visit = "0105402002001002003"
    dataset = f"r{visit}_{i:04d}_wfi06_f146"
    path = tmp_path / f"{dataset}_cat.parquet"
    start = datetime(2026, 9, 29, 20, tzinfo=timezone.utc) + timedelta(seconds=i * 90)
    end = start + timedelta(seconds=70)
    timestamps = [dt.isoformat().replace("+00:00", "Z") for dt in (start, end)]
    columns = {
        "label": np.arange(1, n + 1, dtype=np.int32),
        "ra_psf": np.array(ra, dtype=np.float64),
        "dec_psf": np.zeros(n),
        "x_psf": np.arange(n, dtype=np.float32) + 20,
        "y_psf": np.arange(n, dtype=np.float32) + 30,
        "psf_flux": np.full(n, 1000.0),
        "psf_flux_err": np.full(n, 1.0),
        "is_extended": np.zeros(n, dtype=bool),
        "nn_distance": np.full(n, 2.0),
        "psf_gof": np.full(n, 10.0),
        **{
            f: np.zeros(n, dtype=np.int32)
            for f in ("image_flags", "image_flags2", "warning_flags", "psf_flags")
        },
        **kwargs,
    }
    units = {
        "x_psf": "pix",
        "y_psf": "pix",
        "psf_flux": "nJy",
        "psf_flux_err": "nJy",
        "nn_distance": "arcsec",
        **(units or {}),
    }
    attributes = {
        "telescope": "ROMAN",
        "instrument.name": "WFI",
        "model_type": "ImageSourceCatalogModel",
        "product_type": "l2",
        "coordinates.reference_frame": "ICRS",
        "filename": path.name,
        "observation.program": "1054",
        "observation.visit_id": visit,
        "instrument.detector": "WFI06",
        "instrument.optical_element": "F146",
        "ref_file.crds.context": "test",
        "calibration_software_version": "1.2.0",
        "exposure.truncated": "False",
        "exposure.data_problem": "?",
        "exposure.engineering_quality": "OK",
        "exposure.start_time": timestamps[0],
        "exposure.end_time": timestamps[1],
        "exposure.effective_exposure_time": "66.4",
        **(meta or {}),
    }
    schema = "datatype:\n" + "\n".join(
        "- {name: "
        + name
        + (", unit: " + units[name] if name in units else "")
        + ", datatype: float64}"
        for name in columns
    )
    headers = {("roman.meta." + k).encode(): v.encode() for k, v in attributes.items()}
    headers[b"table_meta_yaml"] = schema.encode()
    pq.write_table(pa.table(columns).replace_schema_metadata(headers), path)
    ephemeris = None
    if orbit:
        stamp = Time(start)
        pos, vel = get_body_barycentric_posvel("earth", stamp, ephemeris="builtin")
        ephemeris = {
            "type": "DEFINITIVE",
            "time": float(stamp.utc.mjd),
            "ephemeris_reference_frame": "ICRS/BCRS",
            **{
                f"spatial_{a}": float(v)
                for a, v in zip(
                    "xyz", pos.xyz.to_value(u.km) + [1.5e6, 0, 0], strict=True
                )
            },
            **{
                f"velocity_{a}": float(v)
                for a, v in zip("xyz", vel.xyz.to_value(u.km / u.s), strict=True)
            },
        }
    product = Product(
        program=1054,
        visit_id=visit,
        dataset=dataset,
        detector="WFI06",
        band="F146",
        filename=path.name,
        uri="mast:ROMAN/product/" + path.name,
        size=path.stat().st_size,
        start_utc=timestamps[0],
        end_utc=timestamps[1],
        exposure_s=66.4,
        ra=10,
        dec=0,
        calibration="1.2.0",
        crds_context="test",
        filedate=timestamps[1],
        archive_id=str(i),
        kind="catalog",
        engineering_quality="OK",
        exposure_truncated=False,
        exposure_data_problem="?",
        ephemeris=ephemeris,
    )
    return product, path


def test_spherical_matching_wrap_motion_and_ambiguity(tmp_path):
    item = detector(
        tmp_path,
        1,
        [
            0.00001,
            12.000001,
            12.000002,
            13.0,
            14.0 + 1.075 / 3600,
            87.0,
        ],
        dec_psf=np.array([0, 0, 0, 0, 0, 89.99999]),
    )
    stars = [
        Source("wrap", 359.99999, 0),
        Source("double", 12, 0),
        Source("shared-a", 13, 0),
        Source("shared-b", 13.00001, 0),
        Source("missing", 15, 0),
        Source(
            "moving", 14, 0, {"ref_epoch": 2016.0, "pmra_masyr": 100, "pmdec_masyr": 0}
        ),
        Source("pole", 50, 89.99999),
    ]
    audit = {}
    curves = catalog_curves([item], stars, audit=audit)
    assert [c.quality[0] for c in curves] == [
        0,
        Q.AMBIGUOUS,
        Q.AMBIGUOUS,
        Q.AMBIGUOUS,
        Q.MISSING,
        0,
        0,
    ]
    assert curves[0].extras["separation_arcsec"][0] == pytest.approx(0.072)
    assert curves[0].extras["east_arcsec"][0] == pytest.approx(0.072)
    assert curves[5].extras["separation_arcsec"][0] < 0.001
    assert curves[1].extras["label"][0] == 0 and np.isnan(curves[1].flux[0])
    assert curves[4].extras["label"][0] == 0 and np.isnan(curves[4].error[0])
    assert audit["matched"] == 3 and audit["ambiguous"] == 3 and audit["missing"] == 1
    assert (
        audit["frames"][0]["sha256"] == hashlib.sha256(item[1].read_bytes()).hexdigest()
    )
    assert audit["time_system"] == "MJD_UTC" and audit["corrected_exposures"] == 0
    assert "observer_x_km" not in curves[0].extras
    json.dumps(audit, allow_nan=False)


def test_detector_label_is_local_and_timing_is_source_specific(tmp_path):
    a = detector(tmp_path, 1, [10.0, 30.0], orbit=True)
    b = detector(
        tmp_path, 2, [30.0, 10.0], psf_flux=np.array([800.0, 900.0]), orbit=True
    )
    stars = [Source("blue", 10, 0), Source("red", 30, 0)]
    audit = {}
    x, y = catalog_curves([b, a, a], stars, audit=audit)
    assert audit["duplicate_products"] == 1 and audit["exposures"] == 2
    assert x.extras["label"].tolist() == [1, 2]
    assert x.flux.tolist() == [1000, 900]
    assert y.flux.tolist() == [1000, 800]
    assert x.exposure_id.tolist() == [a[0].dataset, b[0].dataset]
    assert x.time_system == "BJD_TDB" and x.time[0] != y.time[0]
    timing = ExposureTiming.from_metadata(a[0].timing_meta)
    assert x.time[0] == timing.bjd_tdb(10, 0)
    state = timing.provenance["ephemeris"]
    assert x.extras["observer_x_km"][0] == pytest.approx(
        state["position_km"][0] + state["velocity_km_s"][0] * state["propagation_s"]
    )
    assert x.metadata["ephemeris_types"] == ["DEFINITIVE"]
    # Time systems are never mixed within a curve, including missing epochs.
    c = detector(tmp_path, 3, [10.0])
    x, y = catalog_curves([a, b, c], stars)
    assert x.time_system == "MJD_UTC" and x.time[0] == timing.mid_mjd_utc
    assert y.quality[-1] == Q.MISSING and "observer_z_km" not in x.extras


def test_native_flags_preserved_and_conservative_masking(tmp_path):
    n = 10
    positions = np.arange(n) + 10.0
    image = np.array([0, 4, 2, 6, 0, 0, 0, -(2**31), 0, 0], dtype=np.int32)
    entry = detector(
        tmp_path,
        1,
        positions,
        image_flags=image,
        image_flags2=(np.arange(n) == 4).astype(np.int32),
        psf_flags=(np.arange(n) == 5).astype(np.int32),
        warning_flags=(np.arange(n) == 6).astype(np.int32),
        psf_flux=np.array([-1.0, 2, 3, 4, 5, 6, 7, 8, np.nan, 10]),
        psf_flux_err=np.array([1.0] * 9 + [0.0]),
    )
    stars = [Source(str(i), ra, 0) for i, ra in enumerate(positions)]
    result = catalog_curves([entry], stars)
    assert [c.quality[0] for c in result] == [
        0,
        0,
        Q.IMAGE_DQ,
        Q.IMAGE_DQ,
        Q.IMAGE_DQ,
        Q.PSF_FAILED,
        Q.CENTROID_WARNING,
        Q.IMAGE_DQ,
        Q.BAD_FLUX_OR_ERROR,
        Q.BAD_FLUX_OR_ERROR,
    ]
    assert result[0].valid[0] and result[0].flux[0] == -1
    assert result[1].extras["image_flags"][0] == 4
    assert result[7].extras["image_flags"][0] == 2**31
    assert result[2].flux[0] == 3 and not result[2].valid[0]
    strict = catalog_curves([entry], stars, allow_recovered_jumps=False)
    assert strict[1].quality[0] == Q.IMAGE_DQ
    bad = detector(tmp_path, 2, [10.0], meta={"exposure.truncated": "True"})
    assert catalog_curves([bad], stars[:1])[0].quality[0] == Q.EXPOSURE_PROBLEM


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"meta": {"model_type": "OtherModel"}}, "model_type"),
        ({"meta": {"instrument.detector": "WFI05"}}, "detector"),
        ({"meta": {"coordinates.reference_frame": "FK5"}}, "reference_frame"),
        ({"meta": {"product_type": "l3"}}, "product_type"),
        ({"meta": {"exposure.effective_exposure_time": "0"}}, "duration"),
        ({"meta": {"exposure.start_time": "2023-01-01T00:00:00"}}, "time differs"),
        ({"units": {"psf_flux": "Jy"}}, "unit"),
        ({"units": {"ra_psf": "rad"}}, "sky-coordinate units"),
        ({"label": np.array([1, 1], dtype=np.int32)}, "duplicate"),
        ({"image_flags": np.array([2.0, 4.0])}, "column type"),
    ],
)
def test_bad_catalog_rejected(tmp_path, kwargs, message):
    entry = detector(tmp_path, 1, [10, 11], **kwargs)
    with pytest.raises(IngestError, match=message):
        catalog_curves([entry], [Source("target", 10, 0)])


def test_comparison_stars_remove_throughput_without_diluting_target(tmp_path):
    products = []
    positions = 10 + np.arange(21) / 1000
    for i, factor in enumerate([1.0, 0.8, 1.1, 1.3], start=1):
        flux = np.full(21, factor * 1000.0)
        flux[0] *= 0.95 if i == 2 else 1
        bad = np.zeros(21, dtype=np.int32)
        if i == 4:
            bad[1:] = 2
        products.append(
            detector(tmp_path, i, positions, psf_flux=flux, image_flags=bad)
        )
    roster = [Source("science", 10.0, 0.0)]
    audit = {}
    (target,) = catalog_curves(products, roster, audit=audit)
    np.testing.assert_allclose(target.flux[:3], [1000, 950, 1000], rtol=1e-6)
    np.testing.assert_allclose(
        target.extras["ensemble_scale"], [1, 0.8, 1.1, 1], rtol=1e-6
    )
    np.testing.assert_array_equal(target.extras["ensemble_references"], [20, 20, 20, 0])
    assert target.error[1] > target.extras["raw_error"][1] / 0.8
    assert target.quality[-1] == Q.NO_ZERO_POINT and audit["corrected_exposures"] == 3
    assert audit["frames"][-1]["ensemble_status"] == "masked_no_zero_point"
    (raw,) = catalog_curves(products, roster, ensemble=False)
    np.testing.assert_allclose(raw.flux, [1000, 760, 1100, 1300])
    assert raw.valid.all()


def test_independent_pixel_phase_validation_preserves_injected_depth(tmp_path):
    rng = np.random.default_rng(41)
    n = 201
    products = []
    positions = 10.0 + np.arange(n) / 1000
    signal = np.ones(18)
    signal[7:10] = 0.95
    for i, depth in enumerate(signal):
        x, y = rng.uniform(0, 1, size=(2, n))
        intrinsic = np.full(n, 1000.0)
        intrinsic[0] *= depth
        intrinsic[1:4] *= rng.uniform(0.7, 1.3, size=3)
        measured = intrinsic * np.exp(
            0.036 * np.sin(2 * np.pi * x) + 0.012 * np.cos(2 * np.pi * y)
        )
        products.append(
            detector(
                tmp_path,
                i + 1,
                positions,
                psf_flux=measured,
                x_psf=100.0 + x,
                y_psf=200.0 + y,
            )
        )
    audit = {}
    (target,) = catalog_curves(products, [Source("target", 10.0, 0.0)], audit=audit)
    assert audit["phase_corrected_exposures"] >= 15
    assert np.all(target.valid)
    corrected = target.flux / np.median(target.flux[signal == 1])
    raw = target.extras["raw_flux"] / 1000
    assert np.std(corrected - signal) < 0.5 * np.std(raw - signal)
    assert np.median(corrected[signal < 1]) == pytest.approx(0.95, abs=0.008)
    np.testing.assert_allclose(
        target.flux * target.extras["ensemble_scale"], target.extras["raw_flux"]
    )


def test_lazy_loading_auto_targets_and_revision_keyed_resume(tmp_path):
    directory = tmp_path / "aligned"
    entries = [detector(tmp_path, i + 1, [10.0, 11.0, 12.0]) for i in range(3)]
    products = [entry[0] for entry in entries]
    calls = []

    def load(product):
        calls.append(("load", product.dataset))
        return tmp_path / product.filename

    def release(product, path):
        assert path.name == product.filename
        calls.append(("release", product.dataset))

    options = dict(
        load_product=load, release_product=release, limit=2, cache_dir=directory
    )
    initial = catalog_curves(products[:2], **options)
    assert len(initial) == 2 and initial[0].source.metadata["reference_label"] == 1
    assert calls == [
        (action, p.dataset) for p in products[:2] for action in ("load", "release")
    ]
    calls.clear()
    audit = {}
    replay = catalog_curves(products[:2], **options, audit=audit)
    assert not calls and audit["cache_hits"] == 2
    assert [c.source for c in initial] == [c.source for c in replay]
    roster = [c.source for c in initial]
    refreshed = catalog_curves(products, roster, **options, audit=audit)
    assert audit["cache_hits"] == 2 and calls == [
        ("load", products[2].dataset),
        ("release", products[2].dataset),
    ]
    np.testing.assert_array_equal(refreshed[0].flux[:2], initial[0].flux)
    calls.clear()
    revision = replace(products[2], archive_id="4")
    catalog_curves([*products[:2], revision], roster, **options, audit=audit)
    assert audit["cache_hits"] == 2 and len(calls) == 2
    calls.clear()
    for cache in directory.rglob("*.npz"):
        cache.write_bytes(b"interrupted")
    catalog_curves(products, roster, **options, audit=audit)
    assert audit["cache_hits"] == 0 and len(calls) == 6
    with pytest.raises(IngestError, match="Conflicting revisions"):
        catalog_curves([products[2], revision], roster, **options)


def test_cancellation_and_release_on_failure(tmp_path):
    p, path = detector(tmp_path, 1, [10.0])
    calls = []

    def stop():
        raise RuntimeError("cancel")

    with pytest.raises(RuntimeError, match="cancel"):
        catalog_curves([p], load_product=lambda p: calls.append("load"), cancel=stop)
    assert not calls
    path.write_bytes(b"truncated")
    with pytest.raises(IngestError, match="size"):
        catalog_curves(
            [p],
            load_product=lambda p: path,
            release_product=lambda p, f: calls.append(f),
        )
    assert calls == [path]
    with pytest.raises(IngestError, match="No detector"):
        catalog_curves([])
    with pytest.raises(IngestError, match="coordinates"):
        catalog_curves([(p, path)], [Source("unknown")])
    with pytest.raises(IngestError, match="Duplicate"):
        catalog_curves([(p, path)], [Source("a", 1, 0), Source("a", 2, 0)])


def test_separate_fields_on_one_detector_calibrate_independently(tmp_path):
    entries = []
    for j, center in enumerate([10.0, 80.0]):
        for i, factor in enumerate(([1, 0.8, 1.1], [1, 1.2, 0.9])[j]):
            p, path = detector(
                tmp_path,
                1 + 2 * i + j,
                center + np.arange(24) * 0.001,
                psf_flux=np.full(24, 1000.0 * factor),
            )
            entries.append((replace(p, ra=(center + i * 0.002)), path))
    audit = {}
    stars = [Source("one", 10, 0), Source("two", 80, 0)]
    first, second = catalog_curves(entries, stars, audit=audit)
    assert audit["fields"] == audit["fields_with_targets"] == 2
    assert audit["corrected_exposures"] == 6
    assert audit["quality_counts"]["MISSING"] == 6
    assert first.valid.tolist() == [True, False, True, False, True, False]
    assert second.valid.tolist() == [False, True, False, True, False, True]
    for curve in (first, second):
        np.testing.assert_allclose(curve.flux[curve.valid], 1000.0)


def test_duplicate_local_product_with_different_bytes_rejected(tmp_path):
    p, path = detector(tmp_path, 1, [10.0])
    changed = tmp_path / "changed.parquet"
    raw = path.read_bytes()
    changed.write_bytes(raw[:-1] + b"\x00")
    with pytest.raises(IngestError, match="Conflicting bytes"):
        catalog_curves([(p, path), (p, changed)], [Source("x", 10, 0)])


def _rolling_products(tmp_path):
    products = []
    # Consecutive dithers differ by more than the field radius, but every
    # center falls within it relative to the first observation. Catalog PSF
    # positions also vary slightly each epoch, so reselecting changes the key.
    for i, offset in enumerate([0, 40, -40, 35, -35, 30]):
        ra = 10.0 + np.arange(31) * 0.001 + i * 0.002 / 3600
        p, _ = detector(
            tmp_path, i + 1, ra, psf_flux=np.full(len(ra), 800.0 + 200.0 * i)
        )
        products.append(replace(p, ra=10 + offset / 3600))
    return products


def test_rolling_catalog_window_reuses_frozen_references_and_recalibrates(tmp_path):
    import shutil

    products = _rolling_products(tmp_path)
    cache = tmp_path / "matched"
    roster = [Source("star", 10.0, 0.0)]
    calls = []

    def load(product):
        calls.append(product.dataset)
        return tmp_path / product.filename

    def process(window, directory=cache):
        audit = {}
        (curve,) = catalog_curves(
            window,
            roster,
            cache_dir=directory,
            load_product=load,
            audit=audit,
        )
        return curve, audit

    first, before = process(products[:4])
    assert calls == [p.dataset for p in products[:4]]
    assert before["fields"] == 1 and before["corrected_exposures"] == 4
    calls.clear()
    shifted, after = process(products[1:5])
    assert calls == [products[4].dataset]
    assert after["cache_hits"] == 3 and after["restored_fields"] == 1
    assert before["comparison_fields"] == after["comparison_fields"]
    (field,) = after["comparison_fields"]
    assert (
        field["anchor"]["dataset"]
        == field["selected_from"]["dataset"]
        == products[0].dataset
    )
    assert field["anchor"]["revision"] == products[0].revision
    assert field["anchor"]["ra_deg"] == 10.0
    assert (
        field["anchor"]["sha256"]
        == hashlib.sha256((tmp_path / products[0].filename).read_bytes()).hexdigest()
    )
    assert len(field["positions_icrs_deg"]) == 30
    assert after["corrected_exposures"] == 4
    # Overlapping raw measurements are identical. The new median is based
    # only on the active window, and no seed exposure is counted twice.
    np.testing.assert_array_equal(
        first.extras["raw_flux"][1:], shifted.extras["raw_flux"][:-1]
    )
    np.testing.assert_array_equal(
        shifted.exposure_id, [p.dataset for p in products[1:5]]
    )
    assert not np.allclose(
        first.extras["ensemble_scale"][1:], shifted.extras["ensemble_scale"][:-1]
    )
    np.testing.assert_allclose(shifted.flux, np.sqrt(1200.0 * 1400.0))
    calls.clear()
    replay, audit = process(products[1:5])
    assert not calls and audit["cache_hits"] == 4
    np.testing.assert_array_equal(replay.flux, shifted.flux)
    np.testing.assert_array_equal(replay.error, shifted.error)
    # Independently rebuild with only the field manifest and current raw
    # measurements. The original anchor exposure has aged out.
    other = tmp_path / "independent"
    shutil.copytree(cache / "fields", other / "fields")
    rebuilt, audit = process(products[1:5], directory=other)
    assert calls == [p.dataset for p in products[1:5]]
    assert audit["cache_hits"] == 0 and audit["restored_fields"] == 1
    np.testing.assert_array_equal(rebuilt.flux, shifted.flux)
    np.testing.assert_array_equal(rebuilt.error, shifted.error)
    assert audit["comparison_fields"] == after["comparison_fields"]
    calls.clear()
    _, audit = process(products[:4])
    assert not calls and audit["cache_hits"] == 4


def test_rolling_catalog_registry_invalidation_and_corruption(tmp_path, monkeypatch):
    from app.roman import ingest_catalog

    products = _rolling_products(tmp_path)
    cache = tmp_path / "matched"
    roster = [Source("star", 10.0, 0.0)]
    calls = []

    def load(product):
        calls.append(product.dataset)
        return tmp_path / product.filename

    def process(epochs, sources=roster, **kwargs):
        calls.clear()
        audit = {}
        catalog_curves(
            epochs, sources, cache_dir=cache, load_product=load, audit=audit, **kwargs
        )
        return audit

    first = process(products[:4])
    assert first["cache_hits"] == 0
    changed = [products[1], replace(products[2], archive_id="800"), products[3]]
    audit = process(changed)
    assert calls == [products[2].dataset] and audit["cache_hits"] == 2
    # A revised seed is checked even if the original exposure is later in
    # the iterable. Preserve the original run's other instrument settings.
    updated_origin = replace(products[0], archive_id="810")
    audit = process([products[1], updated_origin])
    assert audit["invalidated_fields"] == 1
    assert audit["comparison_fields"][0]["anchor"]["dataset"] == products[1].dataset
    (registry,) = (cache / "fields").glob("*.json")
    corrupted = json.loads(registry.read_text())
    corrupted["payload"]["fields"][0]["positions_icrs_deg"][0][0] += 1
    registry.write_text(json.dumps(corrupted))
    audit = process(products[:3])
    assert audit["invalidated_fields"] == 1 and audit["restored_fields"] == 0
    assert audit["comparison_fields"] == first["comparison_fields"]
    for options in (
        {"allow_recovered_jumps": False},
        {"max_separation_arcsec": 0.05},
        {"sources": [Source("other", 10.001, 0.0)]},
        {"ensemble": False},
    ):
        changed = process(products[:3], **options)
        assert changed["restored_fields"] == 0
        assert changed["cache_hits"] == 0
    monkeypatch.setattr(ingest_catalog, "_CACHE_VERSION", "future-test-version")
    changed = process(products[:3])
    assert changed["cache_hits"] == changed["restored_fields"] == 0


def test_rolling_manifest_without_anchor_rebuilds_exactly_and_fails_closed(tmp_path):
    from app.roman import files

    products = _rolling_products(tmp_path)
    roster = [Source("star", 10.0, 0.0)]
    audit = {}

    def run(window, *, records=None, cache=None, targets=roster):
        (curve,) = catalog_curves(
            window,
            targets,
            cache_dir=cache,
            comparison_fields=records,
            load_product=lambda p: tmp_path / p.filename,
            audit=audit,
        )
        return curve

    run(products[:4], cache=tmp_path / "matched")
    current = run(products[1:5], cache=tmp_path / "matched")
    records = json.loads(json.dumps(audit["comparison_fields"]))
    assert not audit["comparison_replay"]
    (tmp_path / products[0].filename).unlink()
    restored = run(products[1:5], records=records)
    assert audit["comparison_replay"] and audit["comparison_fields"] == records
    assert (
        current.metadata["comparison_fields_sha256"]
        == restored.metadata["comparison_fields_sha256"]
    )
    np.testing.assert_array_equal(current.flux, restored.flux)
    np.testing.assert_array_equal(current.error, restored.error)
    with pytest.raises(IngestError, match="original target roster"):
        run(products[1:5], records=records, targets=[Source("different", 10.0, 0.0)])
    with pytest.raises(IngestError, match="pointing"):
        run([replace(products[2], ra=225.0)], records=records)
    with pytest.raises(IngestError, match="different product revision"):
        run([replace(products[0], archive_id="924")], records=records)
    with pytest.raises(IngestError, match="nonempty"):
        run(products[1:5], records=[])
    records[0]["positions_icrs_deg"][0][1] = -300.0
    with pytest.raises(IngestError, match="checksum"):
        run(products[1:5], records=records, cache=tmp_path / "matched")
    records[0].pop("sha256")
    records[0]["sha256"] = files.digest(records[0])
    with pytest.raises(IngestError, match="positions"):
        run(products[1:5], records=records)


def test_reference_selection_can_follow_a_sparse_anchor(tmp_path):
    products = _rolling_products(tmp_path)
    sparse, _ = detector(tmp_path, 1, [10.0, 10.001])
    products[0] = sparse
    roster = [Source("science", 10.0, 0.0)]
    audit = {}
    calls = []

    def load(product):
        calls.append(product.dataset)
        return tmp_path / product.filename

    options = dict(cache_dir=tmp_path / "matched", load_product=load, audit=audit)
    catalog_curves(products[:5], roster, **options)
    (record,) = audit["comparison_fields"]
    assert record["anchor"]["dataset"] == sparse.dataset
    assert record["selected_from"]["dataset"] == products[1].dataset
    calls.clear()
    catalog_curves(products[2:6], roster, **options)
    assert calls == [products[5].dataset]
    assert audit["cache_hits"] == 3 and audit["comparison_fields"] == [record]
    assert audit["corrected_exposures"] == 4


def test_explicitly_frozen_automatic_targets_survive_window_shift(tmp_path):
    products = _rolling_products(tmp_path)
    audit = {}
    calls = []

    def load(product):
        calls.append(product.dataset)
        return tmp_path / product.filename

    options = dict(
        cache_dir=tmp_path / "matched", load_product=load, audit=audit, limit=2
    )
    curves = catalog_curves(products[:4], **options)
    records = audit["comparison_fields"]
    assert len(records[0]["positions_icrs_deg"]) >= 12
    calls.clear()
    replay = catalog_curves(products[:4], comparison_fields=records, **options)
    assert not calls
    np.testing.assert_array_equal(curves[0].flux, replay[0].flux)
    sources = [c.source for c in curves]
    catalog_curves(products[1:5], sources, **options)
    assert calls == [products[4].dataset]
    assert audit["comparison_fields"] == records and audit["cache_hits"] == 3


def test_early_nonstellar_reference_pool_remains_excluded_on_replay(tmp_path):
    products = _rolling_products(tmp_path)[:5]
    # These centroids can match later reference positions. Their own first
    # exposure did not support a comparison selection, so it must stay masked.
    products[0], _ = detector(
        tmp_path,
        1,
        10 + np.arange(31) * 0.001,
        is_extended=np.arange(31) != 0,
    )
    sources = [Source("star", 10.0, 0.0)]
    cache = tmp_path / "matched"
    audit = {}
    pairs = [(p, tmp_path / p.filename) for p in products]
    (first,) = catalog_curves(pairs, sources, audit=audit, cache_dir=cache)
    assert first.quality[0] == Q.NO_ZERO_POINT
    records = audit["comparison_fields"]
    assert records[0]["unseeded_revisions"] == [products[0].revision]
    (reloaded,) = catalog_curves(products, sources, audit=audit, cache_dir=cache)
    assert audit["cache_hits"] == len(products)
    (fresh,) = catalog_curves(pairs, sources, comparison_fields=records)
    for c in (reloaded, fresh):
        np.testing.assert_array_equal(c.quality, first.quality)
        np.testing.assert_array_equal(c.flux, first.flux)
        np.testing.assert_array_equal(c.error, first.error)


def test_rolling_overlapping_fields_keep_original_center_precedence(tmp_path):
    products = _rolling_products(tmp_path)[:4]
    products = [
        replace(p, ra=10.0 + offset / 3600)
        for p, offset in zip(products, [0, 100, 50, 105], strict=True)
    ]
    sources = [Source("star", 10.0, 0.0)]
    cache = tmp_path / "matched"
    audit = {}
    options = dict(load_product=lambda p: tmp_path / p.filename, audit=audit)
    catalog_curves(products[:3], sources, cache_dir=cache, **options)
    assert audit["fields"] == 2
    # The first frame of the new window belongs to field B. The middle
    # frame is in both footprints and retains its original field A.
    catalog_curves(products[1:], sources, cache_dir=cache, **options)
    assert audit["cache_hits"] == 2 and audit["restored_fields"] == 2
    anchors = [products[i].dataset for i in (1, 0, 1)]
    assert [frame["field_anchor"] for frame in audit["frames"]] == anchors
    records = audit["comparison_fields"]
    catalog_curves(products[1:], sources, comparison_fields=records, **options)
    assert [frame["field_anchor"] for frame in audit["frames"]] == anchors
