import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import mid_transit_choice
from app.models import ReductionSelection

CATALOG = {"ra": 346.6263919, "dec": -5.0434618, "pName": "TRAPPIST-1 f", "sName": "TRAPPIST-1", "pPer": 9.20754, "pPerUnc": 3.2e-05,
           "midT": 2457671.3737299, "midTUnc": 1.57e-05, "rprs": 0.0804, "rprsUnc": 0.00047, "aRs": 69.543, "aRsUnc": 0.4, "inc": 89.74,
           "incUnc": 0.019, "omega": 368.81, "ecc": 0.01007, "teff": 2566.0, "teffUncPos": 26.0, "teffUncNeg": -26.0, "met": 0.0535,
           "metUncPos": 0.088, "metUncNeg": -0.088, "logg": 5.2396, "loggUncPos": 0.0056, "loggUncNeg": -0.0073, "dist": float("nan"),
           "pm_dec": -492.0, "pm_ra": 901.0}
CHOICE = {"bjd_tdb": 2457634.577744, "uncertainty": 0.00043249, "source": "Published TTV forecast, https://doi.org/10.3847/2515-5172/ad8b46"}


class Archive:
    candidate = False

    def __init__(self, planet=None):
        self.planet = planet

    def planet_info(self):
        return self.planet, self.candidate, dict(CATALOG)


class MidTransitChoiceTests(unittest.TestCase):
    def run_choice(self, extra=None, flags=("-red", "-nea")):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "inits.json"
            path.write_text(json.dumps({"planetary_parameters": {"Planet Name": "TRAPPIST-1 f", "Host Star Name": "TRAPPIST-1"}, **(extra or {})}))
            argv = ["exotic", flags[0], str(path), flags[1]]
            with patch("exotic.api.nea.NASAExoplanetArchive", Archive):
                changed = mid_transit_choice.apply(argv)
            return changed, argv, json.loads(path.read_text())

    def test_a_chosen_time_replaces_only_the_catalog_mid_transit_and_switches_exotic_to_supplied_parameters(self):
        changed, argv, inits = self.run_choice({mid_transit_choice.KEY: CHOICE})
        self.assertTrue(changed)
        self.assertEqual(argv[3], "-ov")
        parameters = inits["planetary_parameters"]
        self.assertEqual((parameters["Published Mid-Transit Time (BJD-UTC)"], parameters["Mid-Transit Time Uncertainty"]), (2457634.577744, 0.00043249))
        # Everything else is what EXOTIC's own lookup returned, under EXOTIC's own names.
        self.assertEqual((parameters["Planet Name"], parameters["Orbital Period (days)"], parameters["Orbital Inclination (deg)"]), ("TRAPPIST-1 f", 9.20754, 89.74))
        self.assertEqual(parameters["Ratio of Distance to Stellar Radius (a/Rs)"], 69.543)
        self.assertEqual(parameters["Star Distance (pc)"], 0)  # the pinned CLI's handling of an absent optional value
        self.assertEqual(inits[mid_transit_choice.KEY]["catalog_mid_transit"], 2457671.3737299)

    def test_a_period_published_with_the_chosen_time_replaces_the_catalog_period(self):
        # L 98-59 b: NASA's newest row gives only a period rounded to 2.25 d, which EXOTIC pairs with an older paper's time.
        choice = {**CHOICE, "bjd_tdb": 2460700.39702, "uncertainty": 0.00031, "period": 2.25311419, "period_uncertainty": 1.8e-07,
                  "source": "Schwarz et al. 2026 (NASA Exoplanet Archive)"}
        changed, argv, inits = self.run_choice({mid_transit_choice.KEY: choice})
        self.assertTrue(changed)
        self.assertEqual(argv[3], "-ov")
        parameters = inits["planetary_parameters"]
        self.assertEqual((parameters["Orbital Period (days)"], parameters["Orbital Period Uncertainty"]), (2.25311419, 1.8e-07))
        self.assertEqual((parameters["Published Mid-Transit Time (BJD-UTC)"], parameters["Mid-Transit Time Uncertainty"]), (2460700.39702, 0.00031))
        self.assertEqual(parameters["Orbital Inclination (deg)"], 89.74)
        record = inits[mid_transit_choice.KEY]
        self.assertEqual((record["catalog_period"], record["catalog_period_uncertainty"]), (9.20754, 3.2e-05))
        for broken in ({**choice, "period": 0}, {**choice, "period_uncertainty": 0}, {**choice, "period": float("inf")},
                       {key: value for key, value in choice.items() if key != "period_uncertainty"}):
            with self.assertRaises(ValueError):
                self.run_choice({mid_transit_choice.KEY: broken})

    def test_without_a_choice_or_outside_a_catalog_reduction_nothing_changes(self):
        for extra, flags in ((None, ("-red", "-nea")), ({mid_transit_choice.KEY: CHOICE}, ("-pre", "-ov")), ({mid_transit_choice.KEY: CHOICE}, ("-red", "-ov"))):
            changed, argv, inits = self.run_choice(extra, flags)
            self.assertFalse(changed)
            self.assertEqual(argv[3], flags[1])
            self.assertEqual(inits["planetary_parameters"], {"Planet Name": "TRAPPIST-1 f", "Host Star Name": "TRAPPIST-1"})

    def test_an_invalid_choice_or_a_candidate_stops_the_run_instead_of_guessing(self):
        for broken in ({**CHOICE, "bjd_tdb": float("nan")}, {**CHOICE, "uncertainty": 0}, {"bjd_tdb": 2457634.5}, "2457634.5"):
            with self.assertRaises(ValueError):
                self.run_choice({mid_transit_choice.KEY: broken})
        with patch.object(Archive, "candidate", True), self.assertRaises(ValueError):
            self.run_choice({mid_transit_choice.KEY: CHOICE})

    def test_a_selection_needs_the_time_its_uncertainty_and_its_source_together(self):
        base = dict(reference_frame="science/a.fits", target=(10, 10), comparisons=[(20, 20)], planet_name="TRAPPIST-1 f", pixel_binning="2x2",
                    filter_name="SDSS z", latitude=28.76, longitude=-17.88, elevation=2363)
        chosen = ReductionSelection(**base, mid_transit=2457634.577744, mid_transit_uncertainty=0.00043249, mid_transit_source=CHOICE["source"])
        self.assertEqual(chosen.mid_transit, 2457634.577744)
        self.assertIsNone(ReductionSelection(**base).mid_transit)
        with self.assertRaises(ValueError):
            ReductionSelection(**base, mid_transit=2457634.577744)
        # A period comes only with the time published beside it, and with its own uncertainty.
        time = dict(mid_transit=2457634.577744, mid_transit_uncertainty=0.00043249, mid_transit_source=CHOICE["source"])
        paired = ReductionSelection(**base, **time, mid_transit_period=9.2, mid_transit_period_uncertainty=1e-5)
        self.assertEqual((paired.mid_transit_period, paired.mid_transit_period_uncertainty), (9.2, 1e-5))
        for broken in ({**time, "mid_transit_period": 9.2}, {**time, "mid_transit_period_uncertainty": 1e-5},
                       {"mid_transit_period": 9.2, "mid_transit_period_uncertainty": 1e-5}, {**time, "mid_transit_period": 0, "mid_transit_period_uncertainty": 1e-5}):
            with self.assertRaises(ValueError):
                ReductionSelection(**base, **broken)


if __name__ == "__main__":
    unittest.main()
