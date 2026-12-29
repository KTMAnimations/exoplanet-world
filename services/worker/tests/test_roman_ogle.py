"""Optical phase forecasts, eligibility, measurement quality and persistence."""

from dataclasses import replace
import io
import json
from unittest.mock import patch
import zipfile

from astropy.time import Time
import numpy as np
import pytest
import requests

from app.roman import ogle, service
from app.roman.files import digest, record
from app.roman.models import LightCurve, Source
from app.roman.pipeline import execute
from app.roman.review import extra, save_extra
from app.roman.workspace import Conflict, Workspace

NAME = "OGLE-BLG-ECL-123456"
MATCH = dict(
    catalog="OGLE bulge",
    classification="eclipsing_binary",
    name=NAME,
    table="J/AcA/66/405/ident",
    parameter_table="J/AcA/66/405/ecl",
    check_status="ok",
    parameter_status="ok",
    epoch_definition="primary eclipse",
    epoch=2457000.25,
    period_days=0.55,
    time_system="HJD",
    separation_arcsec=0.12,
    ra_deg=270.0,
    dec_deg=-30.0,
)
CAT = {"matches": [MATCH], "status": "possible_match", "checks": []}
SIGNAL = dict(time_system="BJD_TDB", band="F146", kind="transit")


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Unexpected live request")

    monkeypatch.setattr(ogle.requests, "get", reject)


def shape(phase):
    return 0.26 * np.cos(4 * np.pi * phase) + 0.08 * np.cos(2 * np.pi * phase)


def raw_data(last=2024, drift=True):
    rng = np.random.default_rng(58241)
    rows = []
    for i in range(last - 2009):
        t = Time(f"{2010 + i}-06-01", scale="utc").jd
        phase = (np.arange(384) + 0.5) / 384
        times = MATCH["epoch"] + MATCH["period_days"] * (
            np.floor((t - MATCH["epoch"]) / MATCH["period_days"])
            + phase
            + np.arange(384) % 40
        )
        shift = -0.00074 * max(i - 4, 0) ** 2 if drift else 0.0
        mag = 18.5 + shape(phase - shift) + rng.normal(0, 0.002, len(times))
        rows.extend(f"{x:.9f} {y:.6f} 0.012\n" for x, y in zip(times, mag))
    return "".join(rows).encode()


def example(n=36):
    times = 2461313.0 + np.arange(n) * 0.015
    hjd = ogle._heliocentric(times, 270.0, -30.0)
    phase = (hjd - MATCH["epoch"]) / MATCH["period_days"] + 0.107
    flux = 0.2 + 10.0 ** (-0.4 * shape(phase))
    return LightCurve(
        source=Source("Private", 270.0, -30.0),
        time=times,
        flux=flux,
        error=np.full(n, 0.02),
        quality=np.zeros(n, dtype=int),
        exposure_s=np.full(n, 66.0),
        band=np.full(n, "F146"),
        time_system="BJD_TDB",
        exposure_id=np.array(
            [f"r01420{i // 4:014d}_{1 + i % 4:04d}_wfi06_f146" for i in range(n)]
        ),
    )


def compare(tmp, curve, **kw):
    return ogle.check_ogle(curve, SIGNAL, CAT, cache_dir=tmp, **kw)


def prepared(tmp, raw):
    path = tmp / "ogle-iv" / (NAME + ".dat")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


@pytest.mark.parametrize(
    "override",
    [
        {"parameter_table": "other"},
        {"period_days": 0},
        {"separation_arcsec": 1.01},
        {"ra_deg": -1},
        {"name": "OGLE-BLG-ECL-123456/other"},
        {"name": "OGLE-BLG-ECL-12345١"},
        {"parameter_status": "missing"},
        {"check_status": "failed"},
        {"time_system": "MJD_UTC"},
        {"epoch_definition": "secondary minimum"},
        {"epoch": True},
        {"dec_deg": float("nan")},
    ],
)
def test_only_exact_type(override):
    assert ogle.candidate({"matches": [{**MATCH, **override}]}, SIGNAL) is None


