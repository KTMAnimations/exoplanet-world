"""retries keep pinned exotic selection"""
from contextlib import chdir
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas
import requests
from exotic.api.nea import NASAExoplanetArchive

from app.exotic_catalog_cache import (
    COLUMNS, FRESH_SECONDS, MAX_AGE_SECONDS, SELECTION, SOURCE, cached_catalog_scrape, complete_atmosphere,
)
from app.exotic_process import ArchiveDownload, NasaCatalogError, catalog_query, saved_planet_identity


class CompositeAtmosphereTests(unittest.TestCase):
    def setUp(self):
        self.name = "EPIC 206317286 b"
        self.host = "EPIC 206317286"
        self.star = dict(pl_name=self.name, hostname=self.host, tran_flag=1, st_teff=4752, st_tefferr1=138,
                         st_tefferr2=-138, st_tefflim=0, st_logg=4.596, st_loggerr1=.15, st_loggerr2=-.15, st_logglim=0,
                         st_met=.019, st_meterr1=.235, st_meterr2=-.235, st_metlim=0, st_metratio="[Fe/H]",
                         pl_orbper=1.58252, pl_tranmid=2457011.3327)
        planet = dict.fromkeys(COLUMNS, float("nan"))
        planet.update(pl_name=self.name, hostname=self.host, tran_flag=1, default_flag=0, pl_pubdate="2019-09",
                      pl_orbper=1.58316, pl_tranmid=2456978.0822, pl_ratdor=6.1, pl_ratror=.0168, pl_trandep=.03,
                      pl_radj=.109, st_rad=.669, st_mass=.711, ra=337.6178427, dec=-7.972456)
        self.table = pandas.DataFrame([planet, {**planet, "default_flag": 1, "pl_pubdate": "2019-07",
                                                "pl_orbper": 1.58252, "pl_tranmid": 2457011.3327}])
        self.client = NASAExoplanetArchive(planet=self.name)
        self.client._archive_download = ArchiveDownload()
        self.client._archive_download.table = self.table
        self.get = self.enterContext(patch("app.exotic_catalog_cache.requests.get"))
        self.get.return_value.json.return_value = [self.star]

    def test_exotic_supplies_only_missing_stellar_measurements_and_keeps_them_for_retries(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory), \
                patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": directory}), \
                patch.object(NASAExoplanetArchive, "_tap_query", catalog_query), \
                patch.object(NASAExoplanetArchive, "_new_scrape", cached_catalog_scrape(
                    NASAExoplanetArchive._new_scrape, NasaCatalogError, saved_planet_identity)):
            self.client.planet = "K2-303 b"
            Path("planet-identity.json").write_text(json.dumps({"version": 1, "source": SOURCE,
                "planet_name": self.name, "host_name": self.host, "requested_name": self.client.planet}))
            result = self.client.planet_info()
            self.assertEqual(result[0], self.name)
            self.assertFalse(result[1])
            fit = result[2]
            self.assertEqual((fit["pPer"], fit["midT"], fit["aRs"]), (1.58316, 2456978.0822, 6.1))
            self.assertEqual((fit["teff"], fit["logg"], fit["met"]), (4752, 4.596, .019))
            self.assertEqual((fit["teffUncNeg"], fit["loggUncPos"]), (-138, .15))
            self.assertTrue(self.table.st_teff.isna().all())
            source = json.loads(Path("nasa-parameters.json").read_text())["stellar_composite"]
            self.assertEqual(source["fields"], ["st_teff", "st_logg", "st_met"])
            self.assertEqual(source["table"], "pscomppars")
            self.assertEqual(NASAExoplanetArchive(planet="K2-303 b").planet_info(), result)
            self.get.assert_called_once()
            self.assertIn("from pscomppars where pl_name = 'EPIC 206317286 b'", self.get.call_args.kwargs["params"]["query"])

    def test_complete_planets_and_other_published_rows_are_unchanged(self):
        self.table.loc[1, ["st_teff", "st_logg", "st_met"]] = [6000, 4.3, -.4]
        self.assertIs(complete_atmosphere(self.client, self.table, NasaCatalogError), self.table)
        self.get.assert_not_called()
        self.table.loc[1, "st_logg"] = float("nan")
        result = complete_atmosphere(self.client, self.table, NasaCatalogError)
        self.assertEqual(result.loc[1, "st_teff"], 6000)
        self.assertEqual(result.loc[1, "st_met"], -.4)
        self.assertTrue(pandas.isna(result.loc[0, "st_teff"]))
        self.assertEqual(result.loc[0, "st_logg"], 4.596)

    def test_composite_lookup_refuses_limits_alias_mixups_and_ambiguous_rows(self):
        cases = [[], [self.star, self.star], [{}]]
        for change in ({"hostname": "Other"}, {"pl_name": "EPIC 206317286 c"}, {"tran_flag": 0},
                       {"st_teff": float("nan")}, {"st_logg": None}, {"st_logglim": 1}, {"st_tefferr2": 0}):
            cases.append([{**self.star, **change}])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(NasaCatalogError):
                self.get.return_value.json.return_value = rows
                complete_atmosphere(self.client, self.table, NasaCatalogError)
        self.get.side_effect = requests.Timeout()
        with self.assertRaisesRegex(NasaCatalogError, "temporarily unavailable"):
            complete_atmosphere(self.client, self.table, NasaCatalogError)


class CatalogSnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        context = chdir(self.root)
        context.__enter__(); self.addCleanup(context.__exit__, None, None, None)
        environment = patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": str(self.root)})
        environment.start(); self.addCleanup(environment.stop)
        self.identity = {"planet_name": "WASP-39 b", "host_name": "WASP-39"}
        self.verified = Mock(return_value=self.identity)
        self.row = dict.fromkeys(COLUMNS, 1.0)
        self.row.update(pl_name="WASP-39 b", hostname="WASP-39", tran_flag=1,
                        pl_pubdate="2024-08", pl_orbper=4.0552842, pl_tranmid=2459783.5015,
                        pl_ratdor=11.39, pl_orbincl=87.7369, ra=217.3266477, dec=-3.4444994,
                        st_teff=5326.6, pl_orbpererr1=3.5e-6, pl_orbpererr2=-3.5e-6,
                        pl_trandep=2.34348052, pl_trandeperr1=0.02298713, pl_trandeperr2=-0.02298713)
        self.file = self.root / "eaConf.json"
        self.file.write_text(json.dumps([self.row]))
        self.client = SimpleNamespace(planet="WASP-39 b")
        self.original = Mock(side_effect=NasaCatalogError("HTTP 526, both services down"))
        self.scrape = cached_catalog_scrape(self.original, NasaCatalogError, self.verified)

    def test_existing_job_retries_without_network_and_keeps_exact_upstream_parameters(self):
        before = self.file.read_bytes(), self.file.stat().st_mtime_ns
        expected = NASAExoplanetArchive()
        expected._get_params(self.row.copy())
        with patch.object(NASAExoplanetArchive, "_new_scrape", self.scrape):
            client = NASAExoplanetArchive(planet="WASP-39 b")
            name, candidate, actual = client.planet_info()
        self.assertEqual((name, candidate), ("WASP-39 b", False))
        self.assertEqual(actual, expected.pl_dict)
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mtime_ns), before)
        self.original.assert_not_called()
        snapshot = json.loads((self.root / "nasa-parameters.json").read_text())
        self.assertEqual(snapshot["retrieved_at"], self.file.stat().st_mtime)
        self.assertEqual(snapshot["selection"], SELECTION)
        self.assertEqual(snapshot["rows"], [self.row])

    def test_older_snapshot_attempts_live_refresh_then_recovers_during_outage(self):
        retrieved = time.time() - 2 * FRESH_SECONDS
        os.utime(self.file, (retrieved, retrieved))
        self.assertEqual(self.scrape(self.client), ("WASP-39 b", False))
        self.original.assert_called_once_with(self.client, filename="eaConf.json")
        saved = json.loads((self.root / "nasa-parameters.json").read_text())
        self.assertEqual(saved["retrieved_at"], retrieved)

    def test_successful_refresh_replaces_old_selection_and_records_new_retrieval(self):
        retrieved = time.time() - 2 * FRESH_SECONDS
        os.utime(self.file, (retrieved, retrieved))
        fresh = {**self.row, "pl_orbper": 4.0552941}
        def refresh(client, filename):
            Path(filename).write_text(json.dumps([fresh]))
            return client.planet, False
        self.original.side_effect = refresh
        self.scrape(self.client)
        saved = json.loads((self.root / "nasa-parameters.json").read_text())
        self.assertEqual(saved["rows"], [fresh])
        self.assertGreater(saved["retrieved_at"], retrieved + FRESH_SECONDS)

    def test_old_or_future_snapshot_cannot_be_used(self):
        for retrieved in [time.time() - MAX_AGE_SECONDS - 10, time.time() + 100]:
            with self.subTest(retrieved=retrieved):
                os.utime(self.file, (retrieved, retrieved))
                with self.assertRaises(NasaCatalogError):
                    self.scrape(self.client)

    def test_wrong_planet_host_missing_columns_invalid_numbers_and_partial_rows_are_rejected(self):
        rows = [[{**self.row, "pl_name": "WASP-39 c"}], [{**self.row, "hostname": "Other"}],
                [{k: v for k, v in self.row.items() if k != "pl_orbpererr1"}],
                [{**self.row, "pl_orbper": float("nan")}], [{**self.row, "ra": 360}],
                [{**self.row, "tran_flag": True}], [{**self.row, "tran_flag": 0}],
                [{**self.row, "pl_tranmid": "2459783.5015"}], [], [self.row, self.row]]
        for invalid in rows:
            with self.subTest(invalid=invalid):
                self.file.write_text(json.dumps(invalid))
                with self.assertRaises(NasaCatalogError):
                    self.scrape(self.client)

    def test_unverified_identity_and_another_planet_require_live_lookup(self):
        for identity in [None, {"planet_name": "WASP-39 c", "host_name": "WASP-39"}]:
            self.verified.return_value = identity
            with self.subTest(identity=identity), self.assertRaises(NasaCatalogError):
                self.scrape(self.client)

    def test_snapshot_restores_deleted_eaconf_without_changing_retrieval_date(self):
        self.scrape(self.client)
        snapshot_path = self.root / "nasa-parameters.json"
        saved = json.loads(snapshot_path.read_text())
        self.file.unlink()
        self.scrape(self.client)
        self.assertEqual(json.loads(self.file.read_text()), [self.row])
        self.assertEqual(json.loads(snapshot_path.read_text())["retrieved_at"], saved["retrieved_at"])
        self.original.assert_not_called()

    def test_invalid_manifest_never_falls_back_to_retimestamped_eaconf(self):
        saved = {"version": 1, "source": SOURCE, "selection": SELECTION,
                 "retrieved_at": time.time(), "rows": [self.row]}
        path = self.root / "nasa-parameters.json"
        for invalid in [{**saved, "source": "Unverified"}, {**saved, "version": 0},
                        {**saved, "selection": "Other version"},
                        {**saved, "retrieved_at": time.time() - MAX_AGE_SECONDS - 10},
                        {**saved, "rows": []}, []]:
            with self.subTest(invalid=invalid):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(NasaCatalogError):
                    self.scrape(self.client)

    def test_corrupt_oversized_and_symlinked_cache_files_are_not_used(self):
        self.file.write_text("{broken")
        with self.assertRaises(NasaCatalogError):
            self.scrape(self.client)
        self.file.write_text(" " * (64 * 1024 + 1))
        with self.assertRaises(NasaCatalogError):
            self.scrape(self.client)
        other = self.root / "other.json"
        other.write_text(json.dumps([self.row]))
        self.file.unlink()
        self.file.symlink_to(other)
        with self.assertRaises(NasaCatalogError):
            self.scrape(self.client)

    def test_cache_write_failure_preserves_success_and_does_not_refresh_legacy_age(self):
        retrieved = self.file.stat().st_mtime_ns
        with patch("app.exotic_catalog_cache.atomic_json", side_effect=OSError("Disk full")):
            self.assertEqual(self.scrape(self.client), ("WASP-39 b", False))
        self.assertEqual(self.file.stat().st_mtime_ns, retrieved)
        self.original.assert_not_called()
        os.utime(self.file, (time.time() - MAX_AGE_SECONDS - 10,) * 2)
        self.original.side_effect = None
        self.original.return_value = "WASP-39 b", False
        with patch("app.exotic_catalog_cache.atomic_json", side_effect=OSError("Disk full")):
            self.assertEqual(self.scrape(self.client), ("WASP-39 b", False))

    def test_non_catalog_errors_are_not_hidden_by_stale_cache(self):
        retrieved = time.time() - 2 * FRESH_SECONDS
        os.utime(self.file, (retrieved, retrieved))
        self.original.side_effect = RuntimeError("Actual processing bug")
        with self.assertRaisesRegex(RuntimeError, "Actual processing bug"):
            self.scrape(self.client)

    def test_files_outside_job_and_other_filenames_are_not_used_as_cache(self):
        for filename in [str(self.root.parent / "eaConf.json"), "other.json"]:
            with self.subTest(filename=filename), self.assertRaises(NasaCatalogError):
                self.scrape(self.client, filename=filename)

    def test_installing_wrapper_twice_is_idempotent(self):
        self.assertIs(cached_catalog_scrape(self.scrape, NasaCatalogError, self.verified), self.scrape)
