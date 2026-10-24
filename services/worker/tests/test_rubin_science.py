from dataclasses import replace
from pathlib import Path
import sys

import numpy as np
import pytest
from astropy.table import Table, MaskedColumn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.rubin.adapter import RubinError
from app.rubin.benchmark import control_curve, host_split, injection_truth, match, rate, score, summarize
from app.rubin.fixtures import demo_curve, demo_planet, demo_truth
from app.rubin.models import ExperimentConfig, SearchConfig, Target
from app.rubin.science import TIME_OFFSET, barycentric_time, fit_shape, normalize, prepare, search, transit_model


def test_native_times_are_converted_not_relabelled():
    a, provenance = barycentric_time(np.array([60900., 60900.1]), 225., -39.5)
    b, _ = barycentric_time(np.array([60900., 60900.1]), 45., 39.5)
    assert np.max(np.abs(a - b)) > 30 / 86400
    # Opposite sky directions cancel the barycentric projection. The remaining
    # TAI-to-TDB conversion is approximately the 32.184-second TT offset.
    native = np.array([60900., 60900.1]) + 2400000.5 - TIME_OFFSET
    assert np.max(np.abs(((a + b) / 2 - native) * 86400 - 32.184)) < .1
    assert np.all(np.abs(a - (np.array([60900., 60900.1]) + 2400000.5 - TIME_OFFSET)) < .007)
    assert abs(np.diff(a)[0] - .1) < 2e-5
    assert provenance["native"] == "MJD TAI"


def test_quality_preserves_negative_flux_and_exact_ids():
    rows = Table({"expMidptMJD": np.arange(7) / 10 + 60900., "psfFlux": [10., -1., 30., 40., 50., 60., 70.],
                  "psfFluxErr": [1., 1., 1., 1., 2., 1., 1.], "expTime": [30.] * 7,
                  "band": ["r"] * 7, "visit": np.array([700000000000000001 + i for i in range(7)], dtype=np.int64)})
    rows["visit"][4] = rows["visit"][3]
    rows["psfFlux_flag"] = MaskedColumn([False, False, True, False, False, False, False],
                                         mask=[False, False, False, False, False, True, False])
    curve = prepare(rows, {"source": {"ra": 225., "dec": -39.5}, "quality_columns": ["psfFlux_flag"]})
    assert curve.flux.tolist() == [10., -1., 40., 70.]
    assert curve.visit[0] == "700000000000000001"
    assert curve.metadata["rejections"]["duplicate_visit"] == 1


def test_independent_bands_and_no_dense_sample_requirement():
    curve = demo_curve()
    data, y, err, baseline = normalize(curve, SearchConfig())
    for band in np.unique(data.band):
        assert abs(np.median(y[data.band == band]) - 1.) < 1e-12
    assert np.all(err > 0)
    assert len(baseline["band_baseline_njy"]) == 4
    short = curve.subset(np.arange(len(curve.time)) % 10 == 0)
    assert len(normalize(short, SearchConfig())[0].time) < 200


def test_injection_uses_real_exposure_not_observation_gaps():
    curve = demo_curve()
    truth = {**demo_truth(), "duration_hours": .8}
    center = truth["epoch_bjd_tdb"] - TIME_OFFSET
    curve = curve.subset(np.arange(len(curve.time)) < 3)
    curve = replace(curve, time=np.array([center, center + .1, center + 10]), band=np.array(["r"] * 3))
    short = transit_model(replace(curve, exposure=np.ones(3)), truth, supersample=51)
    long = transit_model(replace(curve, exposure=np.full(3, 3500.)), truth, supersample=51)
    assert short[0] < long[0] < 1
    assert short[1] == pytest.approx(1.)
    assert long[1] == pytest.approx(1.)


