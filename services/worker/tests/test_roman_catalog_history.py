"""VIRAC2 historical checks use mocked archive calls throughout."""

from __future__ import annotations

import csv
import io
import json

import numpy as np
import pytest

from app.roman import historical as history
from app.roman import catalog_sources
from app.roman.models import Source

SID = "13558764008289"
TARGET = Source("private target", 268, -29, metadata={"f146_mag": 18.3})
ROW = dict(
    source_id=SID,
    catalog="ESO VIRAC2",
    name="VIRAC2 " + SID,
    ra_deg=268,
    dec_deg=-29,
    ref_epoch=2014.0,
    pmra_masyr=0,
    pmdec_masyr=0,
    separation_arcsec=0.0,
    check_status="ok",
)
CATALOGS = dict(
    target=dict(ra_deg=268, dec_deg=-29, comparison_jyear=2026.5),
    host=dict(ROW, status="candidate"),
    neighbors=[],
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*a, **kw):
        pytest.fail("No network call expected")

    monkeypatch.setattr(catalog_sources.requests.Session, "get", unexpected)


def measurements(nights=72, period=0.2717101, copies=3):
    rng = np.random.default_rng(2442625)
    centers = (
        np.sort(rng.choice(300, size=nights, replace=False))
        + 56000
        + rng.uniform(-0.18, 0.18, nights)
    )
    rows = []
    for day in centers:
        for j in range(copies):
            t = day + j * 0.0005
            mag = (
                16.7
                + 0.24 * np.sin(2 * np.pi * (t - centers[0]) / period)
                + rng.normal(0, 0.02)
            )
            rows.append(
                dict(
                    sourceid=SID,
                    catid=str(100000 + len(rows)),
                    mjdobs=t,
                    filter="Ks",
                    mag=mag,
                    emag=0.02,
                    phot_flag=0,
                    ambiguous_match=0,
                )
            )
    return rows


def archive(monkeypatch, rows, status=200):
    data = io.StringIO()
    writer = csv.DictWriter(data, fieldnames=history._COLUMNS.split(","))
    writer.writeheader()
    writer.writerows(rows)
    calls = []

    class Result:
        status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def iter_content(self, size):
            yield data.getvalue().encode()

    def get(session, endpoint, *, params, timeout, stream, allow_redirects):
        assert endpoint == "https://archive.eso.org/tap_cat/sync"
        assert not session.trust_env and stream and not allow_redirects
        assert 0 < timeout[1] <= 15
        assert params == history._epoch_query(SID).params
        assert params["query"].endswith("WHERE sourceid=" + SID)
        assert "private target" not in str(params)
        calls.append(params)
        return Result()

    monkeypatch.setattr(catalog_sources.requests.Session, "get", get)
    return calls


def test_requires_explicit_consent_unambiguous_virac_id_and_verified_target():
    assert history.check_history(TARGET, CATALOGS)["status"] == "offline"
    assert history.check_history(TARGET, {}, online=True)["status"] == "no_counterpart"
    assert (
        history.check_history(Source("other", 267, -29), CATALOGS, online=True)[
            "status"
        ]
        == "invalid_catalog"
    )
    bad = dict(CATALOGS, host=dict(CATALOGS["host"], source_id="bad identifier"))
    assert (
        history.check_history(TARGET, bad, online=True)["status"] == "invalid_catalog"
    )
    mixed = dict(CATALOGS, neighbors=[dict(ROW, source_id="123456")])
    assert history.check_history(TARGET, mixed, online=True)["status"] == "ambiguous"
    distant = dict(
        CATALOGS,
        host={"status": "unresolved"},
        neighbors=[dict(ROW, dec_deg=-29 + 1 / 3600, separation_arcsec=1.0)],
    )
    assert (
        history.check_history(TARGET, distant, online=True)["status"]
        == "no_counterpart"
    )
    with pytest.raises(ValueError):
        history.check_history(TARGET, CATALOGS, online="false")


