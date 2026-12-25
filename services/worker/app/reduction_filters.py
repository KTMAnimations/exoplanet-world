"""keep explicit passbands intact at exotic input"""
import math


def standard_passbands():
    from exotic.api.filters import fwhm
    bands = {}
    for name, item in fwhm.items():
        bounds = [float(value) for value in item["fwhm"]]
        if all(math.isfinite(value) for value in bounds) and 200 <= bounds[0] < bounds[1] <= 4000:
            bands[name] = bounds
    return bands


def aavso_accepts(name):
    from exotic.api.filters import fwhm
    from .aavso_filters import accepted
    entry = fwhm.get(name)
    return bool(entry) and accepted(entry["name"], name)


def exotic_filter(name, minimum=None, maximum=None):
    """custom form when aavso rejects label"""
    name = name.strip()
    expected = standard_passbands().get(name)
    if minimum is None and maximum is None:
        #only incompatible labels need bounds
        return (name, None, None) if expected is None or aavso_accepts(name) else ("Custom", *expected)
    if expected and all(abs(a - b) < 1e-8 for a, b in zip(expected, (minimum, maximum))) and aavso_accepts(name):
        return name, minimum, maximum
    #keep user bounds from exotic matcher
    return "Custom", minimum, maximum
