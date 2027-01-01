from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID
from weakref import WeakKeyDictionary

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError

from .automation import ProgressReporter, SubmissionError, goto_aavso, invalid_field_labels, report_progress, require_aavso_navigation, validation_reason
from .models import SubmissionStatus
from .portal_queue import portal_idle
from .timing import stage

SETTINGS = "https://apps.aavso.org/v2/accounts/settings/"
SPEC_SOURCE = "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/"
#hints only read live inventory
_last_matches: WeakKeyDictionary[Page, dict[tuple, tuple[str, bool]]] = WeakKeyDictionary()


def match_key(setup: dict, site_id: str | None = None) -> tuple:
    if site_id is None:
        return ("sites", normalized(setup["site_name"]), setup["latitude"], setup["longitude"], setup["altitude"])
    return ("equipment", site_id, normalized(setup["equipment_name"]), setup.get("aperture"),
            setup.get("focal_length"), setup.get("filters"))


def remember_match(page: Page, key: tuple, entry_id: str) -> None:
    hints = _last_matches.setdefault(page, {})
    if len(hints) >= 64 and key not in hints:
        del hints[next(iter(hints))]
    #reuse only visited detail routes
    hints[key] = (entry_id, page.url == f"{SETTINGS}{key[0]}/{entry_id}/")


def saved_matches(page: Page) -> dict[str, list]:
    """hints kept between sign ins"""
    return {json.dumps(key): [entry_id, direct] for key, (entry_id, direct) in _last_matches.get(page, {}).items()}


def restore_matches(page: Page, saved: dict) -> None:
    """offer hints from earlier sign in"""
    hints = _last_matches.setdefault(page, {})
    for text, value in saved.items():
        try:
            key = tuple(json.loads(text))
            entry_id, direct = value
        except (TypeError, ValueError):
            continue
        if (len(hints) < 64 and key and key[0] in {"sites", "equipment"} and isinstance(entry_id, str)
                and re.fullmatch(r"[1-9][0-9]*", entry_id) and all(part is None or isinstance(part, str) for part in key)):
            hints.setdefault(key, (entry_id, direct is True))


@dataclass(frozen=True)
class SetupField:
    key: str
    aliases: tuple[str, ...]
    value: str
    required: bool = False


def normalized(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def setup_for_job(work_root: Path, job_id: UUID) -> dict:
    root = work_root / str(job_id)
    metadata_path = root / "observing-setup.json"
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    else:
        #old jobs predate metadata export
        initialization = root / "inits.json"
        if not initialization.exists():
            raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "Inspect this ZIP again to read its observing setup.")
        info = json.loads(initialization.read_text(encoding="utf-8")).get("user_info", {})
        secondary = str(info.get("Secondary Observer Codes (blank if none)", ""))
        metadata = {
            "instrument": "micro" if "MOBS" in secondary else None,
            "latitude": info.get("Obs. Latitude"),
            "longitude": info.get("Obs. Longitude"),
            "elevation": info.get("Obs. Elevation (meters)"),
            "filter": info.get("Filter Name (aavso.org/filters)", "CV"),
            "telescope": "MicroObservatory" if "MOBS" in secondary else "",
        }
    instrument = metadata.get("instrument")
    if instrument not in {"micro", "table", "lco", "liverpool", "eso", "noirlab"}:
        raise SubmissionError(
            SubmissionStatus.SETUP_MISMATCH,
            "This ZIP uses an unrecognized instrument. Review its hardware specifications in AAVSO account settings.",
        )
    for key, low, high in (("latitude", -90, 90), ("longitude", -180, 180), ("elevation", -500, 10000)):
        try:
            value = float(metadata.get(key))
        except (ValueError, TypeError):
            value = float("nan")
        if not math.isfinite(value) or not low <= value <= high:
            raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                f"The observation has no valid {key}. Confirm observation settings before submitting; no AAVSO site was created.")
    if instrument == "liverpool":
        from .liverpool_setup import setup_from_metadata
        return setup_from_metadata(metadata)
    if instrument == "lco":
        from .lco_setup import setup_from_metadata
        return setup_from_metadata(metadata)
    if instrument == "eso":
        from .eso_setup import setup_from_metadata
        return setup_from_metadata(metadata)
    if instrument == "noirlab":
        from .noirlab_setup import setup_from_metadata
        return setup_from_metadata(metadata)
    micro = instrument == "micro"
    telescope = str(metadata.get("telescope") or ("MicroObservatory" if micro else "Luke"))
    name = "MicroObservatory" if micro else "Table Mountain Facility"
    equipment_name = f"MicroObservatory ({telescope})" if micro and telescope != "MicroObservatory" else telescope
    return {
        "site_name": name,
        "equipment_name": equipment_name,
        "latitude": str(metadata["latitude"]),
        "longitude": str(metadata["longitude"]),
        "altitude": str(metadata["elevation"]),
        "telescope": "MicroObservatory 6-inch Maksutov" if micro else "0.4 m Luke telescope",
        "aperture": "152" if micro else "400",
        "focal_length": "560" if micro else "1219",
        "camera": "KAF-1402ME" if micro else "FLI Camera",
        "gain": "53.6" if micro else "",
        "readout_noise": "15" if micro else "",
        "dark_current": "15" if micro else "",
        "linearity": "4095" if micro else "",
        "width": str(metadata.get("width") or (650 if micro else 1365)),
        "height": str(metadata.get("height") or (500 if micro else 1365)),
        "pixel_width": "13.8" if micro else "27",
        "pixel_height": "13.8" if micro else "27",
        "filters": str(metadata.get("filter") or "CV") if micro else "R,V,I,C,B,U",
        "instrument": instrument,
        "source": SPEC_SOURCE,
    }


