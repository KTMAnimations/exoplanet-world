"""Local ICRS east/north directions for the FITS viewer's right/up pixel axes."""
import json
import warnings

import numpy as np
from astropy.wcs import FITSFixedWarning, WCS
from .liverpool_metadata import nominal_liverpool_wcs


CHART_PIXELS = 900


def _sip_projection(wcs, width, height):
    """Rescale forward FITS SIP coordinates to the drawing's right/up pixel grid."""
    sip = wcs.sip
    if (sip is None or tuple(wcs.wcs.ctype) != ("RA---TAN-SIP", "DEC--TAN-SIP")
            or wcs.wcs.radesys not in ("ICRS", "FK5") or max(sip.a_order, sip.b_order) > 5):
        return ""
    size = np.maximum(1, np.round(np.array([width, height]) * CHART_PIXELS / max(width, height))).astype(int)
    step = np.array([width, height]) / size
    cd = wcs.pixel_scale_matrix * step
    crpix = (wcs.wcs.crpix - .5) / step + .5
    cards = {"NAXIS1": int(size[0]), "NAXIS2": int(size[1]), "RADESYS": wcs.wcs.radesys}
    if wcs.wcs.radesys == "FK5":
        cards["EQUINOX"] = float(wcs.wcs.equinox)
    for axis in range(2):
        cards[f"CRVAL{axis+1}"] = wcs.wcs.crval[axis]
        cards[f"CRPIX{axis+1}"] = crpix[axis]
        for j in range(2):
            cards[f"CD{axis+1}_{j+1}"] = cd[axis, j]
    for label, coeff, delta in (("A", sip.a, step[0]), ("B", sip.b, step[1])):
        cards[f"{label}_ORDER"] = coeff.shape[0] - 1
        for i, j in zip(*np.nonzero(coeff)):
            cards[f"{label}_{i}_{j}"] = coeff[i,j] * step[0]**i * step[1]**j / delta
    cards = {k: float(f"{v:.12g}") if isinstance(v, float) else v for k,v in cards.items()}
    return "|" + json.dumps(cards, separators=(",", ":"), allow_nan=False)


def image_chart_geometry(header_or_wcs, width, height):
    unavailable = {"chart_orientation": None, "chart_field": None, "chart_nominal": False}
    nominal = False
    try:
        if isinstance(header_or_wcs, WCS):
            wcs = header_or_wcs.celestial
        else:
            nominal = nominal_liverpool_wcs(header_or_wcs)
            if not header_or_wcs.get("CTYPE1") or not header_or_wcs.get("CTYPE2"):
                return unavailable
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FITSFixedWarning)
                wcs = WCS(header_or_wcs).celestial
        if not wcs.has_celestial:
            return unavailable
        x, y = (width - 1) / 2, (height - 1) / 2
        sky = wcs.pixel_to_world([x, x + 1, x], [y, y, y + 1]).icrs
        east, north = sky[0].spherical_offsets_to(sky[1:])
        matrix = np.array([east.deg, north.deg])
        scale = np.max(np.abs(matrix))
        if not np.isfinite(scale) or scale == 0:
            return unavailable
        span = np.linalg.norm(matrix, axis=0) * np.array([width, height]) * 60
        matrix = np.round(matrix / scale, 3)
        if abs(np.linalg.det(matrix)) < 0.01:
            return unavailable
        orientation = ",".join(f"{value + 0.:.3f}" for value in matrix.flat)
        # The chart service draws fields of 0.1 to 60 arcminutes. A wider one, such as a
        # header WCS left by a failed pipeline fit, keeps its orientation and gets the
        # target-centred chart instead of no chart.
        if not (np.isfinite(span).all() and (.1 <= span).all() and (span <= 60).all() and .1 <= span[0] / span[1] <= 10):
            field = None
        else:
            field = f"{sky[0].ra.deg:.6f},{sky[0].dec.deg:.6f},{span[0]:.4f},{span[1]:.4f}"
            if not nominal:
                field += _sip_projection(wcs, width, height)
        return {"chart_orientation": orientation, "chart_field": field, "chart_nominal": nominal}
    except (ValueError, TypeError, AttributeError, ArithmeticError, RuntimeError):
        # Missing or unusable astrometry must never block displaying the pixels.
        return unavailable
