"""Limb darkening for WD 1856+534, a hydrogen atmosphere confirmed by
Xu et al. (2021), doi:10.3847/1538-3881/ac2d26. Never infer DA from gravity.
"""
import math

import numpy as np

if __package__:
    from .wd1856_grid import DA
else:
    from wd1856_grid import DA


#exotic passbands in nanometers
DIRECT = {(553.1, 693.1): 2, (697.5, 827.5): 3}
BROAD = {(404.2, 845.8), (500.0, 1000.0)}
CENTERS = (354.3, 477.0, 623.1, 762.5, 909.7, 1000.4)


def matches(planet):
    def compact(key):
        return "".join(str(planet.get(key, "")).lower().split())

    return compact("pName") == "wd1856+534b" and compact("sName") in ("", "wd1856+534")


def _profiles(teff, logg):
    if not (4500 <= teff <= 5000 and 7.75 <= logg <= 8.25):
        raise ValueError("WD 1856+534 limb darkening requires 4500–5000 K and log g 7.75–8.25.")
    t = 4500 if teff <= 4750 else 4750
    g = 7.75 if logg <= 8 else 8
    x, y = (teff - t) / 250, (logg - g) / 0.25
    return sum(wt * wg * np.asarray(DA[temp, gravity])
               for temp, wt in ((t, 1 - x), (t + 250, x))
               for gravity, wg in ((g, 1 - y), (g + 0.25, y)))


def _coefficients(teff, logg, band):
    grid = _profiles(teff, logg)
    if band in DIRECT:
        return grid[DIRECT[band], 1:]
    if band not in BROAD:
        raise ValueError("WD 1856+534 limb darkening is unavailable for this passband.")
    #integrate photon counts over exotic boxcar
    edges = np.linspace(*band, 257)
    wave = (edges[:-1] + edges[1:]) / 2
    #interpolate central intensity and limb deficits
    intensity = grid[:, 0]
    photons = np.interp(wave, CENTERS, intensity) / wave
    return np.array([np.sum(np.interp(wave, CENTERS, intensity * term) / wave) / photons.sum()
                     for term in grid[:, 1:].T])


def coefficients(planet, band):
    """Propagate independent asymmetric stellar errors through the DA grid."""
    for key in ("teff", "logg", "teffUncPos", "teffUncNeg", "loggUncPos", "loggUncNeg"):
        if planet.get(key) is None or not math.isfinite(planet[key]):
            raise ValueError("WD 1856+534 limb darkening requires stellar parameters and uncertainties.")
    t, g = planet["teff"], planet["logg"]
    values = _coefficients(t, g, band)
    variance = np.zeros(4)
    for side, sign in (("Pos", 1), ("Neg", -1)):
        dt = sign * abs(planet["teffUnc" + side])
        dg = sign * abs(planet["loggUnc" + side])
        variance += (_coefficients(t + dt, g, band) - values) ** 2 / 2
        variance += (_coefficients(t, g + dg, band) - values) ** 2 / 2
    return [(float(value), math.sqrt(var)) for value, var in zip(values, variance)]


def get_ld_values(namespace, planet, info):
    """Keep EXOTIC's filter resolution and coefficient format."""
    class DwarfLimb(namespace["LimbDarkening"]):
        def calculate_ld(self):
            band = (self.wl_min, self.wl_max)
            self.set_ld(*coefficients(planet, band))
            note = "Limb darkening from Claret et al. (2020, A&A 634 A93), DA models."
            if band in BROAD:
                note += " Broadband estimate from photon-weighted Sloan profiles. Errors cover stellar parameters only."
            if note not in (info.get("notes") or ""):
                info["notes"] = ((info.get("notes") or "") + " " + note).strip()

    ld = DwarfLimb(planet)
    namespace["nonlinear_ld"](ld, info)
    terms = ld.ld0, ld.ld1, ld.ld2, ld.ld3
    return [pair[0] for pair in terms], *terms
