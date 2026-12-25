"""Run the pinned EXOTIC CLI with validated, bounded NASA catalog requests.

EXOTIC 4.3.1 parses TAP error documents as CSV without checking HTTP status or
columns. Patch that HTTP boundary in the child only, with NASA's own PS table
export as a fallback. Native LCO inputs expose the same masked float64 pixels
and midpoint headers as staged FITS, decoding one original at a time. Parameter
selection and fitting remain EXOTIC's.
"""
import sys

# The native CLI only supervises the shared engine. Delegate before importing
# Pandas, SciPy and EXOTIC's native dependency tree that this process never uses.
if __name__ == "__main__" and sys.platform != "emscripten":
    from exotic_reduction import reduce
    sys.exit(reduce())

from io import StringIO
from contextlib import contextmanager
from functools import wraps
import builtins
from datetime import datetime, timezone
import hashlib
import json
import math
import logging
import os
from pathlib import Path
import tempfile
import re
import runpy
import time
import traceback
from urllib.parse import quote

import pandas
import requests
import numpy as np

try:
    from .catalog_targets import resolve_planet_coordinates, planet_catalog_key, planet_host
    from .nasa_snapshot import MAX_AGE_SECONDS as SAVED_CATALOG_AGE, SAVED_URL, valid_table
    from .lco_inputs import native_lco_inputs
    from .exotic_centroids import NonFiniteReferenceStar, guarded_centroid, initial_target_measurement, target_measurement_available
    from .exotic_catalog_cache import cached_catalog_scrape
    from .exotic_alignment import accelerated_alignment
    from .exotic_photometry import parallel_photometry
    from .exotic_startup import startup_progress, report as report_startup
    from .exotic_wcs_grid import banded_wcs_grid, comparison_coordinates
    from .exotic_fitting import guarded_entry, guarded_fitting
    from .exotic_diagnostics import optional_diagnostics
    from .exotic_sampling import reproducible_sampling
    from .exotic_transit_cache import cached_transit_models
    from .quick_look import quick_look
    from .registration_preview import registration_preview
except ImportError:  # The production runner invokes this file as a child script.
    from catalog_targets import resolve_planet_coordinates, planet_catalog_key, planet_host
    from nasa_snapshot import MAX_AGE_SECONDS as SAVED_CATALOG_AGE, SAVED_URL, valid_table
    from lco_inputs import native_lco_inputs
    from exotic_centroids import NonFiniteReferenceStar, guarded_centroid, initial_target_measurement, target_measurement_available
    from exotic_catalog_cache import cached_catalog_scrape
    from exotic_alignment import accelerated_alignment
    from exotic_photometry import parallel_photometry
    from exotic_startup import startup_progress, report as report_startup
    from exotic_wcs_grid import banded_wcs_grid, comparison_coordinates
    from exotic_fitting import guarded_entry, guarded_fitting
    from exotic_diagnostics import optional_diagnostics
    from exotic_sampling import reproducible_sampling
    from exotic_transit_cache import cached_transit_models
    from quick_look import quick_look
    from registration_preview import registration_preview


CATALOG_ERROR_PREFIX = "NASA catalog lookup failed: "
EXOTIC_ERROR_PREFIX = "EXOTIC reduction failed: "
ARCHIVE = "https://exoplanetarchive.ipac.caltech.edu"
DOWNLOAD_LIMIT = 32 * 1024 * 1024


class _ReferenceStarAbort(BaseException):
    """Carry a fatal reference error past EXOTIC's catch-all centroid retry."""

    def __init__(self, error):
        self.error = error


class LostTarget(ValueError):
    """EXOTIC's own target fits show it measuring empty sky for most of the night."""


# A frame counts as lost when EXOTIC's fitted target peak is under this share of its peak in the starting frame:
# a transit or thin cloud dims the star by a few percent, an empty patch of sky leaves almost nothing.
LOST_PEAK = 0.1
# Judged once this many frames are done (or at the last frame of a shorter night), then after every frame.
LOST_AFTER = 60
LOST_SHARE = 0.75


