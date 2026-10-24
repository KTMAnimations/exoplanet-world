from pathlib import Path
import sys

import pytest
from astropy.table import Table

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.rubin.adapter import CRITICAL, REQUIRED, RubinArchive, RubinError
from app.rubin.models import Target
from app.rubin.storage import read_json


class Job:
    def __init__(self, table):
        self.table, self.phase, self.deleted = table, "PENDING", False
        self.url = "https://data.lsst.cloud/api/tap/async/test-job"
    def run(self):
        self.phase = "COMPLETED"
    def fetch_result(self):
        return self
    def to_table(self):
        return self.table
    def delete(self):
        self.deleted = True


class Service:
    def __init__(self, table):
        self.job, self.calls = Job(table), 0
    def submit_job(self, query, maxrec):
        self.calls += 1
        self.query, self.maxrec = query, maxrec
        return self.job


def test_cache_keeps_full_int64_identity_and_verifies_content(tmp_path):
    service = Service(Table({"objectId": [743582465276261182], "coord_ra": [225.], "coord_dec": [-40.]}))
    archive = RubinArchive(tmp_path, token="test-secret-not-to-store", service=service)
    rows, record = archive.query("SELECT objectId FROM dp2.Object", maxrec=10)
    cached, again = archive.query("SELECT objectId FROM dp2.Object", maxrec=10)
    assert service.calls == 1 and service.job.deleted
    assert int(cached["objectId"][0]) == 743582465276261182
    assert record == again and record["uws_url"] is None
    assert "test-secret" not in next(tmp_path.glob("*/query.json")).read_text()
    path = next(tmp_path.glob("*/rows.ecsv"))
    path.write_text(path.read_text() + "\n# modified\n")
    with pytest.raises(RubinError, match="checksum"):
        archive.query("SELECT objectId FROM dp2.Object", maxrec=10)


def test_no_partial_curve_accepted_at_row_limit(tmp_path):
    archive = RubinArchive(tmp_path, service=Service(Table({"x": [1, 2]})))
    with pytest.raises(RubinError, match="row limit"):
        archive.query("SELECT x FROM data", maxrec=2)
    assert not list(tmp_path.glob("*/rows.ecsv"))


def test_interrupted_remote_job_is_resumed_without_duplicate_submission(tmp_path, monkeypatch):
    import pyvo
    service = Service(Table({"x": [1]}))
    def interrupt():
        raise ConnectionError("Bearer test-secret")
    service.job.run = interrupt
    archive = RubinArchive(tmp_path, service=service)
    with pytest.raises(RubinError) as error:
        archive.query("SELECT x FROM data", maxrec=10)
    assert "test-secret" not in str(error.value)
    saved = read_json(next(tmp_path.glob("*/query.json")))
    assert saved["uws_url"].endswith("test-job")
    resumed = Job(service.job.table)
    monkeypatch.setattr(pyvo.dal, "AsyncTAPJob", lambda url, session: resumed)
    archive.query("SELECT x FROM data", maxrec=10)
    assert service.calls == 1 and resumed.deleted


def schema_rows():
    rows = []
    for table, fields in REQUIRED.items():
        for name in fields | (CRITICAL if table == "ForcedSource" else set()):
            unit = "nJy" if name in {"psfFlux", "psfFluxErr"} else "s" if name == "expTime" else "d" if name == "expMidptMJD" else "deg" if name in {"coord_ra", "coord_dec"} else ""
            rows.append((f"dp2.{table}", name, "double", unit, "TAI" if name == "expMidptMJD" else ""))
    return Table(rows=rows, names=("table_name", "column_name", "datatype", "unit", "description"))


def test_schema_drift_is_an_explicit_failure(tmp_path):
    rows = schema_rows()
    assert RubinArchive(tmp_path / "valid", service=Service(rows)).schema()["time_scale"] == "TAI"
    rows["unit"][rows["column_name"] == "psfFlux"] = "Jy"
    with pytest.raises(RubinError, match="Unexpected unit"):
        RubinArchive(tmp_path / "wrong", service=Service(rows)).schema()


def test_ambiguous_crossmatch_does_not_pick_the_first_source(tmp_path):
    table = Table({"objectId": [1, 2], "coord_ra": [225., 225.00001], "coord_dec": [-40., -40.]})
    service = Service(table)
    archive = RubinArchive(tmp_path, service=service)
    with pytest.raises(RubinError, match="missing or ambiguous"):
        archive.resolve(Target(host="reference star", ra=225., dec=-40.))
    assert "coord_ra" in service.query


def test_lightcurve_join_uses_visit_not_cartesian_detectors(tmp_path, monkeypatch):
    archive = RubinArchive(tmp_path, service=Service(Table({"x": []})))
    queries = []
    monkeypatch.setattr(archive, "query", lambda q, **kwargs: (queries.append(q) or Table(), {}))
    schema = {"columns": {"ForcedSource": {k: {} for k in CRITICAL}}, "query": {"sha256": "a"}}
    archive.lightcurve({"object_id": "743582465276261182"}, schema)
    assert "ON fs.visit=v.visit" in queries[0]
    assert "v.expTime" in queries[0]
    assert "743582465276261182" in queries[0]
