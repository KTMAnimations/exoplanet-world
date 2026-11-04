"""Conservative point-source discovery from calibrated pixels and quality masks.

This is a same-night candidate generator, not an orbit solver or a declaration
of discovery. Thresholds are explicit; failed and unsearched exposures persist.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import math
from importlib.metadata import version

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.stats import SigmaClip
from astropy.time import Time
from astropy.wcs import WCS
from astropy.wcs.utils import pixel_to_skycoord, skycoord_to_pixel
import numpy as np
from photutils.background import Background2D, MedianBackground
from photutils.detection import DAOStarFinder
from PIL import Image
from scipy.ndimage import binary_dilation, map_coordinates
from scipy.spatial import cKDTree

from .archive import ArchiveError
from .fields import load_frame, metadata, validate
from .images import IMAGE_VERSION
from .known import classify, cone
from .linker import Limits, associate, project
from ..rubin.storage import atomic_json, digest, file_hash, now

VERSION = "decam-pixels-v4"
# A detection is stationary only when sources sit at its position in at least three
# exposures that span most of the night: a slow mover matches itself in neighbouring
# frames, so counting epochs alone discarded everything below ~19"/hour.
SETTINGS = {"peak_sigma": 4.0, "min_snr": 7.0, "stationary_radius_arcsec": .8,
            "stationary_epochs": 3, "stationary_span_fraction": .75, "registration_p95_arcsec": .8, "min_registration_stars": 12,
            "astrometric_floor_arcsec": .3, "max_sources_per_frame": 2500,
            "min_motion_arcsec": 3.0, "min_exposures": 4, "max_candidates": 100,
            "static_separation_fwhm": 2.0, "static_flux_fraction": .8, "static_min_snr": 5.0,
            "duplicate_fwhm": .5}
LIMITS = Limits(max_rate=150, max_residual=.8, max_prediction_error=1.2)


def detect(frame):
    data, mask, fwhm = frame["data"], frame["mask"], frame["fwhm"]
    background = Background2D(data, (64,64), filter_size=(3,3), mask=mask,
                              sigma_clip=SigmaClip(sigma=3), bkg_estimator=MedianBackground())
    residual = data-background.background
    noise = background.background_rms
    good = ~mask & np.isfinite(noise) & (noise > 0)
    if np.count_nonzero(good) < .7*data.size:
        raise ArchiveError("Too little valid background for source detection")
    # Detection uses local noise, rather than one sky value for the CCD.
    whitened = np.divide(residual, noise, out=np.zeros_like(residual), where=good)
    finder = DAOStarFinder(threshold=SETTINGS["peak_sigma"], fwhm=fwhm, sharplo=.2, sharphi=1.0,
                           roundlo=-.8, roundhi=.8, exclude_border=True)
    sources = finder(whitened, mask=~good)
    if sources is None:
        return [], {"detected": 0, "accepted": 0, "rejected": 0}
    if len(sources) > SETTINGS["max_sources_per_frame"]:
        raise ArchiveError("This field is too crowded for the bounded source search")
    # Any flagged/saturated pixel near the PSF rejects the entire detection.
    near_bad = binary_dilation(~good, iterations=math.ceil(2*fwhm))
    measurements = []
    for source in sources:
        x,y = float(source["xcentroid"]), float(source["ycentroid"])
        ix,iy = round(x),round(y)
        radius = math.ceil(1.5*fwhm)
        if not (radius+2 <= x < data.shape[1]-radius-2 and radius+2 <= y < data.shape[0]-radius-2) or near_bad[iy,ix]:
            continue
        yy,xx = np.mgrid[iy-radius:iy+radius+1,ix-radius:ix+radius+1]
        aperture = (xx-x)**2+(yy-y)**2 <= (1.5*fwhm)**2
        flux = float(residual[iy-radius:iy+radius+1,ix-radius:ix+radius+1][aperture].sum())
        gain = float(frame["header"].get("GAINA", 1))
        variance = float(np.sum(noise[iy-radius:iy+radius+1,ix-radius:ix+radius+1][aperture]**2)) + max(flux,0)/max(gain,.1)
        snr = flux/math.sqrt(variance) if variance > 0 else 0
        if not math.isfinite(snr) or snr < SETTINGS["min_snr"]:
            continue
        coord = pixel_to_skycoord(x,y,frame["wcs"]).icrs
        # Scale from local WCS, with an explicit uncalibrated systematic floor.
        next_pixel = pixel_to_skycoord(x+1,y,frame["wcs"]).icrs
        scale = float(coord.separation(next_pixel).arcsec)
        uncertainty = math.hypot(SETTINGS["astrometric_floor_arcsec"], fwhm*scale/(2.355*snr))
        identity = digest([frame["id"], round(x,6), round(y,6)])[:24]
        measurements.append({"id": identity, "exposure": frame["id"], "mjd_utc": frame["mjd_utc"],
            "ra": float(coord.ra.deg), "dec": float(coord.dec.deg), "x": x, "y": y, "snr": snr,
            "uncertainty_arcsec": uncertainty, "flux": flux, "exptime": frame["exptime"],
            "date_utc": Time(frame["mjd_utc"],format="mjd",scale="utc").isot+"Z",
            "catalog_id": "", "expname": frame["id"]})
    measurements = unique(measurements, fwhm)
    return measurements, {"detected": len(sources), "accepted": len(measurements), "rejected": len(sources)-len(measurements)}


def unique(measurements, fwhm):
    """One source can yield two peaks a pixel apart; a second sighting within the
    linker's tolerance would abandon its track as blended. Keep the stronger."""
    if not measurements: return measurements
    tree, kept = cKDTree([(m["x"], m["y"]) for m in measurements]), set()
    for i in sorted(range(len(measurements)), key=lambda i: -measurements[i]["snr"]):
        if not kept & set(tree.query_ball_point((measurements[i]["x"], measurements[i]["y"]), SETTINGS["duplicate_fwhm"] * fwhm)):
            kept.add(i)
    return [measurements[i] for i in sorted(kept)]


