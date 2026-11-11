"""NASA outage regression fixtures; never query the live catalog in tests."""
from contextlib import chdir
import json
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas
import requests

from app.exotic_process import ArchiveDownload, CATALOG_ERROR_PREFIX, NasaCatalogError, archive_text, catalog_query, main
from exotic.api.nea import NASAExoplanetArchive


BASE = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?query="
NAMES = {"select": "pl_name", "from": "ps", "where": "tran_flag = 1 and default_flag = 1",
         "order by": "pl_pubdate desc", "format": "csv"}
OUTAGE = '<?xml version="1.0"?><VOTABLE><INFO name="QUERY_STATUS" value="ERROR">Failed to connect to cx_Oracle</INFO></VOTABLE>'


def response(body, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = body.encode()
    result.encoding = "utf-8"
    return result


class NasaCatalogTests(unittest.TestCase):
    def setUp(self):
        identity = patch("app.exotic_process.resolve_planet_coordinates", side_effect=lambda name: {"planet_name": "TrES-5 b" if name.upper() == "TRES-5 B" else name})
        self.identity = identity.start(); self.addCleanup(identity.stop)
        get = patch("app.exotic_process.requests.get")
        self.get = get.start()
        self.addCleanup(get.stop)
        sleep = patch("app.exotic_process.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        download = patch("app.exotic_process.download_query", side_effect=ValueError("Download also unavailable"))
        self.download = download.start()
        self.addCleanup(download.stop)
        # The saved-table fallback has its own tests in test_nasa_snapshot.py.
        saved = patch("app.exotic_process.saved_catalog", return_value=None)
        saved.start()
        self.addCleanup(saved.stop)

    def test_named_queries_use_verified_aliases_and_quote_apostrophes(self):
        from types import SimpleNamespace
        from urllib.parse import unquote
        for original, canonical in [("HATP-10 b", "WASP-11 b"), ("Teegarden's Star b", "Teegarden's Star b")]:
            self.identity.side_effect = lambda name: {"planet_name": canonical}
            self.get.return_value = response('pl_name\n"' + canonical + '"\n')
            client = SimpleNamespace(planet=original)
            catalog_query(client, BASE, {**NAMES, "where": "tran_flag=1 and pl_name = '" + original + "'"})
            self.assertEqual(client.planet, canonical)
            self.assertIn("pl_name = '" + canonical.replace("'", "''") + "'", unquote(self.get.call_args.args[0]))

    def test_verified_reduction_identity_is_saved_separately_from_source_reports(self):
        from types import SimpleNamespace
        self.identity.side_effect = lambda name: {"planet_name": "WASP-11 b", "host_name": "WASP-11"}
        self.get.return_value = response('pl_name\n"WASP-11 b"\n')
        with tempfile.TemporaryDirectory() as root, patch.dict("os.environ", {"EXORELAY_JOB_ROOT": root}):
            catalog_query(SimpleNamespace(planet="HATP-10 b"), BASE, {**NAMES, "where": "tran_flag=1 and pl_name = 'HATP-10 b'"})
            identity = json.loads((Path(root) / "planet-identity.json").read_text())
            self.assertEqual(identity["requested_name"], "HATP-10 b")
            self.assertEqual(identity["planet_name"], "WASP-11 b")

    def test_retry_reuses_verified_job_identity_even_when_name_service_is_down(self):
        from types import SimpleNamespace
        self.identity.side_effect = OSError("NASA name lookup timed out")
        self.get.return_value = response('pl_name,pl_orbper\n"WASP-39 b",4.0552941\n')
        saved = {"version": 1, "source": "NASA Exoplanet Archive", "requested_name": "WASP-39 b",
                 "planet_name": "WASP-39 b", "host_name": "WASP-39"}
        with tempfile.TemporaryDirectory() as root, patch.dict("os.environ", {"EXORELAY_JOB_ROOT": root}):
            (Path(root) / "planet-identity.json").write_text(json.dumps(saved))
            table = catalog_query(SimpleNamespace(planet="WASP-39 b"), BASE,
                {**NAMES, "select": "pl_name,pl_orbper", "where": "tran_flag=1 and pl_name = 'WASP-39 b'"})
        self.identity.assert_not_called()
        self.get.assert_called_once()
        self.assertEqual(table.iloc[0].to_dict(), {"pl_name": "WASP-39 b", "pl_orbper": 4.0552941})

    def test_verified_alias_cache_accepts_original_or_canonical_name_only(self):
        from types import SimpleNamespace
        self.identity.side_effect = OSError("NASA name lookup timed out")
        self.get.return_value = response('pl_name\n"WASP-11 b"\n')
        saved = {"version": 1, "source": "NASA Exoplanet Archive", "requested_name": "HATP-10 b",
                 "planet_name": "WASP-11 b", "host_name": "WASP-11"}
        with tempfile.TemporaryDirectory() as root, patch.dict("os.environ", {"EXORELAY_JOB_ROOT": root}):
            file = Path(root) / "planet-identity.json"
            for name in ["HATP-10 b", "WASP-11 b"]:
                file.write_text(json.dumps(saved))
                client = SimpleNamespace(planet=name)
                catalog_query(client, BASE, {**NAMES, "where": "tran_flag=1 and pl_name = '" + name + "'"})
                self.assertEqual(client.planet, "WASP-11 b")
            with self.assertRaisesRegex(NasaCatalogError, "identity could not be verified"):
                catalog_query(SimpleNamespace(planet="WASP-39 b"), BASE,
                    {**NAMES, "where": "tran_flag=1 and pl_name = 'WASP-39 b'"})
        self.assertEqual(self.identity.call_count, 1)

    def test_invalid_or_untrusted_identity_cache_requires_fresh_verification(self):
        from types import SimpleNamespace
        saved = {"version": 1, "source": "NASA Exoplanet Archive", "requested_name": "TrES-5 b", "planet_name": "TrES-5 b"}
        self.identity.side_effect = OSError("Name lookup unavailable")
        query = {**NAMES, "where": "tran_flag=1 and pl_name = 'TrES-5 b'"}
        with tempfile.TemporaryDirectory() as root, patch.dict("os.environ", {"EXORELAY_JOB_ROOT": root}):
            file = Path(root) / "planet-identity.json"
            for invalid in [{**saved, "source": "FITS header"}, {**saved, "version": 0},
                            {**saved, "planet_name": "TrES-5"}, {**saved, "requested_name": None}, []]:
                file.write_text(json.dumps(invalid))
                with self.subTest(invalid=invalid), self.assertRaises(NasaCatalogError):
                    catalog_query(SimpleNamespace(planet="TrES-5 b"), BASE, query)
            file.write_text("{broken")
            with self.assertRaises(NasaCatalogError):
                catalog_query(SimpleNamespace(planet="TrES-5 b"), BASE, query)
        self.get.assert_not_called()

    def test_valid_names_preserve_upstream_query_and_table(self):
        self.get.return_value = response('pl_name\n"TrES-5 b"\n"WASP-104 b"\n')
        table = catalog_query(None, BASE, NAMES)
        self.assertEqual(list(table.pl_name), ["TrES-5 b", "WASP-104 b"])
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.get.call_args.kwargs["timeout"], (5, 25))
        self.assertIn("tran_flag%20%3D%201%20and%20default_flag%20%3D%201", self.get.call_args.args[0])
        self.sleep.assert_not_called()
        self.download.assert_not_called()

    def test_actual_http_400_oracle_outage_retries_then_recovers(self):
        self.get.side_effect = [response(OUTAGE, 400), response('pl_name\n"TrES-5 b"\n')]
        table = catalog_query(None, BASE, NAMES)
        self.assertEqual(list(table.pl_name), ["TrES-5 b"])
        self.assertEqual(self.get.call_count, 2)
        self.sleep.assert_called_once_with(2)

    def test_html_empty_and_wrong_schema_are_not_accepted_as_catalogs(self):
        for body in ["<html>Bad Gateway</html>", "", "error\nDatabase offline\n", 'pl_name\n""\n', 'pl_name\n42\n']:
            with self.subTest(body=body):
                self.get.reset_mock()
                self.get.side_effect = None
                self.get.return_value = response(body)
                with self.assertRaises(NasaCatalogError):
                    catalog_query(None, BASE, NAMES)
                self.assertEqual(self.get.call_count, 3)

    def test_all_requested_parameter_columns_are_required_and_values_unchanged(self):
        query = {**NAMES, "select": "pl_name,pl_orbper,st_teff"}
        self.get.side_effect = [response('pl_name\n"TrES-5 b"\n'),
                                response('pl_name,pl_orbper,st_teff\n"TrES-5 b",1.4822446,5171\n')]
        table = catalog_query(None, BASE, query)
        self.assertEqual(table.iloc[0].to_dict(), {"pl_name": "TrES-5 b", "pl_orbper": 1.4822446, "st_teff": 5171})

    def test_network_timeouts_and_server_failures_recover(self):
        self.get.side_effect = [requests.Timeout("fixture"), response("Unavailable", 503), response('pl_name\n"TrES-5 b"\n')]
        self.assertEqual(list(catalog_query(None, BASE, NAMES).pl_name), ["TrES-5 b"])
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [2, 5])

    def test_a_rejected_adql_query_does_not_retry(self):
        self.get.return_value = response("Invalid query", 400)
        with self.assertRaisesRegex(NasaCatalogError, "HTTP 400"):
            catalog_query(None, BASE, NAMES)
        self.assertEqual(self.get.call_count, 1)
        self.sleep.assert_not_called()
        self.download.assert_not_called()

    def test_persistent_tap_outage_uses_validated_download(self):
        self.get.return_value = response(OUTAGE, 400)
        expected = pandas.DataFrame({"pl_name": ["TrES-5 b"]})
        self.download.side_effect = None
        self.download.return_value = expected
        self.assertIs(catalog_query(None, BASE, NAMES), expected)
        self.assertEqual(self.get.call_count, 3)
        self.download.assert_called_once_with(None, NAMES, True)

    def test_http_error_with_valid_looking_csv_is_rejected(self):
        self.get.return_value = response('pl_name\n"TrES-5 b"\n', 503)
        with self.assertRaises(NasaCatalogError):
            catalog_query(None, BASE, NAMES)

    def test_valid_empty_results_and_null_scientific_values_are_preserved(self):
        self.get.return_value = response("pl_name,pl_orbper\n")
        query = {**NAMES, "select": "pl_name,pl_orbper"}
        self.assertTrue(catalog_query(None, BASE, query).empty)
        self.get.return_value = response('pl_name,pl_orbper\n"TrES-5 b",\n')
        self.assertTrue(pandas.isna(catalog_query(None, BASE, query).iloc[0].pl_orbper))

    def test_text_mode_is_validated_before_returning_original_csv(self):
        text = 'pl_name\n"TrES-5 b"\n'
        self.get.return_value = response(text)
        self.assertEqual(catalog_query(None, BASE, NAMES, dataframe=False), text)
        self.get.return_value = response(OUTAGE, 400)
        with self.assertRaises(NasaCatalogError):
            catalog_query(None, BASE, NAMES, dataframe=False)

    def test_pinned_exotic_no_longer_crashes_or_overwrites_cache_during_outage(self):
        self.get.return_value = response(OUTAGE, 400)
        client = NASAExoplanetArchive(planet="TrES-5 b")
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "pl_names.json"
            file.write_text(json.dumps({"tres5b": "TrES-5 b"}))
            original = file.read_bytes()
            with patch.object(NASAExoplanetArchive, "_tap_query", catalog_query):
                with self.assertRaisesRegex(NasaCatalogError, "temporarily unavailable"):
                    client.planet_names(filename=str(file))
            self.assertEqual(file.read_bytes(), original)
        # The upstream tenacity wrappers must not multiply our bounded attempts.
        self.assertEqual(self.get.call_count, 3)

    def test_pinned_exotic_writes_only_validated_planet_names(self):
        self.get.side_effect = [response(OUTAGE, 400), response('pl_name\n"TrES-5 b"\n')]
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "pl_names.json"
            with patch.object(NASAExoplanetArchive, "_tap_query", catalog_query):
                NASAExoplanetArchive(planet="TrES-5 b").planet_names(filename=str(file))
            self.assertEqual(json.loads(file.read_text()), {"tres5b": "TrES-5 b"})

    def test_nested_upstream_catalog_retries_still_stop_after_three_requests(self):
        self.get.return_value = response(OUTAGE, 400)
        with patch.object(NASAExoplanetArchive, "_tap_query", catalog_query), \
                patch("exotic.api.nea.os.path.exists", return_value=False):
            with self.assertRaises(NasaCatalogError):
                NASAExoplanetArchive(planet="TrES-5 b").planet_info()
        self.assertEqual(self.get.call_count, 3)

    def test_launcher_keeps_upstream_cli_and_exits_cleanly_on_catalog_error(self):
        original = NASAExoplanetArchive._tap_query
        original_scrape = NASAExoplanetArchive._new_scrape
        try:
            with patch("app.exotic_process.runpy.run_module", side_effect=NasaCatalogError("fixture")) as run, \
                    patch("builtins.print") as log:
                self.assertEqual(main(), 1)
                run.assert_called_once_with("exotic.exotic", run_name="exotic.exotic")
                log.assert_any_call("EXOPLANET_WORLD_STAGE: 20\tLoading EXOTIC libraries and reference data", flush=True)
                log.assert_called_with(CATALOG_ERROR_PREFIX + "fixture", flush=True)
                self.assertIs(NASAExoplanetArchive._tap_query, catalog_query)
        finally:
            NASAExoplanetArchive._tap_query = original
            NASAExoplanetArchive._new_scrape = original_scrape


