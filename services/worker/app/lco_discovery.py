"""Resumable, time-stratified discovery of public archive OBJECT spellings.

Coarse windows across all years are visited before subdividing busy windows.
This finds older hosts promptly instead of exhausting thousands of images of
the newest target first. Every page is metadata only; full dataset counts are
verified separately. This module does not make requests or own a rate budget.
"""
from datetime import date, datetime, timedelta, timezone

FIRST_YEAR = 2013


def windows(prefixes, today=None):
    today = today or datetime.now(timezone.utc).date()
    return [{"prefix": prefix, "start": f"{year}-01-01",
             "end": date(year + 1, 1, 1).isoformat(),
             "offset": 0, "depth": 0, "checked": 0, "retry_after": 0, "done": False}
            for year in range(today.year, FIRST_YEAR - 1, -1) for prefix in prefixes
            if prefix not in {"TOI", "TIC"} or year >= 2018]


def window_key(item):
    return ":".join(str(item[field]) for field in ("prefix", "start", "end"))


def valid_window(item, prefixes):
    try:
        return (isinstance(item, dict) and item["prefix"] in prefixes
                and date(FIRST_YEAR, 1, 1) <= date.fromisoformat(item["start"]) < date.fromisoformat(item["end"])
                <= date(datetime.now(timezone.utc).year + 1, 1, 1)
                and type(item["offset"]) is int and 0 <= item["offset"] <= 10_000_000
                and type(item["depth"]) is int and 0 <= item["depth"] <= 10
                and type(item["done"]) is bool
                and all(type(item[field]) in (int, float) and 0 <= item[field] < 1e12
                        for field in ("checked", "retry_after")))
    except (KeyError, ValueError, TypeError):
        return False


def parameters(item, limit=100):
    # Archive end is inclusive; our saved windows have an exclusive end.
    end = datetime.combine(date.fromisoformat(item["end"]), datetime.min.time(), timezone.utc) - timedelta(microseconds=1)
    return {"target_name": item["prefix"], "reduction_level": 91, "configuration_type": "EXPOSE",
            "public": "true", "limit": limit, "offset": item["offset"],
            "start": item["start"] + "T00:00:00Z", "end": end.isoformat(), "ordering": "-observation_date",
            "pagination_style": "cursor" if not item["offset"] else "limitoffset"}


def advance(item, count, more, now):
    """Return the updated window and any smaller windows needed for full pages."""
    updated = {**item, "checked": now, "retry_after": 0}
    start, end = date.fromisoformat(item["start"]), date.fromisoformat(item["end"])
    if more and (end - start).days > 7:
        middle = start + (end - start) // 2
        children = [{**item, "start": first.isoformat(), "end": last.isoformat(),
                     "offset": 0, "depth": item["depth"] + 1, "checked": 0,
                     "retry_after": 0, "done": False} for first, last in ((middle, end), (start, middle))]
        return {**updated, "done": True}, children
    return {**updated, "offset": item["offset"] + count, "done": not more}, []
