import copy
import unittest
from unittest.mock import patch

from app.discovery import hunt, hunt_catalog


HEADER = b'TIC,Tmag,Per,T0-pri,Dur-pri,T0-sec,Phase,Dur-sec\n'
VALID = b'20,12,10,2000,3,2007,0.7,2\n'


class AdditionalBinaries(unittest.TestCase):
    def data(self):
        return {'binaries': {}, 'tmag': {}, 'planets': {}}

    def test_measured_eccentric_eclipses_add_a_searchable_host(self):
        data = self.data()
        evidence = hunt_catalog.extend(data, HEADER + VALID)
        self.assertEqual(evidence['added'], 1)
        self.assertEqual(hunt.targets('binaries', data), ['20'])
        self.assertIsNone(data['binaries']['20']['morph'])
        signals = hunt.mask_signals('20', data, (1900, 2100))
        self.assertEqual(signals[1]['epochs_btjd'], [2007.])
        self.assertAlmostEqual(signals[0]['half_width_days'], .75 * 3 / 24 + .05)
        self.assertAlmostEqual(signals[1]['half_width_days'], .75 * 2 / 24 + .05)

    def test_existing_mask_is_never_replaced_by_the_new_catalog(self):
        data = self.data()
        data['binaries']['20'] = {'period_days': 9.9, 'source': 'original'}
        before = copy.deepcopy(data)
        self.assertEqual(hunt_catalog.extend(data, HEADER + VALID)['existing'], 1)
        self.assertEqual(data, before)

    def test_missing_broad_overlapping_and_inconsistent_eclipses_stay_out(self):
        content = (HEADER + b'21,12,10,2000,3,,0.7,2\n'
                   b'22,12,1,2000,3,2000.5,0.5,3\n'
                   b'23,12,10,2000,3,2001,0.7,2\n'
                   b'24,12,10,2000,3,2000.01,0.001,2\n')
        data = self.data()
        self.assertEqual(hunt_catalog.extend(data, content)['incomplete_or_inapplicable'], 4)
        self.assertFalse(data['binaries'])

    def test_schema_and_duplicate_rows_fail_explicitly(self):
        for content in (b'TIC,Per\n20,10\n', HEADER + VALID + VALID, HEADER):
            with self.assertRaises(ValueError):
                hunt_catalog.extend(self.data(), content)

    def test_long_binary_priority_keeps_every_short_system(self):
        data = self.data()
        data['binaries'] = {str(i): {'period_days': 10 if i <= 4 else 2, 'morph': .2} for i in range(1, 7)}
        data['tmag'] = {str(i): 10 - i for i in range(1, 7)}
        order = hunt.targets('binaries', data)
        self.assertEqual(order, ['4', '3', '2', '6', '1', '5'])
        self.assertEqual(set(order), set(data['binaries']))

    def test_optional_archive_failure_keeps_original_campaign_and_is_cached(self):
        data = {**self.data(), 'checked_at': 1.}
        cache = {}
        def cached(key, ttl, operation):
            if key.startswith('hunt-catalogs:hunt-'):
                return data
            self.assertEqual(ttl, 3600)
            if key not in cache:
                cache[key] = operation()
            return cache[key]
        with patch('app.discovery.archive.cached_json', side_effect=cached), \
                patch('app.discovery.archive.request_bytes', side_effect=OSError('offline')) as request:
            first, second = hunt.catalogs(), hunt.catalogs()
        self.assertEqual(first['additional_binaries']['status'], 'unavailable')
        self.assertEqual(second, first)
        request.assert_called_once()
        self.assertNotIn('additional_binaries', data)


if __name__ == '__main__':
    unittest.main()


class CataloguedBinary(unittest.TestCase):
    def test_a_star_in_the_eb_catalogs_is_named_with_its_period_ratio_without_fetching(self):
        import hashlib, tempfile
        from app.discovery.archive import atomic_json
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {'EXORELAY_WORK_ROOT': folder}):
            from app.discovery.archive import root
            cache = root() / 'cache'
            name = lambda key: cache / (hashlib.sha256(key.encode()).hexdigest() + '.json')
            atomic_json(name('hunt-catalogs:' + hunt.VERSION), {'binaries': {'150101799': {'period_days': 1.577227, 'morph': .341}}})
            atomic_json(name('hunt-catalogs:' + hunt_catalog.VERSION), {'binaries': {'20': {'period_days': 10., 'source': hunt_catalog.TABLE}}})
            with patch.object(hunt, 'request_bytes', side_effect=AssertionError('no fetch'), create=True):
                found = hunt.catalogued_binary('150101799', .78864)
                self.assertEqual((found['catalog'], found['period_ratio']), ('TESS EB catalog', 2))
                self.assertEqual(found['url'], 'https://tessebs.villanova.edu/150101799')
                self.assertEqual(hunt.catalogued_binary('20', 3.)['catalog'], 'TESS full-frame EB catalog')
                self.assertIsNone(hunt.catalogued_binary('20', 3.)['period_ratio'], 'Another period: the star is still a catalogued binary')
                self.assertIsNone(hunt.catalogued_binary('1', 1.))