def test_recovers_irregular_grouped_signal_keeps_aliases_and_evidence(
    monkeypatch, tmp_path
):
    rows = measurements()
    rows.extend(
        [
            dict(rows[0], phot_flag=1),
            dict(rows[1], ambiguous_match=1),
            dict(rows[2], filter="J"),
            dict(rows[3], emag=0),
            dict(rows[4]),
        ]
    )
    calls = archive(monkeypatch, rows)
    response = history.check_history(TARGET, CATALOGS, online=True, cache_dir=tmp_path)
    json.dumps(response, allow_nan=False)
    assert response["status"] == "periodic_lead"
    assert response["association"] == "candidate"
    assert response["groups"] == 72 and response["samples"] == 216
    series = history.history_series(response)
    assert len(series["time_mjd"]) == 216 and len(series["grouped_mag"]) == 72
    assert np.all(np.diff(series["time_mjd"]) > 0)
    assert np.all(series["grouped_error_mag"] >= 0.02 / np.sqrt(3) - 1e-12)
    assert all(len(a) == 0 for a in history.history_series({}).values())
    assert response["period_days"] == pytest.approx(0.2717101, abs=0.00002)
    assert response["period_hours"] == pytest.approx(0.2717101 * 24, abs=0.0005)
    assert response["grouped_fap"] < 0.01 and response["loo_prediction_gain"] > 0
    assert response["excluded"] == dict(
        other_filter=1, missing=1, flagged=2, duplicate=1
    )
    assert {
        "sidereal_day_lower",
        "sidereal_day_upper",
        "half_period",
        "double_period",
    } <= {a["kind"] for a in response["aliases"]}
    assert "url" in response["checks"][0] and "sha256" in response["checks"][0]
    assert all("fap" not in p for p in response["peaks"])
    cached = history.check_history(TARGET, CATALOGS, cache_dir=tmp_path, online=True)
    assert cached["checks"][0]["origin"] == "cache"
    snapshot = json.loads(json.dumps(response["snapshot"]))
    replay = history.check_history(TARGET, CATALOGS, snapshot=snapshot)
    assert replay["peaks"] == response["peaks"] and len(calls) == 1
    snapshot["rows"][0]["mag"] -= 0.01
    with pytest.raises(ValueError, match="checksum"):
        history.check_history(TARGET, CATALOGS, snapshot=snapshot)


def test_unique_ir_counterpart_with_ambiguous_gaia_and_sampling_limits(monkeypatch):
    archive(monkeypatch, measurements(nights=8, copies=25))
    catalogs = dict(
        CATALOGS,
        host=dict(status="ambiguous"),
        neighbors=[ROW, dict(name="Gaia", catalog="Gaia DR3", separation_arcsec=0.06)],
    )
    result = history.check_history(TARGET, catalogs, online=True)
    assert (
        result["association"] == "ambiguous" and result["status"] == "insufficient_data"
    )
    assert result["groups"] == 8 and result["samples"] == 200
    assert result["period_hours"] is None and result["grouped_fap"] is None
    assert any("blend" in flag for flag in result["flags"])


def test_virac2_stored_under_gaia_host_and_missing_quality_are_handled(monkeypatch):
    rows = measurements(nights=25, copies=1)
    for row in rows:
        row["mag"] = 16.7
    rows[-1]["ambiguous_match"] = None
    archive(monkeypatch, rows)
    paired = dict(
        CATALOGS,
        host=dict(status="candidate", catalog="Gaia DR4", virac2_counterpart=ROW),
    )
    result = history.check_history(TARGET, paired, online=True)
    assert result["source_id"] == SID and result["groups"] == 24
    assert result["status"] == "insufficient_data"


@pytest.mark.parametrize(
    "failure", ["service", "wrong_source", "conflicting_duplicate", "truncated"]
)
def test_unusable_archive_evidence_never_gives_a_period(monkeypatch, failure):
    rows = measurements(nights=22, copies=1)
    if failure == "wrong_source":
        rows[0]["sourceid"] = "555555"
    if failure == "conflicting_duplicate":
        rows.append(dict(rows[0], mag=13))
    if failure == "truncated":
        rows = rows * 200
    archive(monkeypatch, rows, status=503 if failure == "service" else 200)
    result = history.check_history(TARGET, CATALOGS, online=True)
    assert result["status"] == "unavailable" and result["grouped_fap"] is None
    assert not result["peaks"]


def test_link_closest_binary_to_independent_half_period(monkeypatch):
    archive(monkeypatch, measurements())
    report = dict(
        name="OGLE-BLG-ECL-123456",
        period_days=0.5434221,
        classification="eclipsing_binary",
        catalog="OGLE bulge",
        separation_arcsec=0.11,
    )
    unrelated = dict(report, name="unrelated", separation_arcsec=4.8)
    result = history.check_history(
        TARGET, dict(CATALOGS, matches=[report, unrelated]), online=True
    )
    assert len(result["known_period_matches"]) == 1
    match = result["known_period_matches"][0]
    assert match["relation"] == "half_period"
    assert abs(match["delta_seconds"]) < 1
    assert any(report["name"] in f for f in result["flags"])
