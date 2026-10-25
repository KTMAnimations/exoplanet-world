"""EXOTIC filter labels that AAVSO's exoplanet database accepts.

Exosite accepts AAVSO's own filter designations with EXOTIC's matching description,
and EXOTIC's custom form: N/A, "Custom" and the measured passband. It returns a
server error, and saves nothing, for EXOTIC entries that reuse an AAVSO code with an
instrument-specific description (observed October 2026: "Astrodon ExoPlanet-BB" as CBB
and "PanSTARRS z-short" as ZS; older records show Exosite once accepted the former).
Every other label is reported in the custom form with its exact passband, and the
original filter name stays in the report notes.

The list keeps AAVSO's own designations, as sourced in EXOTIC's filter table, and
the clear-filter labels found in accepted public Exosite records.
"""
import json

# AAVSO code -> EXOTIC 4.3.1 descriptions Exosite accepts with it.
ACCEPTED = {
    "U": {"Johnson U"}, "B": {"Johnson B"}, "V": {"Johnson V"}, "RJ": {"Johnson R"}, "IJ": {"Johnson I"},
    "R": {"Cousins R"}, "I": {"Cousins I"},
    "SU": {"Sloan u"}, "SG": {"Sloan g"}, "SR": {"Sloan r"}, "SI": {"Sloan i"}, "SZ": {"Sloan z"},
    "CV": {"MObs CV", "Clear (unfiltered) reduced to V sequence"},
    "CBB": {"Clear with blue-blocking"},
    "N/A": {"Custom"},
}


def accepted(code, description) -> bool:
    return description in ACCEPTED.get(code, ())


def compatible_report(text: str) -> str:
    """Report an EXOTIC filter Exosite cannot accept in the custom form, with the same passband."""
    lines = text.splitlines(keepends=True)
    found = {line.split("=", 1)[0]: index for index, line in enumerate(lines)
             if line.startswith(("#FILTER=", "#FILTER-XC=", "#NOTES="))}
    if "#FILTER-XC" not in found:
        return text
    def ending(line):
        return line[len(line.rstrip("\r\n")):]
    line = lines[found["#FILTER-XC"]]
    try:
        label = json.loads(line.rstrip("\r\n").split("=", 1)[1])
        code, description, passband = label["name"], label["desc"], label["fwhm"]
        bounds = [float(item["value"]) for item in passband if item["units"] == "nm"]
    except (ValueError, KeyError, TypeError):
        return text
    written = lines[found["#FILTER"]].rstrip("\r\n").split("=", 1)[1].strip() if "#FILTER" in found else code
    if accepted(code, description) and written == code:
        return text
    if len(bounds) != 2 or not bounds[0] < bounds[1]:
        return text  # Without a passband there is no custom form to report.
    lines[found["#FILTER-XC"]] = "#FILTER-XC=" + json.dumps({"name": "N/A", "desc": "Custom", "fwhm": passband}) + ending(line)
    if "#FILTER" in found:
        lines[found["#FILTER"]] = "#FILTER=N/A" + ending(lines[found["#FILTER"]])
    if "#NOTES" in found and "Original filter:" not in lines[found["#NOTES"]]:
        notes = lines[found["#NOTES"]]
        lines[found["#NOTES"]] = f"{notes.rstrip(chr(13) + chr(10)).rstrip()} Original filter: {description}." + ending(notes)
    return "".join(lines)
