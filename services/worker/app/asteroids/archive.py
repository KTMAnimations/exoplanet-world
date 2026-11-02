"""Bounded access to public DAD rows and individual-exposure NOIRLab images."""
from __future__ import annotations

import csv
import hashlib
import io
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

import numpy as np
import requests
from astropy.io import fits
from astropy.table import Table
from astropy.time import Time
from astropy.wcs import WCS
from PIL import Image
from scipy.ndimage import map_coordinates

from ..rubin.storage import atomic_json, file_hash, now, read_json

QUERY_URL = "https://datalab.noirlab.edu/query/query"
SIA_URL = "https://datalab.noirlab.edu/sia/calibrated_all"
SOURCE_URL = "https://datalab.noirlab.edu/data/decam-asteroid-database"
DATASET = re.compile(r"[A-Za-z0-9_-]{1,90}")


class ArchiveError(ValueError):
    pass


def download(url, *, params=None, limit=20_000_000, headers=None, timeout=60):
    try:
        with requests.get(url, params=params, headers=headers, timeout=(15, timeout), stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            if response.is_redirect:
                raise ArchiveError("The archive changed its download endpoint; retry after checking the source")
            blocks, size = [], 0
            for block in response.iter_content(65536):
                size += len(block)
                if size > limit:
                    raise ArchiveError("Archive response exceeds this workspace's size limit")
                blocks.append(block)
            return b"".join(blocks)
    except requests.RequestException:
        raise ArchiveError("The public archive did not respond. Your saved work is safe; retry shortly.") from None


def query(sql, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(sql.encode()).hexdigest()
    path = directory / f"{key}.csv"
    record = read_json(directory / f"{key}.json")
    if record and path.is_file():
        if file_hash(path) != record["sha256"]:
            raise ArchiveError("Saved archive rows failed their checksum")
        data = path.read_bytes()
    else:
        # Public anonymous access, as documented in the official Data Lab client.
        data = download(QUERY_URL, params={"sql": sql, "ofmt": "csv", "async": "false"},
                        headers={"X-DL-AuthToken": "anonymous.0.0.anon_access"})
        if data.lstrip().startswith((b"Error", b"<")):
            raise ArchiveError("The archive could not answer this query; retry later")
        path.write_bytes(data)
        record = {"endpoint": QUERY_URL, "query": sql, "sha256": file_hash(path), "retrieved_at": now()}
        atomic_json(directory / f"{key}.json", record)
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8"))))
    if len(rows) >= 20000:
        raise ArchiveError("The archive query reached its row limit; this field was not partially analyzed")
    return rows, record


def catalog(directory):
    rows, _ = query("select dataset,nexposures,date,night,ngrp,filter from dad_dr2.movds "
                    "where nexposures between 4 and 12 and ngrp between 1 and 800 order by date desc limit 10000", directory)
    return [{"id": r["dataset"], "date": r["date"].split(" ")[0], "exposures": int(r["nexposures"]),
             "tracklets": int(r["ngrp"]), "filter": r["filter"].split(" ")[0]} for r in rows if DATASET.fullmatch(r["dataset"])]


def field_query(dataset):
    if not DATASET.fullmatch(dataset):
        raise ArchiveError("Choose a valid DECam sequence")
    return ("select o.dataset,o.groupid,o.movid,o.expid,o.ra_obs,o.dec_obs,o.x,o.y,o.xco,o.yco,o.cutout,"
            "e.expname,e.dateobs,e.mjdobs,e.exptime,e.tsep,g.mpcid,g.nobs,g.mag,g.rate "
            "from dad_dr2.movobs o join dad_dr2.movexp e on o.dataset=e.dataset and o.expid=e.expid "
            "join dad_dr2.movgrp g on o.dataset=g.dataset and o.groupid=g.groupid "
            f"where o.dataset='{dataset}' order by o.expid,o.groupid")


def normalize(rows):
    """Check units/time, remove exact duplicate detections, hide all labels."""
    detections, labels, originals, seen = [], {}, {}, {}
    for row in rows:
        try:
            ra, dec = float(row["ra_obs"]), float(row["dec_obs"])
            start, seconds = float(row["mjdobs"]), float(row["exptime"])
            parsed = float(Time(row["dateobs"].replace(" ", "T"), format="isot", scale="utc").mjd)
            if not all(math.isfinite(x) for x in (ra, dec, start, seconds)) or not (0 <= ra < 360 and -90 <= dec <= 90 and 0 < seconds < 3600):
                raise ValueError()
            if abs(parsed - start) * 86400 > 1:
                raise ArchiveError("Exposure date and MJD disagree; the sequence needs a timestamp check")
        except (ValueError, KeyError, TypeError):
            raise ArchiveError("The archive has incomplete or invalid coordinates or exposure times") from None
        key = (str(row["expid"]), ra, dec)
        label = row.get("mpcid", "").strip()
        if key in seen:
            previous = seen[key]
            # Conflicting labels cannot become a convenient ground truth.
            if labels[previous] != label:
                labels[previous] = ""
            continue
        # Opaque ID derived solely from scientific inputs, never group/designation.
        identity = hashlib.sha256(repr((key, start, seconds)).encode()).hexdigest()[:24]
        seen[key] = identity
        detections.append({"id": identity, "exposure": str(row["expid"]), "ra": ra, "dec": dec,
                           "mjd_utc": start + seconds / 172800})
        labels[identity], originals[identity] = label, dict(row)
    return detections, labels, originals


def image_metadata(ra, dec, directory):
    directory = Path(directory)
    path = directory / "images.xml"
    if not path.exists():
        content = download(SIA_URL, params={"POS": f"{ra:.9f},{dec:.9f}",
            "SIZE": f"{0.04 / max(math.cos(math.radians(dec)), 0.1):.9f},0.04", "VERB": 2})
        path.write_bytes(content)
    try:
        return Table.read(path, format="votable")
    except Exception:
        path.unlink(missing_ok=True)
        raise ArchiveError("Image metadata was incomplete; retry image retrieval") from None


def prepare_images(observations, directory, checkpoint=lambda: None):
    """Resample each verified exposure to the SAME north-up sky grid.

    This preserves visible asteroid motion. Centering each frame on the moving
    object, using a stack, or silently substituting another night is forbidden.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    ra = math.degrees(math.atan2(np.mean([math.sin(math.radians(o["ra"])) for o in observations]),
                                np.mean([math.cos(math.radians(o["ra"])) for o in observations]))) % 360
    dec = float(np.mean([o["dec"] for o in observations]))
    rows = image_metadata(ra, dec, directory)
    width, scale = 320, 0.4  # 128 arcsec field, sufficient for declared speed/span
    # Expand if necessary to contain the whole accepted track plus sky context.
    from .linker import project
    extent = np.max(np.abs(project([o["ra"] for o in observations], [o["dec"] for o in observations], (ra, dec))))
    scale = max(scale, (float(extent) + 18) * 2 / width)
    if scale * width > 144:
        raise ArchiveError("Motion exceeds the image review cutout size; export coordinates for a larger image search")
    target = WCS(naxis=2)
    target.wcs.crpix = [(width + 1) / 2] * 2
    target.wcs.cdelt = [-scale / 3600, scale / 3600]
    target.wcs.crval = [ra, dec]
    target.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    yy, xx = np.mgrid[:width, :width]
    sky = target.all_pix2world(xx, yy, 0)
    pixels, provenance = [], []
    for index, observation in enumerate(observations):
        checkpoint()
        start = observation["mjd_utc"] - observation["exptime"] / 172800
        candidates = []
        for row in rows:
            if str(row["prodtype"]) != "image" or str(row["proctype"]).lower() != "instcal":
                continue
            try:
                difference = abs(float(Time(str(row["date_obs"]), scale="utc").mjd) - start) * 86400
            except Exception:
                continue
            if difference <= 1:
                candidates.append(row)
        if not candidates:
            raise ArchiveError("Original calibrated images are unavailable for this sequence; the sky-position plot remains available")
        # Multiple CCD entries may touch the cutout. Require a unique usable
        # image covering the target; never pick a different time to fill a gap.
        usable = []
        for row in candidates[:8]:
            url = str(row["access_url"])
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc != "datalab.noirlab.edu" or parts.path != "/svc/cutout":
                continue
            fits_path = directory / (hashlib.sha256(url.encode()).hexdigest()[:20] + ".fits")
            if not fits_path.exists():
                fits_path.write_bytes(download(url, limit=8_000_000))
            try:
                with fits.open(fits_path, memmap=False) as hdus:
                    hdu = next(h for h in hdus if h.data is not None and h.data.ndim == 2)
                    header = hdu.header
                    primary = hdus[0].header
                    stamp = header.get("DATE-OBS", primary.get("DATE-OBS"))
                    exposure = header.get("EXPTIME", primary.get("EXPTIME"))
                    if stamp is None or exposure is None or abs(float(Time(stamp, scale="utc").mjd) - start) * 86400 > 1 or abs(float(exposure) - observation["exptime"]) > 0.1:
                        continue
                    wcs = WCS(header).celestial
                    x, y = wcs.all_world2pix(*sky, 0)
                    data = hdu.data.astype(float)
                    display = map_coordinates(data, [y, x], order=1, cval=np.nan, mode="constant")
                    ox, oy = wcs.all_world2pix(observation["ra"], observation["dec"], 0)
                    if not (5 <= ox < data.shape[1] - 5 and 5 <= oy < data.shape[0] - 5):
                        continue
                    usable.append((display, {"url": url, "sha256": file_hash(fits_path), "date_utc": stamp,
                        "exptime": float(exposure), "file": fits_path.name}))
            except Exception:
                continue
        if not usable:
            raise ArchiveError("No image passed the exposure-time, coordinate and coverage checks")
        display, record = max(usable, key=lambda item: np.isfinite(item[0]).sum())
        pixels.append(display)
        px, py = target.all_world2pix(observation["ra"], observation["dec"], 0)
        provenance.append({**record, "index": index, "marker": [float(px), float(width - 1 - py)],
                           "mjd_utc": observation["mjd_utc"], "width": width, "scale_arcsec_pixel": scale})
    # Common robust stretch for all frames; independently normalizing each
    # object's peak can make noise look like constant-brightness detections.
    stack = np.stack(pixels)
    finite = stack[np.isfinite(stack)]
    lo, hi = np.percentile(finite, [5, 99.5])
    if hi <= lo:
        raise ArchiveError("The images contain no usable intensity range")
    for i, display in enumerate(pixels):
        scaled = np.nan_to_num(np.clip((display - lo) / (hi - lo), 0, 1), nan=0)
        Image.fromarray(np.uint8(np.flipud(scaled) * 255)).save(directory / f"frame-{i}.png")
    result = {"state": "ready", "frames": provenance, "north_up": True, "center": [ra, dec],
              "stretch": {"low": float(lo), "high": float(hi)}, "source": SOURCE_URL}
    atomic_json(directory / "images.json", result)
    return result
