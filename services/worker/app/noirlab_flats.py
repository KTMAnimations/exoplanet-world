"""select consistent flat stacks before publication"""
from collections import defaultdict
import hashlib
import json
import re
from statistics import median

from . import noirlab as nl
from .executions import check_cancelled
from .file_integrity import file_sha256
from .lco_downloads import checksum_name, regular_file


DOMES = re.compile(r"(?:d|dome)[_ -]*flats?", re.I)
SETUP = frozenset("""
    DTTELESC DTINSTRU DTCALDAT DTPROPID DETECTOR CAMERA CCDCAMRC CLIENTRC FWHEELRC
    CCDSUM CCDSIZE CCDNAME NAMPS AMPLIST AMPNAME AMPINTEG AMPSEC READMODE RDSPEED
    RDNOISE READOUT PREAMP SATURATE FILTER FILTERS FILTERID FILTER1 FILTER2
""".split())


def setup_signature(headers):
    #compare every amplifier with science
    fields = [{k: nl.text(v) for k, v in header.items() if k in SETUP or "GAIN" in k} for header in headers]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _replacement_label(label, layout, band):
    #y4kcam labels encode filter and binning
    return bool(DOMES.fullmatch(label) or (
        layout == "y4kcam-2x2" and band in ("B", "V", "R", "I") and label == f"flat{band.lower()}2"))


def validate_dome(headers, item):
    merged = {**headers[0], **headers[1]}
    label = nl.text(merged.get("OBJECT")).lower()
    if (not _replacement_label(label, nl.layout_for(headers), nl.band(merged, "flat"))
            or label != item["dome_label"]
            or (not DOMES.fullmatch(label) and (nl.text(merged.get("IMGTYPE")).upper() != "FLAT"
                                               or nl.text(merged.get("SHUTTER")).upper() != "OPEN"))
            or nl.text(merged.get("OBSTYPE")).lower() not in {"flat", "dflat", "dome flat"}
            or float(merged["EXPTIME"]) != item["exposure"]
            or setup_signature(headers) != item["dome_setup"]):
        raise ValueError(nl.FLAT_EXPOSURE)


def illumination(header):
    return {key: nl.text(header[key]) for key in header
            if key in {"OBJECT", "OBSTYPE", "SHUTTER", "SHUTSTAT"} or "LAMP" in key}


def _eligible(root, manifest):
    from .input_retention import record
    #never revise reviewed or restored inputs
    return (not any(key in manifest for key in ("flat_replacement", "unusable", "damaged"))
            and not root.is_symlink() and not (root / nl.MANIFEST).is_symlink()
            and not record(root).get("expired_at")
            and not any((root / name).exists() or (root / name).is_symlink()
                        for name in ("dataset", "observation-review.json", "input-provenance.json",
                                     "input-restore-review.json", "input-restore-state.json")))


def _best_block(groups, size, middle):
    blocks = []
    for matches in groups:
        matches.sort(key=lambda item: (item["observed"], item["md5"]))
        for start in range(len(matches) - size + 1):
            block = matches[start:start + size]
            if block[-1]["observed"] - block[0]["observed"] <= 600:
                distance = abs(median([item["observed"] for item in block]) - middle)
                blocks.append((-len(matches), distance, block[0]["md5"], block))
    return min(blocks)[3] if blocks else []


def consistent_flats(run, flats, size, middle):
    """prefer one burst over mixed calibration sets"""
    selected = flats[:size]
    if len({(f["object"], f["exposure"]) for f in selected}) <= 1:
        return selected
    groups = defaultdict(list)
    for item in flats:
        if (_replacement_label(item["object"].lower(), run["layout"], run["band"])
                and item["label"] == run["archive_filter"] and item["proposal"]
                and f"{item['proposal']}:y4kcam" == run["dataset_scope"]):
            groups[item["object"], item["exposure"]].append(item)
    return _best_block(groups.values(), size, middle) or selected


