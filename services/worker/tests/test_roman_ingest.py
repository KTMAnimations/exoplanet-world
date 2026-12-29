"""Offline acceptance tests for private uploads and local survey tables."""

import dataclasses
import hashlib
import json

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.roman.ingest import IngestError, iter_curves, merge_curves, read_sources


HEADER = "source_id,time,time_system,band,flux,error,exposure_s,quality"
POINT = "001,2461332.45,BJD_TDB,F146,100,0.1,52.4,0"


def table(tmp_path, rows, header=HEADER):
    path = tmp_path / "curves.csv"
    path.write_text("\ufeff" + "\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def test_unsorted_bands_duplicates_masked_data_and_provenance(tmp_path):
    path = table(
        tmp_path,
        [
            POINT + ",e2,11,-7,43,45,0.8",
            "1,61340.1,MJD_UTC,F158,-1,0.5,1,0,e2,,,,,",
            "001,2461331.45,BJD_TDB,F146,,,52.4,4294967295,e1,,,,,",
            POINT + ",e2,11,-7,43,45,0.8",
            "001,2461332.45,BJD_TDB,F087,105,1,13,0,e3,,,,,",
        ],
        HEADER + ",exposure_id,ra_deg,dec_deg,x_px,y_px,radius_solar",
    )
    audit = {}
    events = []
    a, b = iter_curves(path, csv_only=True, audit=audit, progress=events.append)
    assert (a.source_id, b.source_id) == ("001", "1")
    assert a.source.ra_deg == 11 and a.source.dec_deg == -7
    assert a.source.metadata == {"radius_solar": 0.8}
    assert a.time_system == "BJD_TDB"
    assert a.exposure_id.tolist() == ["e1", "e2", "e3"]
    assert a.band.tolist() == ["F146", "F146", "F087"]
    assert a.quality.dtype == np.uint32
    assert a.quality.tolist() == [0xFFFFFFFF, 0, 0]
    assert a.valid.tolist() == [False, True, True]
    assert np.isnan(a.flux[0]) and np.isnan(a.error[0])
    assert a.extras["x_px"][1] == 43
    assert b.flux[0] == -1 and b.valid[0]
    assert len(events) >= 2
    assert audit["input_rows"] == 5 and audit["rows"] == 4
    assert audit["duplicate_rows"] == 1 and audit["sources"] == 2
    assert audit["complete"] and audit["usable"] == 3
    assert (
        a.metadata["input_sha256"]
        == audit["sha256"]
        == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    json.dumps(audit, allow_nan=False)


def test_large_exact_ids_and_explicit_local_parquet_mapping(tmp_path):
    path = tmp_path / "sample.parquet"
    pq.write_table(
        pa.table(
            {
                "object": pa.array([2**64 - 2] * 2, type=pa.uint64()),
                "midpoint": [61300.0, 61301.0],
                "weighted_difference": [-0.1, 0.2],
                "uncertainty": [0.02, 0.02],
                "dq": [0, 0],
                "optional_unmapped": ["ignored", "ignored"],
            }
        ),
        path,
    )
    mapping = {
        "source_id": "object",
        "time": "midpoint",
        "flux": "weighted_difference",
        "error": "uncertainty",
        "quality": "dq",
    }
    defaults = {
        "time_system": "MJD_TDB",
        "band": "F146",
        "flux_unit": "nJy",
        "flux_kind": "difference",
        "exposure_s": 42.0,
        "reference_flux": 2.0,
    }
    audit = {}
    (curve,) = iter_curves(path, mapping=mapping, defaults=defaults, audit=audit)
    assert curve.source_id == str(2**64 - 2)
    np.testing.assert_allclose(curve.direct_flux, [1.9, 2.2])
    np.testing.assert_allclose(curve.flux, [-0.1, 0.2])
    assert audit["ignored_columns"] == ["optional_unmapped"]
    assert curve.metadata["flux_unit"] == "nJy"
    assert (
        curve.metadata["columns"] == mapping and curve.metadata["defaults"] == defaults
    )
    with pytest.raises(IngestError, match="overriding"):
        list(iter_curves(path, mapping=mapping, defaults={**defaults, "quality": 0}))
    with pytest.raises(IngestError, match="constant"):
        list(iter_curves(path, mapping=mapping, defaults={**defaults, "error": 1}))
    with pytest.raises(IngestError):
        list(iter_curves(path, mapping=mapping, defaults=defaults, csv_only=True))
    with pytest.raises(IngestError):
        list(iter_curves(path, csv_only=True))


def test_difference_flux_without_reference_remains_signed(tmp_path):
    path = table(tmp_path, [POINT + ",difference"], HEADER + ",flux_kind")
    (curve,) = iter_curves(path)
    assert curve.reference_flux is None
    with pytest.raises(ValueError, match="reference flux"):
        _ = curve.direct_flux


@pytest.mark.parametrize("dtype", [pa.float32(), pa.list_(pa.float64())])
def test_reject_lossy_or_vector_time(tmp_path, dtype):
    path = tmp_path / "unmapped.parquet"
    time = [[2461332.45]] if pa.types.is_list(dtype) else [2461332.45]
    fields = dict(zip(HEADER.split(","), ([x] for x in POINT.split(",")), strict=True))
    fields["time"] = pa.array(time, type=dtype)
    pq.write_table(pa.table(fields), path)
    with pytest.raises(IngestError, match="time"):
        list(iter_curves(path))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_id", "../outside"),
        ("source_id", "=FORMULA"),
        ("source_id", "abc\x00name"),
        ("source_id", "a" * 257),
        ("time", "61340"),
        ("time", "NaN"),
        ("time_system", "BJD_UTC"),
        ("time_system", "MJD_UTC"),
        ("time_system", ""),
        ("quality", "-1"),
        ("quality", "0.0"),
        ("quality", "4294967296"),
        ("quality", ""),
        ("band", "F146/other"),
        ("band", ""),
        ("flux", "nan"),
        ("flux", "Inf"),
        ("flux", "1e450"),
        ("error", ""),
        ("error", "0"),
        ("error", "-0.1"),
        ("exposure_s", "0"),
        ("flux_kind", "magnitude"),
        ("flux_unit", "mag"),
        ("reference_flux", "3"),
        ("ra_deg", "1.0"),
        ("mass_solar", "-1"),
        ("pmra_masyr", "0.2"),
    ],
)
def test_reject_malformed_observations(tmp_path, field, value):
    row = dict(zip(HEADER.split(","), POINT.split(","), strict=True))
    row[field] = value
    path = table(tmp_path, [",".join(row.values())], ",".join(row))
    with pytest.raises(IngestError):
        list(iter_curves(path, csv_only=True))