def lost_target(found, total):
    """The stop message once the target is lost in most completed frames, else None. `found` holds one bool per
    completed frame, in order."""
    done = len(found)
    if done < min(LOST_AFTER, max(total - 1, 1)):
        return None
    lost = done - sum(found)
    if lost < LOST_SHARE * done:
        return None
    return (f"EXOTIC lost the target star in {lost} of {done} frames: it was measuring empty sky. "
            "The telescope drifted or the frames' sky coordinates are wrong, and EXOTIC's image alignment could not recover the star.")


class NasaCatalogError(RuntimeError):
    """No validated NASA response is available for this reduction."""


def archive_text(path, params):
    """Bound reads from the archive's public table export service."""
    with requests.get(ARCHIVE + path, params=params, timeout=(5, 25), stream=True) as response:
        response.raise_for_status()
        chunks = []
        size = 0
        for chunk in response.iter_content(chunk_size=65536):
            size += len(chunk)
            if size > DOWNLOAD_LIMIT:
                raise ValueError("NASA's table download exceeded the size limit.")
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8-sig")


class ArchiveDownload:
    """Read NASA's own PS export when its separate TAP service is unavailable.

    Only the pinned EXOTIC PS queries are supported. Apply their exact filters
    and publication-date order to the original numeric columns; never use the
    composite table or the viewer's formatted display values.
    """

    def __init__(self):
        self.workspace = None
        self.table_path = None
        self.table = None

    def query(self, query):
        match = re.fullmatch(
            r"tran_flag\s*=\s*1(?P<default>\s+and\s+default_flag\s*=\s*1)?"
            r"(?:\s+and\s+pl_name\s*=\s*'(?P<planet>(?:[^']|'')+)')?", query.get("where", ""))
        columns = [column.strip() for column in query.get("select", "").split(",")]
        if (query.get("from") != "ps" or query.get("format", "csv") != "csv"
                or query.get("order by") != "pl_pubdate desc" or not match
                or any(not re.fullmatch(r"[a-z][a-z0-9_]*", column) for column in columns)):
            raise ValueError("This query is not supported by NASA's table download.")
        needed = set(columns) | {"pl_name", "tran_flag", "default_flag", "pl_pubdate"}
        if self.table is None or not needed.issubset(self.table.columns):
            if self.workspace is None:
                page = archive_text("/cgi-bin/TblView/nph-tblView", {"app": "ExoTbls", "config": "PS"})
                workspace = re.search(r"new TblView\s*\(\s*'[^']+'\s*,\s*'([\w./-]{1,256})'", page)
                if not workspace or workspace[1].startswith("/") or ".." in workspace[1].split("/"):
                    raise ValueError("NASA's table download did not provide a workspace.")
                metadata = json.loads(archive_text("/cgi-bin/FileDownload/nph-download",
                                                 {"url": workspace[1] + "/PS_params.json"}))
                table_path = metadata["tblPaths"]["PS"]
                if not isinstance(table_path, str) or not table_path.endswith("/PS.tbl"):
                    raise ValueError("NASA's download did not identify the PS table.")
                self.workspace, self.table_path = workspace[1], table_path
            text = archive_text("/cgi-bin/IceTable/nph-iceTblDownload", {
                "workspace": self.workspace, "table": self.table_path, "format": "csv",
                "rows": "all", "columns": ",".join(sorted(needed)), "mission": "ExoplanetArchive"})
            table = pandas.read_csv(StringIO(text), comment="#")
            if (not needed.issubset(table.columns) or table.empty
                    or table.pl_name.isna().any()
                    or any(not isinstance(name, str) or not name.strip() for name in table.pl_name)
                    or not table.tran_flag.isin([0, 1]).all()
                    or not table.default_flag.isin([0, 1]).all()):
                raise ValueError("NASA's table download failed catalog validation.")
            self.table = table
            print("Using NASA's official Planetary Systems table download (PS; DOI 10.26133/NEA12).", flush=True)
        selected = self.table.loc[self.table.tran_flag == 1]
        if match["default"]:
            selected = selected.loc[selected.default_flag == 1]
        if match["planet"] is not None:
            selected = selected.loc[selected.pl_name == match["planet"].replace("''", "'")]
        # Oracle's DESC default is NULLS FIRST. Ties retain the source row order.
        return selected.sort_values("pl_pubdate", ascending=False, na_position="first", kind="stable")[columns].copy()