def moving_sources(groups, center):
    if any(len(group) < SETTINGS["min_registration_stars"] for group in groups):
        raise ArchiveError("Too few reference stars to verify image registration")
    points = [project([s["ra"] for s in group],[s["dec"] for s in group],center) for group in groups]
    trees = [cKDTree(p) for p in points]
    registration = []
    for i in range(1,len(groups)):
        distances, indexes = trees[i].query(points[0], distance_upper_bound=2)
        valid = np.isfinite(distances)
        # Require mutual nearest neighbors, not blended one-to-many matches.
        reference_indexes = np.flatnonzero(valid)
        if len(reference_indexes):
            _, reverse = trees[0].query(points[i][indexes[valid]])
            reference_indexes = reference_indexes[reverse == reference_indexes]
        residuals = distances[reference_indexes]
        if len(residuals) < SETTINGS["min_registration_stars"] or np.percentile(residuals,95) > SETTINGS["registration_p95_arcsec"]:
            raise ArchiveError("Static-star registration failed; moving sources were not accepted")
        registration.append({"reference_stars": len(residuals), "median_arcsec": float(np.median(residuals)),
                             "p95_arcsec": float(np.percentile(residuals,95))})
    moving, stationary = [], 0
    times = [float(np.median([s["mjd_utc"] for s in group])) if group else 0.0 for group in groups]
    span = max(times) - min(times)
    for i, group in enumerate(groups):
        for point, source in zip(points[i],group):
            matched = [j for j, tree in enumerate(trees) if tree.query_ball_point(point,SETTINGS["stationary_radius_arcsec"])]
            spread = max(times[j] for j in matched) - min(times[j] for j in matched) if matched else 0.0
            if len(matched) >= SETTINGS["stationary_epochs"] and (span <= 0 or spread >= SETTINGS["stationary_span_fraction"] * span):
                stationary += 1
            else:
                moving.append(source)
    return moving, {"stationary_detections_removed": stationary, "registration": registration}


def _aperture(frame, ra, dec):
    """Forced flux and S/N in a 1-FWHM aperture at a sky position, without recentring."""
    x, y = skycoord_to_pixel(SkyCoord(ra * u.deg, dec * u.deg), frame["wcs"])
    x, y, fwhm = float(x), float(y), frame["fwhm"]
    radius = max(5, math.ceil(2 * fwhm)); ix, iy = round(x), round(y)
    if not (radius <= ix < frame["data"].shape[1] - radius and radius <= iy < frame["data"].shape[0] - radius): return None
    data = frame["data"][iy - radius:iy + radius + 1, ix - radius:ix + radius + 1]
    mask = frame["mask"][iy - radius:iy + radius + 1, ix - radius:ix + radius + 1] | ~np.isfinite(data)
    yy, xx = np.mgrid[-radius:radius + 1, -radius:radius + 1]
    aperture = (xx + ix - x) ** 2 + (yy + iy - y) ** 2 <= fwhm ** 2
    outer = (xx ** 2 + yy ** 2 >= (.75 * radius) ** 2) & ~mask
    if np.any(mask[aperture]) or outer.sum() < 16: return None
    background = float(np.median(data[outer])); noise = 1.4826 * float(np.median(np.abs(data[outer] - background)))
    if not math.isfinite(noise) or noise <= 0: return None
    flux = float((data[aperture] - background).sum())
    gain = max(float(frame["header"].get("GAINA", 1)), .1)
    return flux, flux / math.sqrt(noise ** 2 * aperture.sum() + max(flux, 0) / gain)


