"""Build the commissioning WFI06 rehearsal roster from Terry et al. v0.1.

Download CAT.F146.parquet from https://doi.org/10.5281/zenodo.24993197.
Run with the worker dependencies (NumPy, SciPy, PyArrow) and the catalog path.
The AB interval was chosen in a commissioning pilot. Membership within each
interval is random and does not depend on the individual light curves.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from scipy.spatial import cKDTree

_SOURCE = "10.5281/zenodo.24993197"
_FILE_BYTES = 1_072_640_132
_PROJECTION_SHA256 = "a895dd3d88feefde25cb12e943aef04683d1105920031abea717d36a05a4fbeb"
_FIELD, _DETECTOR = 3, 6
_EDGES = np.linspace(17.9, 18.4, 11)
_SEED = 1420
_COLUMNS = ("ABmag", "q", "sat", "field", "det", "x", "y")
_HEADER = (
    "F146_zero_based_file_index",
    "field",
    "detector",
    "ra_icrs_deg",
    "dec_icrs_deg",
    "x_px",
    "y_px",
    "F146_AB",
    "q",
)


def _groups(table: pq.ParquetFile):
    """Read every potential bright neighbor but only the necessary sky positions."""
    for i in range(table.metadata.num_row_groups):
        group = table.metadata.row_group(i)
        magnitude = group.column(table.schema.names.index("ABmag")).statistics
        sky = magnitude.max >= _EDGES[0] and magnitude.min < _EDGES[-1]
        if magnitude.min < max(19, _EDGES[-1]):
            yield i, (*_COLUMNS, "ra", "dec") if sky else _COLUMNS


def _projection_hash(path: Path, table: pq.ParquetFile) -> str:
    """Verify the source header, footer and compressed columns actually used."""
    if path.stat().st_size != _FILE_BYTES:
        raise ValueError("Expected CAT.F146.parquet from Zenodo record 24993197")
    with path.open("rb") as stream:
        digest = hashlib.sha256(stream.read(4))
        stream.seek(-65536, 2)
        digest.update(stream.read())
        for i, keys in _groups(table):
            group = table.metadata.row_group(i)
            for name in keys:
                column = group.column(table.schema.names.index(name))
                stream.seek(column.dictionary_page_offset or column.data_page_offset)
                digest.update(stream.read(column.total_compressed_size))
    return digest.hexdigest()


def _footprint(table: pq.ParquetFile) -> dict[str, np.ndarray]:
    """Retain only one detector from each relevant magnitude-sorted row group."""
    if table.metadata.num_rows != 28_889_444:
        raise ValueError("Unexpected Terry et al. catalog revision")
    columns = {key: [] for key in (*_COLUMNS, "ra", "dec", "index")}
    for i, keys in _groups(table):
        offset = sum(table.metadata.row_group(j).num_rows for j in range(i))
        data = table.read_row_group(i, columns=list(keys))
        if any(values.null_count for values in data.columns):
            raise ValueError("Missing Terry catalog values")
        field = data["field"].cast("int8").to_numpy()
        det = data["det"].to_numpy()
        rows = np.flatnonzero((field == _FIELD) & (det == _DETECTOR))
        columns["index"].append(offset + rows)
        for name in keys:
            values = field if name == "field" else data[name].to_numpy()
            columns[name].append(values[rows])
        if "ra" not in keys:
            for name in ("ra", "dec"):
                columns[name].append(np.full(len(rows), np.nan))
    return {name: np.concatenate(parts) for name, parts in columns.items()}


def _eligible(data: dict[str, np.ndarray]) -> np.ndarray:
    magnitude = data["ABmag"].astype(np.float64)
    q = data["q"]
    x, y = data["x"], data["y"]
    # Terry uses one-based pixels. Match by ICRS sky coordinates downstream.
    keep = (
        (magnitude >= _EDGES[0])
        & (magnitude < _EDGES[-1])
        & (data["sat"] == 0)
        & (q >= 0)
        & (q < 0.1)
        & (x > 21)
        & (x < 4068)
        & (y > 21)
        & (y < 4068)
        & np.isfinite(data["ra"])
        & np.isfinite(data["dec"])
    )
    bright = magnitude < 19
    candidates = np.flatnonzero(keep)
    xy = np.column_stack((x, y))
    distances, _ = cKDTree(xy[bright]).query(xy[candidates], k=2)
    # For a bright target its own row is the nearest match. For a fainter
    # target the first match is already a distinct comparison star.
    nearest_other = np.where(bright[candidates], distances[:, 1], distances[:, 0])
    return candidates[nearest_other > 6]


def _stratified(
    data: dict[str, np.ndarray], eligible: np.ndarray
) -> tuple[np.ndarray, list[int]]:
    rng = np.random.default_rng(_SEED)
    mag = data["ABmag"][eligible].astype(np.float64)
    groups = []
    sizes = []
    for lo, hi in zip(_EDGES[:-1], _EDGES[1:], strict=True):
        pool = eligible[(mag >= lo) & (mag < hi)]
        if len(pool) < 100:
            raise ValueError(f"Too few stars in the [{lo:.2f}, {hi:.2f}) AB bin")
        groups.append(rng.choice(pool, size=100, replace=False))
        sizes.append(len(pool))
    # Restore magnitude order so smaller worker runs can sample this
    # roster at evenly spaced indices and retain the full magnitude range.
    return np.sort(np.concatenate(groups)), sizes


def build_roster(catalog: Path, output: Path) -> dict:
    with pq.ParquetFile(catalog) as table:
        if _projection_hash(catalog, table) != _PROJECTION_SHA256:
            raise ValueError("Catalog projection differs from the published v0.1 input")
        data = _footprint(table)
    eligible = _eligible(data)
    selected, sizes = _stratified(data, eligible)
    with output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(_HEADER)
        for i in selected:
            writer.writerow(
                [
                    data["index"][i],
                    _FIELD,
                    _DETECTOR,
                    f"{data['ra'][i]:.9f}",
                    f"{data['dec'][i]:.9f}",
                    f"{data['x'][i]:.3f}",
                    f"{data['y'][i]:.3f}",
                    f"{data['ABmag'][i]:.6f}",
                    f"{data['q'][i]:.3f}",
                ]
            )
    return {
        "catalog": _SOURCE,
        "field": _FIELD,
        "detector": _DETECTOR,
        "seed": _SEED,
        "eligible": len(eligible),
        "eligible_per_bin": sizes,
        "ab_bin_edges": np.round(_EDGES, 2).tolist(),
        "selected": len(selected),
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--out", type=Path, default=Path("roster_unsaturated.csv"))
    options = parser.parse_args()
    print(json.dumps(build_roster(options.catalog, options.out), indent=2))