def site_fields(setup: dict) -> list[SetupField]:
    return [
        SetupField("name", ("site name", "my site name", "name"), setup["site_name"], True),
        SetupField("latitude", ("latitude", "lat"), setup["latitude"], True),
        SetupField("longitude", ("longitude", "lon", "long"), setup["longitude"], True),
        #number input takes whole metres
        SetupField("altitude", ("altitude", "elevation", "alt"), str(round(float(setup["altitude"]))), True),
    ]


#server errors on long equipment comments
COMMENTS_LIMIT = 509


def described(setup: dict, name: str, details: str | None) -> str:
    text = (f"{setup.get('program', 'NASA Exoplanet Watch')}; {name}; "
            f"detector {setup['width']} x {setup['height']} pixels; "
            f"{setup['pixel_width']} x {setup['pixel_height']} microns; filters {setup['filters']}.")
    return f"{text} {details}" if details else text


def equipment_description(setup: dict) -> str:
    #keep accepted descriptions unchanged
    description = described(setup, setup["equipment_name"], setup.get("extra_comments"))
    if len(description) <= COMMENTS_LIMIT or not setup.get("compact_comments"):
        return description[:COMMENTS_LIMIT]
    description = described(setup, setup.get("full_name") or setup["equipment_name"], setup["compact_comments"])
    if len(description) > COMMENTS_LIMIT:
        description = description.rsplit(" Specifications: ", 1)[0]
    return description[:COMMENTS_LIMIT]


def previous_equipment_description(setup: dict) -> str | None:
    """old over long description if any"""
    previous = described(setup, setup["equipment_name"], setup.get("extra_comments"))
    return previous if len(previous) > COMMENTS_LIMIT else None


def equipment_fields(setup: dict, site_id: str) -> list[SetupField]:
    description = equipment_description(setup)
    fields = [
        SetupField("name", ("equipment name", "my equipment name", "name"), setup["equipment_name"], True),
        #v2 registers equipment apart from sites
        SetupField("site", ("site", "site id", "observing site"), site_id),
        SetupField("observing_type", ("observing type", "observation type"), "Exoplanet|CCD", True),
        SetupField("telescope", ("telescope model", "telescope details model", "telescope binoculars", "telescope"), setup["telescope"], True),
        SetupField("aperture", ("aperture",), setup["aperture"], True),
        SetupField("focal_length", ("focal length", "focallength"), setup["focal_length"], True),
        SetupField("camera_type", ("camera type", "detector type"), "CCD"),
        SetupField("camera", ("detector model", "detector details model", "camera model", "camera", "detector"), setup["camera"], True),
        SetupField("gain", ("gain",), setup["gain"]),
        SetupField("readout_noise", ("readout noise", "read noise"), setup["readout_noise"]),
        SetupField("dark_current", ("dark current",), setup["dark_current"]),
        SetupField("linearity", ("linearity threshold", "linearity", "linear threshold"), setup["linearity"]),
        SetupField("width", ("ccd detector pixel count width", "pixel count width", "detector width", "pixel width count", "pixels x", "naxis1"), setup["width"]),
        SetupField("height", ("ccd detector pixel count height", "pixel count height", "detector height", "pixel height count", "pixels y", "naxis2"), setup["height"]),
        SetupField("pixel_width", ("ccd detector pixel width", "detector pixel width", "pixel size x"), setup["pixel_width"]),
        SetupField("pixel_height", ("ccd detector pixel height", "detector pixel height", "pixel size y"), setup["pixel_height"]),
        SetupField("filters", ("filters", "filter list", "filter"), setup["filters"]),
        SetupField("comments", ("comments", "notes", "description"), description, True),
    ]
    return [field for field in fields if field.value]


