import json
import unittest
from unittest.mock import patch

from app.lco_recent import RecentTargets, target_record
from test_lco import raw_frame


class LcoRecentTests(unittest.TestCase):
    def test_only_public_calibrated_known_transiting_hosts_are_suggested(self):
        target = target_record(raw_frame())
        self.assertEqual(target['target'], 'HAT-P-32')
        self.assertEqual(target['query'], {'target': 'HAT-P-32', 'start': '', 'end': '', 'page': '0'})
        # Choosing a host exposes other observing nights too. The existing
        # sequence/refinement flow still verifies completeness before import.
        self.assertNotIn('url', target)
        self.assertNotIn('files', target)
        for change in [{'target_name': 'HAT-P-320'}, {'target_name': 'TV Cam'},
                       {'target_name': 'HD 114762'}, {'public_date': '2099-01-01T00:00:00Z'},
                       {'reduction_level': 0}, {'configuration_type': 'SPECTRUM'}]:
            self.assertIsNone(target_record(raw_frame(**change)), change)

    def test_recent_metadata_is_sorted_deduplicated_cached_and_has_no_download_links(self):
        raw = [raw_frame(1), raw_frame(2), raw_frame(3, target_name='WASP-52')]
        with patch('app.lco_recent.FAMILIES', ('HAT', 'WASP')), \
             patch('app.lco_recent.api_json', return_value={'results': raw}) as api:
            archive = RecentTargets()
            result = archive.listing()
            self.assertEqual([item['target'] for item in result['targets']], ['WASP-52', 'HAT-P-32'])
            self.assertEqual(result['targets'][1]['observed_at'], '2020-11-14T05:02:00+00:00')
            self.assertFalse(result['partial'])
            self.assertIs(archive.listing(), result)
            self.assertEqual(api.call_count, 2)
            for call in api.call_args_list:
                self.assertEqual(call.kwargs['params']['public'], 'true')
                self.assertEqual(call.kwargs['params']['limit'], 100)
                self.assertEqual(call.kwargs['params']['ordering'], '-observation_date')
                self.assertEqual(call.kwargs['attempts'], 1)
            self.assertNotIn('X-Amz', json.dumps(result))

    def test_partial_results_survive_one_outage_and_stale_results_are_bounded(self):
        def lookup(**kwargs):
            if kwargs['params']['target_name'] == 'WASP':
                raise ValueError('LCO unavailable')
            return {'results': [raw_frame()]}
        with patch('app.lco_recent.FAMILIES', ('HAT', 'WASP')), \
             patch('app.lco_recent.time.monotonic', return_value=100) as clock, \
             patch('app.lco_recent.api_json', side_effect=lookup) as api:
            archive = RecentTargets()
            result = archive.listing()
            self.assertTrue(result['partial'])
            self.assertEqual(len(result['targets']), 1)
            clock.return_value = 4000
            api.side_effect = ValueError('LCO unavailable')
            stale = archive.listing()
            self.assertTrue(stale['stale'])
            self.assertEqual(stale['fetched_at'], result['fetched_at'])
            calls = api.call_count
            self.assertEqual(archive.listing(), stale)
            self.assertEqual(api.call_count, calls)  # Failed refresh is cooled down too.
            clock.return_value = 100000
            with self.assertRaisesRegex(ValueError, 'search by name'):
                archive.listing()

    def test_empty_results_are_real_and_a_total_initial_outage_is_not_an_empty_success(self):
        with patch('app.lco_recent.FAMILIES', ('HAT',)), \
             patch('app.lco_recent.api_json', return_value={'results': []}):
            self.assertEqual(RecentTargets().listing()['targets'], [])
        with patch('app.lco_recent.FAMILIES', ('HAT',)), \
             patch('app.lco_recent.api_json', side_effect=ValueError('unavailable')) as api:
            archive = RecentTargets()
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, 'search by name'):
                    archive.listing()
            self.assertEqual(api.call_count, 1)


if __name__ == '__main__':
    unittest.main()
