from pathlib import Path
import sys
from uuid import uuid4
import time

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.rubin.api import router
from app.rubin.manager import RubinManager
from app.rubin.models import ExperimentConfig
from app.rubin.storage import atomic_json


def test_worker_auth_and_owner_isolation(tmp_path, monkeypatch):
    owner, stranger, job = (str(uuid4()) for _ in range(3))
    manager = RubinManager(root=tmp_path)
    atomic_json(manager.directory(owner, job) / "job.json", {"id": job, "state": "complete", "created_at": "2026-01-01"})
    monkeypatch.setenv("EXOPLANET_WORLD_RUBIN_OWNER", owner)
    monkeypatch.setenv("RSP_TOKEN", "test-secret-never-return")
    def authorize(authorization: str | None = Header(default=None)):
        if authorization != "Bearer service-test":
            raise HTTPException(401)
    app = FastAPI()
    app.include_router(router(manager, authorize))
    client = TestClient(app)
    assert client.get(f"/rubin/{owner}/jobs/{job}").status_code == 401
    headers = {"Authorization": "Bearer service-test"}
    response = client.get(f"/rubin/{owner}/jobs/{job}", headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    for suffix in ("", "/export", "/figures/figure-aaaaaaaaaaaaaaaaaaaa-band_median.png"):
        assert client.get(f"/rubin/{stranger}/jobs/{job}{suffix}", headers=headers).status_code == 404
    assert client.delete(f"/rubin/{stranger}/jobs/{job}", headers=headers).status_code == 404
    own = client.get(f"/rubin/{owner}/status", headers=headers)
    other = client.get(f"/rubin/{stranger}/status", headers=headers)
    assert own.json()["authenticated_access"] and not other.json()["authenticated_access"]
    assert "test-secret" not in own.text
    assert manager.directory(owner, job).exists()


def test_only_one_supervisor_owns_a_workspace(tmp_path):
    first, second = RubinManager(root=tmp_path), RubinManager(root=tmp_path)
    try:
        first.start()
        second.start()
        assert first.thread and first.thread.is_alive()
        assert second.thread is None
    finally:
        second.stop()
        first.stop()


def test_reduction_priority_suspends_private_work_and_shutdown_keeps_checkpoints(tmp_path):
    owner, busy = str(uuid4()), [False]
    manager = RubinManager(lambda: busy[0], root=tmp_path)
    def wait_until(predicate):
        deadline = time.monotonic() + 10
        while not predicate():
            assert time.monotonic() < deadline, "Supervisor transition timed out"
            time.sleep(.05)
    try:
        manager.start()
        job = manager.create(owner, ExperimentConfig(mode="demo", injections_per_host=0))
        wait_until(lambda: manager.process is not None)
        busy[0] = True
        wait_until(lambda: manager.suspended)
        assert manager.get(owner, job["id"])["state"] == "waiting"
        busy[0] = False
        wait_until(lambda: not manager.suspended)
        assert manager.get(owner, job["id"])["state"] == "running"
    finally:
        manager.stop()
    assert manager.get(owner, job["id"])["state"] in {"queued", "complete"}
    assert manager.directory(owner, job["id"]).is_dir()


def test_website_cannot_create_or_list_synthetic_checks(tmp_path):
    owner, real, synthetic = str(uuid4()), str(uuid4()), str(uuid4())
    manager = RubinManager(root=tmp_path)
    atomic_json(manager.directory(owner, real) / "job.json", {"id": real, "mode": "smoke", "state": "complete", "created_at": "2026-01-02"})
    atomic_json(manager.directory(owner, synthetic) / "job.json", {"id": synthetic, "mode": "demo", "state": "complete", "created_at": "2026-01-01"})
    app = FastAPI()
    app.include_router(router(manager, lambda: None))
    client = TestClient(app)
    assert [item["id"] for item in client.get(f"/rubin/{owner}/jobs").json()["items"]] == [real]
    for body in ({"mode": "demo"}, {}):
        response = client.post(f"/rubin/{owner}/jobs", json=body)
        assert response.status_code == 422 and "local developer command" in response.json()["detail"]
    assert not any(path.name == "job.json" for path in (manager.directory(owner) / "jobs").glob("*/job.json")
                   if path.parent.name not in {real, synthetic})
