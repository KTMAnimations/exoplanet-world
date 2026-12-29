"""Persistent astrometric comparison lists for rolling detector windows.

Only positions and selection provenance persist. Fluxes, uncertainties and
calibration coefficients are estimated from the requested measurements.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as data_field
from pathlib import Path

import numpy as np

from . import files
from .ingest_table import IngestError

_SHA = re.compile(r"[0-9a-f]{64}")


def _direction(ra: float, dec: float) -> np.ndarray:
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid field center.")
    ra, dec = np.deg2rad([ra, dec])
    return np.array([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)])


def _origin(product, sha256: str) -> dict:
    return {
        "dataset": product.dataset,
        "uri": product.uri,
        "revision": product.revision,
        "sha256": sha256,
        "ra_deg": float(product.ra),
        "dec_deg": float(product.dec),
    }


@dataclass(eq=False)
class Field:
    anchor: dict
    direction: np.ndarray
    references: np.ndarray | None = None
    selected_from: dict | None = None
    restored: bool = False
    unseeded: set[str] = data_field(default_factory=set)

    def record(self) -> dict:
        entry = {
            "anchor": self.anchor,
            "selected_from": self.selected_from,
            "positions_icrs_deg": self.references.tolist()
            if self.references is not None
            else [],
        }
        if self.unseeded and self.references is not None:
            entry["unseeded_revisions"] = sorted(self.unseeded)
        return entry


class ComparisonFields:
    """One run-local, checksummed registry per instrument setup and target list."""

    def __init__(self, cache_dir, products, *, config: dict, replay=None):
        self.root = Path(cache_dir) / "fields" if cache_dir is not None else None
        self.config = config
        self.chord = 2 * np.sin(np.deg2rad(config["field_radius_arcsec"] / 3600) / 2)
        self.groups: dict[tuple, list[Field]] = {}
        self.used: dict[Field, tuple] = {}
        self.invalidated = 0
        self.dirty = set()
        self.replay = None if replay is None else self._replay(replay)
        self.incoming = {}
        if (self.root is not None or self.replay is not None) and isinstance(
            products, (list, tuple)
        ):
            # Archive selections are metadata. Never invoke a product downloader
            # in this preflight. Check origin revisions even for reordered input.
            for item in products:
                product, path = item if isinstance(item, tuple) else (item, None)
                self.incoming[product.dataset] = (product, path)

    def _identity(self, group) -> dict:
        program, band, detector, roster = group
        return {
            **self.config,
            "program": program,
            "band": band,
            "detector": detector,
            "roster_astrometry_sha256": roster,
        }

    def _path(self, group):
        return self.root / (files.digest(self._identity(group)) + ".json")

    @staticmethod
    def _replay(records) -> dict:
        if not isinstance(records, (list, tuple)) or not records:
            raise IngestError("Expected a nonempty saved comparison field list.")
        groups = {}
        try:
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError("Expected a comparison field object.")
                payload = dict(record)
                if payload.pop("sha256") != files.digest(payload):
                    raise ValueError("Comparison field checksum mismatch.")
                key = files.digest(payload.pop("identity"))
                groups.setdefault(key, []).append(payload)
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            raise IngestError(f"Invalid comparison field manifest. {exc}") from exc
        return groups

    def _current(self, origin: dict, group) -> bool:
        program, band, detector, _ = group
        dataset = origin["dataset"]
        pattern = (
            rf"r{program:05d}[0-9]{{14}}_[0-9]{{4}}_{detector.lower()}_{band.lower()}"
        )
        if (
            not _SHA.fullmatch(origin["revision"])
            or not _SHA.fullmatch(origin["sha256"])
            or not re.fullmatch(pattern, dataset)
            or origin["uri"] != f"mast:ROMAN/product/{dataset}_cat.parquet"
        ):
            return False
        incoming = self.incoming.get(dataset)
        if incoming is None:
            # It is expected that the exposure that established an anchor
            # eventually ages out of the requested rolling window.
            return True
        product, path = incoming
        if (
            product.revision != origin["revision"]
            or product.ra != origin["ra_deg"]
            or product.dec != origin["dec_deg"]
        ):
            return False
        return (
            path is None
            or not Path(path).is_file()
            or files.file_sha(Path(path)) == origin["sha256"]
        )

    def _decode(self, group, entries) -> list[Field]:
        fields = []
        for entry in entries:
            anchor, selected = entry["anchor"], entry["selected_from"]
            if not self._current(anchor, group) or (
                selected is not None
                and selected != anchor
                and not self._current(selected, group)
            ):
                if self.replay is not None:
                    raise ValueError(
                        "The comparison field references a different product revision."
                    )
                self.invalidated += 1
                self.dirty.add(group)
                continue
            direction = _direction(anchor["ra_deg"], anchor["dec_deg"])
            if any(
                np.linalg.norm(f.direction - direction) <= self.chord for f in fields
            ):
                raise ValueError("Duplicate field centers.")
            coords = entry["positions_icrs_deg"]
            references = None
            if selected is not None:
                references = np.asarray(coords, dtype=np.float64)
                within = (
                    self.config["min_references"]
                    <= len(coords)
                    <= self.config["max_references"]
                )
                if (
                    not self.config["ensemble"]
                    or not within
                    or references.shape != (len(coords), 2)
                    or not np.isfinite(references).all()
                    or np.any((references[:, 0] < 0) | (references[:, 0] >= 360))
                    or np.any(np.abs(references[:, 1]) > 90)
                    or np.linalg.norm(
                        _direction(selected["ra_deg"], selected["dec_deg"]) - direction
                    )
                    > self.chord
                ):
                    raise ValueError("Invalid comparison-star positions.")
            elif coords:
                raise ValueError("Missing comparison selection provenance.")
            unseeded = entry.get("unseeded_revisions", [])
            if not isinstance(unseeded, list) or any(
                not _SHA.fullmatch(key) for key in unseeded
            ):
                raise ValueError(
                    "Invalid list of exposures preceding comparison selection."
                )
            fields.append(
                Field(
                    anchor,
                    direction,
                    references,
                    selected,
                    restored=True,
                    unseeded=set(unseeded),
                )
            )
        return fields

    def _load(self, group) -> list[Field]:
        identity = self._identity(group)
        if self.replay is not None:
            entries = self.replay.get(files.digest(identity))
            if entries is None:
                raise IngestError(
                    "Saved comparison fields require the original target roster, instrument and extraction settings."
                )
            try:
                return self._decode(group, entries)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise IngestError(
                    f"Cannot replay saved comparison fields. {exc}"
                ) from exc
        if self.root is None:
            return []
        try:
            record = files.read(self._path(group))
            payload = record["payload"]
            if (
                record["sha256"] != files.digest(payload)
                or payload["identity"] != identity
            ):
                raise ValueError("Invalid field registry checksum or identity.")
            return self._decode(group, payload["fields"])
        except FileNotFoundError:
            return []
        except (KeyError, TypeError, ValueError, OverflowError):
            # Never trust a partial or inconsistent registry. Recover from
            # validated per-exposure checkpoints or the actual products.
            self.invalidated += 1
            return []

    def match(self, product, roster: str) -> Field:
        self.incoming.setdefault(product.dataset, (product, None))
        group = (product.program, product.band, product.detector, roster)
        if group not in self.groups:
            self.groups[group] = self._load(group)
        direction = _direction(product.ra, product.dec)
        for field in self.groups[group]:
            if np.linalg.norm(direction - field.direction) <= self.chord:
                self.used[field] = group
                return field
        if self.replay is not None:
            raise IngestError(
                "No saved comparison field covers this detector pointing."
            )
        field = Field({}, direction)
        self.groups[group].append(field)
        self.used[field] = group
        return field

    def register(
        self, field: Field, product, sha256: str, references: np.ndarray
    ) -> None:
        for origin in (field.anchor, field.selected_from):
            if origin and origin["dataset"] == product.dataset:
                if origin["sha256"] != sha256 or origin["revision"] != product.revision:
                    raise IngestError(
                        "Comparison field origin differs from its recorded revision or bytes."
                    )
        if (
            field.references is not None
            and len(references) >= self.config["min_references"]
        ):
            if references is not field.references and not np.array_equal(
                references, field.references
            ):
                raise IngestError(
                    "Comparison positions differ from the saved field. Supply the original target roster."
                )
        changed = not field.anchor
        if changed:
            field.anchor = _origin(product, sha256)
        if (
            field.references is None
            and self.config["ensemble"]
            and len(references) < self.config["min_references"]
        ):
            # A sparse first exposure may have a low count of isolated stars
            # but still match stars selected in a later, cleaner exposure.
            # Preserve its original exclusion and checkpoint on exact replay.
            field.unseeded.add(product.revision)
        if (
            field.references is None
            and self.config["ensemble"]
            and len(references) >= self.config["min_references"]
        ):
            if self.replay is not None:
                raise IngestError("Reference stars differ from the saved selection.")
            field.references = references
            field.selected_from = _origin(product, sha256)
            changed = True
        group = self.used[field]
        if (
            (changed or group in self.dirty)
            and self.root is not None
            and self.replay is None
        ):
            self.dirty.discard(group)
            payload = {
                "identity": self._identity(group),
                "fields": [entry.record() for entry in self.groups[group]],
            }
            files.save(
                self._path(group),
                {"payload": payload, "sha256": files.digest(payload)},
                sync=True,
            )

    def audit(self) -> dict:
        # Include the actual coordinates. A rolling revision may no longer
        # contain the exposure from which they were originally measured.
        records = []
        # Preserve original center precedence in the overlap of two
        # footprints even if the new window encounters them in reverse order.
        for group, fields in self.groups.items():
            for field in fields:
                if field in self.used:
                    entry = {"identity": self._identity(group), **field.record()}
                    records.append({**entry, "sha256": files.digest(entry)})
        return {
            "comparison_fields": records,
            "comparison_replay": self.replay is not None,
            "restored_fields": sum(field.restored for field in self.used),
            "invalidated_fields": self.invalidated,
        }
