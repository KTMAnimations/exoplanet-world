"""Bounded public DECam single-exposure fields; no asteroid catalog inputs."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import math
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from astropy.wcs.utils import pixel_to_skycoord, skycoord_to_pixel
import numpy as np

from .archive import ArchiveError, download, query
from ..rubin.storage import atomic_json, digest, now, read_json
from .storage import resolve, store, original_hash

WIDTH_DEG = .1


def calibration_pair(group):
    """Select a unique numbered archive reduction with its exact matching mask.

    Custom products (e.g. saneo) can coexist with the standard v1/v2 reduction.
    Never mix their pixels or masks, nor silently choose between tied detectors.
    """
    images = [r for r in group if r['prodtype'] == 'image']
    masks = {r['access_url']: r for r in group if r['prodtype'] == 'dqmask'}
    pairs = []
    for image in images:
        mask = masks.get(image['access_url'].replace('_ooi_', '_ood_'))
        if not mask: continue
        name = parse_qs(urlsplit(image['access_url']).query).get('siaRef', [''])[0]
        version = re.search(r'_ooi_[^/]+_v([0-9]+)\.fits(?:\.fz)?$', name)
        pairs.append((int(version.group(1)) if version else -1, image, mask))
    if not pairs: return None
    best = max(pair[0] for pair in pairs)
    chosen = [pair for pair in pairs if pair[0] == best]
    if len(chosen) != 1 or (best < 0 and len(images) != 1): return None
    return chosen[0][1:]


def quality_mask(dq, version):
    """CP masks changed from bit flags to integer codes at V3.5.0.

    Multi-exposure difference detections include moving objects and must not
    be used as bad-pixel flags. The remaining flags stay conservative.
    https://www.rubin.community/t/decam-data-quality-masks/133 (CP team)
    """
    # CP also emits two-component versions, e.g. V4.10. Satellite code 8
    # occurs in those real masks; retain it as bad, never as moving-source data.
    # https://github.com/legacysurvey/legacypipe/blob/main/py/legacypipe/decam.py
    match = re.fullmatch(r"[Vv]?(\d+)\.(\d+)(?:\.(\d+))?(?:[a-zA-Z][a-zA-Z0-9._-]*)?", str(version).strip())
    if not match or not np.isfinite(dq).all() or np.any(dq != np.floor(dq)) or np.any(dq < 0):
        raise ArchiveError("The quality-mask version or values are unsupported")
    version_tuple = tuple(int(part or 0) for part in match.groups())
    flags = dq.astype(np.int64)
    if version_tuple >= (3,5,0):
        if np.any(flags > 8):raise ArchiveError("Unrecognized CP quality-mask code")
        return (flags != 0) & (flags != 7), int(np.count_nonzero(flags == 7))
    if np.any(flags & ~215):raise ArchiveError("Unrecognized legacy CP quality-mask flag")
    return (flags & ~128) != 0, int(np.count_nonzero(flags & 128))


def validate(search):
    try:
        night = date.fromisoformat(search["date"])
        ra, dec = float(search["ra"]), float(search["dec"])
        if not (date(2012, 1, 1) <= night < date.today() and math.isfinite(ra) and math.isfinite(dec)
                and 0 <= ra < 360 and -75 <= dec <= 75):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise ArchiveError("Choose a past UTC date since 2012, RA 0–360° and declination −75–75°") from None
    result = {"date": night.isoformat(), "ra": round(ra, 7), "dec": round(dec, 7), "width_arcmin": 6}
    if search.get('start_utc') is not None:
        try:
            start = datetime.fromisoformat(search['start_utc'])
            if start.tzinfo is not None or start.date() != night: raise ValueError()
            result['start_utc'] = start.isoformat()
        except (ValueError, TypeError): raise ArchiveError('The search window must begin on the selected UTC date') from None
    return result


def metadata(search, directory):
    search = validate(search)
    ra, dec = search["ra"], search["dec"]
    end = date.fromisoformat(search["date"]) + timedelta(days=1)
    start = search.get('start_utc', search['date'])
    if search.get('start_utc'):
        end = min(datetime.fromisoformat(start)+timedelta(hours=2), datetime.combine(end, datetime.min.time())).isoformat()
    half_ra = 1.4 / math.cos(math.radians(dec))
    bounds = " or ".join(f"ra_j2000 between {r-half_ra:.9f} and {r+half_ra:.9f}" for r in (ra-360, ra, ra+360))
    # Exposure-level date search is indexed; querying all detector rows by date
    # alone can time out. Only exact exposure IDs enter the footprint lookup.
    rows, receipt = query("select obs_id,date_obs,filter from ivoa_nsa.exposure "
        "where instrument='DECam' and proctype='InstCal' and prodtype='image' "
        f"and date_obs >= '{start}' and date_obs < '{end}' and ({bounds}) "
        f"and dec_j2000 between {dec-1.4:.9f} and {dec+1.4:.9f} order by date_obs,obs_id limit 257", directory)
    if len(rows) >= 257:
        raise ArchiveError("This night exceeds the bounded exposure search; choose another night")
    ids = sorted({r["obs_id"] for r in rows if re.fullmatch(r"ct4m[0-9]{8}t[0-9]{6}", r["obs_id"])})
    if len(ids) < 4:
        raise ArchiveError("Fewer than four public DECam exposures cover this night and pointing")
    names = ",".join(f"'{i}'" for i in ids)
    # Require the full cutout inside the metadata rectangle before downloading.
    # Rotated footprints and the aligned mask still undergo the exact WCS check.
    half_width = WIDTH_DEG / (2*math.cos(math.radians(dec)))
    centers = " or ".join(f"(spat_lolimit1 <= {r-half_width:.9f} and spat_hilimit1 >= {r+half_width:.9f})" for r in (ra-360, ra, ra+360))
    products, product_receipt = query("select obs_id,access_url,date_obs,exptime,prodtype,obs_bandpass "
        "from ivoa_nsa.siav1 where instrument_name='DECam' and proctype='InstCal' "
        f"and prodtype in ('image','dqmask') and obs_id in ({names}) and ({centers}) "
        f"and spat_lolimit2 <= {dec-WIDTH_DEG/2:.9f} and spat_hilimit2 >= {dec+WIDTH_DEG/2:.9f} "
        "order by date_obs,obs_id,access_url limit 1025", directory)
    if len(products) >= 1025:
        raise ArchiveError("Image metadata was truncated; no partial field was analyzed")
    groups = {}
    for row in products:
        groups.setdefault(row["obs_id"], []).append(row)
    usable, excluded = [], []
    for identity, group in groups.items():
        pair = calibration_pair(group)
        if pair is None:
            excluded.append({"exposure": identity, "reason": "Missing or ambiguous calibrated image/quality mask"})
            continue
        image, mask = pair
        # Match the detector, calibration version and exposure, not just date.
        if mask["access_url"] != image["access_url"].replace("_ooi_", "_ood_"):
            excluded.append({"exposure": identity, "reason": "Image and quality-mask products differ"})
            continue
        usable.append({**image, "mask_url": mask["access_url"]})
        if len(group) > 2:
            excluded.append({'exposure': identity, 'reason': 'Selected unique numbered archive reduction; other reductions excluded',
                'selected_image': image['access_url'], 'selected_mask': mask['access_url']})
    windows = []
    for start in usable:
        start_time = Time(start["date_obs"], scale="utc").mjd
        windows.append([r for r in usable if r["obs_bandpass"] == start["obs_bandpass"]
                        and 0 <= (Time(r["date_obs"], scale="utc").mjd-start_time)*1440 <= 120][:8])
    selected = max(windows, key=len, default=[])
    if len(selected) < 4:
        raise ArchiveError("No sequence has four matching calibrated exposures and quality masks within two hours")
    selected_ids = {r["obs_id"] for r in selected}
    excluded.extend({"exposure": r["obs_id"], "reason": "Outside selected same-filter, two-hour, eight-exposure window"}
                    for r in usable if r["obs_id"] not in selected_ids)
    return selected, {"exposure_query": receipt, "detector_query": product_receipt, "excluded": excluded,
                      "pointing_exposures": len(ids), "selected_exposures": len(selected)}


def fetch(url, search, directory):
    parsed = urlsplit(url)
    args = parse_qs(parsed.query)
    if (parsed.scheme != "https" or parsed.netloc != "datalab.noirlab.edu" or parsed.path != "/svc/cutout"
            or not args.get("extn") or not args.get("siaRef")):
        raise ArchiveError("Unrecognized archive image endpoint")
    # Literal commas are required by this provider's cutout parser.
    url += f"&POS={search['ra']:.9f},{search['dec']:.9f}&SIZE={WIDTH_DEG/math.cos(math.radians(search['dec'])):.9f},{WIDTH_DEG}"
    path = Path(directory) / (digest(url)[:24] + ".fits")
    receipt_path = path.with_suffix(".json")
    record = read_json(receipt_path)
    stored = resolve(path)
    if record and stored.exists():
        if original_hash(stored) != record["sha256"]:
            raise ArchiveError("Saved field image failed its checksum")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        content = download(url, limit=20_000_000)
        stored = store(path, content)
        record = {"url": url, "sha256": original_hash(stored), "retrieved_at": now(), "file": path.name}
        atomic_json(receipt_path, record)
    return stored, record


def read_image(path):
    with fits.open(path, memmap=False) as hdus:
        hdu = next(h for h in hdus if h.data is not None and h.data.ndim == 2)
        # Some archived masks contain malformed HISTORY-like cards. Preserve
        # the detector header without re-inserting those unrelated cards.
        header = hdu.header.copy()
        for key in ("TIMESYS", "INSTRUME", "WCSCAL", "DATE-OBS", "EXPTIME", "FWHM", "SATURATE", "GAINA", "PLVER", "PROCTYPE", "PRODTYPE"):
            if key not in header and key in hdus[0].header:
                header[key] = hdus[0].header[key]
        return np.array(hdu.data, dtype=float), header, WCS(header).celestial


def align_quality_mask(dq, shape, wcs, mask_wcs):
    """Crop an integer-aligned mask without interpolating its flag values.

    The archive sometimes rounds image and mask cutout extents differently by
    one pixel. Verify the native grids at nine positions before cropping; a
    differing rotation, distortion, scale or missing coverage is an error.
    """
    height,width=shape
    xx,yy=np.meshgrid([0,(width-1)/2,width-1],[0,(height-1)/2,height-1])
    mx,my=skycoord_to_pixel(pixel_to_skycoord(xx,yy,wcs).icrs,mask_wcs)
    if not np.isfinite([mx,my]).all():raise ArchiveError("The quality-mask WCS is invalid")
    dx,dy=int(round(float(np.median(mx-xx)))),int(round(float(np.median(my-yy))))
    if np.max(np.hypot(mx-xx-dx,my-yy-dy))>.02:
        raise ArchiveError("The quality mask is not on the same native pixel grid")
    if dx<0 or dy<0 or dx+width>dq.shape[1] or dy+height>dq.shape[0]:
        raise ArchiveError("The quality mask does not cover the calibrated image")
    return dq[dy:dy+height,dx:dx+width]


def load_frame(row, search, directory):
    path, image_receipt = fetch(row["access_url"], search, directory)
    mask_path, mask_receipt = fetch(row["mask_url"], search, directory)
    data, header, wcs = read_image(path)
    dq, mask_header, mask_wcs = read_image(mask_path)
    stamp, seconds = header.get("DATE-OBS"), float(header.get("EXPTIME", 0))
    if (str(header.get("TIMESYS", "")).upper() != "UTC" or str(header.get("INSTRUME", "")).lower() != "decam"
            or str(header.get("WCSCAL", "")).lower() != "successful" or not stamp or not 0 < seconds <= 300
            or abs((Time(stamp, scale="utc").mjd-Time(row["date_obs"], scale="utc").mjd)*86400) > 1
            or abs(seconds-float(row["exptime"])) > .1):
        raise ArchiveError("FITS instrument, calibration or UTC exposure metadata could not be verified")
    if mask_header.get("DATE-OBS") != stamp or mask_header.get("EXPTIME") != seconds or mask_header.get("CCDNUM") != header.get("CCDNUM"):
        raise ArchiveError("The quality mask does not match the exposure")
    dq = align_quality_mask(dq,data.shape,wcs,mask_wcs)
    half = WIDTH_DEG / 2 - .002  # 7.2-arcsec cutout edge excluded explicitly.
    ra, dec = search["ra"], search["dec"]
    coords = SkyCoord([ra, *[ra+s*half/math.cos(math.radians(dec)) for s in (-1,-1,1,1)]] * u.deg,
                      [dec, dec-half, dec+half, dec-half, dec+half] * u.deg)
    x, y = skycoord_to_pixel(coords, wcs)
    if (not np.isfinite([x,y]).all()
            or np.any(x < 5) or np.any(y < 5) or np.any(x >= data.shape[1]-5) or np.any(y >= data.shape[0]-5)):
        raise ArchiveError("The complete field is not covered by the image and aligned quality mask")
    fwhm, saturation = float(header.get("FWHM", 0)), float(header.get("SATURATE", 0))
    if not 1.5 <= fwhm <= 12 or not math.isfinite(saturation) or saturation <= 0:
        raise ArchiveError("PSF or saturation calibration is unavailable")
    if header.get("PLVER") != mask_header.get("PLVER") or str(header.get("PROCTYPE", "")).lower() != "instcal":
        raise ArchiveError("Image and quality-mask pipeline versions do not match")
    bad, difference_pixels = quality_mask(dq, header.get("PLVER"))
    masked = bad | ~np.isfinite(data) | (data >= saturation)
    if masked.mean() > .25:
        raise ArchiveError("More than a quarter of the field is masked")
    return {"id": row["obs_id"], "data": data, "mask": masked, "wcs": wcs, "header": header,
            "mjd_utc": float(Time(stamp, scale="utc").mjd) + seconds/172800, "exptime": seconds, "fwhm": fwhm,
            "provenance": {"image": image_receipt, "quality_mask": mask_receipt, "date_utc": stamp,
                           "exptime": seconds, "filter": row["obs_bandpass"], "masked_fraction": float(masked.mean()),
                           "pipeline_version": header["PLVER"], "difference_detection_pixels_retained": difference_pixels}}
