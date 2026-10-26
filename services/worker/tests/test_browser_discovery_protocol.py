import importlib.util
from pathlib import Path
import unittest

from app.discovery.evidence import scientific_sources
from app.discovery.remote_bundle import protocol

SCRIPT = Path(__file__).resolve().parents[3] / 'scripts' / 'browser_discovery_sources.py'


class BrowserProtocolTests(unittest.TestCase):
    def test_browser_contributors_hash_the_same_sources_as_the_server(self):
        spec = importlib.util.spec_from_file_location('browser_discovery_sources', SCRIPT)
        browser = importlib.util.module_from_spec(spec); spec.loader.exec_module(browser)
        sources = browser.discovery_sources(Path(__file__).resolve().parents[1] / 'app' / 'discovery')
        self.assertEqual(sources, scientific_sources(), 'The browser bundle must ship every scientific source')
        self.assertEqual(browser.source_sha256(sources), protocol()['source_sha256'])


if __name__ == '__main__':
    unittest.main()
