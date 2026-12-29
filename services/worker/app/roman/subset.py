"""Select exact source IDs from local flat, per-measurement Parquet partitions.

Only the explicitly chosen rows are validated as observations. Input receipts
describe file metadata and projected work, never a digest of unread data pages.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import os
import tempfile
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from . import ingest_table as table
from .files import digest
from .ingest_table import IngestError

_TEXT = {"source_id", "exposure_id", "time_system", "band", "flux_kind", "flux_unit"}
_MAX_FILES = 4096
_MAX_ROSTER_BYTES = 32 * 1024**2


@dataclass(frozen=True)
class SubsetLimits:
    """Bounds on work before publication, including selected duplicate rows."""

    max_rows: int = 1_000_000
    max_bytes: int = 512 * 1024**2
    max_scan_rows: int = 100_000_000
    max_scan_bytes: int = 8 * 1024**3
    batch_size: int = 8192

    def __post_init__(self):
        for name, n in asdict(self).items():
            if type(n) is not int or n <= 0:
                raise IngestError(f"{name} must be a positive integer.")
        if self.batch_size > 65536 or self.max_rows > table._MAX_ROWS:
            raise IngestError(
                "Maximum batch size is 65536 and selected row limit is 10000000."
            )


def _roster_ids(path: Path):
    if not path.is_file() or path.stat().st_size > _MAX_ROSTER_BYTES:
        raise IngestError("Expected a local roster CSV of at most 32 MiB.")
    with path.open("rb") as stream:
        rows = table._csv_records(stream, hashlib.sha256(), _MAX_ROSTER_BYTES)
        _, names = next(rows, (None, []))
        if "source_id" not in names or len(names) != len(set(names)):
            raise IngestError(
                "Roster CSV requires a source_id header and unique column names."
            )
        index = names.index("source_id")
        for line, row in rows:
            if len(row) != len(names):
                raise IngestError(f"Wrong number of roster columns on line {line}.")
            yield row[index]


def _targets(source_ids, roster):
    if isinstance(source_ids, (str, bytes)):
        raise IngestError("Supply an iterable of exact source IDs.")
    ids = set()
    for values in (source_ids, _roster_ids(Path(roster)) if roster is not None else ()):
        for value in values:
            token = table._id(value, "source_id")
            if str(value) != token:
                raise IngestError("Source IDs cannot have surrounding whitespace.")
            if token in ids:
                raise IngestError(f"Duplicate requested source_id {token!r}.")
            ids.add(token)
            if len(ids) > table._MAX_SOURCES:
                raise IngestError("Request at most 100000 source IDs.")
    if not ids:
        raise IngestError("Supply at least one source ID or a roster CSV.")
    return sorted(ids)


def _base_type(dtype):
    return dtype.value_type if pa.types.is_dictionary(dtype) else dtype


def _project(parquet, mapping, defaults):
    schema = parquet.schema_arrow
    if (schema.metadata or {}).get(
        b"roman.meta.model_type"
    ) == b"ImageSourceCatalogModel":
        raise IngestError("Use archive mode for Roman per-exposure detector catalogs.")
    if any(pa.types.is_nested(_base_type(field.type)) for field in schema):
        raise IngestError("Only flat Parquet partitions are supported.")
    info = {}
    columns = table._schema(schema.names, mapping, defaults, False, info)
    for key, name in columns.items():
        dtype = _base_type(schema.field(name).type)
        if pa.types.is_null(dtype) and key not in table._REQUIRED:
            continue
        text = pa.types.is_string(dtype) or pa.types.is_large_string(dtype)
        integer = pa.types.is_integer(dtype)
        floating = pa.types.is_floating(dtype)
        if key in {"source_id", "exposure_id", "quality"} and not (text or integer):
            raise IngestError(f"{key} requires text or integer values.")
        if key in _TEXT - {"source_id", "exposure_id"} and not text:
            raise IngestError(f"{key} requires text values.")
        if key in {"time", "ra_deg", "dec_deg"} and floating and dtype.bit_width < 64:
            raise IngestError(f"{key} needs at least float64 precision.")
        if not (text or integer or floating):
            raise IngestError(f"Unsupported scalar type for {key}.")
    info["types"] = {f.name: str(f.type) for f in schema}
    return columns, info


def _lookup(ids, dtype):
    if pa.types.is_integer(dtype):
        high = (1 << (dtype.bit_width - int(pa.types.is_signed_integer(dtype)))) - 1
        # A textual "001" must never select the integer 1.
        numbers = (
            int(s)
            for s in ids
            if s.isascii() and s.isdecimal() and (s == "0" or not s.startswith("0"))
        )
        values = sorted(x for x in numbers if x <= high)
    else:
        values = ids
    return values, pa.array(values, type=dtype)


def _candidates(chunk, values, lookup):
    """Prune only with usable statistics in the column's exact logical type."""
    if not values:
        return None
    try:
        stats = chunk.statistics
        if stats is None or not stats.has_min_max:
            return lookup
        low, high = stats.min, stats.max
        if (
            type(low) is not type(values[0])
            or type(high) is not type(low)
            or low > high
        ):
            return lookup
        first = bisect_left(values, low)
        last = bisect_right(values, high, lo=first)
        return None if first == last else lookup.slice(first, last - first)
    except (UnicodeError, NotImplementedError, pa.ArrowInvalid):
        # Unknown or undecodable statistics are never evidence of absence.
        return lookup


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _footer(stream, size):
    if size < 12:
        raise IngestError("Truncated Parquet partition.")
    stream.seek(-8, 2)
    trailer = stream.read(8)
    n = int.from_bytes(trailer[:4], "little")
    if trailer[4:] != b"PAR1" or n > min(size - 12, 32 * 1024**2):
        raise IngestError("Expected a regular Parquet footer up to 32 MiB.")
    stream.seek(-8 - n, 2)
    fingerprint = hashlib.sha256(stream.read(n + 8)).hexdigest()
    stream.seek(0)
    return fingerprint


