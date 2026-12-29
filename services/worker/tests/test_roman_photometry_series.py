"""Optional, offline replay of injections onto observed commissioning pixels.

Set ROMAN_TEST_WFI06_SERIES to the local directory with the first 15 images
and ROMAN_TEST_G146_PSF to the specified RST1PASS file. No fixture download
or mutation is performed. The reference roster only sets source positions.
"""

import os
from pathlib import Path

import numpy as np
import pytest

from app.roman.ingest_table import read_sources
from app.roman.photometry import (
    EffectivePSF,
    build_curves,
    extract_frame,
    inject_frame,
    localize,
)
from app.roman.wfi import read_frame


def _injection_trial(folder, response):
    # Blind extraction learns its own PSF. The injected response is an
    # independent, detector-specific empirical profile from RST1PASS.
    assert (
        response.provenance["sha256"]
        == "3ae5084bb4d52f9a389d4e9b4f309e908f785fa296d17e41764c43ad1944d17c"
    )
    roster = (
        Path(__file__).resolve().parents[1] / "app/roman/data/rehearsal_sources.csv"
    )
    sources = read_sources(roster)
    index = next(i for i, s in enumerate(sources) if s.source_id == "1885131")
    star = sources[index]
    paths = [
        folder / f"r010540200200100{visit}_{num:04}_wfi06_f146_cal.asdf"
        for visit in ("2003", "2009", "2015")
        for num in range(1, 6)
    ]
    event = range(5, 10)
    ids = [paths[j].stem for j in event]
    control = []
    for path in paths:
        with read_frame(path, allow_recovered_jumps=True) as frame:
            control.append(extract_frame(frame, sources, exposure_id=path.stem))
        del frame
    result = localize(control, star.source_id, ids)
    assert result["status"] == "unresolved"

    def test_signal(dx, dy, flux):
        altered = control.copy()
        for j in event:
            path = paths[j]
            m = control[j]
            original = read_frame(path, allow_recovered_jumps=True)
            injected = inject_frame(
                original, x=m.x[index] + dx, y=m.y[index] + dy, flux=flux, psf=response
            )
            del original
            altered[j] = extract_frame(injected, sources, exposure_id=path.stem)
            del injected
        result = localize(altered, star.source_id, ids, brightening=flux > 0)
        curve = build_curves(altered, [star])[0]
        during = np.isin(curve.exposure_id, ids)
        delta = np.median(curve.flux[during]) - np.median(curve.flux[~during])
        assert result["pair_count"] == 5
        return delta, result, altered

    delta, position, _ = test_signal(0.0, 0.0, -450.0)
    assert position["status"] == "consistent" and position["offset_px"] < 0.3
    assert delta == pytest.approx(-450.0, abs=140.0)
    _, position, altered = test_signal(3.0, -1.0, 600.0)
    assert position["status"] == "off_target"
    np.testing.assert_allclose(
        [position["dx_px"], position["dy_px"]], [3.0, -1.0], atol=0.25
    )
    opposite = localize(altered, star.source_id, ids)
    assert opposite["status"] == "unresolved"
    assert opposite["opposite_sign"]["brightening"]


def test_commissioning_series_with_an_independent_injection_psf():
    folder = os.environ.get("ROMAN_TEST_WFI06_SERIES")
    filename = os.environ.get("ROMAN_TEST_G146_PSF")
    if not (folder and filename):
        pytest.skip("Provide the optional commissioning series and G146 response.")
    model = EffectivePSF.from_stdpsf(filename, detector="WFI06", band="F146")
    _injection_trial(Path(folder), model)
