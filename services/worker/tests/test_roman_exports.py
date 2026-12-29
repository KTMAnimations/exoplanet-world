"""Reproducible full ledgers, with temporary synthetic WFI catalogs only."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.roman import review
from app.roman.combine import select_subset
from app.roman.files import encoded, ledger, read, revision_dir, save
from app.roman.pipeline import execute
from app.roman.workspace import Workspace
from test_roman_ingest_catalog import _rolling_products


@pytest.fixture(scope="module")
def original(tmp_path_factory):
    root = tmp_path_factory.mktemp("private-roman-inputs")
    products = _rolling_products(root)
    manifest = root / "selection.json"
    save(manifest, {"products": [p.to_dict() for p in products]})
    ws = Workspace(root / "runs")
    run_id = ws.create(
        {
            "mode": "archive",
            "max_sources": 1,
            "search": "transit",
            "sources_csv": "source_id,ra_deg,dec_deg\n0005,10.0,0.0\n",
        },
        local={"manifest": str(manifest), "cache": str(root), "offline": True},
    )["id"]
    run = execute(ws, run_id)
    assert run["state"] == "complete", run
    return ws.path(run_id)


@pytest.fixture
def run(tmp_path, original):
    ws = Workspace(tmp_path / "workspace")
    shutil.copytree(original, ws.root / original.name)
    return ws, original.name


def test_stable_headers_payload_and_refit_digest(run, tmp_path, monkeypatch):
    ws, run_id = run
    path = ws.path(run_id)
    rev = revision_dir(path, 1)
    first = ws.export(run_id, revision=1)
    baseline = tmp_path / "original.zip"
    baseline.write_bytes(first)
    excluded = read(rev / "manifest.json")["products"][0]["dataset"]
    frozen, *_ = select_subset(baseline, None, {excluded}, "Test the first exposure")
    pin = frozen["audit"]["sensitivity"]["baseline"]
    assert (pin["run_id"], pin["revision"]) == (run_id, 1)

    # Simulate another ZIP writer wall clock and local time zone without
    # modifying the process-wide timezone or the contents of the run.
    monkeypatch.setattr(
        zipfile,
        "time",
        SimpleNamespace(
            time=lambda: 1800000000.0,
            localtime=lambda seconds: time.gmtime(seconds + 11 * 3600),
        ),
    )
    for file in path.rglob("*.json"):
        os.utime(file, (1, 1))  # Earlier than the ZIP/DOS timestamp range.
    (path / "config.json").chmod(0o644)
    again = ws.export(run_id)
    assert again == first
    assert hashlib.sha256(again).hexdigest() == pin["bundle_sha256"]
    with zipfile.ZipFile(io.BytesIO(again)) as archive:
        assert archive.testzip() is None
        assert archive.namelist()[:5] == [
            "run.json",
            "config.json",
            "poll.json",
            "results.json",
            "manifest.json",
        ]
        assert "local.json" not in archive.namelist()
        assert archive.read("run.json") == encoded(ws.get(run_id))
        assert archive.read("results.json") == encoded(ledger(rev))
        private_cache = ws.options(path)["cache"].encode()
        for member in archive.infolist():
            assert member.date_time == (1980, 1, 1, 0, 0, 0)
            assert member.compress_type == zipfile.ZIP_DEFLATED
            assert member.create_system == 3
            assert member.external_attr >> 16 == stat.S_IFREG | 0o600
            assert member.filename == Path(member.filename).name
            assert not member.extra and not member.comment
            data = archive.read(member)
            assert private_cache not in data and str(path).encode() not in data
            if member.filename not in {"run.json", "results.json", "manifest.json"}:
                folder = (
                    path if member.filename in {"config.json", "poll.json"} else rev
                )
                assert data == (folder / member.filename).read_bytes()


def test_reviews_and_polls_change_payload_while_revision_is_pinned(run):
    ws, run_id = run
    path = ws.path(run_id)
    rev = revision_dir(path, 1)
    rid = ledger(rev)[0]["id"]
    initial = ws.export(run_id)
    ws.update_result(
        run_id, rid, {"action": "review", "decision": "uncertain", "note": "Follow up."}
    )
    reviewed = ws.export(run_id, revision=1)
    assert hashlib.sha256(initial).digest() != hashlib.sha256(reviewed).digest()
    with zipfile.ZipFile(io.BytesIO(reviewed)) as archive:
        assert (
            archive.read("review-history.jsonl")
            == (rev / "review-history.jsonl").read_bytes()
        )
        assert (
            json.loads(archive.read("results.json"))[0]["review"]["decision"]
            == "uncertain"
        )
    assert ws.export(run_id) == reviewed
    save(path / "poll.json", {"checked_utc": "2027-01-01T01:02:03Z"})
    assert ws.export(run_id, revision=1) != reviewed


def test_historical_revision_omits_latest_poll_and_keeps_its_own_pin(run, tmp_path):
    ws, run_id = run
    path = ws.path(run_id)
    local = ws.options(path)
    selected = read(Path(local["manifest"]))["products"]
    later = tmp_path / "changed-selection.json"
    save(later, {"products": selected[1:]})
    save(path / "local.json", {**local, "manifest": str(later)})
    ws.action(run_id, "refresh")
    current = execute(ws, run_id)
    assert (current["state"], current["revision"]) == ("complete", 2)
    older = ws.export(run_id, revision=1)
    assert older != ws.export(run_id, revision=2)
    with zipfile.ZipFile(io.BytesIO(older)) as archive:
        assert "poll.json" not in archive.namelist()
        assert json.loads(archive.read("run.json"))["revision"] == 1
        assert json.loads(archive.read("manifest.json"))["products"] == selected
    save(path / "poll.json", {"checked_utc": "2027-01-01T01:02:03Z"})
    assert ws.export(run_id, revision=1) == older
    with pytest.raises(FileNotFoundError):
        ws.export(run_id, revision=3)


def test_bounded_copy_stops_at_original_length_if_history_grows(run, monkeypatch):
    ws, run_id = run
    log = revision_dir(ws.path(run_id), 1) / "review-history.jsonl"
    initial = b'{"note":"keep bytes intact"}\r\n' * 24000
    extra = b'{"note":"later"}\n'
    log.write_bytes(initial)
    original_open = Path.open
    sizes = []

    def watch(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        if path == log and stream.mode == "rb":
            original_read = stream.read

            def bounded(size=-1):
                assert 0 < size <= 128 * 1024
                sizes.append(size)
                data = original_read(size)
                if len(sizes) == 1:
                    with original_open(log, "ab") as append:
                        append.write(extra)
                return data

            stream.read = bounded
        return stream

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "open", watch)
        first = ws.export(run_id)
    assert len(sizes) > 1
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        assert archive.read(log.name) == initial
    with zipfile.ZipFile(io.BytesIO(ws.export(run_id))) as archive:
        assert archive.read(log.name) == initial + extra


def test_parallel_exports_and_single_result_dispatch(run):
    ws, run_id = run
    expected = ws.export(run_id)
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(ws.export, [run_id] * 6)) == [expected] * 6
    rid = ledger(revision_dir(ws.path(run_id), 1))[0]["id"]
    with patch.object(review, "artifact", return_value=b"single") as artifact:
        assert ws.export(run_id, rid) == b"single"
        with pytest.raises(ValueError, match="already identifies"):
            ws.export(run_id, rid, revision=1)
        artifact.assert_called_once_with(ws.path(run_id), rid, None)
