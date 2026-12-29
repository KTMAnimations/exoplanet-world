"""Offline scientific regression cases for the Roman catalog checks."""

import csv
from datetime import datetime, timedelta, timezone
import io
import json

import pytest
from astropy.time import Time

from app.roman import catalog_ogle
from app.roman import catalog_sources as sources
from app.roman.catalogs import check_catalogs, load_snapshot
from app.roman.models import Source

TARGET = Source("private target", 0, 0)
SIGNAL = dict(
    kind="transit",
    period_days=2.5,
    epoch=2461200.25,
    duration_hours=2.5,
    epoch_err_days=0.0003,
    period_err_days=0.000001,
    time_system="BJD_TDB",
    depth=0.01,
    depth_err=0.0002,
    band="F146",
)
STAR_ID = "4056562118221482112"
PLANET = dict(
    name="test b",
    ra_deg=0,
    dec_deg=0,
    classification="planet",
    epoch=2458700.25,
    period_days=2.5,
    epoch_err_days=0.0002,
    period_err_days=0.0000001,
    time_system="BJD_TDB",
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A default catalog check must be offline")

    monkeypatch.setattr(sources.requests.Session, "get", unexpected)


def local(*rows, age_days=0):
    timestamp = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
    return dict(
        catalog="Follow-up",
        reference="observer log revision 2",
        retrieved_at=timestamp,
        rows=list(rows),
    )


def run(*rows, source=TARGET, signal=SIGNAL, age_days=0, **options):
    result = check_catalogs(
        source, signal, snapshots=[local(*rows, age_days=age_days)], **options
    )
    json.dumps(result, allow_nan=False)
    return result


def test_default_offline_empty_and_missing_coordinates():
    result = check_catalogs(TARGET, SIGNAL)
    assert result["status"] == "incomplete"
    assert result["coverage"] == "none"
    assert all(c["status"] == "not_checked" for c in result["checks"])
    result = check_catalogs(Source("synthetic"), SIGNAL, online=True)
    assert result["status"] == "missing_coordinates"
    assert result["checks"] == [] and result["snapshots"] == []
    with pytest.raises(ValueError):
        check_catalogs(TARGET, SIGNAL, online="false")
    with pytest.raises(ValueError):
        check_catalogs(TARGET, SIGNAL, timeout_s=0)


@pytest.mark.parametrize(
    ("changes", "relation", "status"),
    [
        ({}, "same_ephemeris", "matched"),
        ({"period_days": 5.0}, "harmonic", "possible_match"),
        ({"period_days": 1.25}, "harmonic", "possible_match"),
        ({"period_days": 3.01}, "different_period", "incomplete"),
        ({"period_days": 2.50001}, "period_tension", "possible_match"),
        ({"period_err_days": 0.0004}, "phase_unconstrained", "possible_match"),
        ({"period_err_days": None}, "unquantified_drift", "possible_match"),
        ({"epoch": 2458700.75}, "different_phase", "possible_match"),
        ({"epoch": None}, "period_only", "possible_match"),
        ({"time_system": "BJD"}, "period_only", "possible_match"),
        ({"time_system": "HJD_UTC"}, "period_only", "possible_match"),
        ({"time_system": "JD_TDB"}, "period_only", "possible_match"),
        ({"ra_deg": 0.6 / 3600}, "same_ephemeris", "possible_match"),
        ({"classification": "false_positive"}, "same_ephemeris", "matched"),
        ({"classification": "microlensing"}, "different_phenomenon", "incomplete"),
    ],
)
def test_concordance_requires_spatial_period_and_epoch_evidence(
    changes, relation, status
):
    result = run(dict(PLANET, **changes))
    row = result["matches"][0]
    assert (result["status"], row["relation"]) == (status, relation)
    assert result["coverage"] == "partial"
    assert "novel" not in result
    if changes.get("classification") == "false_positive":
        assert any("false-positive" in f for f in result["flags"])


def test_single_epoch_and_time_systems_are_not_silently_mixed():
    signal = dict(SIGNAL, kind="single_dip", period_days=None)
    assert run(PLANET, signal=signal)["matches"][0]["relation"] == "single_epoch"
    event = dict(PLANET, time_system="JD_UTC")
    signal = dict(SIGNAL, time_system="MJD_UTC", epoch=SIGNAL["epoch"] - 2400000.5)
    assert run(event, signal=signal)["status"] == "matched"
    assert (
        run(PLANET, signal=signal)["matches"][0]["comparison"]["comparable_times"]
        is False
    )


def test_measured_independent_event_conflict_downgrades_agreeing_linear_fit():
    timing = dict(
        status="measured", epoch=2461202.79, err_minus_minutes=1, err_plus_minutes=2
    )
    signal = dict(
        SIGNAL,
        events=[
            dict(cycle=0, epoch=2461200.25),
            dict(cycle=1, epoch=2461202.75, timing=timing),
        ],
    )
    result = run(PLANET, signal=signal)
    row = result["matches"][0]
    assert result["status"] == "possible_match"
    assert row["relation"] == "event_timing_conflict"
    assert row["comparison"]["event_timing"]["measured_epochs"] == 1
    assert row["comparison"]["event_timing"]["discrepant_cycles"] == [1]
    assert "events" not in result["compared_signal"]


def test_anomaly_uses_own_epoch_and_width_in_mixed_jd_formats():
    signal = dict(
        kind="microlensing",
        epoch=61199.75,
        time_system="MJD_UTC",
        duration_hours=500,
        anomalies=[
            dict(epoch=61199.1, duration_hours=0.5),
            dict(epoch=61199.9, duration_hours=0.5),
        ],
    )
    report = dict(
        name="anomaly",
        classification="microlensing_anomaly",
        ra_deg=0,
        dec_deg=0,
        epoch=2461200.40,
        time_system="JD_UTC",
    )
    row = run(report, signal=signal)["matches"][0]
    assert (
        row["relation"] == "possible_event"
        and row["comparison"]["anomaly_epoch"] == 61199.9
    )
    assert (
        run(dict(report, epoch=2461200.42), signal=signal)["matches"][0]["relation"]
        == "different_event"
    )


def test_lensing_epoch_match_and_anomaly_have_distinct_meanings():
    signal = dict(
        SIGNAL,
        kind="short_lens",
        period_days=None,
        depth=None,
        anomalies=[dict(epoch=2461200.33)],
    )
    lens = dict(
        name="survey 101",
        classification="microlensing",
        ra_deg=0,
        dec_deg=0,
        epoch=2461200.25,
        time_system="BJD_TDB",
        t_e_days=0.4,
    )
    anomaly = dict(
        lens,
        name="survey 101 anomaly",
        classification="microlensing_anomaly",
        epoch=2461200.33,
    )
    other = dict(lens, name="survey 022", epoch=2461192.25)
    result = run(lens, anomaly, other, signal=signal)
    assert [r["relation"] for r in result["matches"]] == [
        "same_event",
        "possible_event",
        "different_event",
    ]
    assert any("unreported anomaly" in f for f in result["flags"])
    assert any(c["catalog"] == "NASA ML" for c in result["checks"])


def test_precision_pmra_cosdec_seam_and_unknown_motions():
    target = Source("high latitude", 0.0, 60.0)
    # Ten years at +100 mas/yr of mu_alpha* moves two arcseconds in RA at Dec 60.
    star = dict(
        name="PM host",
        classification="star",
        ra_deg=360 - 2 / 3600,
        dec_deg=60,
        pmra_masyr=100,
        pmdec_masyr=0,
        ref_epoch=2017.5,
    )
    result = run(star, source=target, observed_jyear=2027.5)
    assert result["host"]["status"] == "candidate"
    assert result["host"]["separation_arcsec"] < 1e-5
    target = Source(
        "target",
        360 - 2 / 3600,
        60,
        dict(ref_epoch=2017.5, pmra_masyr=100, pmdec_masyr=0),
    )
    result = run(dict(PLANET, dec_deg=60), source=target, observed_jyear=2027.5)
    assert result["matches"][0]["separation_arcsec"] < 1e-5
    target = Source("target", 0.0, 0.0, dict(ref_epoch=2000))
    assert run(PLANET, source=target)["status"] == "possible_match"
    assert " OR " in sources.build_query("NASA TOI", 359.9999, 0).params["query"]
    assert "ra >=" not in sources.build_query("NASA TOI", 0, 89.9999).params["query"]


def test_wfi_positions_without_pm_compare_at_actual_exposure_epoch():
    # The source was measured in a reference exposure a quarter year before
    # this signal. At 2 arcsec/yr, comparing at the signal epoch misses it.
    target = Source(
        "reference detection", 0, 0, dict(ref_epoch=2026.5, detector="WFI06")
    )
    record = dict(
        PLANET, ra_deg=360 - 20 / 3600, ref_epoch=2016.5, pmra_masyr=2000, pmdec_masyr=0
    )
    result = run(record, source=target, observed_jyear=2026.75)
    assert result["target"]["comparison_jyear"] == 2026.5
    assert result["status"] == "matched"
    assert result["matches"][0]["separation_arcsec"] < 1e-5


def test_blending_requires_same_band_and_ambiguous_hosts_prevent_strong_association():
    target = Source("target", 0, 0, dict(f146_mag=18.0, radius_solar=3.5))
    host = dict(name="host", classification="star", ra_deg=0, dec_deg=0, ruwe=2.8)
    neighbor = dict(host, name="neighbor", ra_deg=0.6 / 3600, f146_mag=20.5)
    far = dict(host, name="field", ra_deg=1, g_mag=19.1)
    g_only = dict(host, name="G only", ra_deg=1 / 3600, g_mag=16.7)
    result = run(host, neighbor, far, g_only, PLANET, source=target)
    assert result["host"]["status"] == "candidate"
    assert result["host"]["opaque_radius_rjup_if_unblended"] > 2
    assert any("RUWE" in f for f in result["flags"])
    assert len(result["neighbors"]) == 2
    assert result["neighbors"][0]["could_mimic"]
    assert result["neighbors"][0]["max_blend_depth"] == pytest.approx(1 / 11)
    assert result["neighbors"][1]["could_mimic"] is None
    assert "field" not in {r["name"] for r in result["snapshots"][0]["rows"]}
    replay = check_catalogs(target, SIGNAL, snapshots=result["snapshots"])
    assert replay["snapshots"] == result["snapshots"]
    with pytest.raises(ValueError, match="different position"):
        check_catalogs(Source("other", 1.2, 0), SIGNAL, snapshots=result["snapshots"])
    result = run(host, dict(neighbor, ra_deg=0.15 / 3600), PLANET, source=target)
    assert (
        result["host"]["status"] == "ambiguous" and result["status"] == "possible_match"
    )
    assert (
        run(host, neighbor, source=target, signal=dict(SIGNAL, band="F087"))[
            "neighbors"
        ][0]["could_mimic"]
        is None
    )


@pytest.mark.parametrize("suffix", ["csv", "parquet", "json"])
def test_local_roundtrip_and_staleness(tmp_path, suffix):
    path = tmp_path / ("input." + suffix)
    original = local(PLANET, age_days=3)
    if suffix == "json":
        path.write_text(json.dumps(original))
    else:
        row = dict(PLANET, **{k: v for k, v in original.items() if k != "rows"})
        if suffix == "csv":
            with path.open("w") as file:
                writer = csv.DictWriter(file, fieldnames=list(row))
                writer.writeheader()
                writer.writerow(row)
        else:
            import pyarrow as pa
            import pyarrow.parquet as pq

            pq.write_table(pa.Table.from_pylist([row]), path)
    loaded = load_snapshot(path)
    result = check_catalogs(TARGET, SIGNAL, snapshots=[loaded])
    assert result["status"] == "possible_match"
    assert result["checks"][-1]["status"] == "stale"
    assert result["snapshots"][0]["original_sha256"] == loaded["sha256"]
    loaded["rows"][0]["epoch"] += 1
    with pytest.raises(ValueError, match="checksum"):
        check_catalogs(TARGET, SIGNAL, snapshots=[loaded])


@pytest.mark.parametrize(
    "changes",
    [
        {"epoch": 8123},
        {"time_system": None},
        {"ra_deg": -0.01},
        {"pmra_masyr": 1.0},
        {"classification": "suspect"},
        {"period_days": 0.0},
        {"depth": 10},
        {"private_flux": 1.0},
    ],
)
def test_local_rejects_ambiguous_units_and_extra_fields(changes):
    with pytest.raises(ValueError):
        run(dict(PLANET, **changes))


def _tap(query, rows):
    cols = [c.split(".")[-1] for c in query.columns.split(",")]
    stream = io.StringIO()
    output = csv.DictWriter(stream, fieldnames=cols)
    output.writeheader()
    output.writerows(rows)
    return stream.getvalue().encode()


def test_gaia_dr4_units_phases_multiplicity_and_tcb_to_tdb():
    query = sources.build_query("Gaia DR4", 0, 0)
    row = dict(
        source_id=STAR_ID,
        ra=0,
        dec=0,
        ref_epoch=2017.5,
        reference_time=1000,
        frequency=0.5,
        frequency_error=1e-8,
        derived_primary_ecl_phase=0.25,
        derived_primary_ecl_duration=0.0625,
        derived_primary_ecl_depth=0.4,
        derived_secondary_ecl_phase=0.75,
        transit_reference_time=2000,
        transit_period=3,
        transit_duration=0.25,
        transit_depth=20,
        paczynski1_tmax=1100,
        paczynski1_te=75,
        gaia_candidate_id="Gaia candidate 1",
    )
    records, count = sources._parse(
        query, _tap(query, [row, dict(row, gaia_candidate_id="Gaia candidate 2")])
    )
    assert count == 2
    assert (
        len(records) == 7
    )  # one star, two eclipses, two candidates, one transit, one lens
    assert records[0]["source_id"] == STAR_ID
    primary = next(r for r in records if r["name"].endswith("primary eclipse"))
    assert primary["epoch"] == pytest.approx(
        Time(2456198.0, format="jd", scale="tcb").tdb.jd, abs=1e-8
    )
    assert primary["period_days"] == pytest.approx(2 * (1 - 1.550519768e-8), abs=1e-12)
    assert primary["duration_hours"] == pytest.approx(3)
    assert primary["depth"] == pytest.approx(1 - 10**-0.16)
    transit = next(r for r in records if r.get("method") == "Transit")
    assert transit["depth"] == pytest.approx(1 - 10**-0.008)
    assert transit["duration_hours"] == pytest.approx(6)
    assert next(r for r in records if r["classification"] == "microlensing")[
        "t_e_days"
    ] == pytest.approx(75)


def test_nasa_limits_depths_and_untrusted_reference_html():
    query = sources.build_query("NASA PS", 0, 0)
    ps = dict(
        ra=0,
        dec=0,
        pl_name="A b",
        pl_orbper=4,
        pl_orbperlim=1,
        pl_trandep=2.3,
        pl_tranmiderr1=0.002,
        pl_tranmiderr2=-0.003,
        pl_tranmid=2450000,
        pl_tsystemref="BJD-TDB",
        pl_refname="<script>bad()</script>",
    )
    rec = sources._parse(query, _tap(query, [ps]))[0][0]
    assert "period_days" not in rec and "bad()" not in str(rec)
    assert rec["time_system"] == "BJD_TDB" and rec["epoch_err_days"] == 0.003
    assert rec["depth"] == pytest.approx(0.023)
    query = sources.build_query("NASA TOI", 0, 0)
    toi = dict(ra=0, dec=0, toi="10.01", tid="123", tfopwg_disp="FP", pl_trandep=3000)
    rec = sources._parse(query, _tap(query, [toi]))[0][0]
    assert rec["time_system"] == "BJD" and rec["classification"] == "false_positive"
    assert rec["depth"] == pytest.approx(0.003)


def fake_archive(monkeypatch, responses, target=TARGET):
    requests_seen = []
    queries = {
        catalog: sources.build_query(catalog, target.ra_deg, target.dec_deg)
        for catalog in sources.REFERENCES
    }
    if catalog_ogle.in_bulge(target.ra_deg, target.dec_deg):
        field = catalog_ogle.field_query(target.ra_deg, target.dec_deg)
        queries[catalog_ogle.INDEX] = field
        empty = "".join(
            f"#Name: {table}\n#Column\tRAJ2000\n"
            for table in field.params["-source"].split(",")
        )
        responses.setdefault(catalog_ogle.INDEX, empty.encode())
        if catalog_ogle.PARAMETERS in responses:
            rows = field.parser(responses[catalog_ogle.INDEX])[0]
            queries[catalog_ogle.PARAMETERS] = catalog_ogle.period_query(
                rows, target.ra_deg, target.dec_deg
            )

    class Response:
        def __init__(self, query):
            reply = responses.get(query.catalog, [])
            self.status_code = reply if type(reply) is int else 200
            self.data = _tap(query, reply) if isinstance(reply, list) else reply

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield self.data

    def get(session, endpoint, *, params, timeout, stream, allow_redirects):
        # Exact-match the entire outgoing request, including the absence of signal data.
        query = next(
            q for q in queries.values() if q.endpoint == endpoint and q.params == params
        )
        requests_seen.append(query.catalog)
        assert stream and not allow_redirects and session.trust_env is False
        assert all(t <= 12 for t in timeout)
        return Response(query)

    monkeypatch.setattr(sources.requests.Session, "get", get)
    return requests_seen


def test_catalog_replay_pm_identity_bounded_queries_and_cache_tampering(
    monkeypatch, tmp_path
):
    ps = dict(
        ra=0.003,
        dec=0,
        pl_name="Known b",
        gaia_dr4_id="Gaia DR4 " + STAR_ID,
        pl_orbper=2.5,
        pl_orbpererr1=0.0000001,
        pl_tranmid=2458700.25,
        pl_tranmiderr1=0.0002,
        pl_tsystemref="BJD-TDB",
    )
    star = dict(
        source_id=STAR_ID,
        ra=0,
        dec=0,
        pmra=0,
        pmdec=0,
        ref_epoch=2017.5,
        ra_error=0.1,
        dec_error=0.1,
        pmra_error=0.2,
        pmdec_error=0.2,
    )
    calls = fake_archive(monkeypatch, {"NASA PS": [ps], "Gaia DR4": [star]})
    signal = dict(SIGNAL, private="private string", events=[{"epoch": 2461200.25}])
    result = check_catalogs(TARGET, signal, cache_dir=tmp_path, online=True)
    assert result["status"] == "matched" and result["coverage"] == "complete"
    assert result["host"]["source_id"] == STAR_ID
    assert 0 < result["host"]["astrometric_error_bound_arcsec"] < 0.1
    assert result["matches"][0]["raw_separation_arcsec"] > 10
    assert result["matches"][0]["separation_arcsec"] == pytest.approx(0)
    assert {c["origin"] for c in result["checks"]} == {"live"}
    assert len(calls) == 4
    assert "private" not in json.dumps(result["checks"])
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(result["snapshots"][0]))
    assert load_snapshot(path) == result["snapshots"][0]
    for online in (True, False):
        cached = check_catalogs(TARGET, signal, cache_dir=tmp_path, online=online)
        assert cached["snapshots"] == result["snapshots"]
        assert {c["origin"] for c in cached["checks"]} == {"cache"}
        assert len(calls) == 4
    replay = check_catalogs(TARGET, signal, snapshots=result["snapshots"])
    assert replay["matches"] == result["matches"]
    assert {c["origin"] for c in replay["checks"]} == {"replay"}
    with pytest.raises(ValueError, match="identity"):
        check_catalogs(Source("wrong", 180, 0), signal, snapshots=result["snapshots"])
    for file in tmp_path.glob("catalog-*.json"):
        if json.loads(file.read_text())["catalog"] == "NASA PS":
            file.write_text(file.read_text().replace("Known b", "Unknown b"))
    tampered = check_catalogs(TARGET, signal, cache_dir=tmp_path)
    assert tampered["status"] == "incomplete"
    assert tampered["checks"][0]["status"] == "invalid_cache"
    result["snapshots"][0]["rows"] = []
    with pytest.raises(ValueError, match="checksum"):
        check_catalogs(TARGET, signal, snapshots=result["snapshots"])