def static_points(observations, frames):
    """IDs of measurements that sit on a fixed source.

    Close pairs of stars or galaxies can be detected one component at a time, so
    neither passes the stationary filter and the linker joins them into a
    plausible track. A real mover has left its position in exposures where its
    track is far away; a fixed source still shows the same flux there. Another
    object passing the position at those times is not fixed, so the flux must
    match in the median over every such exposure.
    """
    times = np.array([o["mjd_utc"] for o in observations])
    ra = np.unwrap(np.deg2rad([o["ra"] for o in observations])); dec = np.array([o["dec"] for o in observations])
    fit_ra, fit_dec = np.polyfit(times, ra, 1), np.polyfit(times, dec, 1)
    static = set()
    for obs in observations:
        own = _aperture(next(f for f in frames if f["id"] == obs["exposure"]), obs["ra"], obs["dec"])
        if not own or own[0] <= 0: continue
        point = SkyCoord(obs["ra"] * u.deg, obs["dec"] * u.deg)
        ratios, snrs = [], []
        for frame in frames:
            where = SkyCoord(math.degrees(np.polyval(fit_ra, frame["mjd_utc"])) % 360 * u.deg, np.polyval(fit_dec, frame["mjd_utc"]) * u.deg)
            scale = float(pixel_to_skycoord(0, 0, frame["wcs"]).separation(pixel_to_skycoord(1, 0, frame["wcs"])).arcsec)
            # A slow mover never gets far enough from itself to be tested.
            if float(point.separation(where).arcsec) < SETTINGS["static_separation_fwhm"] * frame["fwhm"] * scale: continue
            there = _aperture(frame, obs["ra"], obs["dec"])
            if there: ratios.append(there[0] / own[0]); snrs.append(there[1])
        if ratios and np.median(ratios) >= SETTINGS["static_flux_fraction"] and np.median(snrs) >= SETTINGS["static_min_snr"]:
            static.add(obs["id"])
    return static


def render(track, frames, directory):
    directory = Path(directory); directory.mkdir(parents=True,exist_ok=True)
    observations = track["observations"]
    center = (float(np.angle(np.mean(np.exp(1j*np.deg2rad([o["ra"] for o in observations]))),deg=True)%360),
              float(np.mean([o["dec"] for o in observations])))
    extent = float(np.max(np.abs(project([o["ra"] for o in observations],[o["dec"] for o in observations],center))))
    width, scale = 320, max(.4,(extent+18)*2/320)
    target = WCS(naxis=2); target.wcs.crpix=[160.5,160.5]; target.wcs.cdelt=[-scale/3600,scale/3600]
    target.wcs.crval=center; target.wcs.ctype=["RA---TAN","DEC--TAN"]
    yy,xx=np.mgrid[:width,:width]; sky=pixel_to_skycoord(xx,yy,target).icrs
    displays, provenance = [], []
    for index,obs in enumerate(observations):
        frame=frames[obs["exposure"]]
        x,y=skycoord_to_pixel(sky,frame["wcs"])
        data=np.where(frame["mask"],np.nan,frame["data"])
        displays.append(map_coordinates(data,[y,x],order=1,cval=np.nan,mode="constant"))
        mx,my=skycoord_to_pixel(SkyCoord(obs["ra"]*u.deg,obs["dec"]*u.deg),target)
        provenance.append({"index":index,"marker":[float(mx),float(width-1-my)],"width":width,
            "scale_arcsec_pixel":scale,"date_utc":obs["date_utc"],"mjd_utc":obs["mjd_utc"],
            "sha256":frame["provenance"]["image"]["sha256"],"url":frame["provenance"]["image"]["url"]})
    stack=np.stack(displays); finite=stack[np.isfinite(stack)]
    if not len(finite):raise ArchiveError("Candidate image coverage is unavailable")
    lo,hi=np.percentile(finite,[5,99.5])
    if hi<=lo:raise ArchiveError("Candidate images have no usable intensity range")
    for i,display in enumerate(displays):
        scaled=np.nan_to_num(np.clip((display-lo)/(hi-lo),0,1),nan=0)
        Image.fromarray(np.uint8(np.flipud(scaled)*255)).save(directory/f"frame-{i}.png")
    atomic_json(directory/"images.json",{"state":"ready","version":IMAGE_VERSION,"frames":provenance,"north_up":True,
                "center":list(center),"stretch":{"low":float(lo),"high":float(hi)},"source":"DECam calibrated field pixels"})