def test_unique_match_and_clock():
    assert ogle.candidate(CAT, SIGNAL) == MATCH
    assert ogle.candidate(CAT, {**SIGNAL, "time_system": "MJD_UTC"}) is None
    assert (
        ogle.candidate(
            {"matches": [MATCH, dict(MATCH, name="OGLE-BLG-ECL-654321")]}, SIGNAL
        )
        is None
    )
    assert ogle.candidate({}, SIGNAL) is None
    assert ogle.candidate(CAT, None) is None


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"x",
        b"25000 18 .1",
        b"2457884 18 nan",
        b"2457884 18 .1 extra",
        b"2457884 18 .1\n1 2",
        b"# OGLE\n2457222 17.1 .032\n",
    ],
)
def test_bad_optical_rows(body):
    with pytest.raises(ValueError):
        ogle._read(body)


def test_duplicate_hjd_errors_and_large_input(monkeypatch):
    n, t, m, e = ogle._read(
        b"2457834.1 17 .18\n2457834.1 18 .07\n2457835 16 .2\n2457850 18 0\n2457822 19 .04"
    )
    assert (
        n == 5
        and list(t) == [2457822, 2457834.1]
        and list(m) == [19, 18]
        and list(e) == [0.04, 0.07]
    )
    monkeypatch.setattr(ogle, "_MAX_ROWS", 1)
    with pytest.raises(ValueError):
        ogle._read(b"2457321 16 .1\n2457678 16 .1")


