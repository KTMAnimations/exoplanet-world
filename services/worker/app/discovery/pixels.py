from __future__ import annotations

import hashlib
import io
import zipfile

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from .archive import ArchiveError, request_bytes
from .science import finite, phase


def pixel_review(result, rank, sector):
    star = result.get("star") or {}
    if star.get("ra") is None or star.get("dec") is None:
        raise ArchiveError("TIC coordinates are unavailable. Retry the target lookup first.")
    candidate = next((c for c in result["candidates"] if c["rank"] == rank), None)
    if not candidate or sector not in [p["sector"] for p in result["products"]]:
        raise ArchiveError("Select a candidate and one of its observed sectors.")
    params = {"ra": star["ra"], "dec": star["dec"], "x": 9, "y": 9, "units": "px", "sector": sector}
    content = request_bytes("https://mast.stsci.edu/tesscut/api/v0.1/astrocut", params=params, max_bytes=48 * 1024**2, timeout=120)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = [m for m in archive.infolist() if m.filename.lower().endswith(".fits")]
            if len(members) != 1 or members[0].file_size > 80 * 1024**2:
                raise ArchiveError("TESScut did not return one bounded pixel cutout for this sector.")
            data = archive.read(members[0])  # Never extract archive paths onto disk.
        with fits.open(io.BytesIO(data), memmap=False) as hdus:
            header, table = hdus[1].header, hdus[1].data
            if header.get("TIMESYS", hdus[0].header.get("TIMESYS")) != "TDB":
                raise ArchiveError("TESScut returned an unsupported time system.")
            time = np.asarray(table["TIME"], dtype=float) + header.get("BJDREFI", 2457000) + header.get("BJDREFF", 0) - 2457000
            cube = np.asarray(table["FLUX"], dtype=float)
            if cube.ndim != 3 or cube.shape[1:] != (9, 9):
                raise ArchiveError("TESScut returned an unexpected cutout shape.")
            valid = np.isfinite(time) & (np.asarray(table["QUALITY"]) == 0)
            ph = phase(time, candidate["period_days"], candidate["epoch_btjd"])
            duration = candidate["duration_hours"] / 24
            inside = valid & (np.abs(ph) < duration * .4)
            outside = valid & (np.abs(ph) > duration) & (np.abs(ph) < duration * 2)
            if inside.sum() < 5 or outside.sum() < 10:
                raise ArchiveError("Not enough good in-transit and nearby out-of-transit pixels in this sector. Try another sector.")
            mean_in, mean_out = np.nanmean(cube[inside], axis=0), np.nanmean(cube[outside], axis=0)
            difference = mean_out - mean_in
            uncertainty = np.sqrt(np.nanvar(cube[inside], axis=0) / inside.sum() + np.nanvar(cube[outside], axis=0) / outside.sum())
            snr = np.divide(difference, uncertainty, out=np.zeros_like(difference), where=uncertainty > 0)
            weight = np.where(snr > 3, np.maximum(difference, 0), 0)
            yy, xx = np.indices(weight.shape)
            centroid = [finite((xx * weight).sum() / weight.sum()), finite((yy * weight).sum() / weight.sum())] if weight.sum() > 0 else None
            try:
                target = WCS(hdus[2].header).world_to_pixel_values(star["ra"], star["dec"])
                target = [finite(v) for v in target]
                if len(target) != 2 or any(v is None for v in target):
                    target = None
            except (ValueError, KeyError, IndexError):
                target = None
            offset = float(np.linalg.norm(np.array(centroid) - np.array(target))) if centroid and target else None
            def matrix(arr):
                return [[finite(value) for value in row] for row in arr]
            return {"rank": rank, "sector": sector, "mean": matrix(mean_out), "difference": matrix(difference), "snr": matrix(snr),
                    "target": target, "centroid": centroid, "offset_pixels": finite(offset) if offset is not None else None,
                    "in_cadences": int(inside.sum()), "out_cadences": int(outside.sum()), "sha256": hashlib.sha256(data).hexdigest(),
                    "source": "https://mast.stsci.edu/tesscut/", "query": params,
                    "method": "Mean local out-of-transit minus in-transit image; positive difference pixels above 3 sigma form the centroid. No background-source probability or formal centroid uncertainty is computed."}
    except (zipfile.BadZipFile, OSError, KeyError, IndexError) as exc:
        raise ArchiveError("TESScut could not provide usable pixels. Retry or choose another sector.") from exc