EXPORT = '''# This file was produced by the NASA Exoplanet Archive
loc_rowid,pl_name,hostname,tran_flag,default_flag,pl_pubdate,pl_orbper,st_teff
1,TrES-5 b,TrES-5,1,1,2011-11,1.4822446,5171
2,TrES-5 b,TrES-5,1,0,2021-01,1.48224686,
3,TrES-5 b,TrES-5,1,0,2019-02,1.48224659,5180
4,WASP-104 b,WASP-104,1,1,2014-05,1.7554,5450
5,11 Com b,11 Com,0,1,2023-12,323.21,4874
'''
WORKSPACE = "2026.10.18_13.57.30_955069/TblView/2026.10.18_13.57.30_955069"
PAGE = f"tblView = new TblView ('icetable', '{WORKSPACE}', '/cgi-bin/IceTable/nph-iceTbl', 'PS');"
METADATA = json.dumps({"tblPaths": {"PS": "/exodata/vmexoweb2/ExoTables/PS.tbl"}})


class ArchiveDownloadTests(unittest.TestCase):
    def setUp(self):
        identity = patch("app.exotic_process.resolve_planet_coordinates", side_effect=lambda name: {"planet_name": "TrES-5 b" if name.upper() == "TRES-5 B" else name})
        self.identity = identity.start(); self.addCleanup(identity.stop)
        read = patch("app.exotic_process.archive_text", side_effect=[PAGE, METADATA, EXPORT])
        self.read = read.start()
        self.addCleanup(read.stop)
        saved = patch("app.exotic_process.saved_catalog", return_value=None)
        saved.start()
        self.addCleanup(saved.stop)

    def test_filters_and_publication_order_preserve_original_numeric_values(self):
        download = ArchiveDownload()
        query = {**NAMES, "select": "pl_name,pl_orbper,st_teff", "where": "tran_flag=1 and pl_name = 'TrES-5 b'"}
        table = download.query(query)
        self.assertEqual(list(table.pl_orbper), [1.48224686, 1.48224659, 1.4822446])
        self.assertTrue(pandas.isna(table.iloc[0].st_teff))
        self.assertEqual(list(table.columns), ["pl_name", "pl_orbper", "st_teff"])
        default = download.query({**query, "where": "tran_flag = 1 and default_flag = 1 and pl_name = 'TrES-5 b'"})
        self.assertEqual(default.iloc[0].to_dict(), {"pl_name": "TrES-5 b", "pl_orbper": 1.4822446, "st_teff": 5171})
        self.assertEqual(list(download.query(NAMES).pl_name), ["WASP-104 b", "TrES-5 b"])
        self.assertEqual(self.read.call_count, 3)
        params = self.read.call_args.args[1]
        self.assertEqual(params["rows"], "all")
        self.assertEqual(params["format"], "csv")
        self.assertIn("default_flag", params["columns"])

    def test_unsupported_queries_never_fall_back_to_approximate_results(self):
        queries = [{**NAMES, "from": "pscomppars"}, {**NAMES, "where": "hostname like 'TrES%'"},
                   {**NAMES, "select": "*"}, {**NAMES, "order by": "pl_orbper"},
                   {**NAMES, "format": "json"}, {**NAMES, "where": "tran_flag=1 or default_flag=1"}]
        for query in queries:
            with self.subTest(query=query), self.assertRaises(ValueError):
                ArchiveDownload().query(query)
        self.read.assert_not_called()

    def test_invalid_exports_are_rejected_without_populating_cache(self):
        bad = ["<html>Bad gateway</html>", "pl_name\nTrES-5 b\n", EXPORT.replace(",1,1,2011", ",,1,2011"),
               EXPORT.replace("1,TrES-5 b,", "1,,"), EXPORT.replace(",0,1,2023", ",2,1,2023")]
        for export in bad:
            with self.subTest(export=export):
                self.read.side_effect = [PAGE, METADATA, export]
                download = ArchiveDownload()
                with self.assertRaises(ValueError):
                    download.query(NAMES)
                self.assertIsNone(download.table)

    def test_unknown_planet_stays_empty_without_guessing_a_name(self):
        table = ArchiveDownload().query({**NAMES, "where": "tran_flag=1 and pl_name = 'Unknown b'"})
        self.assertTrue(table.empty)

    def test_null_publication_dates_sort_first_and_equal_dates_keep_source_order(self):
        self.read.side_effect = [PAGE, METADATA, EXPORT.replace("2021-01", "").replace("2011-11", "2019-02")]
        table = ArchiveDownload().query({**NAMES, "select": "pl_name,pl_orbper",
                                        "where": "tran_flag=1 and pl_name = 'TrES-5 b'"})
        self.assertEqual(list(table.pl_orbper), [1.48224686, 1.4822446, 1.48224659])

    def test_pinned_exotic_normalizes_name_and_selects_published_parameters_itself(self):
        def export(path, params):
            if path.endswith("nph-tblView"):
                return PAGE
            if path.endswith("nph-download"):
                return METADATA
            columns = params["columns"].split(",")
            default = {column: 1.0 for column in columns}
            default.update(pl_name="TrES-5 b", hostname="TrES-5", tran_flag=1, default_flag=1,
                           pl_pubdate="2011-11", pl_orbper=1.4822446, st_teff=5171)
            latest = {**default, "default_flag": 0, "pl_pubdate": "2025-11",
                      "pl_orbper": 1.48224686, "st_teff": None}
            return pandas.DataFrame([default, latest], columns=columns).to_csv(index=False)

        self.read.side_effect = export
        with tempfile.TemporaryDirectory() as directory, chdir(directory), \
                patch.object(NASAExoplanetArchive, "_tap_query", catalog_query), \
                patch("app.exotic_process.requests.get", return_value=response(OUTAGE, 400)) as get, \
                patch("app.exotic_process.time.sleep"):
            name, candidate, parameters = NASAExoplanetArchive(planet="TRES-5 b").planet_info()
            self.assertEqual(name, "TrES-5 b")
            self.assertFalse(candidate)
            self.assertEqual(parameters["pPer"], 1.48224686)
            self.assertEqual(parameters["teff"], 5171)
            self.assertEqual(json.loads(Path("eaConf.json").read_text())[0]["pl_pubdate"], "2025-11")
            self.assertEqual(json.loads(Path("pl_names.json").read_text()), {"tres5b": "TrES-5 b"})
        self.assertEqual(get.call_count, 3)
        # Names and full parameters each download once; the all-publications
        # query reuses the latter. EXOTIC still fills the missing temperature.
        self.assertEqual(self.read.call_count, 4)

    def test_failed_parameter_export_stops_with_catalog_error_after_names_succeed(self):
        client = NASAExoplanetArchive(planet="TrES-5 b")
        with patch("app.exotic_process.requests.get", return_value=response(OUTAGE, 400)), \
                patch("app.exotic_process.time.sleep"):
            catalog_query(client, BASE, NAMES)
            self.read.side_effect = requests.Timeout("fixture")
            with self.assertRaises(NasaCatalogError):
                catalog_query(client, BASE, {**NAMES, "select": "pl_name,pl_newcolumn"})

    def test_download_mode_is_reused_for_subsequent_queries_and_text_mode(self):
        client = NASAExoplanetArchive(planet="TrES-5 b")
        with patch("app.exotic_process.requests.get", return_value=response(OUTAGE, 400)) as get, \
                patch("app.exotic_process.time.sleep"):
            names = catalog_query(client, BASE, NAMES)
            text = catalog_query(client, BASE, {**NAMES, "select": "pl_name,pl_orbper,st_teff",
                                 "where": "tran_flag=1 and pl_name = 'TrES-5 b'"}, dataframe=False)
        self.assertEqual(list(names.pl_name), ["WASP-104 b", "TrES-5 b"])
        self.assertEqual(list(pandas.read_csv(StringIO(text)).pl_orbper), [1.48224686, 1.48224659, 1.4822446])
        self.assertEqual(get.call_count, 3)
        self.assertEqual(self.read.call_count, 3)

    def test_new_columns_refresh_export_in_same_public_workspace(self):
        client = ArchiveDownload()
        client.query(NAMES)
        self.read.side_effect = None
        self.read.return_value = EXPORT
        with self.assertRaises(ValueError):
            client.query({**NAMES, "select": "pl_name,pl_missing"})
        self.assertEqual(self.read.call_count, 4)
        self.assertEqual(self.read.call_args.args[0], "/cgi-bin/IceTable/nph-iceTblDownload")

    def test_broken_workspace_and_wrong_table_are_rejected(self):
        for page, metadata in [("<html>Unavailable</html>", METADATA),
                               (PAGE.replace(WORKSPACE, "../private"), METADATA),
                               (PAGE, json.dumps({"tblPaths": {"PS": "/other/pscomppars.tbl"}}))]:
            with self.subTest(page=page, metadata=metadata):
                self.read.side_effect = [page, metadata]
                with self.assertRaises(ValueError):
                    ArchiveDownload().query(NAMES)

    def test_export_reads_are_bounded_and_http_errors_are_rejected(self):
        # Exercise the real HTTP boundary, without making network calls.
        from app import exotic_process
        with patch("app.exotic_process.requests.get") as get:
            stream = get.return_value.__enter__.return_value
            stream.iter_content.return_value = [b"pl_name\n", b"TrES-5 b\n"]
            self.assertEqual(archive_text("/test", {"format": "csv"}), "pl_name\nTrES-5 b\n")
            self.assertEqual(get.call_args.kwargs["timeout"], (5, 25))
            self.assertTrue(get.call_args.kwargs["stream"])
            stream.raise_for_status.side_effect = requests.HTTPError("503")
            with self.assertRaises(requests.HTTPError):
                archive_text("/test", {})
            stream.raise_for_status.side_effect = None
            stream.iter_content.return_value = [b"12345"]
            with patch.object(exotic_process, "DOWNLOAD_LIMIT", 4), self.assertRaises(ValueError):
                archive_text("/test", {})
