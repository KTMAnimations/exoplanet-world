"""NASA coordinates for catalogue hosts: matching, weekly cache and failure handling."""
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

from app import archive_host_positions as positions
from app.lco_host_catalog import catalog

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "noirlab" / "nasa-positions.json").read_text())
NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)


class MatchingTests(unittest.TestCase):
    def test_confirmed_and_toi_rows_map_to_catalogue_keys(self):
        found = positions.build_positions(FIXTURE["confirmed"], FIXTURE["toi"], catalog()[2])
        self.assertEqual(found["wasp19"], [148.4167672, -45.6591078])
        self.assertIn("gj1214", found)
        self.assertIn("hd189733", found)
        hosts = catalog()[1]
        self.assertTrue(set(found) <= set(hosts))
        for row in FIXTURE["toi"]:
            key = catalog()[2].get(positions.host_key(f"TOI-{row['toipfx']}"))
            if row["tfopwg_disp"] in ("FP", "FA") and key and key not in {k for k, h in hosts.items() if h["status"] == "confirmed"}:
                self.assertNotIn(key, found, row)

    def test_unknown_invalid_and_conflicting_rows_are_dropped(self):
        aliases = catalog()[2]
        rows = [{"hostname": "WASP-19", "ra": 148.4167672, "dec": -45.6591078},
                {"hostname": "WASP-19", "ra": 148.6, "dec": -45.6591078},  # 7.7 arcmin away: not trusted.
                {"hostname": "WASP-4", "ra": None, "dec": -42.06},
                {"hostname": "WASP-18", "ra": 400, "dec": -45.6},
                {"hostname": "Not A Catalogue Star", "ra": 1, "dec": 1}]
        self.assertEqual(positions.build_positions(rows, [], aliases), {})
        agreeing = rows[:1] + [{"hostname": "WASP-19", "ra": 148.4168, "dec": -45.6591}]
        self.assertEqual(positions.build_positions(agreeing, [], aliases), {"wasp19": [148.4167672, -45.6591078]})

    def test_confirmed_positions_win_over_toi_rows(self):
        confirmed = [{"hostname": "WASP-19", "ra": 148.4167672, "dec": -45.6591078}]
        toi = [{"toipfx": "655", "tid": 35516889, "tfopwg_disp": "KP", "ra": 150.0, "dec": -45.0}]
        self.assertEqual(positions.build_positions(confirmed, toi, catalog()[2])["wasp19"], [148.4167672, -45.6591078])
        self.assertEqual(positions.build_positions([], toi, catalog()[2])["wasp19"], [150.0, -45.0])
        mixed = [{"toipfx": "655", "tid": 1, "tfopwg_disp": "PC", "ra": 150.0, "dec": -45.0}]  # TOI and TIC name two hosts.
        self.assertEqual(positions.build_positions([], mixed, {"toi655": "wasp19", "tic1": "other"}), {})


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": self.directory.name})
        self.environment.start()
        positions._cache.update(stamp=None, positions=None)
        confirmed = FIXTURE["confirmed"] * 200
        tois = FIXTURE["toi"] * 300
        many = {key: [10.0, -10.0] for key in list(catalog()[1])[:1500]}
        self.tables = {"confirmed": confirmed, "toi": tois}
        self.built = patch.object(positions, "build_positions", side_effect=lambda c, t, a: {**many, "wasp19": [148.4167672, -45.6591078]})
        self.built.start()
        self.calls = []

    def tearDown(self):
        self.built.stop()
        self.environment.stop()
        positions._cache.update(stamp=None, positions=None)
        self.directory.cleanup()

    def fetch(self, sql):
        self.calls.append(sql)
        return self.tables["confirmed" if "pscomppars" in sql else "toi"]

    def test_saves_once_a_week(self):
        self.assertTrue(positions.refresh_positions(self.fetch, NOW))
        path = Path(self.directory.name) / "archive-host-positions.json"
        saved = json.loads(path.read_text())
        self.assertEqual((saved["version"], saved["source"]), (1, positions.SOURCE))
        self.assertEqual(positions.position("wasp19"), (148.4167672, -45.6591078))
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(positions.refresh_positions(self.fetch, NOW + timedelta(days=6)))
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(positions.refresh_positions(self.fetch, NOW + timedelta(days=8)))
        self.assertEqual(len(self.calls), 4)

    def test_failures_keep_the_last_good_copy(self):
        positions.refresh_positions(self.fetch, NOW)
        before = (Path(self.directory.name) / "archive-host-positions.json").read_text()

        def broken(sql):
            raise OSError("offline")

        self.assertFalse(positions.refresh_positions(broken, NOW + timedelta(days=8)))
        self.tables["toi"] = FIXTURE["toi"]  # Too few rows for a complete table.
        self.assertFalse(positions.refresh_positions(self.fetch, NOW + timedelta(days=8)))
        self.assertEqual((Path(self.directory.name) / "archive-host-positions.json").read_text(), before)
        self.assertEqual(positions.position("wasp19"), (148.4167672, -45.6591078))

    def test_too_few_matches_are_not_saved(self):
        self.built.stop()
        with patch.object(positions, "build_positions", return_value={"wasp19": [1, 1]}):
            self.assertFalse(positions.refresh_positions(self.fetch, NOW))
        self.built.start()
        self.assertEqual(positions.positions(), {})

    def test_unreadable_or_other_version_files_give_no_positions(self):
        path = Path(self.directory.name) / "archive-host-positions.json"
        path.write_text("{")
        self.assertEqual(positions.positions(), {})
        path.write_text(json.dumps({"version": 99, "positions": {"wasp19": [1, 1]}}))
        self.assertEqual(positions.positions(), {})
        path.write_text(json.dumps({"version": 1, "positions": {"wasp19": [1, 1], "bad": [500, 1], "short": [1]}}))
        self.assertEqual(positions.positions(), {"wasp19": (1.0, 1.0)})

    def test_fetch_table_asks_nasa_tap_for_json(self):
        requested = []

        def opener(url, timeout):
            requested.append((url, timeout))
            return io.BytesIO(b'[{"hostname": "WASP-19", "ra": 148.4, "dec": -45.6}]')

        rows = positions.fetch_table(positions.QUERIES["confirmed"], opener)
        self.assertEqual(rows, [{"hostname": "WASP-19", "ra": 148.4, "dec": -45.6}])
        url, timeout = requested[0]
        self.assertTrue(url.startswith(positions.SOURCE + "?"))
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["format"], ["json"])
        self.assertEqual(query["query"], ["select hostname,ra,dec from pscomppars where tran_flag=1"])
        self.assertEqual(timeout, 30)


if __name__ == "__main__":
    unittest.main()
