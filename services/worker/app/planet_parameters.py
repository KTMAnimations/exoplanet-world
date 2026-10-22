"""Validated observer-supplied EXOTIC priors; never manufacture missing values."""
import json
import math
from pathlib import Path
import re

from .catalog_targets import planet_catalog_key, planet_host, resolve_planet_coordinates

FIELDS = json.loads(Path(__file__).with_name("planet-parameter-fields.json").read_text())
REQUIRED_MESSAGE = "Insufficient candidate information: We don't have enough stellar and orbital information to complete a full EXOTIC fit for this candidate. The images may still be usable. In Select stars, load the available catalog values and review the missing fit parameters to continue."


def is_candidate(name):
    return bool(re.fullmatch(r"(toi|koi|epic)\d+\.\d{2}", planet_catalog_key(name)))


def validate_parameters(parameters, planet):
    if (not is_candidate(planet) or not isinstance(parameters, dict) or len(parameters) > 80
            or not isinstance(parameters.get("Planet Name"), str)
            or planet_catalog_key(parameters["Planet Name"]) != planet_catalog_key(planet)):
        raise ValueError("Fit parameters must name the selected candidate exactly.")
    result = {"Planet Name": planet, "Host Star Name": planet_host(planet)}
    host = parameters.get("Host Star Name")
    if host is not None:
        if not isinstance(host, str) or not host.strip() or len(host) > 80 or re.search(r"[\x00-\x1f\x7f/\\]", host):
            raise ValueError("Invalid host star name in fit parameters.")
        result["Host Star Name"] = host.strip()
    invalid = []
    for field in FIELDS:
        key = field["name"]
        value = parameters.get(key)
        if value is None and field.get("optional"):
            result[key] = None
            continue
        if isinstance(value, str) and field.get("coordinate"):
            match = re.fullmatch(r"([+-]?)(\d{1,3}):(\d{1,2}):(\d{1,2}(?:\.\d+)?)", value.strip())
            if match and float(match[3]) < 60 and float(match[4]) < 60:
                value = (float(match[2]) + float(match[3])/60 + float(match[4])/3600) * (-1 if match[1] == "-" else 1)
                if field["coordinate"] == "ra":
                    value *= 15
        valid = type(value) in (float, int) and math.isfinite(value)
        if valid and field.get("uncertainty"):
            value = abs(value)
            valid = value > 0
        if valid and "min" in field:
            valid = value > field["min"] if field.get("exclusiveMin") else value >= field["min"]
        if valid and "max" in field:
            valid = value < field["max"] if field.get("exclusiveMax") else value <= field["max"]
        if not valid:
            invalid.append(key)
        else:
            result[key] = value
    if invalid:
        raise ValueError("Missing or invalid fit parameters: " + "; ".join(invalid))
    return result


def require_parameters(planet, parameters=None):
    if parameters is not None:
        return validate_parameters(parameters, planet)
    if is_candidate(planet):
        try:
            identity = resolve_planet_coordinates(planet)
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise ValueError("Could not verify this candidate's confirmed-planet alias. Retry, enter its confirmed designation, or import its fit parameters.") from error
        if not identity or is_candidate(identity["planet_name"]):
            raise ValueError(REQUIRED_MESSAGE)
    return None


def catalog_mode(initialization, *, refit=False):
    if refit:
        return "-ov"
    try:
        data = json.loads(Path(initialization).read_text())
    except FileNotFoundError:
        return "-nea"  # The CLI retains the existing missing-input diagnostic.
    if data.get("exoplanet_world_parameter_source") == "observer":
        validate_parameters(data.get("planetary_parameters"), data.get("planetary_parameters", {}).get("Planet Name", ""))
        return "-ov"
    return "-nea"
