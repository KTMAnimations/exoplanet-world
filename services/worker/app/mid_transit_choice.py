"""An observer-chosen mid-transit prior for a confirmed planet.

EXOTIC searches for the transit around a time predicted from NASA's entry. For
planets with transit-timing variations that prediction can miss the frames'
transit by more than the search range. EXOTIC lets any user supply planet
parameters instead of the catalog's (-ov). This passes EXOTIC's own catalog
values with one of them replaced: the published time the observer chose.
"""
import json
import math
from pathlib import Path

KEY = "exoplanet_world_mid_transit"


def valid(choice) -> bool:
    return (isinstance(choice, dict) and set(choice) == {"bjd_tdb", "uncertainty", "source"}
            and all(type(choice[key]) in (int, float) and math.isfinite(choice[key]) for key in ("bjd_tdb", "uncertainty"))
            and 2400000 < choice["bjd_tdb"] < 2500000 and 0 < choice["uncertainty"] <= 1
            and isinstance(choice["source"], str) and 0 < len(choice["source"]) <= 200)


def apply(argv) -> bool:
    """Before EXOTIC starts a reduction: resolve its catalog parameters now and pass them with the chosen time."""
    if len(argv) < 4 or argv[1] != "-red" or argv[3] != "-nea":
        return False
    path = Path(argv[2])
    data = json.loads(path.read_text())
    choice = data.get(KEY)
    if choice is None:
        return False
    if not valid(choice):
        raise ValueError("The chosen mid-transit time is invalid.")
    from exotic.api.nea import NASAExoplanetArchive
    from .filter_refit import labelled_parameters
    # The same lookup, selection and conversions EXOTIC performs for a catalog run.
    name, candidate, values = NASAExoplanetArchive(planet=data["planetary_parameters"]["Planet Name"]).planet_info()
    if candidate:
        raise ValueError("A chosen mid-transit time needs a confirmed planet's catalog parameters.")
    parameters = labelled_parameters({**values, "pName": name})
    replaced = (parameters["Published Mid-Transit Time (BJD-UTC)"], parameters["Mid-Transit Time Uncertainty"])
    parameters["Published Mid-Transit Time (BJD-UTC)"] = choice["bjd_tdb"]
    parameters["Mid-Transit Time Uncertainty"] = choice["uncertainty"]
    data["planetary_parameters"] = parameters
    data[KEY] = {**choice, "catalog_mid_transit": replaced[0], "catalog_uncertainty": replaced[1]}
    path.write_text(json.dumps(data, allow_nan=False))
    argv[3] = "-ov"
    print(f"Mid-transit prior set by the observer to {choice['bjd_tdb']:.6f} +/- {choice['uncertainty']:.6f} BJD_TDB "
          f"({choice['source']}); NASA's entry gives {replaced[0]} +/- {replaced[1]}. All other parameters are NASA's.", flush=True)
    return True
