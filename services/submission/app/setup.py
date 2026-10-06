from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID

from playwright.async_api import Page

from .automation import SubmissionError, require_aavso_navigation
from .models import SubmissionStatus

SETTINGS = "https://apps.aavso.org/v2/accounts/settings/"
SPEC_SOURCE = "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/"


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
        # Existing completed jobs predate the inspection metadata export.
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
    if instrument not in {"micro", "table"}:
        raise SubmissionError(
            SubmissionStatus.SETUP_MISMATCH,
            "This ZIP uses an unrecognized instrument. Review its hardware specifications in AAVSO account settings.",
        )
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
        SetupField("altitude", ("altitude", "elevation", "alt"), setup["altitude"], True),
    ]


def equipment_fields(setup: dict, site_id: str) -> list[SetupField]:
    fields = [
        SetupField("name", ("equipment name", "my equipment name", "name"), setup["equipment_name"], True),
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
        SetupField("comments", ("comments", "notes", "description"),
            f"NASA Exoplanet Watch; {setup['equipment_name']}; detector {setup['width']} x {setup['height']} pixels; "
            f"{setup['pixel_width']} x {setup['pixel_height']} microns; filters {setup['filters']}."),
    ]
    return [field for field in fields if field.value]


async def read_form_fields(page: Page) -> list[dict]:
    return await page.locator("input:not([type=hidden]), select, textarea").evaluate_all("""controls => controls.filter(el => el.getClientRects().length && !el.disabled).map((el, index) => {
      const label = Array.from(el.labels || []).map(x => x.textContent.trim()).join(' ');
      const headings = Array.from(document.querySelectorAll('legend,h2,h3,h4,h5'));
      const prior = headings.filter(h => h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).at(-1);
      return { id: el.id, name: el.name, label, section: prior?.textContent.trim() || '', tag: el.tagName.toLowerCase(), type: el.type, value: el.value,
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


async def fill_form(page: Page, specs: list[SetupField]) -> dict[str, str]:
    fields = await read_form_fields(page)
    used: set[str] = set()
    applied: dict[str, str] = {}
    for spec in specs:
        field = match_field(fields, spec, used)
        if not field:
            if spec.required:
                raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, f"AAVSO's {spec.key.replace('_', ' ')} field could not be identified. Review it in AAVSO account settings.")
            continue
        identity = field.get("id") or field["name"]
        locator = page.locator(f'[id="{field["id"]}"]') if field.get("id") else page.locator(f'[name="{field["name"]}"]')
        if field["tag"] == "select":
            options = field.get("options", [])
            choices = spec.value.split("|")
            option = next((o for o in options if o["value"] in choices), None)
            if option is None:
                option = next((o for wanted in choices for o in options if normalized(o["label"]) == normalized(wanted)), None)
            if option is None:
                option = next((o for wanted in choices for o in options if normalized(wanted) in normalized(o["label"])), None)
            if not option:
                if spec.required:
                    raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, f"AAVSO does not offer the expected {spec.key.replace('_', ' ')} option.")
                continue
            await locator.select_option(option["value"])
        else:
            await locator.fill(spec.value)
        used.add(identity)
        applied[spec.key] = identity
    return applied


async def open_settings(page: Page, kind: str) -> None:
    await page.goto(f"{SETTINGS}{kind}/", wait_until="domcontentloaded")
    await require_aavso_navigation(page)
    location = urlparse(page.url)
    if location.hostname != "apps.aavso.org" or "/accounts/auth0/" in location.path or "/login" in location.path:
        raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Your AAVSO session expired. Sign in again.")
    if location.path.rstrip("/") != f"/v2/accounts/settings/{kind}":
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO did not open the expected account settings page. Review your site and equipment in AAVSO.")


def entry_selector(page: Page, kind: str):
    label = "Select Site" if kind == "sites" else "Select Equipment"
    return page.get_by_label(label, exact=True)


async def existing_entries(page: Page, kind: str) -> list[tuple[str, str, str]]:
    selector = entry_selector(page, kind)
    await selector.wait_for(state="visible")
    options = await selector.locator("option").evaluate_all(
        "els => els.map(el => ({value:el.value,text:el.textContent.trim()}))"
    )
    # The portal edits saved entries in place, rather than linking to detail pages.
    return [(item["value"], item["text"], page.url) for item in options
            if re.fullmatch(r"[0-9]+", item["value"]) and not item["text"].startswith("-- New ")]


async def select_entry(page: Page, kind: str, entry_id: str) -> None:
    await entry_selector(page, kind).select_option(entry_id)


async def open_create(page: Page, kind: str) -> None:
    if kind not in {"sites", "equipment"}:
        raise ValueError("Unknown AAVSO settings section")
    selector = entry_selector(page, kind)
    await selector.wait_for(state="visible")
    label = "-- New Site --" if kind == "sites" else "-- New Equipment --"
    # Explicitly select the new-entry option so a previously selected record
    # cannot be overwritten when account setup needs a new configuration.
    await selector.select_option(label=label)
    save_label = "Save Site" if kind == "sites" else "Save Equipment"
    await page.get_by_role("button", name=save_label, exact=True).wait_for(state="visible")


async def save_form(page: Page) -> None:
    button = page.get_by_role("button", name=re.compile(r"^(?:save(?: changes| site| equipment)?|create(?: site| equipment)?|add(?: site| equipment)?)$", re.I))
    if not await button.count():
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO's Save control could not be identified.")
    await button.first.click()
    await page.wait_for_load_state("domcontentloaded")
    await page.wait_for_timeout(700)
    errors = page.locator(".errorlist, .invalid-feedback, .alert-danger")
    error_text = " ".join(await errors.all_inner_texts()).strip()
    invalid = await page.locator("input:invalid,select:invalid,textarea:invalid").count()
    if error_text or invalid:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO needs an additional setup value. Review the site or equipment in AAVSO account settings.")


def numeric_match(value: str, expected: str, tolerance: float) -> bool:
    try:
        return abs(float(value) - float(expected)) <= tolerance
    except (ValueError, TypeError):
        return False


async def matching_site(page: Page, setup: dict) -> str | None:
    for entry_id, _name, _url in await existing_entries(page, "sites"):
        await select_entry(page, "sites", entry_id)
        fields = await read_form_fields(page)
        lat = match_field(fields, site_fields(setup)[1], set())
        lon = match_field(fields, site_fields(setup)[2], set())
        alt = match_field(fields, site_fields(setup)[3], set())
        if lat and lon and alt and numeric_match(lat["value"], setup["latitude"], 0.02) and numeric_match(lon["value"], setup["longitude"], 0.02) and numeric_match(alt["value"], setup["altitude"], 50):
            return entry_id
    return None


async def matching_equipment(page: Page, setup: dict, site_id: str) -> str | None:
    candidates = await existing_entries(page, "equipment")
    for entry_id, name, _url in candidates:
        if name and not any(term in normalized(name) for term in (normalized(setup["equipment_name"]), "microobservatory" if setup["instrument"] == "micro" else "luke")):
            continue
        await select_entry(page, "equipment", entry_id)
        fields = await read_form_fields(page)
        specs = equipment_fields(setup, site_id)
        by_key = {spec.key: spec for spec in specs}
        site = match_field(fields, by_key["site"], set())
        aperture = match_field(fields, by_key["aperture"], set())
        focal = match_field(fields, by_key["focal_length"], set())
        if (site is None or site["value"] == site_id) and aperture and focal and numeric_match(aperture["value"], setup["aperture"], 1) and numeric_match(focal["value"], setup["focal_length"], 1):
            # Refresh recognized hardware values, including newly required fields.
            await fill_form(page, specs)
            await save_form(page)
            return entry_id
    return None


async def ensure_observing_setup(page: Page, setup: dict) -> dict:
    await open_settings(page, "sites")
    site_id = await matching_site(page, setup)
    if site_id is None:
        await open_settings(page, "sites")
        await open_create(page, "sites")
        await fill_form(page, site_fields(setup))
        await save_form(page)
        await open_settings(page, "sites")
        site_id = await matching_site(page, setup)
        if site_id is None:
            raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO did not confirm the observing site. Review it in AAVSO account settings.")

    await open_settings(page, "equipment")
    equipment_id = await matching_equipment(page, setup, site_id)
    if equipment_id is None:
        await open_settings(page, "equipment")
        await open_create(page, "equipment")
        await fill_form(page, equipment_fields(setup, site_id))
        await save_form(page)
        await open_settings(page, "equipment")
        equipment_id = await matching_equipment(page, setup, site_id)
        if equipment_id is None:
            raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "AAVSO did not confirm the equipment. Review it in AAVSO account settings.")
    return {"siteId": site_id, "equipmentId": equipment_id, "siteName": setup["site_name"], "equipmentName": setup["equipment_name"], "source": setup["source"]}