def alternatives(root, manifest, rejected, source, cancelled):
    """choose one separate homogeneous flat sequence"""
    search = manifest.get("query") or {}
    if (not _eligible(root, manifest) or search.get("instrument") not in {"y4kcam", "soi"}
            or search.get("target") != manifest["target"] or search.get("night") != manifest["night"]
            or manifest.get("darks") != 0 or any(item["role"] == "dark" for item in manifest["files"])):
        return []
    files = manifest["files"]
    previous = [item for item in files if item["role"] == "flat"]
    if (len(previous) != nl.CALIBRATION_LIMIT or len(previous) * nl.layout_pixels(manifest["layout"]) > nl.STACK_PIXELS
            or 2 * len(rejected) <= len(previous)
            or any(item["reason"] != nl.FLAT_EXPOSURE for item in rejected)):
        return []
    check_cancelled(cancelled)
    rows = source.night_rows(search["telescope"], search["instrument"], manifest["night"])
    frames = nl._night_frames(rows, None)
    by_id = {item["md5"]: item for item in frames}
    if (len(by_id) != len(frames) or any(item["id"] not in by_id or nl.entry(by_id[item["id"]]) != item
                                          for item in files)):
        return []
    science = next(by_id[item["id"]] for item in files if item["role"] == "science")
    program = science["proposal"]
    if (not program or manifest.get("dataset_scope") != f"{program}:{search['instrument']}"
            or any(by_id[item["id"]]["proposal"] != program for item in files)):
        return []
    failed = {(item["exposure"], by_id[item["id"]]["object"].lower()) for item in rejected}
    used = {item["id"] for item in files}
    groups = defaultdict(list)
    for item in frames:
        label = item["object"].lower()
        group = (item["exposure"], label)
        if (item["role"] == "flat" and item["md5"] not in used and group not in failed
                and _replacement_label(label, manifest["layout"], science["band"])
                and item["proposal"] == program and item["night"] == manifest["night"]
                and item["telescope"] == search["telescope"] and item["instrument"] == search["instrument"]
                and item["layout"] in (manifest["layout"], "") and item["band"] == science["band"]
                and item["label"] == science["label"] and 0 < item["bytes"] <= nl.MAX_FILE):
            groups[group].append(item)
    middle = (nl.stamp(manifest["start"]) + nl.stamp(manifest["end"])) / 2
    block = _best_block(groups.values(), len(previous), middle)
    if not block:
        return []
    check_cancelled(cancelled)
    headers = source.header(science["md5"])
    if nl.layout_for(headers) != manifest["layout"]:
        return []
    header = {**headers[0], **headers[1]}
    if (nl.text(header.get("DTCALDAT")) != manifest["night"] or nl.text(header.get("DTPROPID")) != program
            or not nl.text(header.get("DETECTOR")) or nl.band(header, "science") != science["band"]):
        return []
    signature = setup_signature(headers)
    return [{**nl.entry(item), "dome_setup": signature, "dome_label": item["object"].lower()}
            for item in block]


def validate_selection(manifest):
    try:
        originals = manifest["flat_replacement"]["original"]
        flats = [item for item in manifest["files"] if item["role"] == "flat"]
        ids = {item["id"] for item in originals}
        if (len(flats) != nl.CALIBRATION_LIMIT or len(originals) != len(flats) or len(ids) != len(originals)
                or any(item["role"] != "flat" or not nl.NAME.fullmatch(item["filename"])
                       or item["filename"] != nl.filename(item["id"]) for item in originals)
                or sum(item.get("reason") == nl.FLAT_EXPOSURE for item in originals) * 2 <= len(originals)
                or ids.intersection(item["id"] for item in manifest["files"])
                or len({(item["dome_setup"], item["dome_label"], item["exposure"]) for item in flats}) != 1
                or not _replacement_label(flats[0]["dome_label"], manifest["layout"], manifest.get("band"))
                or not all(re.fullmatch("[a-f0-9]{64}", item[key]) for item in flats
                           for key in ("dome_setup", "flat_source_sha256", "flat_sha256"))):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("The verified NOIRLab flat selection changed. Reimport the sequence.") from None


def _staging_id(manifest, candidates):
    #bind staged frames to their setup
    recipe = [[item["id"], item["dome_setup"], item["dome_label"], item["exposure"]] for item in candidates]
    return hashlib.sha256(json.dumps(["dome", manifest["id"], recipe]).encode()).hexdigest()


def staging(root, manifest, candidates):
    from .lco_downloads import DownloadCache
    selection = _staging_id(manifest, candidates)
    for stage in ("downloading", "checksums"):
        prefix = ".noirlab-" + stage + "-"
        if any(path.name not in (prefix + selection, prefix + manifest["id"]) for path in root.glob(prefix + "*")):
            raise ValueError("The saved NOIRLab flat selection changed. Retry the import.")
    return DownloadCache(root, {"id": selection, "files": candidates}, provider="noirlab")


