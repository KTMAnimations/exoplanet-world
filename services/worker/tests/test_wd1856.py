import ast
import importlib.util
import io
import logging
import re
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from exotic.api.ld import LimbDarkening

from app import wd1856
from app.exotic_startup import startup_progress
from app.reduction_filters import exotic_filter


PLANET = dict(pName="WD 1856+534 b", sName="WD 1856+534", teff=4710, logg=7.915,
              teffUncPos=60, teffUncNeg=-60, loggUncPos=.03, loggUncNeg=-.03)
FILTERS = {"Sloan r": (553.1, 693.1), "Sloan i": (697.5, 827.5),
           "PanSTARRS w": (404.2, 845.8), "Astrodon ExoPlanet-BB": (500., 1000.)}


class DwarfTests(unittest.TestCase):
    def test_published_da_node_and_interpolation(self):
        band = FILTERS["Sloan r"]
        result = wd1856._coefficients(4750, 8., band)
        np.testing.assert_array_equal(result, [1.8391, -2.5359, 2.1831, -.7447])
        corners = [wd1856._coefficients(t, g, band) for t in [4500, 4750] for g in [7.75, 8.]]
        np.testing.assert_allclose(wd1856._coefficients(4625, 7.875, band), np.mean(corners, axis=0))

    def test_broadband_matches_direct_intensity_integration(self):
        mu = np.linspace(0, 1, 21)
        basis = 1 - mu[None, :] ** (np.arange(1, 5)[:, None] / 2)
        grid = np.array(wd1856.DA[4750, 8.])
        profiles = grid[:, :1] * (1 - grid[:, 1:] @ basis)
        for band in wd1856.BROAD:
            wave = np.linspace(*band, 16001)
            def photons(column):
                values = np.interp(wave, wd1856.CENTERS, column) / wave
                return (values[:-1] + values[1:]).sum()
            observed = np.array([photons(column) for column in profiles.T])
            predicted = 1 - wd1856._coefficients(4750, 8., band) @ basis
            np.testing.assert_allclose(predicted, observed / observed[-1], rtol=0, atol=2e-6)

    def test_exotic_resolves_filters_and_records_provenance(self):
        #load filter functions without cli startup
        path = Path(importlib.util.find_spec("exotic.exotic").origin)
        names = {"get_ld_values", "nonlinear_ld", "check_all_standard_filters", "custom_range"}
        funcs = [node for node in ast.parse(path.read_text()).body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
        scope = dict(LimbDarkening=LimbDarkening, log=logging.getLogger(), re=re,
                     ld_re_punct_p=re.compile(r"[^a-zA-Z0-9]"))
        exec(compile(ast.Module(body=funcs, type_ignores=[]), str(path), "exec"), scope)
        original = scope["get_ld_values"]
        with patch.object(LimbDarkening, "calculate_ld", side_effect=AssertionError("ordinary grid")), \
                redirect_stdout(io.StringIO()), startup_progress(scope):
            for name, band in FILTERS.items():
                label, low, high = exotic_filter(name, *band)
                info = dict(filter=label, wl_min=low, wl_max=high, notes="Original.")
                for star in [PLANET, dict(PLANET, teff=4920, teffUncPos=50, teffUncNeg=-50, logg=8.05)]:
                    values, *terms = scope["get_ld_values"](star, info)
                    self.assertEqual(values, [value for value, error in terms])
                    self.assertTrue(np.isfinite(terms).all())
                    self.assertTrue(all(error > 0 for value, error in terms))
                    mu = np.linspace(0, 1, 101)
                    profile = 1 - values @ (1 - mu[None, :] ** (np.arange(1, 5)[:, None] / 2))
                    self.assertTrue(profile[0] > 0 and np.all(np.diff(profile) > 0))
                    self.assertEqual((info["wl_min"], info["wl_max"]), band)
                    self.assertEqual(info["filter_desc"], name)
                    self.assertTrue(info["notes"].startswith("Original."))
                    self.assertEqual(info["notes"].count("Claret"), 1)
                    self.assertEqual("estimate" in info["notes"], band in wd1856.BROAD)
        self.assertIs(scope["get_ld_values"], original)

    def test_no_extrapolation_or_guessing_other_atmospheres(self):
        for change in [dict(teff=4400), dict(logg=6), dict(loggUncPos=.5), dict(teffUncNeg=None)]:
            with self.assertRaisesRegex(ValueError, "requires"):
                wd1856.coefficients(dict(PLANET, **change), FILTERS["Sloan i"])
        with self.assertRaisesRegex(ValueError, "passband"):
            wd1856.coefficients(PLANET, (510., 1000.))
        original = Mock()
        scope = dict(get_ld_values=original)
        with redirect_stdout(io.StringIO()), startup_progress(scope):
            for change in [dict(pName="WD 1856+534 c"), dict(sName="Another star"), dict(pName="Other b")]:
                star = dict(PLANET, **change)
                scope["get_ld_values"](star, {})
                original.assert_called_with(star, {})