def test_download_is_explicit_and_fixed(tmp_path):
    curve = example()
    with pytest.raises(ValueError, match="Offline"):
        compare(tmp_path, curve, online=False)
    with pytest.raises(ValueError, match="Specify"):
        compare(tmp_path, curve, online="false")
    with patch.object(ogle.requests, "get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [b"2458548 16 .05\n"]
        result = compare(tmp_path, curve, online=True)
    assert get.call_args.args == (ogle._BASE + "phot_ogle4/I/" + NAME + ".dat",)
    assert get.call_args.kwargs["allow_redirects"] is False
    assert result["status"] == "insufficient"
    assert result["sha256"] == compare(tmp_path, curve, online=False)["sha256"]


def test_failed_refresh_preserves_good_file(tmp_path, monkeypatch):
    cache = prepared(tmp_path, b"2457884 16 .1\n")
    with patch.object(ogle.requests, "get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 302
        with pytest.raises(ValueError, match="unavailable"):
            compare(tmp_path, example(), online=True)
        response.status_code = 200
        response.iter_content.return_value = [b"<html>error</html>"]
        with pytest.raises(ValueError, match="HJD"):
            compare(tmp_path, example(), online=True)
        monkeypatch.setattr(ogle, "_BYTES", 16)
        response.iter_content.return_value = [b"2457884 16 .1\n"] * 2
        with pytest.raises(ValueError, match="MiB"):
            compare(tmp_path, example(), online=True)
        get.side_effect = requests.Timeout("do not expose details")
        with pytest.raises(ValueError, match="failed"):
            compare(tmp_path, example(), online=True)
    assert cache.read_bytes() == b"2457884 16 .1\n"


def test_held_out_seasons_are_earlier_than_roman_and_fit_is_optical_only(tmp_path):
    c = example()
    prepared(tmp_path, raw_data() + b"2461313.55 13 .01\n")
    a = compare(tmp_path, c, online=False)
    b = compare(tmp_path, replace(c, flux=c.flux[::-1]), online=False)
    assert a["status"] == "compared"
    assert a["used"] == 15 * 384 and a["rows"] == a["used"] + 1
    assert a["last_hjd"] < min(c.time)
    assert a["selected_model"] == b["selected_model"] != "catalog"
    assert a["backtests"] == b["backtests"] and len(a["backtests"]) >= 3
    assert all(s["year"] - s["last_training_year"] >= 2 for s in a["backtests"])
    assert a["observations"] == 36 and a["visits"] == 9
    model = {r["method"]: r for r in a["models"]}
    selected = model[a["selected_model"]]
    assert (
        selected["pearson"] > 0.96 and selected["pearson"] > model["catalog"]["pearson"]
    )
    assert selected["omitted_visit_rms_fraction"] < a["constant_omitted_rms_fraction"]
    assert [r["phase_shift"] for r in a["models"]] == [
        r["phase_shift"] for r in b["models"]
    ]
    assert all(r["scale"] >= 0 for r in b["models"])
    assert len(a["samples"]) == 36 and a["samples"][0]["time"] == c.time[0]
    assert a["catalog_sha256"] == digest(CAT)
    json.dumps(a, allow_nan=False)


def test_no_measurements_or_unsupported_clocks_do_not_request_data(tmp_path):
    c = example()
    assert compare(tmp_path, example(11), online=True)["status"] == "insufficient"
    assert (
        compare(tmp_path, replace(c, time=c.time - 4400), online=True)["status"]
        == "insufficient"
    )
    assert (
        compare(tmp_path, replace(c, flux=np.zeros(36)), online=True)["status"]
        == "insufficient"
    )
    assert (
        compare(tmp_path, replace(c, flux=np.ones(36)), online=True)["status"]
        == "insufficient"
    )
    with pytest.raises(ValueError):
        compare(tmp_path, replace(c, time_system="MJD_UTC"), online=True)
    with pytest.raises(ValueError):
        compare(tmp_path, replace(c, source=Source("Missing")), online=True)


def test_catalog_only_and_no_visit_control(tmp_path):
    prepared(tmp_path, raw_data(last=2015))
    c = example()
    data = compare(tmp_path, replace(c, exposure_id=None), online=False)
    assert data["selected_model"] == "catalog" and len(data["models"]) == 1
    assert (
        data["visits"] == 0 and data["models"][0]["omitted_visit_rms_fraction"] is None
    )
    assert data["models"][0]["median_backtest_error_minutes"] is None
    assert all(s["visit"] is None for s in data["samples"])


def test_insufficient_template_and_coverage(tmp_path):
    raw = "".join(f"{2457884 + i} 16 .1\n" for i in range(300)).encode()
    prepared(tmp_path, raw)
    assert compare(tmp_path, example(), online=False)["status"] == "insufficient"
    c = example()
    q = c.quality.copy()
    q[:25] = 1
    assert (
        compare(tmp_path, replace(c, quality=q), online=False)["status"]
        == "insufficient"
    )
    c = replace(c, time=np.repeat(c.time[::4], 4))
    assert compare(tmp_path, c, online=False)["observations"] == 9


def test_queued_review_is_retained_only_with_associated_snapshot(tmp_path):
    from test_roman_workspace import as_csv
    from app.roman.benchmark import demo_curve

    w = Workspace(tmp_path, hosted=True)
    curve = demo_curve(days=12)
    table = as_csv(
        replace(
            curve, time_system="BJD_TDB", time=curve.time - curve.time.min() + 2461300.0
        )
    ).splitlines()
    raw = (
        "\n".join([table[0] + ",ra_deg,dec_deg"] + [r + ",270,-30" for r in table[1:]])
        + "\n"
    )
    run = w.create({"mode": "upload", "light_curve_csv": raw, "search": "transit"})[
        "id"
    ]
    assert execute(w, run)["state"] == "complete"
    rid = w.detail(run)["results"][0]["id"]
    work = w.path(run)
    rev, _, _ = record(work, rid)
    with pytest.raises(ValueError):
        service.enqueue(w, run, rid, {"action": "ogle"})
    save_extra(work, rid, {"catalogs": CAT})
    assert w.result(run, rid)["can_check_ogle"]
    with pytest.raises(ValueError):
        service.enqueue(w, run, rid, {"action": "ogle", "url": "unknown"})
    service.enqueue(w, run, rid, {"action": "ogle"})
    with pytest.raises(Conflict):
        service.enqueue(w, run, rid, {"action": "ogle"})
    with patch.object(ogle, "_download", return_value=raw_data(last=2015)):
        service.run_one(work, rid)
    detail = w.result(run, rid)
    assert detail["activity"]["state"] == "complete"
    assert detail["ogle"]["status"] == "compared" and "samples" not in detail["ogle"]
    saved = extra(rev, rid)["ogle"]
    assert "ogle" in detail["plots"]
    with zipfile.ZipFile(io.BytesIO(w.export(run, rid))) as z:
        assert z.testzip() is None and "ogle.png" in z.namelist()
        assert (
            json.loads(z.read("metadata.json"))["context"]["ogle"]["samples"]
            == saved["samples"]
        )
    save_extra(work, rid, {"catalogs": {"status": "incomplete", "checks": []}})
    assert not w.result(run, rid)["can_check_ogle"]
    assert w.result(run, rid)["ogle"] is None
    with pytest.raises(Conflict):
        save_extra(work, rid, {"ogle": saved})
    assert any(
        json.loads(f.read_text()).get("ogle") == saved
        for f in (rev / "history" / rid).glob("*.json")
    )