async def read_form_fields(page: Page) -> list[dict]:
    return await page.locator("input:not([type=hidden]), select, textarea").evaluate_all("""controls => controls.filter(el =>
      el.getClientRects().length && !el.disabled && getComputedStyle(el).visibility === 'visible').map((el, index) => {
      const label = Array.from(el.labels || []).map(x => x.textContent.trim()).join(' ');
      const headings = Array.from(document.querySelectorAll('legend,h2,h3,h4,h5'));
      const prior = headings.filter(h => h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).at(-1);
      return { id: el.id, name: el.name, label, section: prior?.textContent.trim() || '', tag: el.tagName.toLowerCase(), type: el.type, value: el.value,
        thousandths: el.type === 'number' && Number(el.step) === 0.001,
        options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => ({value:o.value,label:o.textContent.trim()})) : [] };
    })""")


def match_field(fields: list[dict], spec: SetupField, used: set[str]) -> dict | None:
    scored = []
    for field in fields:
        identity = field.get("id") or field.get("name")
        if not identity or identity in used or field.get("type") in {"submit", "button", "checkbox", "radio", "file"}:
            continue
        names = [normalized(str(field.get(key, ""))) for key in ("label", "name", "id")]
        names += [normalized(f"{field.get('section', '')} {field.get('label', '')}")]
        names = [re.sub(r"^(?:id )", "", name) for name in names]
        score = 0
        for alias in spec.aliases:
            for name in names:
                if name == alias:
                    score = max(score, 100 + len(alias))
                elif len(alias) > 3 and re.search(rf"\b{re.escape(alias)}\b", name):
                    score = max(score, 50 + len(alias))
        if score:
            scored.append((score, field))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored or len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def form_option(field: dict, spec: SetupField) -> dict | None:
    options = field.get("options", [])
    for wanted in spec.value.split("|"):
        exact = next((option for option in options if option["value"] == wanted), None)
        if exact:
            return exact
        exact = [option for option in options if normalized(option["label"]) == normalized(wanted)]
        if len(exact) == 1:
            return exact[0]
        partial = [option for option in options if re.search(rf"\b{re.escape(normalized(wanted))}\b", normalized(option["label"]))]
        if len(partial) == 1:
            return partial[0]
    return None


async def fill_form(page: Page, specs: list[SetupField], on_field: Callable[[str, int], None] | None = None) -> dict[str, str]:
    fields = await read_form_fields(page)
    used: set[str] = set()
    applied: dict[str, str] = {}
    for spec in specs:
        #observing type can hide filters
        if spec.key == "filters":
            fields = await read_form_fields(page)
        field = match_field(fields, spec, used)
        if not field:
            if spec.required:
                raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, f"AAVSO's {spec.key.replace('_', ' ')} field could not be identified. Review it in AAVSO account settings.")
            continue
        identity = field.get("id") or field["name"]
        locator = page.locator(f'[id="{field["id"]}"]') if field.get("id") else page.locator(f'[name="{field["name"]}"]')
        if on_field:
            on_field(spec.key.replace("_", " "), len(applied))
        if field["tag"] == "select":
            option = form_option(field, spec)
            if not option:
                if spec.required:
                    raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, f"AAVSO does not offer the expected {spec.key.replace('_', ' ')} option.")
                continue
            await locator.select_option(option["value"])
        else:
            value = spec.value
            if spec.key in {"gain", "readout_noise"} and value and field.get("thousandths"):
                #round only the portal input
                measurement = Decimal(value)
                rounded = measurement.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                if measurement != rounded:
                    value = str(rounded)
            await locator.fill(value)
        used.add(identity)
        applied[spec.key] = identity
    return applied


