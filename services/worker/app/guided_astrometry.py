"""catalog guided plate solving for both hosts"""
from datetime import datetime
from threading import Event

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time
from astropy.wcs import WCS
from astropy.wcs.utils import fit_wcs_from_points, proj_plane_pixel_scales
import numpy as np


class NoGuidedSolution(ValueError):
    pass


def _verify(pixels, sky, initial, width, height, progress):
    if np.ptp(pixels[:, 0]) < width*.35 or np.ptp(pixels[:, 1]) < height*.35:
        return None
    progress(f"Verifying {len(pixels)} matched stars…")
    train = np.arange(len(pixels)) % 3 != 0
    candidate = fit_wcs_from_points((pixels[train, 0], pixels[train, 1]), sky[train], projection=initial)
    predicted = np.column_stack(candidate.world_to_pixel(sky[~train]))
    residuals = np.linalg.norm(predicted-pixels[~train], axis=1)
    if not np.isfinite(residuals).all() or np.sqrt(np.mean(residuals**2)) > .5 or np.max(residuals) > 1.:
        return None
    result = fit_wcs_from_points((pixels[:, 0], pixels[:, 1]), sky, projection=initial)
    scales = np.asarray(proj_plane_pixel_scales(result))*3600
    initial_scale = np.mean(proj_plane_pixel_scales(initial))*3600
    if not np.isfinite(scales).all() or np.any(scales < initial_scale*.5) or np.any(scales > initial_scale*2):
        return None
    return result, {'matched_stars': len(pixels), 'validation_stars': int((~train).sum()),
                    'validation_rms_pixels': float(np.sqrt(np.mean(residuals**2))),
                    'validation_max_pixels': float(np.max(residuals))}