def test_dr3_fallback_is_partial_even_with_a_host(monkeypatch):
    columns = sources.build_query("Gaia DR3", 0, 0).columns.split(",")
    row = [
        STAR_ID,
        "0",
        "0",
        "",
        "",
        "0",
        "0",
        "",
        "",
        "",
        "",
        "16",
        "",
        "VARIABLE",
        "1.2",
    ]
    tsv = "\n".join(
        [
            "#Name: I/355/gaiadr3",
            "\t".join(columns),
            "units",
            "\t".join(["---"] * len(columns)),
            "\t".join(row),
        ]
    )
    calls = fake_archive(monkeypatch, {"Gaia DR4": 503, "Gaia DR3": tsv.encode()})
    result = check_catalogs(TARGET, SIGNAL, online=True)
    assert result["coverage"] == "partial" and result["status"] == "incomplete"
    assert result["host"]["catalog"] == "Gaia DR3"
    assert result["host"]["source_id"] == STAR_ID
    assert result["checks"][-2]["error"] == "HTTP 503"
    assert len(calls) == 5 and any("DR3" in f for f in result["flags"])


def test_vvv_queries_only_original_survey_region_and_preserves_unmatched_red_stars(
    monkeypatch,
):
    target = Source("bulge", 268.31159, -29.27728)
    star = dict(
        source_id=STAR_ID,
        ra=target.ra_deg,
        dec=target.dec_deg,
        ref_epoch=2017.5,
        pmra=0,
        pmdec=0,
        phot_g_mean_mag=17,
    )
    ir = dict(
        sourceid="13562861020091",
        ra=target.ra_deg,
        de=target.dec_deg + 0.03 / 3600,
        ref_epoch=2014,
        pmra=0,
        pmde=0,
        phot_ks_mean_mag=14,
        phot_j_mean_mag=16,
        phot_h_mean_mag=15,
        phot_ks_std_mag=0.03,
        phot_ks_n_epochs=130,
    )
    second = dict(ir, sourceid="13562861020099", de=target.dec_deg + 1 / 3600)
    responses = {"Gaia DR4": [star], "ESO VIRAC2": [ir, second]}
    calls = fake_archive(monkeypatch, responses, target)
    result = check_catalogs(target, SIGNAL, online=True)
    assert result["coverage"] == "complete" and "ESO VIRAC2" in calls
    counterpart = result["host"]["virac2_counterpart"]
    assert counterpart["ks_mag"] == 14 and counterpart["h_mag"] == 15
    assert counterpart["crossmatch_separation_arcsec"] == pytest.approx(0.03)
    assert len(result["neighbors"]) == 1
    assert result["neighbors"][0]["catalog"] == "ESO VIRAC2"
    assert result["neighbors"][0]["max_blend_depth"] is None
    assert (
        check_catalogs(target, SIGNAL, snapshots=result["snapshots"])["host"]
        == result["host"]
    )
    # Two possible IR counterparts must not be merged into the optical star.
    second["de"] = target.dec_deg - 0.05 / 3600
    result = check_catalogs(target, SIGNAL, online=True)
    assert (
        result["host"]["status"] == "ambiguous"
        and result["host"]["candidate_count"] == 3
    )
    assert not any(
        c["catalog"] == "ESO VIRAC2" for c in check_catalogs(TARGET, SIGNAL)["checks"]
    )