@pytest.mark.parametrize(
    ("header", "row"),
    [
        (HEADER, POINT + ",extra"),
        (HEADER + ",error", POINT + ",0.01"),
        (HEADER + ",admin", POINT + ",true"),
        (HEADER, POINT[:-2]),
        (HEADER, '"unfinished'),
        (HEADER, ""),
        ("", ""),
        (HEADER, "q" * 65537),
    ],
)
def test_reject_malformed_structure(tmp_path, header, row):
    with pytest.raises(IngestError):
        list(iter_curves(table(tmp_path, [row], header), csv_only=True))


def test_mixed_observational_conventions_and_conflicts_are_rejected(tmp_path):
    second = POINT.replace("32.45", "33.45")
    for invalid in (
        [POINT, POINT.replace(",100,", ",105,")],
        [POINT, second.replace("BJD_TDB", "JD_TDB")],
    ):
        with pytest.raises(IngestError):
            list(iter_curves(table(tmp_path, invalid)))
    for extra, a, b, second_point in (
        ("exposure_id", "a", "a", second),
        ("exposure_id", "e1", "e2", POINT),
        ("exposure_id", "a", "", second),
        ("flux_unit", "Jy", "nJy", second),
        ("flux_kind", "direct", "difference", second),
        ("ra_deg,dec_deg", "0,2", "0,1", second),
        ("flux_kind,reference_flux", "difference,1", "difference,", second),
        ("x_px", "1", "2", POINT),
    ):
        with pytest.raises(IngestError):
            list(
                iter_curves(
                    table(
                        tmp_path,
                        [POINT + "," + a, second_point + "," + b],
                        HEADER + "," + extra,
                    )
                )
            )


