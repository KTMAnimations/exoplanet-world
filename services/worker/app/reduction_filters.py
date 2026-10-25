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


def aavso_accepts(name):
    from exotic.api.filters import fwhm
    from .aavso_filters import accepted
    entry = fwhm.get(name)
    return bool(entry) and accepted(entry["name"], name)


def exotic_filter(name, minimum=None, maximum=None):
    """EXOTIC's filter name and bounds. A label AAVSO cannot accept uses the custom form with the same passband."""
    name = name.strip()
    expected = standard_passbands().get(name)
    if minimum is None and maximum is None:
        # Requests without bounds name a standard filter; only incompatible labels need them.
        return (name, None, None) if expected is None or aavso_accepts(name) else ("Custom", *expected)
    if expected and all(abs(a - b) < 1e-8 for a, b in zip(expected, (minimum, maximum))) and aavso_accepts(name):
        return name, minimum, maximum
    # EXOTIC's standard/alias matcher otherwise replaces user-supplied bounds.
    # The original name is retained in observing setup, selection and notes.
    return "Custom", minimum, maximum


def exotic_filter_name(name, minimum=None, maximum=None):
    return exotic_filter(name, minimum, maximum)[0]