def test_no_match_requires_complete_current_queries_and_oversize_fails_closed(
    monkeypatch,
):
    responses = {}
    fake_archive(monkeypatch, responses)
    result = check_catalogs(TARGET, SIGNAL, online=True)
    assert result["status"] == "no_match_in_checked_catalogs"
    responses.update(
        {
            "NASA PS": b"<VOTABLE>service error</VOTABLE>",
            "NASA K2": b"0" * (2 * 1024**2 + 1),
            "NASA TOI": 429,
        }
    )
    result = check_catalogs(TARGET, SIGNAL, online=True)
    assert result["status"] == "incomplete" and result["coverage"] == "partial"
    assert [c["status"] for c in result["checks"][:3]] == ["unavailable"] * 3


def test_manual_refresh_bypasses_ttl_without_overriding_offline_or_replay(
    monkeypatch, tmp_path
):
    replies = {}
    calls = fake_archive(monkeypatch, replies)
    first = check_catalogs(TARGET, SIGNAL, cache_dir=tmp_path, online=True)
    replies["NASA TOI"] = 503
    check_catalogs(TARGET, SIGNAL, cache_dir=tmp_path, refresh=True)
    check_catalogs(
        TARGET, SIGNAL, snapshots=first["snapshots"], online=True, refresh=True
    )
    assert len(calls) == 4
    result = check_catalogs(
        TARGET, SIGNAL, cache_dir=tmp_path, online=True, refresh=True
    )
    assert len(calls) == 8
    assert result["status"] == "incomplete"
    assert (
        result["checks"][1]["status"] == "refresh_failed"
        and result["checks"][1]["origin"] == "cache"
    )


