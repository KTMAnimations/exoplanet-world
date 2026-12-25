"""show exotic aperture sums during registration"""
from contextlib import contextmanager
from functools import wraps
import json
import logging
import os
from pathlib import Path
import sys
import time

import numpy as np


FILENAME = "quick-look.registration.json"
SOURCE = "EXOTIC 4.3.1 aperture sums during registration"
APERTURE, ANNULUS = 6, 0   #fixed aperture pair about 2.9 sigma
EVERY_FRAMES, EVERY_SECONDS = 10, 3


def _steadiness(flux):
    """frame to frame scatter ignores slow dips"""
    #jumpy stars should lose on purpose
    return float(np.std(np.diff(flux)) / np.median(flux))


def preview(aper_data, jd_times, done, total):
    """relative flux for first frames done"""
    target = np.asarray(aper_data["target"], dtype=float)[:done, APERTURE, ANNULUS]
    times = np.asarray(jd_times, dtype=float)[:done]
    usable = np.isfinite(times) & np.isfinite(target) & (target > 0)
    choices = []
    for key in sorted((name for name in aper_data if name.startswith("comp") and name[4:].isdigit()), key=lambda name: int(name[4:])):
        comparison = np.asarray(aper_data[key], dtype=float)[:done, APERTURE, ANNULUS]
        good = usable & np.isfinite(comparison) & (comparison > 0)
        if good.sum() < 3:
            continue
        order = np.argsort(times[good], kind="stable")
        flux = (target[good] / comparison[good])[order]
        if np.isfinite(flux).all():
            choices.append((_steadiness(flux), int(key[4:]), times[good][order], flux))
    if choices:
        _, comparison, times, flux = min(choices, key=lambda choice: choice[:2])
    elif any(name.startswith("comp") for name in aper_data) or usable.sum() < 3:
        return None
    else:
        comparison = None
        order = np.argsort(times[usable], kind="stable")
        times, flux = times[usable][order], target[usable][order]
    if times[-1] <= times[0]:
        return None
    if comparison is None:
        flux = flux / np.median(flux)   #raw counts meaningless so plot ratio
    points = np.column_stack(((times - times[0]) * 24, flux, np.zeros(len(flux))))
    return {"version": 1, "source": SOURCE, "startBjd": float(times[0]), "points": points.tolist(), "model": [],
            "frames": int(done), "total": int(total), "comparison": comparison}


def save(root: Path, payload) -> None:
    path = root / FILENAME
    temporary = path.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def registration_preview(namespace, entry):
    original = namespace.get("air_mass")
    root = os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))
    if not callable(original) or not root:
        yield
        return
    root = Path(root)
    state = {"frame": -1, "saved": 0.0, "failed": False}

    @wraps(original)
    def air_mass(*args, **kwargs):
        #called once per frame in registration loop
        try:
            frame = sys._getframe(1)
            if not state["failed"] and frame.f_code is entry.__code__:
                values = frame.f_locals
                index, files = values.get("i"), values.get("inputfiles")
                if (isinstance(index, int) and files is not None and index > state["frame"]
                        and index >= 3 and index % EVERY_FRAMES == 0 and time.monotonic() - state["saved"] >= EVERY_SECONDS
                        and "aper_data" in values and "jd_times" in values):
                    state["frame"] = index
                    payload = preview(values["aper_data"], values["jd_times"], index, len(files))
                    if payload:
                        save(root, payload)
                        state["saved"] = time.monotonic()
        except Exception:
            #optional display must never change reduction
            state["failed"] = True
            logging.getLogger(__name__).warning("Registration preview unavailable; continuing the reduction.")
        return original(*args, **kwargs)

    namespace["air_mass"] = air_mass
    try:
        yield
    finally:
        namespace["air_mass"] = original
        (root / FILENAME).unlink(missing_ok=True)
