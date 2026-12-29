import json
import os
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from app.lco import API, api_json, Archive, archive as service_archive, frame_record, group_runs, query
from app.lco_credentials import configured, headers, page_size, daily_requests
from test_lco import raw_frame


class LcoCredentialTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def response(self, status=200):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = status
        response.headers = {}
        response.iter_content.return_value = [b'{"results":[]}']
        return response

    def test_anonymous_access_has_no_token_and_retains_small_limits(self):
        self.assertFalse(configured())
        self.assertEqual(headers(), {})
        self.assertEqual((page_size(), daily_requests()), (100, 600))
        with patch('app.lco.requests.get', return_value=self.response()) as get:
            api_json(params={'limit': 100})
        self.assertEqual(get.call_args.kwargs['headers'], {})

    def test_token_is_sent_only_in_header_with_redirects_disabled(self):
        secret = 'test-private-lco-token'
        with patch.dict(os.environ, {'EXOPLANET_WORLD_LCO_API_TOKEN': secret}):
            self.assertTrue(configured())
            self.assertEqual((page_size(), daily_requests()), (1000, 30_000))
            with patch('app.lco.requests.get', return_value=self.response()) as get:
                api_json(params={'target_name': 'HAT'})
        self.assertEqual(get.call_args.args, (API,))
        self.assertEqual(get.call_args.kwargs['headers'], {'Authorization': 'Token ' + secret})
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertNotIn(secret, json.dumps(get.call_args.kwargs['params']))

    def test_private_file_takes_precedence_and_missing_or_invalid_credentials_do_not_fall_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'lco-token'
            path.write_text('private-file-token\n')
            with patch.dict(os.environ, {'EXOPLANET_WORLD_LCO_API_TOKEN_FILE': str(path),
                                         'EXOPLANET_WORLD_LCO_API_TOKEN': 'unused-environment-token'}):
                self.assertEqual(headers(), {'Authorization': 'Token private-file-token'})
                for value in ('', 'Token contains-space', 'secret\nheader', 'x' * 4097):
                    path.write_text(value)
                    with patch('app.lco.requests.get') as get:
                        with self.assertRaises(ValueError):
                            api_json()
                        get.assert_not_called()
                path.unlink()
                with self.assertRaisesRegex(ValueError, 'could not be read'):
                    headers()

    def test_rejected_token_is_not_retried_or_sent_anonymously(self):
        for status in (401, 403):
            with patch.dict(os.environ, {'EXOPLANET_WORLD_LCO_API_TOKEN': 'private-test-token'}), \
                 patch('app.lco.requests.get', return_value=self.response(status)) as get:
                with self.assertRaisesRegex(ValueError, 'rejected the configured'):
                    api_json(attempts=2)
                self.assertEqual(get.call_count, 1)

    def test_large_internal_pages_count_all_frames_without_changing_browser_page_offsets(self):
        rows = [raw_frame(i, observation_date=f'2020-11-14T05:{i % 60:02}:00Z') for i in range(1, 1051)]
        def listing(**kwargs):
            params = kwargs['params']
            offset = params['offset']
            return {'results': rows[offset:offset + params['limit']], 'count': 1, 'next': None}
        with patch.dict(os.environ, {'EXOPLANET_WORLD_LCO_API_TOKEN': 'private-test-token'}):
            with patch('app.lco.api_json', side_effect=listing) as api:
                result = Archive(remember=False, page_size=page_size).listing('HAT-P-32')
            self.assertEqual(result['runs'][0]['frames'], 1050)
            self.assertFalse(result['truncated'])
            self.assertEqual([call.kwargs['params']['offset'] for call in api.call_args_list], [0, 1000])
            with patch('app.lco.api_json', side_effect=listing) as api:
                Archive(remember=False).listing('HAT-P-32', page='1')
            self.assertEqual(api.call_args.kwargs['params']['offset'], 100)

    def test_import_recheck_can_select_all_3212_indexed_frames_before_the_deadline(self):
        search = query('KELT-23A', '2024-06-23', '2024-06-23', camera='ep05', filter='z_narrow',
                       site='ogg', telescope_id='2m0a', grouping='night')
        start = datetime(2024, 6, 24, 6, 3, 56, tzinfo=timezone.utc)
        rows = [raw_frame(i, target_name='KELT-23A', observation_day='2024-06-23',
                          observation_date=(start + timedelta(seconds=i * 6)).isoformat(),
                          instrument_id='ep05', primary_optical_element='z_narrow', site_id='ogg',
                          telescope_id='2m0a', exposure_time=3) for i in range(1, 3213)]
        indexed = group_runs([frame_record(row, search) for row in rows], combine_requests=True)[0]
        clock = [0.]

        def listing(**kwargs):
            clock[0] += 1.1  #100 frame scan exceeds the limit
            params = kwargs['params']
            return {'results': rows[params['offset']:params['offset'] + params['limit']], 'next': None}

        with patch.dict(os.environ, {'EXOPLANET_WORLD_LCO_API_TOKEN': 'private-test-token'}), \
             patch.object(service_archive, 'cache', OrderedDict()), patch.object(service_archive, 'remember', False), \
             patch('app.lco.time.monotonic', side_effect=lambda: clock[0]), \
             patch('app.lco.api_json', side_effect=listing) as api:
            result = service_archive.listing(**search)
            self.assertFalse(result['truncated'])
            self.assertEqual(result['runs'][0]['id'], indexed['id'])
            selected = service_archive.select(indexed['id'], search)
            self.assertEqual([frame['id'] for frame in selected['files']], [frame['id'] for frame in indexed['files']])
            self.assertEqual(api.call_count, 4)
            service_archive.listing(**{**search, 'page': '1'})
            self.assertEqual(api.call_args.kwargs['params']['offset'], 100)


if __name__ == '__main__':
    unittest.main()
