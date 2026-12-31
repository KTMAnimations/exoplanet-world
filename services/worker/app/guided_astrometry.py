"""catalog guided plate solving for both hosts"""
from datetime import datetime
from threading import Event

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time
from astropy.wcs import WCS
from astropy.wcs.utils import fit_wcs_from_points, proj_plane_pixel_scales
import numpy as np

from .noirlab_metadata import LAYOUTS, SOI_LAYOUTS, TEK_LAYOUTS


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


def _soi_patterns(points, coordinates, initial, width, height, event, progress, minimum):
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
        if len(chip) < minimum:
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
                for k in np.flatnonzero((distances < 3).sum(axis=1) >= minimum):
                    keep = distances[k] < 3
                    matched = indices[k, keep]
                    key = (tuple(np.flatnonzero(keep)), tuple(matched))
                    if key in seen or len(set(matched)) != len(matched):
                        continue
                    seen.add(key)
                    yield side, offset, chip[keep], coordinates[matched], matched


def _soi_field(points, coordinates, initial, width, height, event, progress):
    for side, offset, chip, sky, _ in _soi_patterns(points, coordinates, initial, width, height, event, progress, 12):
        try:
            solution = _verify(chip, sky, initial, width // 2, height, progress)
        except (ValueError, RuntimeError, np.linalg.LinAlgError):
            continue
        if solution:
            wcs, metrics = solution
            x, y = wcs.all_world2pix([initial.wcs.crval], 0)[0]
            if offset <= x < offset + width // 2 and 0 <= y < height:
                wcs.wcs.name = "SOI-" + side
                return wcs, metrics
    raise NoGuidedSolution("No independently verified catalog pattern was found.")


def _soi_similarity(chip, sky, initial, width, height):
    """fit rotation and scale per detector"""
    if np.ptp(chip[:, 0]) < width*.35 or np.ptp(chip[:, 1]) < height*.35:
        return None
    projected = np.column_stack(initial.world_to_pixel(sky)) - (initial.wcs.crpix - 1)
    catalog = projected[:, 0] + 1j * projected[:, 1]
    observed = chip[:, 0] + 1j * chip[:, 1]
    train = np.arange(len(chip)) % 3 != 2
    for parity, pixels in ((1, observed), (-1, observed.conjugate())):
        basis = np.column_stack((pixels, np.ones(len(chip))))
        a, b = np.linalg.lstsq(basis[train], catalog[train], rcond=None)[0]
        if not .97 < abs(a) < 1.03:
            continue
        errors = np.abs((catalog - b) / a - pixels)
        held = errors[~train]
        if not (np.max(errors) <= 1 and np.mean(errors**2) <= .25 and np.mean(held**2) <= .25):
            continue
        a, b = np.linalg.lstsq(basis, catalog, rcond=None)[0]
        matrix = np.array([[a.real, -parity*a.imag], [a.imag, parity*a.real]])
        result = initial.deepcopy()
        result.wcs.crpix = 1 - np.linalg.solve(matrix, [b.real, b.imag])
        result.wcs.pc = matrix
        result.wcs.set()
        residuals = np.linalg.norm(np.column_stack(result.world_to_pixel(sky)) - chip, axis=1)
        if np.max(residuals) <= 1 and np.mean(residuals**2) <= .25:
            return result, held
    return None


def _soi_pair(points, coordinates, initial, width, height, event, progress, *, attempts=None):
    """require two corroborating detector solutions"""
    sides = {}
    for side, offset, chip, sky, ids in _soi_patterns(points, coordinates, initial, width, height, event, progress, 7):
        if side in sides and len(ids) <= len(sides[side][2]):
            continue
        solution = _soi_similarity(chip, sky, initial, width // 2, height)
        if solution:
            sides[side] = (*solution, set(ids))
    if attempts is not None:
        attempts.append(sides)
    return _soi_pair_result(sides, initial, width, height)


def soi_pair_geometry(left, right, width, height):
    """confirm common orientation and detector gap"""
    center = np.array([[width / 2, height / 2]])
    seam = left.all_world2pix(right.all_pix2world(center, 0), 0)[0] - center[0]
    return (30 < seam[0] < 80 and abs(seam[1]) < 12
            and np.max(np.abs(left.wcs.pc - right.wcs.pc)) < .01
            and np.array_equal(left.wcs.cdelt, right.wcs.cdelt))


def _soi_pair_result(sides, initial, width, height):
    if len(sides) == 2:
        left, left_errors, left_ids = sides["LEFT"]
        right, right_errors, right_ids = sides["RIGHT"]
        if left_ids.isdisjoint(right_ids) and soi_pair_geometry(left, right, width, height):
            for side, offset in (("LEFT", 0), ("RIGHT", width // 2)):
                wcs = sides[side][0]
                x, y = wcs.all_world2pix([initial.wcs.crval], 0)[0]
                if offset <= x < offset + width // 2 and 0 <= y < height:
                    wcs.wcs.name = "SOI-" + side
                    errors = np.concatenate((left_errors, right_errors))
                    return wcs, {"matched_stars": len(left_ids) + len(right_ids), "validation_stars": len(errors),
                                 "validation_rms_pixels": float(np.sqrt(np.mean(errors**2))),
                                 "validation_max_pixels": float(errors.max())}
    raise NoGuidedSolution("No independently verified catalog pattern was found.")


def _soi_cross_pass(attempts, initial, width, height):
    """combine independently verified detectors from one frame"""
    #never override a failed geometry check
    if any(len(sides) == 2 for sides in attempts):
        raise NoGuidedSolution("No independently verified catalog pattern was found.")
    combined = {}
    for side, offset in (("LEFT", 0), ("RIGHT", width // 2)):
        candidates = [sides[side] for sides in attempts if side in sides]
        if not candidates:
            raise NoGuidedSolution("No independently verified catalog pattern was found.")
        combined[side] = max(candidates, key=lambda candidate: len(candidate[2]))
        #reject conflicting solutions across the detector
        corners = np.array([[offset + x, y] for x in (0, width // 2 - 1) for y in (0, height - 1)])
        sky = combined[side][0].all_pix2world(corners, 0)
        for wcs, _, _ in candidates:
            residuals = np.linalg.norm(wcs.all_world2pix(sky, 0) - corners, axis=1)
            if not np.all(residuals <= 1.):
                raise NoGuidedSolution("No independently verified catalog pattern was found.")
    return _soi_pair_result(combined, initial, width, height)


def _windowed_centroids(pixels, mask, noise, event, width, height, *, rise=False):
    """resolve close pairs in sparse fields"""
    import sep
    from scipy.ndimage import gaussian_filter

    settings = ((2., 5., 2.5), (1.25, 6., 2.), (2., 4., 2.5)) if rise else ((1.5, 6., 2.4), (1.25, 8., 3.))
    minimum = 12 if rise else 14
    for sigma, threshold, window in settings:
        if event.is_set():
            raise InterruptedError
        #filter only for initial detection
        smoothed = gaussian_filter(pixels, sigma, output=np.float32)
        error = noise / (2 * np.sqrt(np.pi) * sigma)
        if np.count_nonzero(smoothed > threshold * error) >= sep.get_extract_pixstack():
            del smoothed
            continue
        objects = sep.extract(smoothed, threshold, err=error,
                              mask=mask, minarea=5, filter_kernel=None, deblend_cont=.001)
        del smoothed
        objects = objects[((objects['flag'] & ~int(sep.OBJ_MERGED)) == 0) & (objects['x'] > 5) & (objects['x'] < width-6)
                          & (objects['y'] > 5) & (objects['y'] < height-6)
                          & (objects['b'] > (.7 if rise else .8)) & (objects['a'] < 2.5 * objects['b'])]
        objects = objects[np.argsort(objects['flux'])[::-1]][:120]
        if len(objects) < minimum:
            continue
        #measure centroids on original pixels
        x, y, flags = sep.winpos(pixels, objects['x'], objects['y'], window, mask=mask)
        good = (flags == 0) & (np.hypot(x - objects['x'], y - objects['y']) < 3)
        if np.count_nonzero(good) >= minimum:
            yield np.column_stack((x[good], y[good]))


def _soi_candidates(bright, detect, coordinates, initial, width, height, event, progress, refined=(), *, attempts=None):
    from scipy.spatial import cKDTree

    def detections():
        yield detect(3.)
        #recover bright sources merged at low thresholds
        faint = detect(2.5)
        distinct = bright[cKDTree(faint).query(bright)[0] > 3]
        yield np.vstack((faint, distinct))[:120]
        yield from refined

    if event.is_set():
        raise InterruptedError
    if attempts is None:
        attempts = []
    for centroids in detections():
        try:
            return _soi_pair(centroids, coordinates, initial, width, height, event, progress, attempts=attempts)
        except NoGuidedSolution:
            if event.is_set():
                raise InterruptedError
    if event.is_set():
        raise InterruptedError
    return _soi_cross_pass(attempts, initial, width, height)


def _match_noirlab(points, detect, sky, initial, width, height, event, progress, refined, *,
                   soi, paired, center, half_diagonal):
    """keep wide and focused field matches separate"""
    from itertools import tee

    def match(stars, centroids):
        if not soi:
            return match_field(points, stars, initial, width, height, event, progress)
        attempts = []
        try:
            if paired:
                return _soi_pair(points, stars, initial, width, height, event, progress, attempts=attempts)
            return _soi_field(points, stars, initial, width, height, event, progress)
        except NoGuidedSolution:
            return _soi_candidates(points, detect, stars, initial, width, height, event, progress, centroids,
                                   attempts=attempts)

    limit = 200 if soi else 100
    if len(sky) <= limit:
        return match(sky, refined)
    wide, focused = tee(refined)
    try:
        return match(sky[:limit], wide)
    except NoGuidedSolution:
        if event.is_set():
            raise InterruptedError
        #off-frame stars can exhaust the shortlist
        near = center.separation(sky).deg <= half_diagonal * (1.4 if soi else 1.05)
        if near[:limit].all() or np.count_nonzero(near) < 12:
            raise
        return match(sky[near][:limit], focused)


def _no_triangle_consensus(data, model, threshold, minimum):
    """Can every three-point similarity be ruled out?"""
    if (threshold != 2 or minimum != 10 or data.ndim != 3 or data.shape[1:] != (3, 2)
            or not 80 <= len(data) <= 5000 or data.dtype.kind not in "iu"):
        return False
    source, target = model.source, model.target
    for points in (source, target):
        if (type(points) is not np.ndarray or points.dtype != np.float64 or points.shape[1:] != (2,)
                or not 12 <= len(points) <= 60 or not np.all(np.abs(points) <= 65536)):
            return False
    #closed form planar similarity per triangle
    s, d = source[data[:, :, 0]], target[data[:, :, 1]]
    cent_s, cent_d = s.mean(axis=1), d.mean(axis=1)
    x, y = (s - cent_s[:, None, :]).transpose(2, 0, 1)
    u, v = (d - cent_d[:, None, :]).transpose(2, 0, 1)
    norm = np.sum(x*x + y*y, axis=1)
    if np.any(norm < 1):
        return False
    a = np.sum(x*u + y*v, axis=1) / norm
    b = np.sum(x*v - y*u, axis=1) / norm
    if not np.all(a*a + b*b <= 100**2):
        return False
    tx = cent_d[:, 0] - a*cent_s[:, 0] + b*cent_s[:, 1]
    ty = cent_d[:, 1] - b*cent_s[:, 0] - a*cent_s[:, 1]
    #bound residuals with oversized boxes
    #include the seed among possible votes
    sx, sy = s[:, 0, :].T
    dx, dy = d[:, 0, :].T
    bound = 2 * threshold
    for start in range(0, len(data), 64):
        part = slice(start, start + 64)
        hits = abs(a[part, None]*sx - b[part, None]*sy + tx[part, None] - dx) < bound
        hits &= abs(b[part, None]*sx + a[part, None]*sy + ty[part, None] - dy) < bound
        #test remaining corners only for survivors
        i, j = np.nonzero(hits)
        if len(j) < minimum:
            continue
        i += start
        for vertex in (1, 2):
            xx, yy = s[j, vertex].T
            keep = abs(a[i]*xx - b[i]*yy + tx[i] - d[j, vertex, 0]) < bound
            keep &= abs(b[i]*xx + a[i]*yy + ty[i] - d[j, vertex, 1]) < bound
            i, j = i[keep], j[keep]
        if len(i) >= minimum and np.bincount(i - start).max() >= minimum:
            return False
    return True


def _catalog_transform(points, catalog):
    from types import FunctionType
    import astroalign
    import skimage
    find = astroalign.find_transform
    if (astroalign.__version__ != "2.6.2" or np.__version__ != "1.26.4" or skimage.__version__ not in ("0.23.2", "0.24.0")
            or not isinstance(find, FunctionType) or find.__module__ != "astroalign"):
        return find(points, catalog, max_control_points=60)
    original = astroalign._ransac

    def screen(data, model, thresh, min_matches):
        try:
            with np.errstate(all="raise"):
                ruled_out = type(model) is astroalign._MatchTransform and _no_triangle_consensus(data, model, thresh, min_matches)
        except (ArithmeticError, ValueError, IndexError, TypeError, MemoryError):
            ruled_out = False
        if ruled_out:
            raise astroalign.MaxIterError("No catalog triangle has enough matching neighbors.")
        return original(data, model, thresh, min_matches)

    #isolate screening from photometric registration
    scoped = FunctionType(find.__code__, {**find.__globals__, "_ransac": screen}, find.__name__, find.__defaults__, find.__closure__)
    scoped.__kwdefaults__ = find.__kwdefaults__
    return scoped(points, catalog, max_control_points=60)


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
                _, (pixels, matches) = _catalog_transform(points, catalog)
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


def ioo_conflict(header, shape, solution):
    """check the binned camera before querying gaia"""
    if (shape != (2056, 2048) or header.get('TELESCOP') != 'Liverpool Telescope'
            or header.get('INSTRUME') != 'IO:O' or header.get('CCDXBIN') != 2 or header.get('CCDYBIN') != 2
            or header.get('WCS_ERR') != 0 or not header.get('DATE-OBS')):
        return False
    try:
        if not 10 <= float(header['WCSMATCH']) <= float(header['WCSNREF']):
            return False
        original = WCS(header).celestial
        scale = np.asarray(proj_plane_pixel_scales(original)) * 3600
        if not original.has_celestial or not np.all((scale > .29) & (scale < .32)):
            return False
        points = np.array([[1024., 1028.], [512., 514.], [1536., 514.], [512., 1542.], [1536., 1542.]])
        projected = solution.all_world2pix(original.all_pix2world(points, 0), 0)
        return bool(np.isfinite(projected).all() and np.median(np.linalg.norm(projected - points, axis=1)) > 6.)
    except (KeyError, ValueError, TypeError, RuntimeError, np.linalg.LinAlgError):
        return False


def _ioo_centroids(pixels, mask, objects):
    import sep
    objects = objects[(objects['b'] > 1.) & (objects['a'] < 2.5 * objects['b'])]
    if len(objects) < 12:
        return np.empty((0, 2))
    x, y, flags = sep.winpos(pixels, objects['x'], objects['y'], 4., mask=mask)
    good = (flags == 0) & (np.hypot(x - objects['x'], y - objects['y']) < 5.)
    return np.column_stack((x[good], y[good]))


def _ioo_field(points, sky, original, existing, initial, width, height, progress):
    """require independent catalog evidence across the detector"""
    from scipy.spatial import cKDTree

    predicted = np.column_stack(original.world_to_pixel(sky))
    if len(points) < 12 or len(predicted) < 12 or not np.isfinite(predicted).all():
        return None
    #reject ambiguous pairs in either direction
    distances, indices = cKDTree(points).query(predicted, k=2)
    reverse, _ = cKDTree(predicted).query(points, k=2)
    hits = (distances[:, 0] <= 6.) & (distances[:, 1] > 6.) & (reverse[indices[:, 0], 1] > 6.)
    #avoid distortions near detector edges
    nearby = points[indices[:, 0]]
    hits &= ((nearby > np.array([width, height]) * .05) & (nearby < np.array([width, height]) * .95)).all(axis=1)
    if hits.sum() < 12:
        return None
    matched, catalog = nearby[hits], sky[hits]
    previous = np.column_stack(existing.world_to_pixel(catalog))
    errors = np.linalg.norm(previous - matched, axis=1)
    if (not np.isfinite(errors).all() or np.median(errors) <= 6.
            or np.mean(errors > 3.) < .75 or np.mean(errors[::3] > 3.) < .75):
        return None
    #fit independently without reusing either solution
    verified = _verify(matched, catalog, initial, width, height, progress)
    if not verified:
        return None
    result, metrics = verified
    residuals = np.linalg.norm(np.column_stack(result.world_to_pixel(catalog)) - matched, axis=1)
    if not np.isfinite(residuals).all() or np.max(residuals) > 1.:
        return None
    return result, {**metrics, 'previous_median_error_pixels': float(np.median(errors))}


def _soi_counterpart(target, sky, scale):
    #check neighbors across the full field
    distances = target.separation(sky).arcsec / scale
    hits = np.flatnonzero(distances <= 2.)
    if len(hits) != 1 or np.count_nonzero(distances <= 6.) != 1:
        raise NoGuidedSolution("The SOI target has no unique Gaia counterpart.")
    return sky[hits[0]]


def _soi_host_pair(points, sky, initial, center, half_diagonal, scale, data, header, planet_name, event, progress, lookup):
    """pointing can fall between detectors"""
    from .archive_host_positions import position
    from .lco_host_catalog import host_key
    from .comparison_stars import measure_star, saturation_limit

    if len(points) < 14 or not planet_name:
        return None
    try:
        host = position(host_key(planet_name))
        if host is None and lookup:
            resolved = lookup(planet_name)
            if resolved:
                host = (resolved["ra"], resolved["dec"])
        if host is None:
            return None
        target = SkyCoord(*host, unit="deg")
        if center.separation(target).deg > half_diagonal:
            return None
        match = _soi_counterpart(target, sky, scale)
    except (OSError, ValueError):
        return None
    aimed = initial.deepcopy()
    aimed.wcs.crval = [match.ra.deg, match.dec.deg]
    aimed.wcs.set()
    height, width = data.shape
    distances = center.separation(sky).deg
    #try offset and crowded fields separately
    for radius in (1.65, 1.1):
        if event.is_set():
            raise InterruptedError
        stars = sky[distances <= half_diagonal * radius][:200]
        if len(stars) < 14:
            break
        try:
            wcs, metrics = _soi_pair(points, stars, aimed, width, height, event, progress)
        except NoGuidedSolution:
            continue
        x, y = wcs.all_world2pix([aimed.wcs.crval], 0)[0]
        offset = 0 if wcs.wcs.name == "SOI-LEFT" else width // 2
        if not offset + 20 <= x < offset + width // 2 - 20 or not 20 <= y < height - 20:
            return None
        try:
            measure_star(data, x, y, saturation=saturation_limit(header))
        except ValueError:
            return None
        #retain the measured epoch for projection
        return wcs, {**metrics, "target_position": {"ra": float(match.ra.deg), "dec": float(match.dec.deg),
                                                    "position_epoch": float(match.obstime.jyear)}}
    return None


def solve(data, header, planet_name, event=None, *, hints=None, catalog=None, progress=lambda message: None,
          ioo_challenge=None, soi_target=None):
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
    ioo = ioo_challenge is not None
    if ioo and not ioo_conflict(header, data.shape, ioo_challenge):
        raise NoGuidedSolution('No conflicting Liverpool IO:O solution to verify.')
    layout = header.get("NLLAYOUT")
    soi = layout in SOI_LAYOUTS and (width, height) == (2048, 2028)
    tek = layout in TEK_LAYOUTS and data.shape == LAYOUTS[layout]["shape"]
    dual = tek and layout == "ct09m-dual"
    if soi_target is not None and (not soi or ioo):
        raise NoGuidedSolution("This image does not have two SOI detectors.")
    rise = ((width, height) == (513, 513) and header.get("TELESCOP") == "Liverpool Telescope"
            and header.get("INSTRUME") == "RISE" and header.get("CCDXBIN") == header.get("CCDYBIN") == 2)
    pixels = np.array(data, dtype=np.float64, order="C", copy=True)
    mask = ~np.isfinite(pixels)
    if mask.all():
        raise NoGuidedSolution('No finite reference image pixels.')
    if mask.any():
        pixels[mask] = np.median(pixels[~mask], overwrite_input=True)
    background = sep.Background(pixels, mask=mask)
    noise = max(float(background.globalrms), .01)
    pixels -= background.back()
    del background

    def detect(threshold):
        objects = sep.extract(pixels, threshold, err=noise, mask=mask, minarea=5)
        objects = objects[(objects['flag'] == 0) & (objects['x'] > 5) & (objects['x'] < width-6)
                          & (objects['y'] > 5) & (objects['y'] < height-6)]
        objects = objects[np.argsort(objects['flux'])[::-1]][:120 if soi else 60]
        if ioo:
            return _ioo_centroids(pixels, mask, objects)
        return np.column_stack([objects['x'], objects['y']])

    points = detect(5.)
    refined = _windowed_centroids(pixels, mask, noise, event, width, height, rise=rise) if soi or rise or dual else iter(())
    sparse = soi and len(points) < 12
    if len(points) < 12:
        points = next(refined, points)
    if not soi:
        del pixels, mask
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
    half_diagonal = np.hypot(width, height)*scale/7200
    radius = half_diagonal * 1.4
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
    elif rise or ioo or dual or (tek and layout == "ct09m-upper"):
        rows = query_gaia(center, float(radius), event, deep=True)
    else:
        rows = query_gaia(center, float(radius), event)
    rows = [row for row in rows if number(row.get('ra')) is not None and number(row.get('dec')) is not None]
    rows.sort(key=lambda row: number(row.get('phot_g_mean_mag'), 99))
    rows = rows[:2000 if ioo or soi or tek else 100]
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
    if soi_target is not None:
        target = SkyCoord(*soi_target, unit="deg")
        _soi_counterpart(target, sky, scale)
        initial.wcs.crval = [target.ra.deg, target.dec.deg]
        initial.wcs.set()
    if event.is_set():
        raise InterruptedError
    progress(f"Matching {len(points)} image stars to {len(rows)} catalog stars…")
    try:
        if ioo:
            verified = _ioo_field(points, sky, WCS(header).celestial, ioo_challenge, initial, width, height, progress)
            if not verified:
                raise NoGuidedSolution('No independently verified Liverpool IO:O correction.')
            wcs, metrics = verified
        elif soi or tek:
            preferred = None
            if soi and layout == "soi-567" and soi_target is None:
                preferred = _soi_host_pair(points, sky, initial, center, half_diagonal, scale, data, header,
                                           planet_name, event, progress, resolve_planet_coordinates if catalog is None else None)
            wcs, metrics = preferred or _match_noirlab(
                points, detect, sky, initial, width, height, event, progress, refined,
                soi=soi, paired=sparse or soi_target is not None, center=center, half_diagonal=half_diagonal)
        else:
            wcs, metrics = match_field(points, sky, initial, width, height, event, progress)
    except NoGuidedSolution:
        if rise or dual:
            focused = sky[center.separation(sky).deg <= half_diagonal * 1.05][:100] if dual else sky
            for centroids in refined:
                try:
                    wcs, metrics = match_field(centroids, focused, initial, width, height, event, progress)
                    break
                except NoGuidedSolution:
                    continue
            else:
                raise
        else:
            raise
    progress(f"Verified solution: {metrics['matched_stars']} stars; validation RMS {metrics['validation_rms_pixels']:.3f} pixels.")
    result = wcs.to_header()
    result['IMAGEW'], result['IMAGEH'] = width, height
    return result, metrics