def download_query(client, query, dataframe, download=None):
    download = download or getattr(client, "_archive_download", None) or ArchiveDownload()
    table = download.query(query)
    if table.empty and re.search(r"\band\s+pl_name\s*=", query.get("where", "")):
        raise NasaCatalogError("NASA recognizes the selected identity but has no transiting-planet parameter row for this reduction.")
    if client is not None:
        client._archive_download = download
    return table if dataframe else table.to_csv(index=False)


_saved_catalog = []


def saved_catalog():
    """NASA's PS table as saved by Exoplanet World, used only while NASA is unavailable.

    The server host reads the worker's copy from disk; a browser reduction
    fetches the same file from its own site. Returns an ArchiveDownload whose
    table holds the saved rows, so EXOTIC's queries keep NASA's exact filters.
    """
    if _saved_catalog:
        return _saved_catalog[0]
    try:
        response = requests.get(SAVED_URL, timeout=(5, 60))
        response.raise_for_status()
        retrieved = float(response.headers["x-exoplanet-world-retrieved-at"])
        if (not math.isfinite(retrieved) or not 0 <= time.time() - retrieved <= SAVED_CATALOG_AGE
                or hashlib.sha256(response.content).hexdigest() != response.headers["x-exoplanet-world-sha256"]):
            return None
        table = pandas.read_csv(StringIO(response.content.decode("utf-8-sig")))
        if not valid_table(table):
            return None
    except (requests.RequestException, KeyError, ValueError, UnicodeError,
            pandas.errors.ParserError, pandas.errors.EmptyDataError):
        return None
    download = ArchiveDownload()
    download.table, download.retrieved_at = table, retrieved
    date = datetime.fromtimestamp(retrieved, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"NASA is unavailable. Using NASA's Planetary Systems table (PS; DOI 10.26133/NEA12) as saved by Exoplanet World on {date}.", flush=True)
    _saved_catalog.append(download)
    return download


def saved_catalog_identity(name):
    """A unique exact NASA planet name from the saved table, without aliases."""
    download = saved_catalog()
    if download is None:
        return None
    key = planet_catalog_key(name)
    rows = download.table.loc[[planet_catalog_key(value) == key for value in download.table.pl_name], ["pl_name", "hostname"]]
    names = set(rows.pl_name)
    if len(names) != 1:
        return None
    hosts = {host for host in rows.hostname if isinstance(host, str) and host.strip()}
    planet = names.pop()
    return {"planet_name": planet, **({"host_name": hosts.pop()} if len(hosts) == 1 else {})}


def saved_planet_identity(name):
    """Reuse this job's verified NASA name, never its scientific parameters."""
    root = os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))
    if not root:
        return None
    path = Path(root) / "planet-identity.json"
    try:
        if path.is_symlink() or path.stat().st_size > 64 * 1024:
            return None
        saved = json.loads(path.read_text())
        if (not isinstance(saved, dict) or saved.get("version") != 1
                or saved.get("source") != "NASA Exoplanet Archive"
                or not isinstance(saved.get("requested_name"), str)
                or not isinstance(saved.get("planet_name"), str) or not planet_host(saved["planet_name"])):
            return None
        key = planet_catalog_key(name)
        if key not in {planet_catalog_key(saved["requested_name"]), planet_catalog_key(saved["planet_name"])}:
            return None
        return saved
    except (OSError, ValueError, TypeError):
        return None


