import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from app.catalog_targets import planet_catalog_key, planet_host, resolve_planet_coordinates
from app.planet_parameters import require_parameters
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
        #format fixes keep the planet suffix
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response(payload)]):
            self.assertIsNone(resolve_planet_coordinates("HATP-10 c"))

    def test_missing_planet_does_not_guess(self):
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response({"manifest":{"lookup_status":"System Not Found"}})]):
            self.assertIsNone(resolve_planet_coordinates("Unknown c"))

    def test_exact_candidate_catalogs_supply_missing_coordinates(self):
        cases = [
            ("TOI-7094.01", "toi", "7094.01", "TOI-7094.01", "TOI-7094", "from toi where toi = '7094.01'"),
            ("toi_7094.01", "toi", "7094.01", "TOI-7094.01", "TOI-7094", "from toi where toi = '7094.01'"),
            ("KOI 64.01", "kepoi_name", "K00064.01", "KOI-64.01", "KOI-64", "from cumulative where kepoi_name = 'K00064.01'"),
            ("EPIC-201110617.01", "epic_candname", "EPIC 201110617.01", "EPIC 201110617.01", "EPIC 201110617", "from k2pandc where"),
        ]
        for requested, column, identifier, canonical, host, query_part in cases:
            with self.subTest(requested=requested), patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
                response([]), response({"manifest": {"lookup_status": "System Not Found"}}),
                response([{column: identifier, "ra": 338.635274, "dec": 53.61087}]),
            ]) as request:
                self.assertEqual(resolve_planet_coordinates(requested), {
                    "ra": 338.635274, "dec": 53.61087, "planet_name": canonical, "host_name": host})
                query = parse_qs(urlparse(request.call_args.args[0]).query)["query"][0]
                self.assertIn(query_part, query)
                if column == "epic_candname":
                    self.assertIn("'epic201110617.01' and default_flag = 1", query)

    def test_recognized_candidate_alias_can_fall_back_but_confirmed_identity_wins(self):
        candidate_alias = aliases({"TOI-7094.01": planet("TOI-7094.01", ["TOI-7094.01"])})
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
            response([]), response(candidate_alias),
            response([{"toi": "7094.01", "ra": 338.635274, "dec": 53.61087}]),
        ]):
            self.assertEqual(resolve_planet_coordinates("TOI-7094.01")["host_name"], "TOI-7094")
        confirmed_alias = aliases({"Kepler-64 b": planet("Kepler-64 b", ["KOI-64.01"])})
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
            response([]), response(confirmed_alias),
            response([{"pl_name": "Kepler-64 b", "hostname": "Kepler-64", "ra": 31., "dec": 46.}]),
        ]) as request:
            self.assertEqual(resolve_planet_coordinates("KOI-64.01"), {
                "ra": 31., "dec": 46., "planet_name": "Kepler-64 b", "host_name": "Kepler-64"})
            self.assertEqual(request.call_count, 3)

    def test_numeric_transits_need_confirmed_catalog_evidence_to_use_archive_priors(self):
        name = "TOI-1410.01"
        planet_row = {"pl_name": name, "hostname": "TOI-1410", "ra": 31., "dec": 46.}
        with patch("app.catalog_targets.urllib.request.urlopen", return_value=response([{**planet_row, "tran_flag": 1}])) as lookup:
            self.assertIsNone(require_parameters(name))
            query = parse_qs(urlparse(lookup.call_args.args[0]).query)["query"][0]
            self.assertIn("tran_flag from pscomppars", query)
            self.assertIn("'toi1410.01'", query)
        for extra in [{}, {"tran_flag": 0}, {"tran_flag": True}, {"tran_flag": "1"}, {"tran_flag": 1, "pl_name": "TOI-1410.02"}]:
            with self.subTest(extra=extra), patch("app.catalog_targets.urllib.request.urlopen", return_value=response([{**planet_row, **extra}])):
                with self.assertRaises(ValueError):
                    require_parameters(name)
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
            response([]), response({"manifest": {"lookup_status": "System Not Found"}}),
            response([{"toi": "1410.01", "ra": 31., "dec": 46., "tran_flag": 1}]),
        ]):
            with self.assertRaisesRegex(ValueError, "Insufficient candidate information"):
                require_parameters(name)

    def test_candidate_coordinates_never_substitute_a_suffix_or_accept_invalid_rows(self):
        row = {"toi": "7094.01", "ra": 338.635274, "dec": 53.61087}
        invalid = [None, {}, [None], [{**row, "toi": "7094.02"}], [{**row, "toi": 7094.01}],
                   [row, row], [{**row, "ra": None}], [{**row, "ra": True}],
                   [{**row, "ra": float("nan")}], [{**row, "ra": 360}], [{**row, "dec": -91}]]
        for payload in invalid:
            with self.subTest(payload=payload), patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
                response([]), response({"manifest": {"lookup_status": "System Not Found"}}), response(payload),
            ]):
                with self.assertRaises(ValueError):
                    resolve_planet_coordinates("TOI-7094.01")
        with patch("app.catalog_targets.urllib.request.urlopen", side_effect=[
            response([]), response({"manifest": {"lookup_status": "System Not Found"}}), response([]),
        ]):
            self.assertIsNone(resolve_planet_coordinates("TOI-7094.02"))

    def test_candidate_lookup_uses_only_the_remaining_original_deadline(self):
        candidate_alias = aliases({"TOI-7094.01": planet("TOI-7094.01", ["TOI-7094.01"])})
        with patch("app.catalog_targets.time.monotonic", side_effect=[0, 0, 2, 7]), patch(
            "app.catalog_targets.urllib.request.urlopen", side_effect=[response([]), response(candidate_alias),
                response([{"toi": "7094.01", "ra": 338.635274, "dec": 53.61087}])]
        ) as request:
            resolve_planet_coordinates("TOI-7094.01", timeout_seconds=8)
            self.assertEqual([call.kwargs["timeout"] for call in request.call_args_list], [8, 6, 1])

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
