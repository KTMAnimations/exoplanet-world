"""NASA's saved PS table: refreshed while NASA answers, used only while it is offline."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from app import exotic_process, nasa_snapshot
from app.exotic_process import NasaCatalogError, catalog_query

BASE = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?query="
HEADER = ",".join(nasa_snapshot.COLUMNS)


def row(**values):
    defaults = {"tran_flag": 1, "default_flag": 1, "pl_pubdate": "2011-11"}
    return ",".join(str({**defaults, **values}.get(column, "")) for column in nasa_snapshot.COLUMNS)


TABLE = "\n".join([
    HEADER,
    row(pl_name="TrES-5 b", hostname="TrES-5", pl_orbper=1.4822446, st_teff=5171),
    row(pl_name="TrES-5 b", hostname="TrES-5", default_flag=0, pl_pubdate="2021-01", pl_orbper=1.48224686),
    row(pl_name="WASP-39 b", hostname="WASP-39", pl_orbper=4.0552941, st_teff=5400),
]) + "\n"
SCRAPE = {"select": "pl_name,hostname,pl_orbper,st_teff", "from": "ps", "order by": "pl_pubdate desc", "format": "csv",
          "where": "tran_flag = 1 and default_flag = 1 and pl_name = 'TrES-5 b'"}


def response(body, status=200, headers=None):
    result = requests.Response()
    result.status_code = status
    result._content = body.encode()
    result.encoding = "utf-8"
    result.headers.update(headers or {})
    return result


def saved_response(body=TABLE, retrieved=None, checksum=None):
    return response(body, headers={"x-exoplanet-world-retrieved-at": repr(time.time() - 3600 if retrieved is None else retrieved),
                                   "x-exoplanet-world-sha256": checksum or hashlib.sha256(body.encode()).hexdigest()})


class Stream:
    def __init__(self, body, status=200):
        self.body, self.status = body.encode(), status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(str(self.status))

    def iter_content(self, chunk_size):
        yield from (self.body[index:index + chunk_size] for index in range(0, len(self.body), chunk_size))


class SavedTableTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp()) / "nasa-ps"
        rows = patch.object(nasa_snapshot, "MIN_ROWS", 2)
        rows.start(); self.addCleanup(rows.stop)

    def refresh(self, body, status=200):
        with patch("requests.get", return_value=Stream(body, status)) as get:
            return nasa_snapshot.refresh(self.directory), get

    def test_refresh_saves_named_copies_and_keeps_the_last_good_one(self):
        self.assertTrue(nasa_snapshot.due(self.directory))
        saved, get = self.refresh(TABLE)
        self.assertTrue(saved)
        self.assertIn("from ps where tran_flag = 1", get.call_args.kwargs["params"]["query"])
        path, metadata = nasa_snapshot.saved(self.directory)
        self.assertEqual(path.read_text(), TABLE)
        self.assertEqual(path.name, f"ps-{metadata['sha256'][:16]}.csv")
        self.assertFalse(nasa_snapshot.due(self.directory))
        # NASA's maintenance page, an error and a table missing columns never replace it.
        for body, status in (("<html>Under Maintenance</html>", 503), ("<html>Under Maintenance</html>", 200),
                             ("pl_name,tran_flag\nTrES-5 b,1\nWASP-39 b,1\n", 200)):
            self.assertFalse(self.refresh(body, status)[0])
            self.assertEqual(nasa_snapshot.saved(self.directory)[0], path)
        second, third = TABLE.replace("5171", "5172"), TABLE.replace("5171", "5173")
        self.refresh(second)
        self.refresh(third)
        current = nasa_snapshot.saved(self.directory)[0]
        self.assertEqual(current.read_text(), third)
        self.assertEqual(sorted(p.read_text() for p in self.directory.glob("ps-*.csv")), sorted([second, third]))

    def test_copies_older_than_thirty_days_are_not_served(self):
        self.refresh(TABLE)
        later = time.time() + nasa_snapshot.MAX_AGE_SECONDS + 60
        self.assertIsNone(nasa_snapshot.saved(self.directory, later))
        self.assertTrue(nasa_snapshot.due(self.directory, time.time() + nasa_snapshot.REFRESH_SECONDS))

    def test_worker_serves_the_saved_copy_with_its_checksum(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": root, "EXORELAY_WORKER_TOKEN": "fixture-token"}):
            from fastapi.testclient import TestClient
            from app import main
            client = TestClient(main.app)
            headers = {"Authorization": "Bearer fixture-token"}
            with patch.object(main.store, "path", Path(root) / "jobs.sqlite3"):
                self.assertEqual(client.get("/nasa-ps").status_code, 401)
                self.assertEqual(client.get("/nasa-ps", headers=headers).status_code, 404)
                self.directory = Path(root) / "nasa-ps"
                self.refresh(TABLE)
                served = client.get("/nasa-ps", headers=headers)
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.text, TABLE)
        self.assertEqual(served.headers["x-exoplanet-world-sha256"], hashlib.sha256(TABLE.encode()).hexdigest())
        self.assertLess(time.time() - float(served.headers["x-exoplanet-world-retrieved-at"]), 60)


class ReductionFallbackTests(unittest.TestCase):
    def setUp(self):
        exotic_process._saved_catalog.clear()
        self.addCleanup(exotic_process._saved_catalog.clear)
        rows = patch.object(nasa_snapshot, "MIN_ROWS", 2)
        rows.start(); self.addCleanup(rows.stop)
        identity = patch("app.exotic_process.resolve_planet_coordinates", return_value={"planet_name": "TrES-5 b", "host_name": "TrES-5"})
        self.identity = identity.start(); self.addCleanup(identity.stop)
        archive = patch("app.exotic_process.archive_text", side_effect=requests.HTTPError("503 Service Unavailable"))
        archive.start(); self.addCleanup(archive.stop)
        sleep = patch("app.exotic_process.time.sleep")
        sleep.start(); self.addCleanup(sleep.stop)
        self.saved = saved_response()
        get = patch("app.exotic_process.requests.get", side_effect=self.reply)
        self.get = get.start(); self.addCleanup(get.stop)

    def reply(self, url, **_):
        if url == nasa_snapshot.SAVED_URL:
            return self.saved
        return response("<html><title>NASA ExoPlanet Archive | Under Maintenance</title></html>", 503)

    def test_offline_nasa_reduction_uses_the_saved_table_with_nasas_filters(self):
        client = SimpleNamespace(planet="TrES-5 b")
        with patch("builtins.print") as log:
            table = catalog_query(client, BASE, SCRAPE)
        self.assertEqual(table.to_dict("records"), [{"pl_name": "TrES-5 b", "hostname": "TrES-5", "pl_orbper": 1.4822446, "st_teff": 5171}])
        self.assertTrue(any("as saved by Exoplanet World on" in str(call.args[0]) for call in log.call_args_list))
        # EXOTIC's follow-up query reads the same saved table: newest publication first.
        extra = catalog_query(client, BASE, {**SCRAPE, "where": "tran_flag=1 and pl_name = 'TrES-5 b'"})
        self.assertEqual(list(extra.pl_orbper), [1.48224686, 1.4822446])
        self.assertEqual([call.args[0] for call in self.get.call_args_list].count(nasa_snapshot.SAVED_URL), 1)
        self.assertEqual(client._archive_download.retrieved_at, float(self.saved.headers["x-exoplanet-world-retrieved-at"]))

    def test_unnamed_queries_without_a_client_also_read_the_saved_table(self):
        names = {"select": "pl_name", "from": "ps", "where": "tran_flag = 1 and default_flag = 1",
                 "order by": "pl_pubdate desc", "format": "csv"}
        self.assertEqual(sorted(catalog_query(None, BASE, names).pl_name), ["TrES-5 b", "WASP-39 b"])

    def test_offline_identity_check_uses_an_exact_saved_name_only(self):
        self.identity.side_effect = OSError("HTTP Error 503: Service Unavailable")
        client = SimpleNamespace(planet="TRES-5 B")
        catalog_query(client, BASE, {**SCRAPE, "where": "tran_flag = 1 and default_flag = 1 and pl_name = 'TRES-5 B'"})
        self.assertEqual(client.planet, "TrES-5 b")
        # A NASA answer that conflicts, or a name absent from the table, never falls back.
        for name, error in (("TrES-5 b", ValueError("Ambiguous NASA target")), ("HATP-10 b", OSError("offline"))):
            self.identity.side_effect = error
            with self.subTest(name=name), self.assertRaisesRegex(NasaCatalogError, "identity could not be verified"):
                catalog_query(SimpleNamespace(planet=name), BASE, {**SCRAPE, "where": f"tran_flag = 1 and default_flag = 1 and pl_name = '{name}'"})

    def test_missing_altered_or_old_copies_keep_the_outage_error(self):
        for saved in (response("Not found", 404), saved_response(checksum="0" * 64),
                      saved_response(retrieved=time.time() - nasa_snapshot.MAX_AGE_SECONDS - 60),
                      saved_response(body="<html>Sign in</html>")):
            exotic_process._saved_catalog.clear()
            self.saved = saved
            with self.subTest(status=saved.status_code), \
                    self.assertRaisesRegex(NasaCatalogError, "HTTP 503. NASA's table download is also unavailable"):
                catalog_query(SimpleNamespace(planet="TrES-5 b"), BASE, SCRAPE)

    def test_parameter_cache_keeps_the_saved_tables_date(self):
        from app.exotic_catalog_cache import cached_catalog_scrape
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": root}):
            saved_at = float(self.saved.headers["x-exoplanet-world-retrieved-at"])
            rows = [{"pl_name": "TrES-5 b"}]

            def scrape(client, filename):
                client._archive_download = SimpleNamespace(retrieved_at=saved_at)
                Path(filename).write_text(json.dumps(rows))
                return "TrES-5 b", False
            with patch("app.exotic_catalog_cache.valid_rows", return_value=True):
                cached_catalog_scrape(scrape, NasaCatalogError, lambda name: {"planet_name": name})(
                    SimpleNamespace(planet="TrES-5 b"), filename=str(Path(root).resolve() / "eaConf.json"))
            self.assertEqual(json.loads((Path(root) / "nasa-parameters.json").read_text())["retrieved_at"], saved_at)


class BrowserTransportTests(unittest.TestCase):
    def test_browser_reads_the_saved_table_from_its_own_site(self):
        spec = importlib.util.spec_from_file_location("saved_transport_support", Path(__file__).parents[2] / "browser_runner/browser_support.py")
        support = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(support)
        addresses = []

        class XHR:
            def open(self, method, address, asynchronous):
                addresses.append(address)

            def setRequestHeader(self, *_):
                pass

            def send(self, _data):
                self.status, self.response = 200, b"csv"

            def getAllResponseHeaders(self):
                return "X-Exoplanet-World-Sha256: abc"
        js = SimpleNamespace(XMLHttpRequest=SimpleNamespace(new=XHR),
                             Uint8Array=SimpleNamespace(new=lambda data: SimpleNamespace(to_py=lambda: data)))
        with patch.dict("sys.modules", {"js": js}), patch.object(requests.sessions.Session, "request"), patch("urllib.request.urlopen"):
            support.install_transport("https://example.test")
            self.assertEqual(requests.get(nasa_snapshot.SAVED_URL).headers["x-exoplanet-world-sha256"], "abc")
            requests.get(BASE + "select")
        self.assertEqual(addresses[0], "https://example.test/api/nasa-ps")
        self.assertTrue(addresses[1].startswith("https://example.test/api/browser/catalog?url="))


if __name__ == "__main__":
    unittest.main()