def test_truncation_and_stale_cache_remain_partial(monkeypatch, tmp_path):
    rows = [
        dict(source_id=str(i), ra=i / 100000, dec=0, ref_epoch=2017.5)
        for i in range(1, 258)
    ]
    replies = {"Gaia DR4": rows}
    calls = fake_archive(monkeypatch, replies)
    result = check_catalogs(TARGET, SIGNAL, online=True, cache_dir=tmp_path)
    assert result["coverage"] == "partial"
    assert result["checks"][-1]["status"] == "truncated"
    for file in tmp_path.glob("catalog-*.json"):
        snapshot = json.loads(file.read_text())
        if snapshot["catalog"] == "NASA PS":
            del snapshot["sha256"]
            snapshot["retrieved_at"] = "2020-01-01T00:00:00+00:00"
            snapshot["sha256"] = sources.digest(snapshot)
            file.write_text(json.dumps(snapshot))
    replies["NASA PS"] = 503
    result = check_catalogs(TARGET, SIGNAL, online=True, cache_dir=tmp_path)
    assert len(calls) == 5 and calls[-1] == "NASA PS"
    assert (
        result["checks"][0]["status"] == "stale"
        and result["checks"][0]["error"] == "HTTP 503"
    )


def _vizier_table(table, rows):
    text = f"#Name: {table}\n#Column\trecno\n"
    if rows:
        fields = list(rows[0])
        text += "\t".join(["recno", *fields]) + "\n"
        text += "\t".join([" "] + [" "] * len(fields)) + "\n"
        text += "\t".join(["----"] * (len(fields) + 1)) + "\n"
        for i, row in enumerate(rows):
            text += "\t".join([str(i + 1), *(str(row[k]) for k in fields)]) + "\n"
    return text


