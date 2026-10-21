"""Keep explicit passbands intact at the pinned EXOTIC input boundary."""
import math


def standard_passbands():
    from exotic.api.filters import fwhm
    bands = {}
    for name, item in fwhm.items():
        bounds = [float(value) for value in item["fwhm"]]
        if all(math.isfinite(value) for value in bounds) and 200 <= bounds[0] < bounds[1] <= 4000:
            bands[name] = bounds
    return bands


def exotic_filter_name(name, minimum=None, maximum=None):
    if minimum is None and maximum is None:
        return name.strip()
    expected = standard_passbands().get(name.strip())
    if expected and all(abs(a - b) < 1e-8 for a, b in zip(expected, (minimum, maximum))):
        return name.strip()
    # EXOTIC's standard/alias matcher otherwise replaces user-supplied bounds.
    # The original name is retained in observing setup, selection and notes.
    return "Custom"