class _Selection:
    """A private bounded CSV bridges Arrow's filtered batches to the upload validator."""

    def __init__(self, stream, limits, ids, cancel):
        self.stream = stream
        self.limits = limits
        self.ids = ids
        self.cancel = cancel
        self.header = None
        self.lookups = {}
        self.schemas = {}
        self.inputs = []
        self.stamps = {}
        self.counts = dict(
            input_rows=0,
            row_groups=0,
            skipped_groups=0,
            scan_rows=0,
            projected_uncompressed_bytes=0,
            selected_rows=0,
        )

    def _write(self, rows):
        text = io.StringIO()
        csv.writer(text).writerows(rows)
        data = text.getvalue().encode("utf-8")
        if self.stream.tell() + len(data) > self.limits.max_bytes:
            raise IngestError("Selected staging data exceed max_bytes.")
        self.stream.write(data)

    def partition(self, path, mapping, defaults):
        before = _stamp(path)
        rec = dict.fromkeys(self.counts, 0)
        with path.open("rb") as stream:
            footer = _footer(stream, before[2])
            with pq.ParquetFile(
                stream,
                thrift_string_size_limit=16 * 1024**2,
                thrift_container_size_limit=100_000,
            ) as parquet:
                columns, schema = _project(parquet, mapping, defaults)
                key = digest(schema)
                self.schemas.setdefault(key, schema)
                header = sorted(columns.keys() | defaults.keys())
                if self.header is None:
                    self.header = header
                    self._write([header])
                elif self.header != header:
                    raise IngestError(
                        "Partitions must provide the same canonical fields."
                    )
                meta = parquet.metadata
                rec.update(input_rows=meta.num_rows, row_groups=meta.num_row_groups)
                self._scan(parquet, columns, defaults, rec)
        if _stamp(path) != before:
            raise IngestError("Partition changed during selection.")
        self.stamps[path] = before
        self.inputs.append(
            dict(
                path=str(path),
                bytes=before[2],
                mtime_ns=before[3],
                footer_sha256=footer,
                schema_key=key,
                **rec,
            )
        )
        for k, v in rec.items():
            self.counts[k] += v

    def _scan(self, parquet, columns, defaults, rec):
        schema = parquet.schema_arrow
        id_name = columns["source_id"]
        dtype = _base_type(schema.field(id_name).type)
        if dtype not in self.lookups:
            self.lookups[dtype] = _lookup(self.ids, dtype)
        indices = {name: schema.get_field_index(name) for name in columns.values()}
        for i in range(parquet.metadata.num_row_groups):
            if self.cancel:
                self.cancel()
            group = parquet.metadata.row_group(i)
            if group.num_rows == 0:
                rec["skipped_groups"] += 1
                continue
            chunks = {name: group.column(j) for name, j in indices.items()}
            if any(
                c.file_path or c.total_uncompressed_size < 0 for c in chunks.values()
            ):
                raise IngestError(
                    "External column chunks or invalid byte sizes are unsupported."
                )
            subset = _candidates(chunks[id_name], *self.lookups[dtype])
            if subset is None:
                rec["skipped_groups"] += 1
                continue
            rec["scan_rows"] += group.num_rows
            rec["projected_uncompressed_bytes"] += sum(
                c.total_uncompressed_size for c in chunks.values()
            )
            if self.counts["scan_rows"] + rec["scan_rows"] > self.limits.max_scan_rows:
                raise IngestError("Projected row groups exceed max_scan_rows.")
            if (
                self.counts["projected_uncompressed_bytes"]
                + rec["projected_uncompressed_bytes"]
                > self.limits.max_scan_bytes
            ):
                raise IngestError("Projected column chunks exceed max_scan_bytes.")
            for batch in parquet.iter_batches(
                batch_size=self.limits.batch_size,
                row_groups=[i],
                columns=list(indices),
                use_threads=False,
            ):
                if self.cancel:
                    self.cancel()
                ids = batch.column(id_name)
                if pa.types.is_dictionary(ids.type):
                    ids = ids.dictionary_decode()
                hit = pc.is_in(ids, value_set=subset, skip_nulls=True)
                count = pc.sum(hit).as_py()
                if not count:
                    continue
                rec["selected_rows"] += count
                if (
                    self.counts["selected_rows"] + rec["selected_rows"]
                    > self.limits.max_rows
                ):
                    raise IngestError("Selected observations exceed max_rows.")
                projected = batch.filter(hit).to_pydict()
                self._write(
                    zip(
                        *(
                            projected[columns[k]]
                            if k in columns
                            else [defaults[k]] * count
                            for k in self.header
                        ),
                        strict=True,
                    )
                )