def _soi_field(points, coordinates, initial, width, height, event, progress):
    """match one detector without crossing the gap"""
    from itertools import combinations
    from scipy.spatial import cKDTree

    projected = np.column_stack(initial.world_to_pixel(coordinates))
    finite = np.isfinite(projected).all(axis=1)
    projected, coordinates = projected[finite], coordinates[finite]
    tree = cKDTree(projected)
    catalog = projected[:, 0] + 1j * projected[:, 1]
    #seed transformations with bright star pairs
    for side, offset in (("LEFT", 0), ("RIGHT", width // 2)):
        chip = points[(points[:, 0] >= offset) & (points[:, 0] < offset + width // 2)]
        if len(chip) < 12:
            continue
        progress(f"Matching stars on the {side.lower()} detector…")
        pixels = chip[:, 0] + 1j * chip[:, 1]
        seen = set()
        for i, j in combinations(range(min(len(chip), 6)), 2):
            if event.is_set():
                raise InterruptedError
            if abs(pixels[j] - pixels[i]) < 200:
                continue
            for source in (pixels, pixels.conjugate()):
                ratios = (catalog[None, :] - catalog[:30, None]) / (source[j] - source[i])
                a, b = np.where(np.abs(np.abs(ratios) - 1) < .03)
                predicted = ratios[a, b, None] * (source - source[i]) + catalog[a, None]
                distances, indices = tree.query(np.stack((predicted.real, predicted.imag), axis=-1))
                for k in np.flatnonzero((distances < 3).sum(axis=1) >= 12):
                    keep = distances[k] < 3
                    matched = indices[k, keep]
                    key = (tuple(np.flatnonzero(keep)), tuple(matched))
                    if key in seen or len(set(matched)) != len(matched):
                        continue
                    seen.add(key)
                    try:
                        solution = _verify(chip[keep], coordinates[matched], initial, width // 2, height, progress)
                    except (ValueError, RuntimeError, np.linalg.LinAlgError):
                        continue
                    if solution:
                        wcs, metrics = solution
                        x, y = wcs.all_world2pix([initial.wcs.crval], 0)[0]
                        if offset <= x < offset + width // 2 and 0 <= y < height:
                            wcs.wcs.name = "SOI-" + side
                            return wcs, metrics
    raise NoGuidedSolution("No independently verified catalog pattern was found.")


def match_field(points, coordinates, initial, width, height, event, progress=lambda message: None):
    import astroalign
    from scipy.spatial import cKDTree
    projected = np.column_stack(initial.world_to_pixel(coordinates))
    valid = np.isfinite(projected).all(axis=1)
    projected, coordinates = projected[valid], coordinates[valid]
    if len(points) < 12 or len(projected) < 12:
        raise NoGuidedSolution('Too few stars for independently verified astrometry.')
    previous = np.random.get_state()
    try:
        for mirrored in (False, True):
            if event.is_set():
                raise InterruptedError
            progress("Matching mirrored star patterns…" if mirrored else "Matching star patterns…")
            catalog = projected.copy()
            if mirrored:
                catalog[:, 0] = width-1-catalog[:, 0]
            np.random.seed(20261021)
            try:
                _, (pixels, matches) = astroalign.find_transform(points, catalog, max_control_points=60)
                distances, indices = cKDTree(catalog).query(matches)
                if len(pixels) < 12 or len(set(indices)) != len(indices) or np.max(distances) > 1e-6:
                    continue
                solution = _verify(pixels, coordinates[indices], initial, width, height, progress)
                if solution:
                    return solution
            except (ValueError, RuntimeError, astroalign.MaxIterError, np.linalg.LinAlgError):
                continue
    finally:
        np.random.set_state(previous)
    raise NoGuidedSolution('No independently verified catalog pattern was found.')


def solve(data, header, planet_name, event=None, *, hints=None, catalog=None, progress=lambda message: None):
    import sep
    from .image_scale import image_scale
    from .comparison_stars import number, query_gaia
    from .catalog_targets import resolve_planet_coordinates
    from .astrometry import solve_hints
    event = event or Event()
    hints = hints or solve_hints(header, data.shape[1], data.shape[0])
    scale = image_scale(header) or hints.get('scale_est') or hints.get('scale_upper')
    if not scale or not np.isfinite(scale) or not 0 < scale < 1000:
        raise NoGuidedSolution('A verified image-scale hint is needed for catalog-guided astrometry.')
    progress("Detecting reference stars…")
    height, width = data.shape
    soi = header.get("NLLAYOUT") in ("soi-563", "soi-568") and (width, height) == (2048, 2028)
    pixels = np.array(data, dtype=np.float64, order="C", copy=True)
    mask = ~np.isfinite(pixels)
    if mask.all():
        raise NoGuidedSolution('No finite reference image pixels.')
    pixels[mask] = np.median(pixels[~mask])
    background = sep.Background(pixels, mask=mask)
    noise = max(float(background.globalrms), .01)
    objects = sep.extract(pixels-background.back(), 5., err=noise, mask=mask, minarea=5)
    del background, pixels, mask
    objects = objects[(objects['flag'] == 0) & (objects['x'] > 5) & (objects['x'] < width-6)
                      & (objects['y'] > 5) & (objects['y'] < height-6)]
    objects = objects[np.argsort(objects['flux'])[::-1]][:120 if soi else 60]
    points = np.column_stack([objects['x'], objects['y']])
    if len(points) < 12:
        raise NoGuidedSolution('Too few detected stars for independently verified astrometry.')
    progress(f"Detected {len(points)} reference stars. Loading catalog…")
    if 'center_ra' in hints:
        position = {'ra': hints['center_ra'], 'dec': hints['center_dec']}
    else:
        position = resolve_planet_coordinates(planet_name)
    if not position:
        raise NoGuidedSolution('No verified sky-position hint is available.')
    center = SkyCoord(position['ra'], position['dec'], unit='deg')
    radius = np.hypot(width, height)*scale/7200*1.4
    if radius > 2:
        raise NoGuidedSolution('This field requires the installed wide-field solver.')
    initial = WCS(naxis=2)
    initial.wcs.crpix = [(width+1)/2, (height+1)/2]
    initial.wcs.crval = [center.ra.deg, center.dec.deg]
    initial.wcs.cdelt = [-scale/3600, scale/3600]
    initial.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    #soi pointing may lie near corners
    if catalog is not None:
        rows = catalog
    elif soi:
        rows = query_gaia(center, float(radius * 1.65), event, deep=True)
    else:
        rows = query_gaia(center, float(radius), event)
    rows = [row for row in rows if number(row.get('ra')) is not None and number(row.get('dec')) is not None]
    rows.sort(key=lambda row: number(row.get('phot_g_mean_mag'), 99))
    rows = rows[:200 if soi else 100]
    if len(rows) < 12:
        raise NoGuidedSolution('Too few catalog stars for independently verified astrometry.')
    sky = SkyCoord([float(row['ra']) for row in rows]*u.deg, [float(row['dec']) for row in rows]*u.deg,
        pm_ra_cosdec=[number(row.get('pmra'), 0) for row in rows]*u.mas/u.yr,
        pm_dec=[number(row.get('pmdec'), 0) for row in rows]*u.mas/u.yr,
        obstime=Time([number(row.get('ref_epoch'), 2016.) for row in rows], format='jyear'))
    observed = [value for value in (header.get('UT-OBS'), header.get('DATE-OBS'), hints.get('date_obs')) if value]
    if observed:
        timestamp = None
        for value in observed:
            try:
                timestamp = Time(value)
            except (ValueError, TypeError):
                try:
                    #strip utc offsets astropy cannot parse
                    timestamp = Time(datetime.fromisoformat(str(value).replace('Z', '+00:00')))
                except (ValueError, TypeError):
                    continue
            break
        if timestamp is None:
            raise NoGuidedSolution('The observation date is invalid for catalog proper-motion correction.')
        sky = sky.apply_space_motion(new_obstime=timestamp)
    if event.is_set():
        raise InterruptedError
    progress(f"Matching {len(points)} image stars to {len(rows)} catalog stars…")
    matcher = _soi_field if soi else match_field
    wcs, metrics = matcher(points, sky, initial, width, height, event, progress)
    progress(f"Verified solution: {metrics['matched_stars']} stars; validation RMS {metrics['validation_rms_pixels']:.3f} pixels.")
    result = wcs.to_header()
    result['IMAGEW'], result['IMAGEH'] = width, height
    return result, metrics