def _vizier_field(rows):
    tables = catalog_ogle.field_query(268, -29).params["-source"].split(",")
    return "".join(_vizier_table(t, rows.get(t, [])) for t in tables).encode()


def test_bulge_lens_search_detects_known_eclipsing_binary_and_hjd_convention(
    monkeypatch,
):
    # Mocked values from OGLE-BLG-ECL-157987, J/AcA/66/405. No photometry.
    target = Source("test", 268.294430193, -29.237240994)
    published = "OGLE-BLG-ECL-157987"
    index = _vizier_field(
        {
            "J/AcA/66/405/ident": [
                dict(
                    Star=published,
                    Type="NC",
                    RAJ2000="17 53 10.67",
                    DEJ2000="-29 14 14.0",
                )
            ]
        }
    )
    ephemeris = _vizier_table(
        "J/AcA/66/405/ecl",
        [dict(Star=published, Porb=0.5434221, T0=7000.2631, Depth=0.581, Depth2=0.372)],
    ).encode()
    calls = fake_archive(
        monkeypatch,
        {catalog_ogle.INDEX: index, catalog_ogle.PARAMETERS: ephemeris},
        target,
    )
    signal = dict(SIGNAL, kind="microlensing", period_days=None, depth=None)
    result = check_catalogs(target, signal, online=True)
    assert result["coverage"] == "complete" and result["status"] == "possible_match"
    assert (
        calls.count(catalog_ogle.INDEX) == 1
        and calls.count(catalog_ogle.PARAMETERS) == 1
    )
    row = result["matches"][0]
    assert row["name"] == published and row["classification"] == "eclipsing_binary"
    assert row["relation"] == "variable_alternative"
    assert row["separation_arcsec"] == pytest.approx(0.11127, abs=0.0002)
    assert row["period_days"] == pytest.approx(0.5434221)
    assert row["epoch"] == 2457000.2631 and row["time_system"] == "HJD"
    assert any(published in note for note in result["flags"])
    assert (
        check_catalogs(target, signal, snapshots=result["snapshots"])["matches"]
        == result["matches"]
    )
    calls.clear()
    check_catalogs(target, signal, online=True, include_ogle=False)
    assert catalog_ogle.INDEX not in calls


