"""verify dim targets against two comparison stars"""
import numpy as np

try:
    from .soi_registration import SHAPE, eligible
except ImportError:
    from soi_registration import SHAPE, eligible


def _signal(data, center, sigma, minimum):
    x, y = (round(float(value)) for value in center)
    #keep each stamp inside one amplifier
    if not (0 <= x < SHAPE[1] and 23 <= x % 512 < 489 and 23 <= y < SHAPE[0]-23):
        return None
    patch = data[y-23:y+24, x-23:x+24]
    if not np.isfinite(patch).all():
        return None
    v, u = np.ogrid[-23:24, -23:24]
    dx, dy = u - (center[0]-x), v - (center[1]-y)
    r2 = dx**2 + dy**2
    sky = patch[r2 >= 18**2]
    background = np.median(sky)
    noise = 1.4826 * np.median(np.abs(sky - background))
    signal = patch - background
    peak = np.median(signal[r2 <= 1.75**2])
    if not noise > 0 or not peak >= minimum * noise:
        return None
    weights = np.where(r2 <= (2.7 * sigma)**2, signal, 0)
    total = weights.sum()
    if not total > 0 or np.hypot((weights * dx).sum(), (weights * dy).sum()) > total:
        return None
    #require the expected stellar width
    width2 = (weights * r2).sum() / (2 * total)
    return peak if (.75 * sigma)**2 <= width2 <= (1.25 * sigma)**2 else None


def shared_dimming(data, header, fitted, reference):
    """confirm a drop shared across the field"""
    if (getattr(data, "shape", None) != SHAPE or not header or not eligible(header)
            or not isinstance(reference, dict)):
        return False
    try:
        initial = reference["target"][0]
        current = np.asarray(fitted)
        origin = initial[:2]
        shift = current[:2] - origin
        sx, sy = current[3:5]
        if (not np.isfinite(current).all() or not np.isfinite(initial).all()
                or not 0 < initial[2] or not .02 <= current[2] / initial[2] < .1
                or not 1.5 <= min(sx, sy) <= max(sx, sy) <= min(1.5 * min(sx, sy), 5.)
                or np.hypot(*shift) > 2.):
            return False
        sigma = (sx + sy) * .5
        peak = _signal(data, current[:2], sigma, 30)
        if peak is None or not .65 * current[2] <= peak <= 1.25 * current[2]:
            return False
        scale = peak / initial[2]
        #test independent positions on this detector
        accepted = [origin]
        for key, values in reference.items():
            if not key.startswith("comp"):
                continue
            star = values[0]
            point = star[:2]
            if (not np.isfinite(star).all() or star[2] <= 0 or (point[0] < 1024) != (origin[0] < 1024)
                    or any(np.hypot(*(point - p)) < 60 for p in accepted)):
                continue
            signal = _signal(data, point + shift, sigma, 7)
            if signal is not None and .65 * scale <= signal / star[2] <= 1.45 * scale:
                accepted.append(point)
                if len(accepted) == 3:
                    return True
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        return False
    return False
