"""Official transport choice must preserve the native Gaia query payload."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from discovery_raven_inputs import vizier_mirror
from astroquery.vizier import VizierClass
from astropy.coordinates import SkyCoord
import astropy.units as u


class VizierMirrorTests(unittest.TestCase):
    def test_native_query_payload_and_parameters_are_unchanged(self):
        client = VizierClass()
        native = SimpleNamespace(Vizier=client)
        coords = SkyCoord(161.879549788145, 36.329405448086, unit='deg')
        original = client.VIZIER_SERVER
        before = client.query_region(coords, radius=1*u.arcsec,
                                     catalog='I/355/gaiadr3', get_query_payload=True)
        with vizier_mirror(native, 'vizier.cfa.harvard.edu'):
            self.assertIn('https://vizier.cfa.harvard.edu/', client._server_to_url())
            after = client.query_region(coords, radius=1*u.arcsec,
                                        catalog='I/355/gaiadr3', get_query_payload=True)
            self.assertEqual(before, after)
        self.assertEqual(client.VIZIER_SERVER, original)

    def test_endpoint_restored_after_failure(self):
        client = VizierClass()
        native = SimpleNamespace(Vizier=client)
        original = client.VIZIER_SERVER
        with self.assertRaisesRegex(RuntimeError, 'query failed'):
            with vizier_mirror(native, 'vizier.cfa.harvard.edu'):
                raise RuntimeError('query failed')
        self.assertEqual(client.VIZIER_SERVER, original)

    def test_default_untouched_and_unlisted_server_rejected(self):
        client = VizierClass()
        native = SimpleNamespace(Vizier=client)
        original = client.VIZIER_SERVER
        with vizier_mirror(native, None):
            self.assertEqual(client.VIZIER_SERVER, original)
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            with vizier_mirror(native, 'example.org'):
                self.fail('Unlisted server accepted')
        self.assertEqual(client.VIZIER_SERVER, original)


if __name__ == '__main__':
    unittest.main()