def _verify_directory(directory, files, cancelled):
    if (directory.is_symlink() or not directory.is_dir()
            or {path.name for path in directory.iterdir()} != set(files)):
        raise ValueError("The saved NOIRLab flat selection changed. Retry the import.")
    for name, digest in files.items():
        check_cancelled(cancelled)
        path = directory / name
        regular_file(path, "NOIRLab")
        with path.open("rb") as source:
            if path.stat().st_size > nl.MAX_FILE or file_sha256(source) != digest:
                raise ValueError("A saved NOIRLab flat changed. Retry the import.")


def activate(root, manifest, cancelled):
    """resume the two directory renames"""
    if "flat_replacement" not in manifest:
        return
    flats = [item for item in manifest["files"] if item["role"] == "flat"]
    alternate = root / (".noirlab-downloading-" + _staging_id(manifest, flats))
    current = root / (".noirlab-downloading-" + manifest["id"])
    pending, backup, active = alternate / "flats", alternate / "previous", current / "flats"
    if any(directory.is_symlink() for directory in (root, alternate, current, pending, backup, active)):
        raise ValueError("Invalid NOIRLab calibration directory.")
    if not pending.exists():
        return
    old = manifest["flat_replacement"]["original"]
    _verify_directory(pending, {item["filename"]: item["flat_sha256"] for item in manifest["files"]
                               if item["role"] == "flat"}, cancelled)
    if active.exists() == backup.exists():
        raise ValueError("The staged NOIRLab flat selection changed. Retry the import.")
    _verify_directory(active if active.exists() else backup,
                      {item["filename"]: item["sha256"] for item in old if "sha256" in item}, cancelled)
    check_cancelled(cancelled)
    if active.exists():
        active.rename(backup)
    pending.rename(active)


def pin(root, manifest, original, rejected, replacements, cancelled):
    """keep old flats in job staging"""
    from .input_retention import write
    if not _eligible(root, manifest) or json.loads((root / nl.MANIFEST).read_text()) != manifest:
        raise ValueError("The NOIRLab selection changed. Retry the import.")
    selection = _staging_id(manifest, replacements)
    alternate = root / (".noirlab-downloading-" + selection)
    checksums = root / (".noirlab-checksums-" + selection)
    if any(directory.is_symlink() for directory in (alternate, checksums, original.staging, original.checksums,
                                                   original.staging / "flats")):
        raise ValueError("Invalid NOIRLab calibration directory.")
    _verify_directory(alternate / "flats", {item["filename"]: item["flat_sha256"] for item in replacements}, cancelled)
    old = []
    failed = {item["id"]: item for item in rejected}
    for item in manifest["files"]:
        if item["role"] != "flat":
            continue
        check_cancelled(cancelled)
        saved = {k: v for k, v in item.items() if k != "url"}
        if item["id"] in failed:
            saved.update(failed[item["id"]])
        elif (original.staging / "flats" / item["filename"]).exists():
            verified = original.read_verified(item, nl.MAX_FILE)
            if not verified:
                raise ValueError("The staged NOIRLab flat selection changed. Retry the import.")
            data, digest = verified
            header, _ = nl._inspect_saved(data, item, manifest["layout"], None)
            saved.update(bytes=len(data), sha256=digest, source_sha256=header["NLSRCSHA"])
        old.append(saved)
    _verify_directory(original.staging / "flats", {item["filename"]: item["sha256"] for item in old if "sha256" in item}, cancelled)
    for item in replacements:
        name = checksum_name("flats/" + item["filename"]) + ".sha256"
        source, target = checksums / name, original.checksums / name
        for path in (source, target):
            regular_file(path, "NOIRLab")
            if path.exists() and (path.stat().st_size != 64 or path.read_bytes() != item["flat_sha256"].encode()):
                raise ValueError("A saved NOIRLab flat changed. Retry the import.")
        if not target.exists():
            #publish only complete checksum files
            target.hardlink_to(source)
    chosen = iter(replacements)
    updated = {**manifest, "flat_replacement": {"original": old, "reason": nl.FLAT_EXPOSURE},
               "files": [next(chosen) if item["role"] == "flat" else item for item in manifest["files"]]}
    nl.check_manifest(updated)
    check_cancelled(cancelled)
    write(root / nl.MANIFEST, updated)
