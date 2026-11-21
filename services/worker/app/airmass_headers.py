"""Find airmass headers that an instrument wrote once for a whole sequence.

EXOTIC 4.3.1 reads AIRMASS from each FITS header, then TELALT, and only
calculates airmass from the target position, site and time when neither is
present. Some cameras (Liverpool RISE for one) record the telescope state once
at the start of a multi-hour run and copy it into every frame. EXOTIC then
receives one airmass for the whole night: its airmass coefficient cannot be
measured, and the baseline it derives from that unconstrained coefficient can
sit several percent away from the data.

A true airmass cannot stay identical over a long sequence, so such a header is
omitted from EXOTIC's private input copies. EXOTIC's own calculation then
supplies the airmass. Original files and EXOTIC itself are unchanged.
"""
import math

# EXOTIC's lookup order. TELALT is only consulted when AIRMASS is absent.
AIRMASS_KEYS = ("AIRMASS", "TELALT")
# Shorter sequences can legitimately round to one value near the zenith.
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
    """Return the airmass keywords to leave out of EXOTIC's inputs.

    headers: the retained science headers. times: their observation times in days.
    """
    headers, times = list(headers), list(times)
    if len(headers) < 3 or len(times) != len(headers) or max(times) - min(times) < MINIMUM_SPAN_DAYS:
        return ()
    frozen = []
    for key in AIRMASS_KEYS:
        if not any(key in header for header in headers):
            continue
        if not _constant(headers, key):
            # A varying or partly missing keyword is left for EXOTIC to read as usual.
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
