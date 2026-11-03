"""Verified DECam image retrieval using detector footprints, not SIA center search.

The original archive module remains frozen for the first catalog benchmark.
"""
from __future__ import annotations
import hashlib
import math
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import numpy as np
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from PIL import Image
from scipy.ndimage import map_coordinates
from .archive import ArchiveError, SOURCE_URL, download, query
from ..rubin.storage import atomic_json, file_hash
from .storage import resolve, store, original_hash

IMAGE_VERSION = 2


def exposure_metadata(ra, dec, directory, observations):
    # SIA can omit a detector even when its calibrated pixels are available.
    # Query the footprint table directly; still verify DATE-OBS/EXPTIME/WCS
    # in the downloaded FITS before displaying any pixels.
    ids = set()
    for observation in observations:
        start = Time(observation["mjd_utc"] - observation["exptime"] / 172800, format="mjd", scale="utc")
        ids.add("ct4m" + start.to_datetime().strftime("%Y%m%dt%H%M%S"))
    half_ra = .025 / max(math.cos(math.radians(dec)), .1)
    bounds = []
    for center in (ra - 360, ra, ra + 360):
        bounds.append(f"(spat_lolimit1 <= {center + half_ra:.9f} and spat_hilimit1 >= {center - half_ra:.9f})")
    where_ids = ",".join(f"'{identity}'" for identity in sorted(ids))
    sql = ("select access_url,date_obs,exptime,proctype,prodtype from ivoa_nsa.siav1 "
           "where instrument_name='DECam' and proctype='InstCal' and prodtype='image' "
           f"and obs_id in ({where_ids}) and ({' or '.join(bounds)}) "
           f"and spat_lolimit2 <= {dec + .025:.9f} and spat_hilimit2 >= {dec - .025:.9f} "
           "order by date_obs,access_url limit 257")
    rows, _ = query(sql, Path(directory) / "metadata-v2")
    if len(rows) >= 257:
        raise ArchiveError("Too many exposures overlap this field; use a shorter sequence")
    result = []
    for row in rows:
        url = row["access_url"]
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != "datalab.noirlab.edu" or parts.path != "/svc/cutout":
            continue
        args = parse_qs(parts.query)
        if not args.get("extn") or not args.get("siaRef"):
            continue
        # The cutout endpoint requires literal commas. URL-encoding them can
        # return an entire detector instead of the requested bounded cutout.
        row["access_url"] = url + f"&POS={ra:.9f},{dec:.9f}&SIZE={.04 / max(math.cos(math.radians(dec)), .1):.9f},0.04"
        result.append(row)
    return result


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
    rows = exposure_metadata(ra, dec, directory, observations)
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
            raise ArchiveError("Original calibrated images are unavailable for this sequence; try another object")
        # Multiple CCD entries may touch the cutout. Require a unique usable
        # image covering the target; never pick a different time to fill a gap.
        usable = []
        for row in candidates[:8]:
            url = str(row["access_url"])
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc != "datalab.noirlab.edu" or parts.path != "/svc/cutout":
                continue
            fits_path = directory / (hashlib.sha256(url.encode()).hexdigest()[:20] + ".fits")
            original_name = fits_path.name
            fits_path = resolve(fits_path)
            if not fits_path.exists():
                fits_path = store(fits_path, download(url, limit=8_000_000))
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
                    usable.append((display, {"url": url, "sha256": original_hash(fits_path), "date_utc": stamp,
                        "exptime": float(exposure), "file": original_name}))
            except Exception:
                continue
        if not usable:
            raise ArchiveError("No image passed the exposure-time, coordinate and coverage checks")
        display, record = max(usable, key=lambda item: np.isfinite(item[0]).sum())
        pixels.append(display)
        px, py = target.all_world2pix(observation["ra"], observation["dec"], 0)
        provenance.append({**record, "index": index, "marker": [float(px), float(width - 1 - py)],
                           "mjd_utc": observation["mjd_utc"], "width": width, "scale_arcsec_pixel": scale})
    # Each frame's own sky is removed, then one robust stretch serves all
    # frames; independently normalizing each object's peak can make noise
    # look like constant-brightness detections.
    from .steps import DISPLAY, level, quantize
    pixels, skies = level(pixels)
    stack = np.stack(pixels)
    finite = stack[np.isfinite(stack)]
    lo, hi = np.percentile(finite, [5, 99.5])
    if hi <= lo:
        raise ArchiveError("The images contain no usable intensity range")
    for i, display in enumerate(pixels):
        scaled = np.nan_to_num(np.clip((display - lo) / (hi - lo), 0, 1), nan=0)
        Image.fromarray(np.uint8(np.flipud(scaled) * 255)).save(directory / f"frame-{i}.png")
    for record, display in zip(provenance, quantize(pixels, directory, skies)):
        record.update(display)
    result = {"state": "ready", "version": IMAGE_VERSION, "frames": provenance, "north_up": True, "center": [ra, dec], "pixels": True, "display": DISPLAY,
              "stretch": {"low": float(lo), "high": float(hi)}, "source": SOURCE_URL}
    atomic_json(directory / "images.json", result)
    return result
