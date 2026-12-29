"""Synthetic local partitions, including an end-to-end planted transit."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.roman.ingest import IngestError, iter_curves
from app.roman.subset import SubsetLimits, subset_partitions

ROOT = Path(__file__).resolve().parents[3]
MAPPING = {
    "source_id": "object",
    "flux": "psf",
    "error": "sigma",
    "time": "mid",
    "quality": "dq",
}
DEFAULTS = {
    "time_system": "BJD_TDB",
    "band": "F146",
    "exposure_s": 66.4,
    "flux_unit": "nJy",
}


def partition(path, ids, *, group=2, stats=True, metadata=None, **columns):
    n = len(ids)
    data = {
        "object": ids,
        "mid": [2462000.0 + i / 128 for i in range(n)],
        "psf": [100.0] * n,
        "sigma": [1.0] * n,
        "dq": [0] * n,
        "unused": ["not photometry"] * n,
        **columns,
    }
    pq.write_table(
        pa.table(data, metadata=metadata),
        path,
        row_group_size=group,
        write_statistics=stats,
    )
    return path


def extract(parts, out, ids=("001",), **kw):
    return subset_partitions(
        parts,
        out,
        source_ids=ids,
        mapping=kw.pop("mapping", MAPPING),
        defaults=kw.pop("defaults", DEFAULTS),
        **kw,
    )


def test_partitions_prune_project_filter_and_collapse_overlap(tmp_path, monkeypatch):
    # Two irrelevant groups contain invalid measurements. Neither should be decoded.
    a = partition(
        tmp_path / "a.parquet",
        ["000", "000", "001", "002", "1", "1"],
        psf=[None, None, 100.0, None, None, None],
        exposure_id=[str(i) for i in range(6)],
    )
    b = partition(
        tmp_path / "b.parquet",
        ["001", "001", "009", None],
        mid=[2462000.0 + 2 / 128, 2461999.0, 2461998.0, 2461997.0],
        psf=[100.0, 120.0, None, None],
        dq=[0, 0, 0xFFFFFFFF, 0],
        exposure_id=["2", "001", "b", "c"],
    )
    roster = tmp_path / "targets.csv"
    roster.write_text("\ufeffsource_id,comment\n001,first\n009,masked\n")
    out = tmp_path / "subset.parquet"
    calls = []
    batches = pq.ParquetFile.iter_batches

    def observe(self, *args, **kwargs):
        calls.append(kwargs)
        return batches(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pq.ParquetFile, "iter_batches", observe)
        r = extract(
            [a, b], out, ["missing"], roster=roster, limits=SubsetLimits(batch_size=1)
        )
    assert [c["row_groups"] for c in calls] == [[1], [0], [1]]
    for call in calls:
        assert "unused" not in call["columns"] and not call["use_threads"]
        assert call["batch_size"] == 1
    assert (r["input_rows"], r["scan_rows"], r["selected_rows"], r["output_rows"]) == (
        10,
        6,
        4,
        3,
    )
    assert r["duplicate_rows"] == 1 and r["usable_rows"] == 2 and r["sources"] == 2
    assert r["missing_ids"] == ["missing"] and r["masked_only_ids"] == ["009"]
    assert len(r["warnings"]) == 2
    assert r["output_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    for record, src in zip(r["inputs"], [a, b], strict=True):
        data = src.read_bytes()
        length = int.from_bytes(data[-8:-4], "little")
        assert (
            record["footer_sha256"] == hashlib.sha256(data[-8 - length :]).hexdigest()
        )
        assert "sha256" not in record and r["schemas"][record["schema_key"]][
            "ignored_columns"
        ] == ["unused"]
    json.dumps(r, allow_nan=False)
    saved, masked = iter_curves(out)
    assert saved.source_id == "001" and saved.exposure_id.tolist() == ["001", "2"]
    assert saved.flux.tolist() == [120.0, 100.0]
    assert masked.quality.tolist() == [0xFFFFFFFF] and not masked.valid.any()


def test_uint64_string_dictionary_and_missing_statistics(tmp_path):
    large = 2**64 - 1
    a = partition(
        tmp_path / "integer.parquet",
        pa.array([1, large - 1, large], type=pa.uint64()),
        group=1,
        exposure_id=pa.array([101, 102, large], type=pa.uint64()),
    )
    b = partition(
        tmp_path / "strings.parquet",
        pa.array(["001", "1", "AB", None]).dictionary_encode(),
        stats=False,
        exposure_id=["0007", "other", "e2", "e3"],
    )
    out = tmp_path / "stars.parquet"
    r = extract([a, b], out, [large, "001", "ab"])
    assert r["inputs"][0]["skipped_groups"] == 2
    assert r["inputs"][1]["skipped_groups"] == 0
    assert r["missing_ids"] == ["ab"]
    assert [(c.source_id, c.exposure_id.tolist()) for c in iter_curves(out)] == [
        (str(large), [str(large)]),
        ("001", ["0007"]),
    ]


def test_zero_point_difference_metadata_quality_and_extras(tmp_path):
    p = partition(
        tmp_path / "a.parquet",
        ["001"] * 3,
        psf=[-5.0, 4.0, None],
        sigma=[1.0, 1.0, None],
        dq=[0, 0, 4],
        reference_flux=[100.0, 100.0, None],
        ra_deg=[80.12345678901234, None, None],
        dec_deg=[-69.0, None, None],
        f146_mag=[22.0, None, None],
        x_px=[3.0, 4.0, 5.0],
        band=["F146", "F087", "F146"],
    )
    out = tmp_path / "out.parquet"
    defaults = {k: v for k, v in DEFAULTS.items() if k != "band"}
    extract([p], out, defaults={**defaults, "flux_kind": "difference"})
    (curve,) = iter_curves(out)
    assert curve.source.ra_deg == 80.12345678901234
    assert curve.source.metadata["f146_mag"] == 22.0
    assert curve.metadata["flux_unit"] == "nJy" and curve.flux_kind == "difference"
    np.testing.assert_equal(curve.direct_flux, [95.0, 104.0, np.nan])
    assert curve.band.tolist() == ["F146", "F087", "F146"]
    assert curve.extras["x_px"].tolist() == [3.0, 4.0, 5.0]
    assert curve.valid.tolist() == [True, True, False]


@pytest.mark.parametrize(
    "fields,match",
    [
        ({"object": [1.0]}, "source_id"),
        ({"exposure_id": [1.5]}, "exposure_id"),
        ({"mid": pa.array([2462000.0], type=pa.float32())}, "float64"),
        ({"psf": [[5.0, 6.0]]}, "flat"),
        ({"dq": [1.0]}, "quality"),
        ({"sigma": [0.0]}, "positive error"),
        ({"time_system": ["MJD_UTC"]}, "overriding"),
        ({"mid": [61000.0]}, "absolute date"),
        (
            {"metadata": {b"roman.meta.model_type": b"ImageSourceCatalogModel"}},
            "detector catalog",
        ),
    ],
)
def test_invalid_partitions_rejected_before_publication(tmp_path, fields, match):
    src = partition(tmp_path / "p.parquet", ["001"], **fields)
    out = tmp_path / "out.parquet"
    with pytest.raises(IngestError, match=match):
        extract([src], out)
    assert not out.exists() and not list(tmp_path.glob(".roman-subset-*"))


def test_reject_inconsistent_overlaps_even_with_force(tmp_path):
    a = partition(tmp_path / "a.parquet", ["001"], exposure_id=["001"])
    b = partition(tmp_path / "b.parquet", ["001"], exposure_id=["001"], psf=[101.0])
    out = tmp_path / "out.parquet"
    out.write_bytes(b"prior result")
    with pytest.raises(IngestError, match="Output exists"):
        extract([a], out)
    with pytest.raises(IngestError, match="Conflicting duplicate"):
        extract([a, b], out, force=True)
    assert out.read_bytes() == b"prior result"
    with pytest.raises(IngestError, match="collides"):
        extract([a], a, force=True)
    with pytest.raises(IngestError, match="Duplicate partition"):
        extract([a, a], out, force=True)
    extract([a], out, force=True)
    assert len(list(iter_curves(out))) == 1


@pytest.mark.parametrize("second", ["001", "002"])
def test_incompatible_clocks(tmp_path, second):
    a = partition(tmp_path / "a.parquet", ["001"], time_system=["BJD_TDB"])
    b = partition(
        tmp_path / "b.parquet", [second], time_system=["MJD_UTC"], mid=[61000.0]
    )
    with pytest.raises(IngestError, match="Mixed time_system"):
        extract(
            [a, b],
            tmp_path / "subset.parquet",
            ["001", "002"],
            defaults={k: v for k, v in DEFAULTS.items() if k != "time_system"},
        )


@pytest.mark.parametrize(
    "key,value",
    [
        ("max_scan_rows", 1),
        ("max_rows", 1),
        ("max_scan_bytes", 1),
        ("max_bytes", 1),
        ("max_bytes", 500),
    ],
)
def test_bounds_cover_scan_stage_and_serialized_output(tmp_path, key, value):
    src = partition(tmp_path / "p.parquet", ["001", "001"])
    out = tmp_path / "out.parquet"
    with pytest.raises(IngestError, match=key):
        extract([src], out, limits=SubsetLimits(**{key: value}))
    assert not out.exists() and not list(tmp_path.glob(".roman-subset-*"))


def test_missing_roster_and_schema_incompatibilities(tmp_path):
    src = partition(tmp_path / "p.parquet", ["001"])
    other = partition(tmp_path / "other.parquet", ["001"], x_px=[4.0])
    out = tmp_path / "out.parquet"
    for ids, msg in [
        ([" 001"], "whitespace"),
        (["002"], "No measurements"),
        ([], "at least one"),
        (["1", 1], "Duplicate"),
    ]:
        with pytest.raises(IngestError, match=msg):
            extract([src], out, ids)
    with pytest.raises(IngestError, match="same canonical"):
        extract([src, other], out)
    with pytest.raises(IngestError, match="source_id must"):
        extract([src], out, defaults={**DEFAULTS, "source_id": "001"})
    out.write_bytes(b"unrelated result")
    with pytest.raises(IngestError, match="Output exists"):
        extract([src], out)


def test_multifile_pruning_across_many_small_partitions(tmp_path):
    # 8,192 rows in 512 groups. Only 16 groups, each of 16 rows, can contain this target.
    files = [
        partition(
            tmp_path / f"p{i:03}.parquet",
            [f"{s:06}" for s in range(512)],
            group=16,
            mid=[2462000.0 + i / 1000] * 512,
        )
        for i in range(16)
    ]
    out = tmp_path / "selected.parquet"
    r = extract(
        files, out, ["000071"], limits=SubsetLimits(batch_size=3, max_scan_rows=256)
    )
    assert (r["row_groups"], r["skipped_groups"], r["scan_rows"]) == (512, 496, 256)
    (c,) = iter_curves(out)
    assert c.source_id == "000071" and len(c.time) == 16


def test_both_clis_on_a_planted_transit(tmp_path):
    rng = np.random.default_rng(2048)
    t = np.arange(0.0, 10.0, 1 / 96)
    phase = (t - 0.43 + 1.0) % 2.0 - 1.0
    flux = (
        1.0
        - 0.017 * np.clip((0.05 - np.abs(phase)) / 0.008, 0.0, 1.0)
        + rng.normal(0, 0.0008, len(t))
    )
    parts = []
    for i, ix in enumerate(np.array_split(np.arange(len(t)), 4)):
        parts.append(
            partition(
                tmp_path / f"p{i}.parquet",
                ["007"] * len(ix),
                group=64,
                mid=2462000.0 + t[ix],
                psf=flux[ix],
                sigma=np.full(len(ix), 0.0008),
            )
        )
    out = tmp_path / "observations.parquet"
    env = {
        **os.environ,
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }

    def run(command, *args):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / command), *map(str, args)],
            check=True,
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            timeout=90,
        )
        return json.loads(done.stdout)

    report = run(
        "roman-subset.py",
        *parts,
        "--id",
        "007",
        "--mapping",
        json.dumps(MAPPING),
        "--defaults",
        json.dumps({**DEFAULTS, "flux_unit": "relative"}),
        "-o",
        out,
    )
    assert report["usable_rows"] == 960
    ws = tmp_path / "workspace"
    result = run(
        "roman.py",
        "--workspace",
        ws,
        "run",
        "upload",
        "--curves",
        out,
        "--offline",
        "--workers",
        1,
        "--search",
        "both",
        "--transit",
        '{"physical_fit":false,"max_signals":1}',
    )
    assert result["state"] == "complete" and result["counts"]["failed"] == 0
    hits = run(
        "roman.py", "--workspace", ws, "show", result["id"], "--filter", "transit"
    )["results"]
    assert hits[0]["source_id"] == "007"
    assert hits[0]["period_days"] == pytest.approx(2.0, abs=0.005)


def test_no_clobber_even_when_output_created_during_validation(tmp_path):
    src = partition(tmp_path / "in.parquet", ["001"])
    out = tmp_path / "out.parquet"

    def race(message):
        if message.startswith("Validating"):
            out.write_bytes(b"winning job")

    with pytest.raises(FileExistsError):
        extract([src], out, progress=race)
    assert out.read_bytes() == b"winning job"
    assert not list(tmp_path.glob(".roman-subset-*"))


def test_mutated_input_and_cancel_never_replace_prior_result(tmp_path):
    src = partition(tmp_path / "in.parquet", ["001"])
    out = tmp_path / "out.parquet"
    out.write_bytes(b"old")

    def mutate(message):
        if message.startswith("Validating"):
            partition(src, ["002", "003"])

    with pytest.raises(IngestError, match="changed"):
        extract([src], out, progress=mutate, force=True)
    calls = []

    def cancel():
        calls.append(True)
        if len(calls) == 3:
            raise RuntimeError("stopped")

    with pytest.raises(RuntimeError, match="stopped"):
        extract([src], out, ["002"], force=True, cancel=cancel)
    assert out.read_bytes() == b"old"
    assert not list(tmp_path.glob(".roman-subset-*"))


def test_standard_schema_and_null_optional_columns(tmp_path):
    src = tmp_path / "in.parquet"
    out = tmp_path / "out.parquet"
    pq.write_table(
        pa.table(
            dict(
                source_id=["000"],
                time=[2461400.0],
                time_system=["JD_TDB"],
                band=["F146"],
                flux=[1.0],
                error=[0.02],
                exposure_s=[65.0],
                quality=[0],
                exposure_id=[None],
                flux_unit=[None],
            )
        ),
        src,
    )
    receipt = subset_partitions([src], out, source_ids=["000"])
    assert receipt["output_schema"]["quality"] == "uint32"
    assert receipt["output_schema"]["source_id"] == "string"
    assert (
        len(receipt["selected_csv_sha256"]) == 64
        and "footer" in receipt["input_hash_scope"]
    )
    (c,) = iter_curves(out)
    assert c.source_id == "000" and c.exposure_id is None
    assert c.metadata["flux_unit"] == "arbitrary"


@pytest.mark.parametrize(
    "args",
    [
        {"max_scan_rows": 0},
        {"max_bytes": -5},
        {"batch_size": 65537},
        {"max_rows": 10000001},
    ],
)
def test_invalid_limits(args):
    with pytest.raises(IngestError):
        SubsetLimits(**args)
