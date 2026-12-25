"""filter labels aavso accepts"""
import json

#aavso code to accepted descriptions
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
    """report unaccepted filters in custom form"""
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
        return text  #no passband means no custom form
    lines[found["#FILTER-XC"]] = "#FILTER-XC=" + json.dumps({"name": "N/A", "desc": "Custom", "fwhm": passband}) + ending(line)
    if "#FILTER" in found:
        lines[found["#FILTER"]] = "#FILTER=N/A" + ending(lines[found["#FILTER"]])
    if "#NOTES" in found and "Original filter:" not in lines[found["#NOTES"]]:
        notes = lines[found["#NOTES"]]
        lines[found["#NOTES"]] = f"{notes.rstrip(chr(13) + chr(10)).rstrip()} Original filter: {description}." + ending(notes)
    return "".join(lines)