def test_source_roster_aliases_and_motion(tmp_path):
    path = table(
        tmp_path,
        ["1100385,3,6,268.252373401,-29.290431554,813.675,3393.599,17.001331,0.051"],
        "F146_zero_based_file_index,field,detector,ra_icrs_deg,dec_icrs_deg,x_px,y_px,F146_AB,q",
    )
    (source,) = read_sources(path, csv_only=True)
    assert source.source_id == "1100385"
    assert source.metadata["f146_mag"] == 17.001331 and source.metadata["detector"] == 6
    assert (
        "x_px" not in source.metadata
        and source.metadata["reference_x_1based_px"] == 813.675
    )
    assert (
        source.metadata["roster_sha256"]
        == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    path = table(
        tmp_path,
        ["a,0,-90,2016,2.0,-1"],
        "source_id,ra_deg,dec_deg,ref_epoch,pmra_masyr,pmdec_masyr",
    )
    (source,) = read_sources(path)
    assert source.metadata["pmra_masyr"] == 2


@pytest.mark.parametrize(
    "rows",
    [
        [],
        ["a,0,-91"],
        ["a,360,0"],
        ["a,1,0", "a,1,0"],
        ["a,1,"],
        ["../x,1,2"],
    ],
)
def test_invalid_roster(tmp_path, rows):
    with pytest.raises(IngestError):
        read_sources(table(tmp_path, rows, "source_id,ra_deg,dec_deg"))


def test_limits_and_cancel(tmp_path):
    path = table(tmp_path, [POINT, POINT.replace("001,", "002,")])
    with pytest.raises(IngestError, match="Observation count"):
        list(iter_curves(path, max_rows=1))
    with pytest.raises(IngestError, match="Source count"):
        list(iter_curves(path, max_sources=1))
    with pytest.raises(IngestError, match="Source count"):
        read_sources(
            table(tmp_path, ["a,1,1", "b,2,2"], "source_id,ra_deg,dec_deg"), limit=1
        )
    with path.open("wb") as stream:
        stream.truncate(8 * 1024**2 + 1)
    with pytest.raises(IngestError, match="size limit"):
        list(iter_curves(path, csv_only=True))
    path = table(tmp_path, [POINT] * 2049)
    checks = []

    def stop():
        checks.append(1)
        if len(checks) == 2:
            raise RuntimeError("stop")

    audit = {}
    with pytest.raises(RuntimeError, match="stop"):
        list(iter_curves(path, cancel=stop, audit=audit))
    assert audit["complete"] is False and audit["input_rows"] == 2048


def test_append_and_duplicate_identity(tmp_path):
    path = table(tmp_path, [POINT, POINT.replace("32.45", "33.45")])
    (original,) = iter_curves(path)
    path = table(
        tmp_path,
        [
            POINT.replace("32.45", "33.45") + ",e2,9",
            POINT.replace("32.45", "34.45") + ",e3,8",
        ],
        HEADER + ",exposure_id,x_px",
    )
    (newer,) = iter_curves(path)
    result = merge_curves([newer, original])
    assert result.time.tolist() == [2461332.45, 2461333.45, 2461334.45]
    assert result.exposure_id.tolist() == ["", "e2", "e3"]
    assert result.metadata["duplicate_rows"] == 1
    np.testing.assert_allclose(result.extras["x_px"], [np.nan, 9, 8])
    assert original.exposure_id is None and not original.extras
    with pytest.raises(IngestError, match="duplicate"):
        merge_curves([original, dataclasses.replace(newer, flux=newer.flux * 2)])
    with pytest.raises(IngestError, match="Incompatible"):
        merge_curves([original, dataclasses.replace(newer, time_system="JD_TDB")])
    with pytest.raises(IngestError, match="different source"):
        merge_curves(
            [
                original,
                dataclasses.replace(
                    newer, source=dataclasses.replace(newer.source, source_id="ABC")
                ),
            ]
        )


def test_parquet_optional_nulls_are_absent(tmp_path):
    path = tmp_path / "nulls.parquet"
    fields = dict(zip(HEADER.split(","), ([x] for x in POINT.split(",")), strict=True))
    fields["band"] = pa.array(["F146"]).dictionary_encode()
    pq.write_table(
        pa.table({**fields, "exposure_id": [None], "radius_solar": [None]}), path
    )
    (curve,) = iter_curves(path)
    assert curve.exposure_id is None and curve.source.metadata == {}
    assert curve.band.tolist() == ["F146"]
