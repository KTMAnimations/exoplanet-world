import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from app.catalog_targets import planet_catalog_key, planet_host, resolve_planet_coordinates
from pathlib import Path


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def aliases(planets):
    return {"manifest": {"lookup_status": "OK"}, "system": {"objects": {"planet_set": {"planets": planets}}}}


def planet(name, names):
    return {"alias_set": {"default_name": name, "aliases": names}}


class CatalogTargetTests(unittest.TestCase):
    def test_full_confirmed_catalog_names_are_valid_unique_and_provider_safe(self):
        from pydantic import TypeAdapter
        from app.models import PlanetName
        from app.lco import query
        catalog = json.loads((Path(__file__).resolve().parents[3] / "src/data/nasa-planet-names.json").read_text())
        names = [item[0] for item in catalog["planets"]]
        self.assertGreater(len(names), 6000)
        self.assertEqual(len({planet_catalog_key(name) for name in names}), len(names))
        adapter = TypeAdapter(PlanetName)
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(adapter.validate_python(name), name)
                self.assertIsNotNone(planet_host(name))
                self.assertTrue(query(name)["target"])

    def test_authoritative_host_is_returned_even_when_it_differs_from_planet_spelling(self):
        with patch("app.catalog_targets.urllib.request.urlopen", return_value=response([
            {"pl_name": "TOI-1338 b", "hostname": "TOI-1338 A", "ra": 31., "dec": 46.}
        ])):
            self.assertEqual(resolve_planet_coordinates("TOI-1338 b")["host_name"], "TOI-1338 A")

    def test_formatting_variants_keep_suffix_and_components(self):
        for requested, canonical in [("HATP-32 b", "HAT-P-32 b"), ("hatp32 b", "HAT-P-32 b"),
                                     ("WASP12 b", "WASP-12 b"), ("TRES-3 b", "TrES-3 b"),
                                     ("Kepler_10 c", "Kepler-10 c"), ("TOI–700 d", "TOI-700 d"),
                                     ("CoRoT 2 b", "CoRoT-2 b")]:
            with self.subTest(requested=requested), patch("app.catalog_targets.urllib.request.urlopen", return_value=response([
                {"pl_name":canonical, "ra":31., "dec":46.}
            ])) as request:
                self.assertEqual(resolve_planet_coordinates(requested), {"ra":31., "dec":46., "planet_name":canonical})
                query = parse_qs(urlparse(request.call_args.args[0]).query)["query"][0]
                self.assertIn("'" + planet_catalog_key(canonical) + "'", query)
        self.assertNotEqual(planet_catalog_key("K2-31 b"), planet_catalog_key("K2-31 c"))
        self.assertNotEqual(planet_catalog_key("WASP-77 A b"), planet_catalog_key("WASP-77 B b"))

    def test_alias_must_belong_to_one_selected_planet(self):
        payload = aliases({"b":planet("Kepler-123 b", ["TOI-123 b"]), "c":planet("Kepler-123 c", ["TOI-123 c"])})
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response(payload), response([
            {"pl_name":"Kepler-123 c", "ra":31., "dec":46.}
        ])]) as request:
            self.assertEqual(resolve_planet_coordinates("TOI-123 c"), {"ra":31., "dec":46., "planet_name":"Kepler-123 c"})
            self.assertEqual(parse_qs(urlparse(request.call_args_list[1].args[0]).query)["objname"], ["TOI-123 c"])
            self.assertIn("'kepler123c'", parse_qs(urlparse(request.call_args.args[0]).query)["query"][0])
        for planets in [{"b":planet("Kepler-123 b", ["TOI-123 b"])}, {
            "b":planet("Kepler-123 b", ["TOI-123 c"]), "c":planet("Kepler-123 c", ["TOI-123 c"])
        }]:
            with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response(aliases(planets))]) as request:
                self.assertIsNone(resolve_planet_coordinates("TOI-123 c"))
                self.assertEqual(request.call_count, 2)

    def test_microobservatory_hatp_name_resolves_the_verified_wasp_alias(self):
        payload = aliases({"WASP-11 b": planet("WASP-11 b", ["HAT-P-10 b", "WASP-11 b"])})
        for name in ["HATP-10 b", "hatp10 b", "HAT_P_10 b", "HAT-P-10 b"]:
            with self.subTest(name=name), patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
                response([]), response(payload), response([{"pl_name": "WASP-11 b", "ra": 47.3689472, "dec": 30.6733817}])
            ]) as request:
                self.assertEqual(resolve_planet_coordinates(name), {"ra": 47.3689472, "dec": 30.6733817, "planet_name": "WASP-11 b"})
                self.assertEqual(parse_qs(urlparse(request.call_args_list[1].args[0]).query)["objname"], ["HAT-P-10 b"])
        # Formatting correction never selects a different planet suffix.
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response(payload)]):
            self.assertIsNone(resolve_planet_coordinates("HATP-10 c"))

    def test_missing_planet_does_not_guess(self):
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response({"manifest":{"lookup_status":"System Not Found"}})]):
            self.assertIsNone(resolve_planet_coordinates("Unknown c"))

    def test_ambiguous_malformed_and_mismatched_catalog_data_are_rejected(self):
        for payload in [None, {}, [None], [{"pl_name":"K2-31 c","ra":31,"dec":46}],
                        [{"pl_name":"K2-31 b","ra":360,"dec":46}], [{"pl_name":"K2-31 b","ra":31,"dec":91}],
                        [{"pl_name":"K2-31 b","ra":True,"dec":46}], [{"pl_name":"K2-31 b","ra":None,"dec":46}],
                        [{"pl_name":"K2-31 b","ra":31,"dec":46}, {"pl_name":"K231 b","ra":32,"dec":47}]]:
            with self.subTest(payload=payload), patch("app.catalog_targets.urllib.request.urlopen", return_value=response(payload)):
                with self.assertRaises(ValueError):
                    resolve_planet_coordinates("K2-31 b")

    def test_coordinate_minus_signs_are_not_spelling_differences(self):
        for signed, unsigned in [("2MASS J123456-123456 b", "2MASS J123456123456 b"), ("BD-08 2823 b", "BD08 2823 b")]:
            self.assertNotEqual(planet_catalog_key(signed), planet_catalog_key(unsigned))
            with patch("app.catalog_targets.urllib.request.urlopen", return_value=response([{"pl_name":signed,"ra":31,"dec":46}])):
                with self.assertRaises(ValueError):
                    resolve_planet_coordinates(unsigned)

    def test_alias_lookup_shares_the_original_time_budget(self):
        with patch("app.catalog_targets.time.monotonic", side_effect=[0, 0, 9]), patch(
            "app.catalog_targets.urllib.request.urlopen", return_value=response([])
        ) as request:
            with self.assertRaises(TimeoutError):
                resolve_planet_coordinates("Unknown b", timeout_seconds=8)
            self.assertEqual(request.call_count, 1)

    def test_quoted_names_are_escaped_in_the_query(self):
        with patch("app.catalog_targets.urllib.request.urlopen", return_value=response([{"pl_name":"O'Brien b","ra":31,"dec":46}])) as request:
            resolve_planet_coordinates("O'Brien b")
            self.assertIn("'o''brienb'", parse_qs(urlparse(request.call_args.args[0]).query)["query"][0])