SIGN_IN_SETTLE_MS = 12_000
SETTINGS_READ_MS = 60_000
SAVED_ENTRY_DELAYS = (0, 0.5, 1.5, 4, 8, 16, 30)


class UnverifiedSave(SubmissionError):
    """avoid replaying an ambiguous save"""


def _signing_in(url: str) -> bool:
    path = urlparse(url).path
    return "/accounts/auth0/" in path or "/login" in path


async def open_settings(page: Page, kind: str) -> None:
    await goto_aavso(page, f"{SETTINGS}{kind}/", wait_until="domcontentloaded", timeout=SETTINGS_READ_MS)
    if _signing_in(page.url):
        #give sign in redirect time
        try:
            await page.wait_for_url(lambda url: not _signing_in(url), timeout=SIGN_IN_SETTLE_MS, wait_until="domcontentloaded")
        except PlaywrightError:
            pass
    await require_aavso_navigation(page)
    location = urlparse(page.url)
    if location.hostname != "apps.aavso.org" or "/accounts/auth0/" in location.path or "/login" in location.path:
        raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Your AAVSO session expired. Sign in again.")
    if location.path.rstrip("/") != f"/v2/accounts/settings/{kind}":
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO did not open the expected account settings page. Review your site and equipment in AAVSO.")


def entry_selector(page: Page, kind: str):
    label = "Select Site" if kind == "sites" else "Select Equipment"
    return page.get_by_label(label, exact=True)


Inventory = list[tuple[str, str, str]]


async def existing_entries(page: Page, kind: str) -> Inventory:
    selector = entry_selector(page, kind)
    await selector.wait_for(state="visible", timeout=SETTINGS_READ_MS)
    options = await selector.locator("option").evaluate_all(
        "els => els.filter(el => !el.disabled).map(el => ({value:el.value,text:el.textContent.trim()}))"
    )
    entries = []
    for item in options:
        value = item["value"]
        if not value or item["text"].startswith("-- New "):
            continue
        entry_id = saved_entry_id(value, kind)
        if entry_id is None:
            raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                "AAVSO's saved setup selector uses an unrecognized format. Saved entries could not be verified; no results were submitted.")
        #keep numeric id and navigation path
        entries.append((entry_id, item["text"], value))
    return entries


def saved_entry_id(value: str, kind: str) -> str | None:
    if re.fullmatch(r"[1-9][0-9]*", value):
        return value
    location = urlparse(value)
    if (location.scheme not in {"", "https"} or location.netloc not in {"", "apps.aavso.org"}
            or location.query or location.fragment):
        return None
    match = re.fullmatch(rf"/v2/accounts/settings/{re.escape(kind)}/([1-9][0-9]*)/?", location.path)
    return match.group(1) if match else None


async def select_entry(page: Page, kind: str, entry_id: str, option_value: str | None = None) -> None:
    value = option_value or entry_id
    await settle_form_change(page, lambda: entry_selector(page, kind).select_option(value), kind, value)


async def open_inventory(page: Page, key: tuple) -> str | None:
    """v2 detail has inventory and selected record"""
    kind = key[0]
    entry_id, direct = _last_matches.get(page, {}).get(key, (None, False))
    if direct:
        url = f"{SETTINGS}{kind}/{entry_id}/"
        option = urlparse(url).path

        class StaleSelection(Exception):
            pass

        async def load():
            response = await goto_aavso(page, url, wait_until="domcontentloaded")
            await require_aavso_navigation(page)
            selector = entry_selector(page, kind)
            if (not response or not response.ok or page.url != url or await selector.count() != 1
                    or await selector.input_value() != option):
                raise StaleSelection

        try:
            await settle_form_change(page, load, kind, option)
            return entry_id
        except (StaleSelection, PlaywrightTimeoutError):
            _last_matches[page].pop(key, None)
    await open_settings(page, kind)
    return None