def test_ogle_candidate_time_and_period_conventions_and_missing_tables():
    field = catalog_ogle.field_query(268, -29)
    planet = dict(
        Name="OGLE-TR-1001",
        RAJ2000="17 49 43.17",
        DEJ2000="-29 23 41.9",
        Porb=2.1093174,
        Tc=5378.18379,
        T14=0.1043,
        delta=0.00823,
    )
    rows, count = field.parser(_vizier_field({"J/AcA/73/127/table3": [planet]}))
    assert count == 1 and rows[0]["time_system"] == "BJD_TDB"
    assert rows[0]["epoch"] == 2455378.18379
    assert rows[0]["duration_hours"] == pytest.approx(0.1043 * 24)
    assert rows[0]["depth"] == 0.00823
    with pytest.raises(ValueError, match="Incomplete"):
        field.parser(b"#Name: J/AcA/66/405/ident\n#Column\trecno\n")
    with pytest.raises(ValueError, match="failed"):
        field.parser(b"#INFO\tError=service unavailable\n")


def test_ogle_rrlyrae_parameters_and_identifier_guard():
    field = catalog_ogle.field_query(268, -29)
    sample = dict(
        Name="OGLE-BLG-RRLYR-00001",
        Type="RRab",
        RAJ2000="17 05 07.49",
        DEJ2000="-32 37 57.2",
    )
    rows, _ = field.parser(_vizier_field({"J/AcA/69/321/blgident": [sample]}))
    rr = rows[0]
    query = catalog_ogle.period_query(rows, rr["ra_deg"], rr["dec_deg"])
    assert query.params["Name"] == sample["Name"]
    assert query.params["-source"] == "J/AcA/69/321/blgrrabc"
    period = dict(Name=sample["Name"], Per=0.73258578, e_Per=0.00000114, t0=7000.54808)
    body = _vizier_table(query.params["-source"], [period]).encode()
    ephem = query.parser(body)[0][0]
    assert ephem["period_days"] == 0.73258578 and ephem["period_err_days"] == 0.00000114
    assert (
        ephem["epoch_definition"] == "maximum brightness"
        and ephem["epoch"] == 2457000.54808
    )
    with pytest.raises(ValueError, match="Unrelated"):
        query.parser(body.replace(b"00001\t", b"99999\t"))
    assert catalog_ogle.period_query(rows, 0, 0) is None