def link(measured, frames, checkpoint=lambda:None, progress=lambda message:None):
    """Blind association of moving detections: (accounting, tracks)."""
    blind=[{k:s[k] for k in ("id","exposure","mjd_utc","ra","dec")} for s in measured]
    result=associate(blind,limits=LIMITS)
    candidates=result.pop("tracks")
    if len(candidates)>SETTINGS["max_candidates"]:raise ArchiveError("Too many candidates for reliable review; use another field")
    by_id={s["id"]:s for s in measured}
    # Drop measurements of fixed sources, link once more, and withhold any track still using one.
    static=set()
    for candidate in candidates: static|=static_points([by_id[i] for i in candidate["detection_ids"]],frames)
    if static:
        checkpoint(); progress("Relinking without fixed sources")
        result=associate([b for b in blind if b["id"] not in static],limits=LIMITS)
        candidates=result.pop("tracks")
        for candidate in candidates: static|=static_points([by_id[i] for i in candidate["detection_ids"]],frames)
    kept=[c for c in candidates if not static&set(c["detection_ids"])]
    result.update(static_detections_removed=len(static),static_tracks_withheld=len(candidates)-len(kept))
    return result,kept


def run(search, directory, checkpoint=lambda:None, progress=lambda message:None):
    directory=Path(directory); search=validate(search)
    progress("Finding calibrated exposures")
    rows,selection=metadata(search,directory/"metadata")
    frames,groups,accounting,failed=[],[],[],[]
    for index,row in enumerate(rows):
        checkpoint(); progress(f"Measuring exposure {index+1} / {len(rows)}")
        try:
            frame=load_frame(row,search,directory/"fields")
            sources,counts=detect(frame)
        except (ArchiveError,ValueError) as exc:
            failed.append({"exposure":row["obs_id"],"reason":str(exc)}); continue
        frames.append(frame); groups.append(sources); accounting.append({"exposure":frame["id"],**counts})
    manifest={"selection":selection,"failed_exposures":failed,"detection_counts":accounting,
              "frames":[{"exposure":f["id"],"mjd_utc":f["mjd_utc"],**f["provenance"]} for f in frames]}
    atomic_json(directory/"field-manifest.json",manifest)
    if len(frames)<4:raise ArchiveError("Fewer than four exposures passed pixel, time, mask and coverage checks; see exported evidence")
    checkpoint();progress("Checking stationary stars and linking motion")
    measured,registration=moving_sources(groups,(search["ra"],search["dec"]))
    result,candidates=link(measured,frames,checkpoint,progress)
    by_id={s["id"]:s for s in measured}
    catalogs={}; receipts=[]; catalog_failures=[]
    if candidates:
        for index,frame in enumerate(frames):
            checkpoint();progress(f"Checking known objects {index+1} / {len(frames)}")
            try:
                catalog,receipt=cone(search["ra"],search["dec"],frame["mjd_utc"],directory/"known")
                catalogs[frame["id"]]=catalog; receipts.append(receipt)
            except ArchiveError as exc:catalog_failures.append({"exposure":frame["id"],"reason":str(exc)})
    tracks=[]; frame_map={f["id"]:f for f in frames}
    for candidate in candidates:
        checkpoint()
        observations=[by_id[i] for i in candidate["detection_ids"]]
        track={**candidate,"id":digest(candidate["detection_ids"])[:20],"observations":observations,
               **classify(observations,catalogs)}
        render(track,frame_map,directory/track["id"]); tracks.append(track)
    tracks.sort(key=lambda t:({"unmatched":0,"unchecked":1,"ambiguous":2,"catalog_match":3}[t["catalog_status"]],t["id"]))
    return {**result,"tracks":tracks,"search":search,"method":VERSION,"method_sha256":file_hash(Path(__file__)),
            "implementation_sha256":{name:file_hash(Path(__file__).with_name(name)) for name in ("pixels.py","fields.py","known.py","linker.py")},
            "dependencies":{name:version(name) for name in ("astropy","numpy","scipy","photutils")},
            "settings":SETTINGS,"limits":asdict(LIMITS),"field_manifest":manifest,**registration,
            "known_object_queries":receipts,"known_object_failures":catalog_failures,
            "source":{"sha256":digest(manifest),"retrieved_at":now()},"observatory":{"mpc_code":"W84","telescope":"Blanco / DECam"},
            "coordinate_frame":"ICRS","time_scale":"UTC","created_at":now(),
            "scope":"Independent detections in public calibrated pixels. Unmatched candidates are unconfirmed; archive images may contain previously discovered objects. No orbit fitted or MPC submission made. Point sources only; completeness and the 0.3-arcsec uncertainty floor require external calibration."}