async def settle_form_change(page: Page, action, kind: str | None = None, entry_id: str | None = None) -> None:
    """wait for change and save requests"""
    pending = set()
    failures = []
    def started(request):
        if (request.resource_type in {"document", "xhr", "fetch"}
                and request.frame == page.main_frame and urlparse(request.url).hostname == "apps.aavso.org"):
            pending.add(request)
    def finished(request):
        pending.discard(request)
    def failed(request):
        if request in pending:
            failures.append(True)
        finished(request)
    def response_received(response):
        if response.request in pending and response.status >= 400:
            failures.append(True)
    handlers = {"request": started, "requestfinished": finished, "requestfailed": failed, "response": response_received}
    for event, handler in handlers.items():
        page.on(event, handler)
    try:
        await action()
        await page.wait_for_load_state("domcontentloaded")
        from .verification import verify_if_needed
        if await verify_if_needed(page):
            failures.clear()
        deadline = time.monotonic() + 10
        last = None
        stable_since = time.monotonic()
        while time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            await require_aavso_navigation(page)
            if await verify_if_needed(page):
                failures.clear()
                deadline = time.monotonic() + 10
                last = None
                stable_since = time.monotonic()
            if failures:
                raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                    "AAVSO could not load or save the observing setup. Try again; saved entries will be checked before creating another.")
            if pending:
                #url selector replaces the document
                stable_since = time.monotonic()
                last = None
                continue
            try:
                fields = await read_form_fields(page)
                values = [(field.get("id"), field.get("name"), field.get("value")) for field in fields]
                selected = kind is None or await entry_selector(page, kind).input_value() == entry_id
            except PlaywrightError as exc:
                if "Execution context was destroyed" not in str(exc):
                    raise
                #navigation can start before evaluate
                stable_since = time.monotonic()
                last = None
                continue
            if not selected or not fields or values != last:
                stable_since = time.monotonic()
                last = values
            elif time.monotonic() - stable_since >= 0.5:
                return
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
            "AAVSO's observing setup did not finish loading. Try again; saved entries will be reused.")
    finally:
        for event, handler in handlers.items():
            page.remove_listener(event, handler)


async def open_create(page: Page, kind: str) -> None:
    if kind not in {"sites", "equipment"}:
        raise ValueError("Unknown AAVSO settings section")
    selector = entry_selector(page, kind)
    #empty inventory leaves new entry form
    base = f"{SETTINGS}{kind}/"
    if page.url != base or await selector.input_value() != urlparse(base).path:
        await open_settings(page, kind)
    await selector.wait_for(state="visible")
    label = "-- New Site --" if kind == "sites" else "-- New Equipment --"
    #explicitly select new entry option
    await settle_form_change(page, lambda: selector.select_option(label=label))
    save_label = "Save Site" if kind == "sites" else "Save Equipment"
    await page.get_by_role("button", name=save_label, exact=True).wait_for(state="visible")


async def save_form(page: Page) -> None:
    button = page.get_by_role("button", name=re.compile(r"^(?:save(?: changes| site| equipment)?|create(?: site| equipment)?|add(?: site| equipment)?)$", re.I)).filter(visible=True)
    if await button.count() != 1:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO's Save control could not be identified.")
    await settle_form_change(page, button.click)
    errors = page.locator(".errorlist, .invalid-feedback, .alert-danger").filter(visible=True)
    error_text = " ".join(await errors.all_inner_texts()).strip()
    invalid = await page.locator("input:invalid,select:invalid,textarea:invalid").filter(visible=True).count()
    if error_text or invalid:
        reason = validation_reason([error_text]) if error_text else "Check " + await invalid_field_labels(page.locator("input:invalid,select:invalid,textarea:invalid").filter(visible=True))
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, f"AAVSO setup could not be saved: {reason}")


def numeric_match(value: str, expected: str, tolerance: float) -> bool:
    try:
        return abs(float(value) - float(expected)) <= tolerance
    except (ValueError, TypeError):
        return False


async def matching_site(page: Page, setup: dict, progress: ProgressReporter | None = None, *,
                        selected: str | None = None, entries: Inventory | None = None) -> str | None:
    candidates = await existing_entries(page, "sites") if entries is None else entries
    #label is only a search hint
    expected_name = normalized(setup["site_name"])
    key = match_key(setup)
    preferred, _ = _last_matches.get(page, {}).get(key, (None, False))
    candidates.sort(key=lambda entry: (entry[0] != preferred, normalized(entry[1]) != expected_name))
    for index, (entry_id, name, option_value) in enumerate(candidates):
        report_progress(progress, 26 + 8 * index // len(candidates),
                        f"Checking coordinates and elevation for {name} · site {index + 1} of {len(candidates)}")
        if index or entry_id != selected:
            await select_entry(page, "sites", entry_id, option_value)
        fields = await read_form_fields(page)
        lat = match_field(fields, site_fields(setup)[1], set())
        lon = match_field(fields, site_fields(setup)[2], set())
        alt = match_field(fields, site_fields(setup)[3], set())
        if not all((lat, lon, alt)):
            raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                "AAVSO site location could not be read. Review account settings. No results were submitted.")
        if numeric_match(lat["value"], setup["latitude"], 0.0001) and numeric_match(lon["value"], setup["longitude"], 0.0001) and numeric_match(alt["value"], setup["altitude"], 1):
            remember_match(page, key, entry_id)
            return entry_id
    return None