def catalog_query(self, base_url, query, dataframe=True):
    if getattr(self, "planet", None) and re.search(r"\band\s+pl_name\s*=", query.get("where", "")):
        original = self.planet
        if getattr(self, "_verified_catalog_name", None) != original:
            try:
                identity = saved_planet_identity(original) or resolve_planet_coordinates(original)
            except (OSError, ValueError, TypeError, KeyError) as error:
                # Only an unreachable NASA falls back; a conflicting answer never does.
                identity = saved_catalog_identity(original) if isinstance(error, (OSError, json.JSONDecodeError)) else None
                if not identity:
                    raise NasaCatalogError("The selected planet's catalog identity could not be verified. Retry the lookup before reducing.") from error
            if not identity:
                raise NasaCatalogError("No unique catalog planet matches the selected name. Confirm its full designation.")
            if root := os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT")):
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", dir=root, suffix=".tmp", delete=False) as file:
                        temporary = Path(file.name)
                        json.dump({"version": 1, "requested_name": original, "planet_name": identity["planet_name"],
                                   "host_name": identity.get("host_name"), "source": "NASA Exoplanet Archive"}, file)
                    temporary.replace(Path(root) / "planet-identity.json")
                except OSError:
                    pass  # A cache-write failure cannot change the verified scientific query.
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            self.planet = identity["planet_name"]
            self._verified_catalog_name = self.planet
        escaped = self.planet.replace("'", "''")
        query = {**query, "where": re.sub(r"\band\s+pl_name\s*=.*$", lambda _: f"and pl_name = '{escaped}'", query["where"])}
    if getattr(self, "_archive_download", None) is not None:
        try:
            return download_query(self, query, dataframe)
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            raise NasaCatalogError("NASA's catalog services are temporarily unavailable. Retry this observation later.") from error
    adql = " ".join(f"{key} {value}" for key, value in query.items() if key != "format").strip()
    url = f"{base_url}{quote(adql)}&format={query.get('format', 'csv')}"
    required = {column.strip() for column in query["select"].split(",")}
    delays = (2, 5)
    reason = "NASA returned an invalid catalog response."
    for attempt in range(3):
        retryable = True
        try:
            response = requests.get(url, timeout=(5, 25))
        except requests.Timeout:
            reason = "NASA's catalog request timed out."
        except requests.RequestException:
            reason = "Could not connect to NASA's catalog service."
        else:
            text = response.text
            # TAP currently reports an internal Oracle outage as HTTP 400.
            # Retry that specific service failure, rather than every bad query.
            if "failed to connect to cx_oracle" in text.lower():
                reason = "NASA's catalog database is temporarily unavailable."
            elif not response.ok:
                reason = f"NASA's catalog service returned HTTP {response.status_code}."
                retryable = response.status_code in {408, 429} or response.status_code >= 500
            else:
                try:
                    table = pandas.read_csv(StringIO(text))
                except (pandas.errors.ParserError, pandas.errors.EmptyDataError, UnicodeError):
                    reason = "NASA returned an unreadable catalog table."
                else:
                    if not required.issubset(table.columns):
                        reason = "NASA returned a catalog table without the requested columns."
                    elif "pl_name" in required and (table.pl_name.isna().any()
                            or any(not isinstance(name, str) or not name.strip() for name in table.pl_name)):
                        reason = "NASA returned invalid planet names."
                    else:
                        if table.empty and re.search(r"\band\s+pl_name\s*=", query.get("where", "")):
                            raise NasaCatalogError("NASA recognizes the selected identity but has no transiting-planet parameter row for this reduction.")
                        return table if dataframe else text
        if not retryable:
            raise NasaCatalogError(reason + " Retry this observation when the catalog is available.")
        if attempt == 2:
            break
        print(f"{reason} Retrying NASA catalog request ({attempt + 2}/3)…", flush=True)
        time.sleep(delays[attempt])
    print(reason + " Trying NASA's official Planetary Systems table download…", flush=True)
    try:
        return download_query(self, query, dataframe)
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        saved = saved_catalog()
        if saved is None:
            raise NasaCatalogError(reason + " NASA's table download is also unavailable. Retry this observation later.") from error
    return download_query(self, query, dataframe, saved)


