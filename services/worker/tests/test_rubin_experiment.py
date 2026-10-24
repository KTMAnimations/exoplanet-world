from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.rubin.adapter import RubinError
from app.rubin.benchmark import compare_at_false_alarm
from app.rubin.experiment import Experiment, export, freeze
from app.rubin.models import ExperimentConfig, SearchConfig, Target
from app.rubin.storage import read_json


def config():
    return ExperimentConfig(mode="demo", injections_per_host=0,
                            search=SearchConfig(min_period=2, max_period=3.5, durations_hours=[2.4]))


def test_resume_preserves_finished_cases_and_sealed_policy(tmp_path, monkeypatch):
    import app.rubin.experiment as module
    calls = []
    original = module.search
    def tracked(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, "search", tracked)
    job, cache, plans = tmp_path / "job", tmp_path / "cache", tmp_path / "plans"
    class Interrupted(Exception):
        pass
    def checkpoint(stage, detail):
        if stage == "running_cases" and detail["completed"] == 1:
            raise Interrupted()
    with pytest.raises(Interrupted):
        Experiment(job, cache, plans, checkpoint=checkpoint).run(config())
    first = next((job / "cases").glob("*.json"))
    first_bytes = first.read_bytes()
    report = Experiment(job, cache, plans).run(config())
    assert len(calls) == len(report["cases"])
    assert first.read_bytes() == first_bytes
    assert report["status"] == "complete" and report["synthetic"]
    assert report["selected_hosts"] == 2
    before = len(calls)
    Experiment(job, cache, plans).run(config())
    assert len(calls) == before
    key = freeze(job, plans)
    heldout = config().model_copy(update={"split": "sealed", "frozen_plan_sha256": key})
    sealed = Experiment(tmp_path / "sealed", cache, plans).run(heldout)
    assert set(r["host"] for r in report["cases"]).isdisjoint(r["host"] for r in sealed["cases"])
    assert sealed["selected_hosts"] == 2
    with pytest.raises(RubinError, match="already opened"):
        freeze(job, plans)
    changed = heldout.model_copy(update={"seed": 3})
    with pytest.raises(RubinError, match="does not match"):
        Experiment(tmp_path / "tampered", cache, plans).run(changed)
    import io, zipfile
    with zipfile.ZipFile(io.BytesIO(export(job))) as archive:
        assert {"cases.csv", "report.json", "plan.json", "config.json"} <= set(archive.namelist())
        assert any(name.endswith(".png") for name in archive.namelist())
        assert not any("exposures" in name or "clock" in name for name in archive.namelist())


def test_aliases_of_the_same_rubin_object_share_split(tmp_path):
    class Archive:
        def resolve(self, target):
            return {"object_id": "743582465276261182", "ra": 225., "dec": -40.}
    runner = Experiment(tmp_path / "job", tmp_path / "cache", tmp_path / "plans", archive=Archive())
    runner.config = ExperimentConfig(mode="benchmark", targets=[
        Target(host="name-a", object_id="1", label="confirmed", period=2, reference="catalogue"),
        Target(host="name-b", object_id="2", label="confirmed", period=3, reference="catalogue")])
    plan = runner.plan()
    assert plan["roster"][0]["host"] == plan["roster"][1]["host"]
    assert plan["roster"][0]["split"] == plan["roster"][1]["split"]


def test_roster_deduplicates_known_background_and_reference_aliases(tmp_path):
    class Archive:
        def resolve(self, target):
            if target.host == "missing":
                raise RubinError("No match")
            return {"object_id": "743582465276261182"}
    runner = Experiment(tmp_path / "job", tmp_path / "cache", tmp_path / "plans", archive=Archive())
    runner.config = ExperimentConfig(mode="benchmark", targets=[
        Target(host="background", object_id="1"),
        Target(host="known", object_id="2", label="confirmed", period=2, reference="catalogue"),
        Target(host="alias", object_id="3", label="confirmed", period=2, reference="catalogue",
               epoch_bjd_tdb=2459000, timing_reference="BJD TDB"),
        Target(host="missing", object_id="4")])
    plan = runner.plan()
    assert len(plan["roster"]) == 2 and len(plan["excluded_roster"]) == 2
    assert plan["roster"][0]["target"]["host"] == "alias"
    assert plan["roster"][1]["error"] == "No match"
    assert {r["target"]["host"] for r in plan["excluded_roster"]} == {"background", "known"}
    conflicting = runner.config.targets[1].model_copy(update={"host": "conflicting", "label": "false_positive"})
    runner.config = runner.config.model_copy(update={"targets": [runner.config.targets[1], conflicting]})
    (runner.directory / "plan.json").unlink()
    with pytest.raises(RubinError, match="Conflicting reference labels"):
        runner.plan()


def test_threshold_calibration_requires_enough_independent_controls():
    def row(host, variant, kind):
        return {"host": host, "case": kind, "variant": variant, "kind": kind, "state": "complete",
                "score": {"matches": [{"evidence_eligible": True, "snr": 2 if kind == "gaussian" else 10, "match": "exact"}]}}
    rows = [row(str(i), v, k) for i in range(5) for v in ("band_median", "band_linear") for k in ("gaussian", "injection")]
    assert compare_at_false_alarm(rows, budgets=[.05])[0]["status"] == "insufficient_controls_or_threshold_range"
    rows = [row(str(i), v, k) for i in range(100) for v in ("band_median", "band_linear") for k in ("gaussian", "injection")]
    result = compare_at_false_alarm(rows, budgets=[.05])[0]
    assert result["status"] == "comparable"
    assert result["paired_recovery_difference"]["difference"] == 0