async def matching_equipment(page: Page, setup: dict, site_id: str,
                             outdated: list[tuple[str, str]] | None = None,
                             progress: ProgressReporter | None = None, *, selected: str | None = None,
                             entries: Inventory | None = None) -> str | None:
    """saved equipment entry for this setup"""
    candidates = await existing_entries(page, "equipment") if entries is None else entries
    expected_name = normalized(setup["equipment_name"])
    matches_by_name = [entry for entry in candidates if normalized(entry[1]) == expected_name]
    key = match_key(setup, site_id)
    preferred, _ = _last_matches.get(page, {}).get(key, (None, False))
    matches_by_name.sort(key=lambda entry: entry[0] != preferred)
    for index, (entry_id, _name, option_value) in enumerate(matches_by_name):
        report_progress(progress, 41 + 8 * index // len(matches_by_name),
                        f"Checking telescope and camera settings for {setup['equipment_name']} · record {index + 1} of {len(matches_by_name)}")
        if index or entry_id != selected:
            await select_entry(page, "equipment", entry_id, option_value)
        fields = await read_form_fields(page)
        specs = equipment_fields(setup, site_id)
        by_key = {spec.key: spec for spec in specs}
        site = match_field(fields, by_key["site"], set())
        aperture = match_field(fields, by_key["aperture"], set())
        focal = match_field(fields, by_key["focal_length"], set())
        if (site is None or site["value"] == site_id) and aperture and focal and numeric_match(aperture["value"], setup["aperture"], 1) and numeric_match(focal["value"], setup["focal_length"], 1):
            #never rewrite another telescope configuration
            matches = True
            missing_details = False
            for spec in specs:
                if spec.key in {"name", "site", "aperture", "focal_length", "comments"}:
                    continue
                field = match_field(fields, spec, set())
                if field is None:
                    matches = matches and not spec.required
                    missing_details = missing_details or spec.key in {"width", "height", "pixel_width", "pixel_height", "filters"}
                    continue
                if spec.key in {"width", "height", "pixel_width", "pixel_height", "gain", "readout_noise", "dark_current", "linearity"}:
                    matches = matches and numeric_match(field["value"], spec.value, 0.01)
                elif field.get("tag") == "select":
                    expected = form_option(field, spec)
                    matches = matches and expected is not None and field["value"] == expected["value"]
                else:
                    matches = matches and normalized(field["value"]) == normalized(spec.value)
            if missing_details:
                #v2 lacks geometry and filter controls
                comments = match_field(fields, by_key["comments"], set())
                expected_description = f" {normalized(by_key['comments'].value)} "
                current = matches and comments is not None and expected_description in f" {normalized(comments['value'])} "
                previous = previous_equipment_description(setup)
                if (matches and not current and outdated is not None and comments is not None and previous
                        and normalized(comments["value"]) == normalized(previous)):
                    #rewrite only the app own text
                    outdated.append((entry_id, option_value))
                matches = current
            if not matches:
                continue
            remember_match(page, key, entry_id)
            return entry_id
    return None


async def confirm_saved_entry(page: Page, kind: str, setup: dict, site_id: str | None = None,
                              progress: ProgressReporter | None = None, *, before: Inventory | None = None) -> str | None:
    label = "observing site" if kind == "sites" else "equipment"
    previous = {entry[0] for entry in before or ()}

    async def match(entries: Inventory | None) -> str | None:
        if kind == "sites":
            return await matching_site(page, setup, entries=entries)
        return await matching_equipment(page, setup, site_id, entries=entries)

    for attempt, delay in enumerate(SAVED_ENTRY_DELAYS, start=1):
        report_progress(progress, (36 if kind == "sites" else 53) + min(attempt, 3),
                        f"Verifying saved {label} in AAVSO (check {attempt} of {len(SAVED_ENTRY_DELAYS)})")
        if delay:
            async with portal_idle():
                await asyncio.sleep(delay)
        try:
            await open_settings(page, kind)
            if previous:
                entries = await existing_entries(page, kind)
                entry_id = await match([entry for entry in entries if entry[0] not in previous])
                if entry_id is None and attempt >= 3:
                    #recheck same label for reused ids
                    name = normalized(setup["site_name" if kind == "sites" else "equipment_name"])
                    entry_id = await match([entry for entry in entries
                                            if entry[0] in previous and normalized(entry[1]) == name])
            else:
                entry_id = await match(None)
        except PlaywrightError:
            #retry only the read after saving
            if page.is_closed():
                break
            continue
        if entry_id is not None:
            return entry_id
    return None


