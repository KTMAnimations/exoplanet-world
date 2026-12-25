"""finds airmass headers written once"""
import math

#exotic lookup order for airmass
AIRMASS_KEYS = ("AIRMASS", "TELALT")
#short runs may round to one
MINIMUM_SPAN_DAYS = 30 / 1440


def _constant(headers, key):
    values = []
    for header in headers:
        value = header.get(key)
        if value in (None, "") or isinstance(value, bool):
            return False
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(number):
            return False
        values.append(number)
    return len(set(values)) == 1


def frozen_airmass_keys(headers, times):
    """airmass keywords to leave out"""
    headers, times = list(headers), list(times)
    if len(headers) < 3 or len(times) != len(headers) or max(times) - min(times) < MINIMUM_SPAN_DAYS:
        return ()
    frozen = []
    for key in AIRMASS_KEYS:
        if not any(key in header for header in headers):
            continue
        if not _constant(headers, key):
            #varying keywords left for exotic
            break
        frozen.append(key)
    return tuple(frozen)


def without_keys(header, keys):
    if not keys:
        return header
    result = header.copy()
    for key in keys:
        result.remove(key, ignore_missing=True, remove_all=True)
    result.add_history(f"Exoplanet World omitted {', '.join(keys)}: one value for the whole sequence")
    return result


def frozen_airmass_note(keys):
    if not keys:
        return ""
    return (f" The FITS {' and '.join(keys)} header held one value for the whole sequence, so it was omitted and"
            " EXOTIC calculated airmass using the remaining altitude metadata or the target position, site and time.")
