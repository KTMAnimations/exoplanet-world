"""The existing AAVSO finder-chart contract, fetched by the local computer."""
import re
from urllib.parse import urlencode, urlparse

import requests
from fastapi import HTTPException
from fastapi.responses import RedirectResponse


def finder_chart(planet, source=None):
    from app.catalog_targets import planet_host, resolve_planet_coordinates
    host = planet_host(planet)
    if not host or len(planet) > 80 or re.search(r"[\x00-\x1f/\\]", planet):
        raise HTTPException(422, "Enter the complete planet name.")
    params = {"star": host, "scale": "D", "orientation": "CCD", "fov": "56.44", "maglimit": "15",
              "resolution": "150", "north": "down", "east": "left"}
    try:
        if source in {"skyview", "aavso"}:
            identity = resolve_planet_coordinates(planet)
            if not identity:
                raise ValueError
            if source == "aavso":
                return RedirectResponse("https://apps.aavso.org/vsp/?" + urlencode({**params, "star": identity.get("host_name") or host}), status_code=303)
            return RedirectResponse("https://skyview.gsfc.nasa.gov/cgi-bin/images?" + urlencode({
                "Survey": "DSS2 Red", "Position": f"{identity['ra']},{identity['dec']}", "Coordinates": "J2000",
                "Size": "0.940667", "Pixels": "900", "Scaling": "Log", "Return": "GIF",
                "Draw": "color yellow,thick 2,circle 0 0 18"}), status_code=303)
        params["format"] = "json"
        response = requests.get("https://apps.aavso.org/vsp/api/chart/", params=params, timeout=(5, 30))
        if response.status_code == 400:
            from astropy.coordinates import Angle
            from astropy import units as u
            identity = resolve_planet_coordinates(planet)
            if not identity:
                raise ValueError
            params.pop("star")
            params.update(ra=Angle(identity["ra"] * u.deg).to_string(unit=u.hourangle, sep=":", precision=2),
                          dec=Angle(identity["dec"] * u.deg).to_string(unit=u.deg, sep=":", precision=2, alwayssign=True), title=host)
            response = requests.get("https://apps.aavso.org/vsp/api/chart/", params=params, timeout=(5, 30))
        response.raise_for_status()
        chart = response.json()
        image = urlparse(chart["image_uri"])
        if (image.scheme != "https" or image.netloc != "apps.aavso.org"
                or not re.fullmatch(r"/vsp/chart/[A-Za-z0-9-]+\.png", image.path)
                or not re.fullmatch(r"[A-Za-z0-9-]{1,40}", chart["chartid"])):
            raise ValueError
        return {"host": host, "chart_id": chart["chartid"], "image_url": image.geturl(), "chart_url": image.geturl()}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Finder chart unavailable. Retry or open AAVSO; manual star selection remains available.") from None