async def save_and_verify(page: Page, kind: str, setup: dict, progress: ProgressReporter | None,
                          failure: str, *, site_id: str | None = None, before: Inventory | None = None) -> str:
    try:
        try:
            await save_form(page)
        except PlaywrightTimeoutError:
            #a timed out save may persist
            if page.is_closed():
                raise
        entry_id = await confirm_saved_entry(page, kind, setup, site_id, progress, before=before)
    except SubmissionError as exc:
        raise UnverifiedSave(exc.status, exc.public_message) from exc
    except PlaywrightError as exc:
        raise UnverifiedSave(SubmissionStatus.SETUP_MISMATCH, failure) from exc
    if entry_id is None:
        raise UnverifiedSave(SubmissionStatus.SETUP_MISMATCH, failure)
    return entry_id


@stage("site")
async def ensure_site(page: Page, setup: dict, progress: ProgressReporter | None) -> str:
    selected = await open_inventory(page, match_key(setup))
    sites = await existing_entries(page, "sites")
    site_id = await matching_site(page, setup, progress, selected=selected, entries=sites)
    if site_id is None:
        report_progress(progress, 34, "Preparing a new observing site in AAVSO")
        await open_create(page, "sites")
        await fill_form(page, site_fields(setup), lambda field, count: report_progress(
            progress, 35, f"Setting site {field} · {count} fields filled"))
        report_progress(progress, 36, "Saving observing site in AAVSO")
        site_id = await save_and_verify(page, "sites", setup, progress,
            "AAVSO site location could not be verified. Review account settings. No results were submitted.", before=sites)

    return site_id


@stage("equipment")
async def ensure_observing_setup(page: Page, setup: dict, progress: ProgressReporter | None = None,
                                 on_complete: Callable[[str], None] | None = None) -> dict:
    site_id = await ensure_site(page, setup, progress)
    if on_complete:
        on_complete(f"Verified observing site: {setup['site_name']}")
    report_progress(progress, 40, "Loading saved equipment from AAVSO")
    selected = await open_inventory(page, match_key(setup, site_id))
    outdated: list[tuple[str, str]] = []
    equipment = await existing_entries(page, "equipment")
    equipment_id = await matching_equipment(page, setup, site_id, outdated, progress, selected=selected, entries=equipment)
    if equipment_id is None and outdated:
        #shorten old over long descriptions
        report_progress(progress, 50, "Updating equipment description in AAVSO")
        entry_id, option_value = outdated[0]
        await open_settings(page, "equipment")
        await select_entry(page, "equipment", entry_id, option_value)
        await fill_form(page, [field for field in equipment_fields(setup, site_id) if field.key == "comments"])
        report_progress(progress, 53, "Saving equipment in AAVSO")
        equipment_id = await save_and_verify(page, "equipment", setup, progress,
            "Could not verify the shortened equipment description. Retry to check it again.", site_id=site_id)
    if equipment_id is None:
        report_progress(progress, 50, "Preparing new equipment in AAVSO")
        await open_create(page, "equipment")
        await fill_form(page, equipment_fields(setup, site_id), lambda field, count: report_progress(
            progress, 51, f"Setting equipment {field} · {count} fields filled"))
        report_progress(progress, 53, "Saving equipment in AAVSO")
        equipment_id = await save_and_verify(page, "equipment", setup, progress,
            "Could not verify the saved equipment. Retry to check it again.", site_id=site_id, before=equipment)
    if on_complete:
        on_complete(f"Verified equipment: {setup['equipment_name']}")
    return {"siteId": site_id, "equipmentId": equipment_id, "siteName": setup["site_name"], "equipmentName": setup["equipment_name"], "source": setup["source"]}