def test_blind_bls_recovers_sparse_injected_planet():
    curve = demo_planet()
    config = SearchConfig(min_period=1, max_period=5, durations_hours=[1.2, 2.4, 3.6])
    result = search(curve, config)
    scored = score(result, demo_truth(), curve, config)
    assert scored["recovered"], result["candidates"]
    assert scored["truth_coverage"]["eligible"]
    assert abs(result["candidates"][0]["period"] / demo_truth()["period"] - 1) < .001
    assert result["candidates"][0]["evidence"]["source_attribution"] == "not_evaluated"
    assert result["grid"]["maximum_period"] == 5
    fitted = fit_shape(curve, result["candidates"][0], config)
    assert fitted["status"] == "conditional_fit"
    assert abs(fitted["parameters"]["period"] / demo_truth()["period"] - 1) < .001
    assert "Illustrative" in fitted["reason"]


def test_grid_limit_fails_explicitly():
    with pytest.raises(RubinError, match="above the declared"):
        search(demo_curve(), SearchConfig(max_trials=100))


def test_alias_and_epoch_errors_are_not_strict_recoveries():
    truth = demo_truth()
    candidate = {"period": truth["period"], "epoch_bjd_tdb": truth["epoch_bjd_tdb"]}
    assert match(candidate, truth, 30) == "exact"
    assert match({**candidate, "period": candidate["period"] / 2}, truth, 30) == "half_period_alias"
    assert match({**candidate, "epoch_bjd_tdb": candidate["epoch_bjd_tdb"] + .5}, truth, 30) == "period_match_epoch_mismatch"
    assert match(candidate, {"period": truth["period"]}, 30) == "period_only"


def test_old_reference_epoch_does_not_amplify_fitted_period_error():
    truth = {**demo_truth(), "epoch_bjd_tdb": 2455000.}
    center = truth["epoch_bjd_tdb"] + 2000 * truth["period"]
    for factor, expected in [(1., "exact"), (.5, "half_period_alias"), (2., "double_period_alias")]:
        for error in (-.0001, .0001):
            candidate = {"period": factor * truth["period"] * (1 + error), "epoch_bjd_tdb": center}
            assert match(candidate, truth, 30) == expected
            assert match({**candidate, "epoch_bjd_tdb": center + .4}, truth, 30) == "period_match_epoch_mismatch"


def test_reproducible_injections_and_host_split():
    config = SearchConfig()
    assert injection_truth("host-1", 4, 1729, config) == injection_truth("host-1", 4, 1729, config)
    assert injection_truth("host-1", 4, 1729, config) != injection_truth("host-1", 5, 1729, config)
    assert host_split("host-1", 1729) == host_split("host-1", 1729)
    curve = demo_curve()
    assert np.array_equal(control_curve(curve, "night_sign_flip", 3, "h").flux,
                          control_curve(curve, "night_sign_flip", 3, "h").flux)


def test_failure_is_retained_in_all_roster_denominator():
    rows = [{"host": "h1", "kind": "injection", "state": "complete", "truth": {},
             "score": {"recovered": True, "truth_coverage": {"eligible": True}}},
            {"host": "h2", "kind": "injection", "state": "failed", "truth": {}, "score": {}}]
    report = summarize(rows)
    assert report["metrics"]["injection_recovery_all"]["fraction"] == .5
    assert report["metrics"]["injection_recovery_covered"]["fraction"] == 1
    assert report["failed_cases"] == 1
    assert report["coverage_unknown"] == 1


def test_host_bootstrap_does_not_count_injections_as_independent_stars():
    rows = [{"host": "one", "ok": True}] * 100
    result = rate(rows, lambda r: r["ok"])
    assert result["hosts"] == 1
    assert result["ci95"] is None


def test_configs_reject_ambiguous_identity_or_unfrozen_sealed_run():
    with pytest.raises(ValueError):
        Target(object_id=743582465276261182, host="a")
    with pytest.raises(ValueError):
        Target(object_id="1 OR 1=1", host="a")
    with pytest.raises(ValueError):
        ExperimentConfig(split="sealed")
    with pytest.raises(ValueError):
        SearchConfig(min_period=float("nan"))
    with pytest.raises(ValueError):
        Target(object_id="1", host="a", epoch_bjd_tdb=2460900)