def _standardize(stage, out, selection, report):
    """Run the existing cross-partition overlap validator and emit its sorted curves."""
    limits = selection.limits
    fields = sorted(set(selection.header) | {"flux_kind", "flux_unit"})
    types = {field: pa.string() for field in _TEXT}
    types["quality"] = pa.uint32()
    schema = pa.schema([(k, types.get(k, pa.float64())) for k in fields])
    # Coalesce tiny read batches to avoid a large Parquet metadata footer.
    output_group = max(4096, limits.batch_size)
    buffered = {k: [] for k in fields}
    found, masked = set(), []
    audit = {}
    system = None
    with out.open("wb") as stream:
        with pq.ParquetWriter(stream, schema, compression="zstd") as writer:

            def flush():
                if buffered["source_id"]:
                    writer.write_table(pa.Table.from_pydict(buffered, schema=schema))
                    for values in buffered.values():
                        values.clear()
                    if stream.tell() > limits.max_bytes:
                        raise IngestError("Output Parquet exceeds max_bytes.")

            for curve in table.iter_curves(
                stage,
                max_rows=limits.max_rows,
                max_sources=len(selection.ids),
                audit=audit,
                cancel=selection.cancel,
            ):
                if system and curve.time_system != system:
                    raise IngestError(
                        "Mixed time_system values across selected sources."
                    )
                system = curve.time_system
                found.add(curve.source_id)
                if not curve.valid.any():
                    masked.append(curve.source_id)
                constants = dict(
                    source_id=curve.source_id,
                    time_system=system,
                    flux_kind=curve.flux_kind,
                    flux_unit=curve.metadata["flux_unit"],
                    ra_deg=curve.source.ra_deg,
                    dec_deg=curve.source.dec_deg,
                    **curve.source.metadata,
                )
                start = 0
                while start < len(curve.time):
                    if selection.cancel:
                        selection.cancel()
                    stop = min(
                        len(curve.time),
                        start + output_group - len(buffered["source_id"]),
                    )
                    for field, values in buffered.items():
                        array = curve.extras.get(field, getattr(curve, field, None))
                        if field in constants or array is None:
                            values.extend([constants.get(field)] * (stop - start))
                        else:
                            values.extend(array[start:stop].tolist())
                    start = stop
                    if len(buffered["source_id"]) == output_group:
                        flush()
            flush()
        stream.flush()
        if stream.tell() > limits.max_bytes:
            raise IngestError("Output Parquet exceeds max_bytes.")
        os.fsync(stream.fileno())

    if (
        not audit["complete"]
        or audit["input_rows"] != selection.counts["selected_rows"]
    ):
        raise IngestError("Incomplete validation of the selected rows.")
    missing = sorted(set(selection.ids) - found)
    warnings = []
    if missing:
        warnings.append(f"No measurements found for {len(missing)} requested IDs.")
    if masked:
        warnings.append(
            f"All measurements were excluded for {len(masked)} requested IDs."
        )
    report.update(
        missing_ids=missing,
        masked_only_ids=sorted(masked),
        warnings=warnings,
        sources=len(found),
        time_system=system,
        output_rows=audit["rows"],
        usable_rows=audit["usable"],
        duplicate_rows=audit["duplicate_rows"],
        selected_csv_sha256=audit["sha256"],
        output_schema={field.name: str(field.type) for field in schema},
        output_bytes=out.stat().st_size,
        output_sha256=table.file_digest(out, selection.cancel),
    )


