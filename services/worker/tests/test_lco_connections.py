"""Pagination reuses transport without reusing archive responses or credentials."""
import json
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

import requests

from app.executions import ReductionCancelled
from app.lco import API, Archive, api_connection
from test_lco import raw_frame


class LcoConnectionTests(unittest.TestCase):
    def response(self, rows=(), *, body=None, status=200):
        result = MagicMock()
        result.__enter__.return_value = result
        result.status_code = status
        result.headers = {}
        result.iter_content.return_value = [body if body is not None else
            json.dumps({'results': list(rows), 'count': 1, 'next': None}).encode()]
        return result

    def session(self):
        result = MagicMock()
        result.__enter__.return_value = result
        result.cookies = requests.cookies.RequestsCookieJar()
        return result

    def test_fresh_lookup_uses_one_pool_and_reads_past_an_underestimated_count(self):
        rows = [raw_frame(index) for index in range(1, 7)]
        sessions = [self.session(), self.session()]
        responses = []
        for session in sessions:
            pages = [self.response(rows[:3]), self.response(rows[3:]), self.response()]
            session.get.side_effect = pages
            responses.extend(pages)
        with patch('app.lco.requests.Session', side_effect=sessions) as factory, \
             patch('app.lco.archive_headers', return_value={}), \
             patch('app.lco_host_catalog.archive_target', return_value={}):
            results = [Archive(remember=False, page_size=3).listing('HAT-P-32') for _ in range(2)]
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(results[0]['runs'], results[1]['runs'])
        self.assertEqual(results[0]['runs'][0]['frames'], 6)
        self.assertFalse(results[0]['truncated'])
        for session in sessions:
            self.assertEqual([call.kwargs['params']['offset'] for call in session.get.call_args_list], [0, 3, 6])
            session.__exit__.assert_called_once()
        for response in responses:
            response.__exit__.assert_called_once()

    def test_each_request_reads_current_credentials_and_discards_response_cookies(self):
        session = self.session()
        def get(*args, **kwargs):
            self.assertEqual(dict(session.cookies), {})
            session.cookies.set('ignored-archive-cookie', 'value')
            return self.response()
        session.get.side_effect = get
        with patch('app.lco.requests.Session', return_value=session), \
             patch('app.lco.archive_headers', side_effect=[{'Authorization': 'Token first'}, {'Authorization': 'Token second'}]):
            with api_connection() as api:
                api(params={'offset': 0})
                api(params={'offset': 100})
        self.assertEqual([call.kwargs['headers'] for call in session.get.call_args_list],
                         [{'Authorization': 'Token first'}, {'Authorization': 'Token second'}])
        for call in session.get.call_args_list:
            self.assertEqual(call.args, (API,))
            self.assertFalse(call.kwargs['allow_redirects'])
            self.assertEqual(call.kwargs['timeout'], (5, 15))

    def test_retry_closes_the_failed_response_and_reuses_the_pool(self):
        session = self.session()
        invalid, valid = self.response(body=b'invalid JSON'), self.response()
        session.get.side_effect = [invalid, valid]
        with patch('app.lco.requests.Session', return_value=session), patch('app.lco.archive_headers', return_value={}):
            with api_connection() as api:
                self.assertEqual(api()['results'], [])
        self.assertEqual(session.get.call_count, 2)
        invalid.__exit__.assert_called_once()
        valid.__exit__.assert_called_once()
        session.__exit__.assert_called_once()

    def test_authentication_failure_and_cancellation_close_without_more_requests(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                session = self.session()
                session.get.return_value = self.response(status=401)
                stop = Event()
                if cancelled:
                    stop.set()
                with patch('app.lco.requests.Session', return_value=session), \
                     patch('app.lco.archive_headers', return_value={'Authorization': 'Token test'}):
                    with self.assertRaises(ReductionCancelled if cancelled else ValueError):
                        with api_connection() as api:
                            api(cancelled=stop)
                self.assertEqual(session.get.call_count, 0 if cancelled else 1)
                session.__exit__.assert_called_once()

    def test_injected_archive_api_does_not_open_an_extra_pool(self):
        callback = MagicMock(return_value={'results': []})
        with patch('app.lco.requests.Session') as factory:
            with api_connection(callback) as api:
                self.assertIs(api, callback)
                api(params={'offset': 0})
        factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
