"""observer chosen mid transit prior"""
import ast
import importlib.util
import json
import math
from pathlib import Path

import numpy as np

KEY = "exoplanet_world_mid_transit"


def labelled_parameters(values: dict) -> dict:
    """exotic catalog values under init file names"""
    source = Path(importlib.util.find_spec("exotic.inputs").origin)
    tables = [node.value for node in ast.walk(ast.parse(source.read_text()))
              if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
              and any(isinstance(target, ast.Name) and target.id == "planet_params" for target in node.targets)]
    if len(tables) != 1:
        raise ValueError("The pinned EXOTIC parameter mapping could not be verified.")
    labels = ast.literal_eval(tables[0])
    result = {}
    for key, label in labels.items():
        value = values[key]
        if key not in {"pName", "sName"} and not np.isfinite(value):
            if key not in {"dist", "pm_ra", "pm_dec"}:
                raise ValueError("The saved stellar/orbital parameters are incomplete; review them before refitting.")
            value = 0  #same optional field handling as cli
        result[label[0] if isinstance(label, tuple) else label] = value
    return result


PERIOD = {"period", "period_uncertainty"}


def valid(choice) -> bool:
    """time uncertainty source and optional period"""
    if not isinstance(choice, dict) or set(choice) - PERIOD != {"bjd_tdb", "uncertainty", "source"} or (set(choice) & PERIOD) not in (set(), PERIOD):
        return False
    numbers = [key for key in ("bjd_tdb", "uncertainty", "period", "period_uncertainty") if key in choice]
    return (all(type(choice[key]) in (int, float) and math.isfinite(choice[key]) for key in numbers)
            and 2400000 < choice["bjd_tdb"] < 2500000 and 0 < choice["uncertainty"] <= 1
            and ("period" not in choice or (0 < choice["period"] <= 100000 and 0 < choice["period_uncertainty"] <= 1))
            and isinstance(choice["source"], str) and 0 < len(choice["source"]) <= 200)


def apply(argv) -> bool:
    """resolve catalog parameters before exotic starts"""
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
    #same lookup exotic does for catalog runs
    name, candidate, values = NASAExoplanetArchive(planet=data["planetary_parameters"]["Planet Name"]).planet_info()
    if candidate:
        raise ValueError("A chosen mid-transit time needs a confirmed planet's catalog parameters.")
    parameters = labelled_parameters({**values, "pName": name})
    replaced = (parameters["Published Mid-Transit Time (BJD-UTC)"], parameters["Mid-Transit Time Uncertainty"])
    parameters["Published Mid-Transit Time (BJD-UTC)"] = choice["bjd_tdb"]
    parameters["Mid-Transit Time Uncertainty"] = choice["uncertainty"]
    record = {**choice, "catalog_mid_transit": replaced[0], "catalog_uncertainty": replaced[1]}
    period = ""
    if "period" in choice:
        #use period published with chosen time
        catalog = (parameters["Orbital Period (days)"], parameters["Orbital Period Uncertainty"])
        parameters["Orbital Period (days)"], parameters["Orbital Period Uncertainty"] = choice["period"], choice["period_uncertainty"]
        record.update(catalog_period=catalog[0], catalog_period_uncertainty=catalog[1])
        period = (f" Period prior set with it to {choice['period']!r} +/- {choice['period_uncertainty']!r} d;"
                  f" NASA's entry gives {catalog[0]} +/- {catalog[1]}.")
    data["planetary_parameters"] = parameters
    data[KEY] = record
    path.write_text(json.dumps(data, allow_nan=False))
    argv[3] = "-ov"
    print(f"Mid-transit prior set by the observer to {choice['bjd_tdb']:.6f} +/- {choice['uncertainty']:.6f} BJD_TDB "
          f"({choice['source']}); NASA's entry gives {replaced[0]} +/- {replaced[1]}.{period} All other parameters are NASA's.", flush=True)
    return True