def subset_partitions(
    partitions: Iterable[str | Path],
    output: str | Path,
    *,
    source_ids: Iterable[str | int] = (),
    roster: str | Path | None = None,
    mapping: Mapping[str, str] | None = None,
    defaults: Mapping | None = None,
    limits: SubsetLimits = SubsetLimits(),
    force: bool = False,
    cancel: table.Cancel = None,
    progress: table.Progress = None,
) -> dict:
    """Write one validated, deduplicated upload file and return a JSON-ready audit."""
    output = Path(output)
    if output.suffix.lower() != ".parquet" or not output.parent.is_dir():
        raise IngestError("Choose a .parquet output in an existing directory.")
    if output.is_symlink() or (output.exists() and (not force or not output.is_file())):
        raise IngestError(
            "Output exists. Choose a different path or use --force on a regular file."
        )
    if not isinstance(limits, SubsetLimits):
        raise IngestError("limits must be SubsetLimits.")
    if isinstance(partitions, (str, bytes, Path)):
        raise IngestError("Supply an iterable of local Parquet paths.")
    ids = _targets(source_ids, roster)
    if roster is not None and output.exists() and output.samefile(roster):
        raise IngestError("Output cannot replace the roster.")
    mapping = {} if mapping is None else mapping
    defaults = {} if defaults is None else defaults
    if not isinstance(defaults, Mapping) or "source_id" in defaults:
        raise IngestError(
            "Use a mapping of constants. source_id must be an input column."
        )
    if any(
        type(v) not in (int, float, str)
        or (type(v) is float and not math.isfinite(v))
        or len(str(v)) > table._MAX_FIELD
        for v in defaults.values()
    ):
        raise IngestError("Defaults must be short text or finite numeric scalars.")

    seen = set()
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".roman-subset-") as tmp:
        stage = Path(tmp) / "selected.csv"
        pending = Path(tmp) / "standard.parquet"
        with stage.open("wb") as stream:
            selection = _Selection(stream, limits, ids, cancel)
            for index, item in enumerate(partitions, 1):
                if cancel:
                    cancel()
                path = Path(item)
                if index > _MAX_FILES:
                    raise IngestError(
                        f"Use at most {_MAX_FILES} partitions per selection."
                    )
                if path.suffix.lower() != ".parquet" or not path.is_file():
                    raise IngestError("Expected local .parquet partitions.")
                identity = _stamp(path)[:2]
                if identity in seen or (output.exists() and output.samefile(path)):
                    raise IngestError(
                        "Duplicate partition or output collides with an input."
                    )
                seen.add(identity)
                if progress:
                    progress(f"Selecting from partition {index} ({path.name}).")
                try:
                    selection.partition(path, mapping, defaults)
                except (ValueError, pa.ArrowException, OSError) as exc:
                    raise IngestError(
                        f"Partition {index} ({path.name}). {exc}"
                    ) from exc
        if not selection.counts["selected_rows"]:
            raise IngestError(
                f"No measurements found for any of the {len(ids)} requested IDs."
            )
        report = dict(
            requested_ids=len(ids),
            requested_ids_sha256=digest(ids),
            input_hash_scope="Parquet footer metadata, four-byte length and trailing PAR1 only",
            limits=asdict(limits),
            pyarrow_version=pa.__version__,
            schemas=selection.schemas,
            inputs=selection.inputs,
            output=str(output),
            **selection.counts,
        )
        if progress:
            progress("Validating selected observations and overlapping epochs.")
        _standardize(stage, pending, selection, report)
        if cancel:
            cancel()
        if any(_stamp(path) != original for path, original in selection.stamps.items()):
            raise IngestError("Partition changed before publication.")
        pending.chmod(0o600)
        if force:
            os.replace(pending, output)
        else:
            # Atomic create even if another process won the race during validation.
            os.link(pending, output)
        return report