def run_exotic():
    # Load the pinned CLI's functions, then call its normal entry point. Its
    # standalone logger otherwise opens the same file as captured stdout and
    # overwrites parts of tracebacks with independent file offsets.
    report_startup(20, "Loading EXOTIC libraries and reference data")
    namespace = runpy.run_module("exotic.exotic", run_name="exotic.exotic")
    report_startup(23, "Loading planet parameters")
    entry = guarded_entry(namespace["main"])
    globals_ = entry.__globals__
    original = globals_["fit_centroid"]
    guarded = guarded_centroid(original, globals_["mesh_box"], globals_["plateStatus"])
    initialization = {"skipped_leading_targets": [], "omitted_comparisons": [], "wcs_target_disagreements": []}
    target_validity = {}
    # The photometry loop's last target fit in each frame, as found or lost; EXOTIC may refit a frame after alignment.
    target_found = {}
    starting_peak = []

    @wraps(original)
    def fit_centroid(data, pos, starIndex, *args, **kwargs):
        frame = sys._getframe(1)
        # The parallel adapter adds one wrapper. Locate the pinned main frame
        # without depending on a wrapper count or source line numbers.
        while frame is not None and frame.f_code is not entry.__code__:
            frame = frame.f_back
        local = frame.f_locals if frame is not None else {}
        initializing = starIndex == 0 and "ifile" in local and "psf_data" not in local
        if initializing:
            current = len(initialization["skipped_leading_targets"]) + 1
            report_startup(29, f"Checking target frame {current} of {len(local['inputfiles'])}")
        try:
            parameters = initial_target_measurement(guarded, data, pos, *args, **kwargs) if initializing else guarded(data, pos, starIndex, *args, **kwargs)
        except (ValueError, RuntimeError, FloatingPointError) as error:
            if isinstance(error, NonFiniteReferenceStar):
                raise _ReferenceStarAbort(error) from None
            raise
        if starIndex == 0 and frame is not None:
            filename = str(globals_["plateStatus"].filename)
            target_validity[filename] = target_measurement_available(parameters)
            if not initializing and "psf_data" in local and starting_peak:
                if filename not in target_found:
                    # A new frame: judge the frames already finished.
                    # EXOTIC sorts its input names into a NumPy array, which has no truth value.
                    files = local.get("inputfiles")
                    stop = lost_target(list(target_found.values()), 0 if files is None else len(files))
                    if stop:
                        raise _ReferenceStarAbort(LostTarget(stop))
                peak = float(parameters[2]) if target_validity[filename] else float("nan")
                target_found[filename] = bool(np.isfinite(peak) and peak >= LOST_PEAK * starting_peak[0])
        info = local.get("exotic_infoDict")
        if guarded.masked_fits and isinstance(info, dict):
            note = "Masked PSF fitting uses finite wing samples only; masked cores are rejected."
            if note not in (info.get("notes") or ""):
                info["notes"] = (info.get("notes") or "") + " " + note
        if initializing:
            filename = str(globals_["plateStatus"].filename)
            if not target_measurement_available(parameters):
                initialization["skipped_leading_targets"].append(Path(filename).name)
                if filename == str(local["inputfiles"][-1]):
                    raise _ReferenceStarAbort(NonFiniteReferenceStar(
                        "No usable target measurement was found in any retained frame. "
                        "The selected target cores are masked or cannot be fitted; review the target and data quality."))
            else:
                initialization["reference_frame"] = Path(filename).name
                starting_peak[:] = [abs(float(parameters[2]))]
                if isinstance(info, dict):
                    retained = []
                    for index, pixel in enumerate(info["comp_stars"]):
                        try:
                            candidate = guarded(data, pixel, index + 1)
                            usable = np.isfinite(candidate[0])
                        except (ValueError, RuntimeError, FloatingPointError):
                            usable = False
                        if usable:
                            retained.append(pixel)
                        else:
                            initialization["omitted_comparisons"].append({"label": f"C{index+1}", "pixel": [float(value) for value in pixel]})
                    if not retained:
                        raise _ReferenceStarAbort(NonFiniteReferenceStar(
                            "No selected comparison star has a usable core in the starting frame. "
                            "Choose other comparisons or exclude that frame."))
                    info["comp_stars"] = retained
                    if initialization["omitted_comparisons"]:
                        print(f"Omitted {len(initialization['omitted_comparisons'])} comparison candidates with unusable starting cores.", flush=True)
        return parameters

    globals_["fit_centroid"] = fit_centroid
    original_prompt = globals_.get("prompt_user_for_coordinates")
    if callable(original_prompt):
        @wraps(original_prompt)
        def keep_reviewed_target(input_x, input_y, calculated_x, calculated_y):
            # EXOTIC's CLI asks whether to replace these pixels when a FITS
            # header WCS disagrees. The observer already reviewed this target
            # in our star-selection UI; an unattended run must keep that choice.
            selected = [float(input_x), float(input_y)]
            predicted = [float(calculated_x), float(calculated_y)]
            initialization["wcs_target_disagreements"].append({"selected_pixel": selected, "header_wcs_pixel": predicted})
            print(f"FITS-header WCS predicts target pixel {predicted}; keeping reviewed target pixel {selected}.", flush=True)
            return input_x, input_y

        globals_["prompt_user_for_coordinates"] = keep_reviewed_target
    log = globals_["log"]
    previous = log.level, log.propagate
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    log.propagate = False
    try:
        with startup_progress(globals_), banded_wcs_grid(globals_), comparison_coordinates(globals_), accelerated_alignment(globals_), parallel_photometry(globals_, entry), guarded_fitting(globals_), cached_transit_models(), optional_diagnostics(globals_), quick_look(globals_, entry), registration_preview(globals_, entry):
            try:
                entry()
            except _ReferenceStarAbort as stopped:
                raise stopped.error from None
    finally:
        if (root := os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))) and (target_validity or initialization["wcs_target_disagreements"]):
            try:
                path = Path(root) / "photometry-review.json"
                temporary = path.with_suffix(".json.tmp")
                temporary.write_text(json.dumps({"version": 1, **initialization, "masked_gaussian_fits": guarded.masked_fits,
                    "unavailable_target_frames": [Path(name).name for name, valid in target_validity.items() if not valid],
                    "policy": "native finite fits; finite-only Gaussian fitting for masked wings; intact 5x5 core required"}))
                temporary.replace(path)
            except OSError:
                log.warning("Could not save the masked-photometry audit summary.")
        globals_["fit_centroid"] = original
        if callable(original_prompt):
            globals_["prompt_user_for_coordinates"] = original_prompt
        log.removeHandler(handler)
        handler.close()
        log.setLevel(previous[0])
        log.propagate = previous[1]


@contextmanager
def captured_logging():
    # exotic.inputs calls basicConfig(filename='exotic.log') at import time.
    # Install a stream handler first so that call cannot open a competing writer.
    root = logging.getLogger()
    previous = list(root.handlers), root.level
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    root.handlers = [handler]
    root.setLevel(logging.WARNING)
    try:
        yield
    finally:
        root.handlers = previous[0]
        root.setLevel(previous[1])
        handler.close()


def main():
    with captured_logging():
        return reduction_main()


def reduction_main():
    from exotic.api.nea import NASAExoplanetArchive

    NASAExoplanetArchive._tap_query = catalog_query
    NASAExoplanetArchive._new_scrape = cached_catalog_scrape(
        NASAExoplanetArchive._new_scrape, NasaCatalogError, saved_planet_identity)
    try:
        job_root = os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))
        with reproducible_sampling(job_root, portable=True), native_lco_inputs(job_root), noninteractive_input():
            try:
                from .mid_transit_choice import apply as apply_mid_transit
            except ImportError:
                from mid_transit_choice import apply as apply_mid_transit
            apply_mid_transit(sys.argv)
            run_exotic()
    except NasaCatalogError as error:
        print(CATALOG_ERROR_PREFIX + str(error), flush=True)
        return 1
    except Exception as error:
        traceback.print_exc()
        print(EXOTIC_ERROR_PREFIX + f"{type(error).__name__}: {error}", flush=True)
        return 1
    return 0


@contextmanager
def noninteractive_input():
    original = builtins.input
    def unavailable(prompt=""):
        raise ValueError("EXOTIC needs additional observation metadata: " + str(prompt).strip())
    builtins.input = unavailable
    try:
        yield
    finally:
        builtins.input = original


if __name__ == "__main__":
    sys.exit(main())
