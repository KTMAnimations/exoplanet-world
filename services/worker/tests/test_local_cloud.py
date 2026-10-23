"""Exercise shared HTTP connections without external services or credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Lock, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from local_runner.cloud import CloudConnection, CloudError, read_json


@contextmanager
def website(respond):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            payload = respond(self, body)
            content = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Content-Type', 'application/json')
            self.send_header('Set-Cookie', 'session=should-not-persist; Path=/')
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


class LocalCloudTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def cloud(self, server='https://example.test'):
        cloud = CloudConnection(Path(self.temp.name), server, 8765)
        cloud.connection['token'] = 'first-device-token'
        self.addCleanup(cloud.close)
        return cloud

    def mock_client(self, handler):
        factory = httpx.Client
        patched = patch('local_runner.cloud.httpx.Client',
                        side_effect=lambda **kwargs: factory(transport=httpx.MockTransport(handler), **kwargs))
        mock = patched.start()
        self.addCleanup(patched.stop)
        return mock

    def test_keepalive_reuses_socket_without_caching_authorization_or_cookies(self):
        seen = []
        def respond(request, _body):
            seen.append((request.client_address, request.headers.get('Authorization'), request.headers.get('Cookie')))
            return {'ok': True}
        with website(respond) as server:
            cloud = self.cloud(server)
            self.assertEqual(cloud.request('POST', '/poll'), {'ok': True})
            cloud.connection['token'] = 'second-device-token'
            cloud.request('POST', '/poll')
            cloud.request('POST', '/pair', authenticated=False)
            self.assertEqual(len({row[0] for row in seen}), 1, 'Requests should reuse the same TCP connection')
            self.assertEqual([row[1] for row in seen], ['Bearer first-device-token', 'Bearer second-device-token', None])
            self.assertEqual([row[2] for row in seen], [None, None, None])
            self.assertEqual(list(cloud._http.cookies.jar), [])
            cloud.close()

    def test_two_uploads_allow_heartbeat_and_shutdown_preserves_active_streams(self):
        release, both_uploading = Event(), Event()
        lock = Lock()
        uploads = []
        def respond(request, body):
            if request.path.endswith('/results'):
                with lock:
                    uploads.append(body)
                    if len(uploads) == 2:
                        both_uploading.set()
                if not release.wait(5):
                    raise RuntimeError('Test did not release uploads')
                return {'accepted': True}
            return {'run': True}
        with website(respond) as server, ThreadPoolExecutor(max_workers=2) as executor:
            cloud = self.cloud(server)
            futures = [executor.submit(cloud.request, 'POST', f'/jobs/{index}/results', content=io.BytesIO(body))
                       for index, body in enumerate((b'first-evidence', b'second-evidence'))]
            try:
                self.assertTrue(both_uploading.wait(3))
                self.assertEqual(cloud.request('POST', '/poll', timeout=1), {'run': True})
                client = cloud._http
                cloud.close()
                cloud.close()  # Closing twice must not close an active upload.
                self.assertFalse(client.is_closed)
                with self.assertRaises(CloudError):
                    cloud.request('POST', '/poll')
            finally:
                release.set()
            self.assertEqual([future.result(3) for future in futures], [{'accepted': True}] * 2)
            self.assertCountEqual(uploads, [b'first-evidence', b'second-evidence'])
            self.assertTrue(client.is_closed)
            self.assertIsNone(cloud._http)

    def test_per_request_timeouts_and_redirect_policy_are_preserved(self):
        seen = []
        def handle(request):
            seen.append(request)
            return httpx.Response(302, headers={'Location': 'https://other.test/'}, json={'redirect': True})
        factory = self.mock_client(handle)
        cloud = self.cloud()
        for path, options in [('/poll', {}), ('/jobs/one/results', {}), ('/poll', {'timeout': 7}),
                              ('/poll', {'timeout': None})]:
            self.assertEqual(cloud.request('POST', path, **options), {'redirect': True})
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(len(seen), 4, 'Do not follow redirects or replay requests')
        self.assertEqual([request.extensions['timeout'] for request in seen], [
            {'connect': 10, 'read': 20, 'write': 20, 'pool': 20},
            {'connect': 10, 'read': 150, 'write': 150, 'pool': 150},
            {'connect': 7, 'read': 7, 'write': 7, 'pool': 7},
            {'connect': None, 'read': None, 'write': None, 'pool': None}])

    def test_failed_mutation_is_not_retried_and_client_can_send_next_request(self):
        seen = []
        def handle(request):
            seen.append(request)
            if len(seen) == 1:
                raise httpx.ReadError('Connection lost after request', request=request)
            return httpx.Response(200, json={'accepted': True})
        factory = self.mock_client(handle)
        cloud = self.cloud()
        with self.assertRaises(CloudError) as failure:
            cloud.request('POST', '/results', content=b'evidence')
        self.assertEqual(failure.exception.status, 503)
        self.assertEqual(len(seen), 1, 'An uncertain mutation must never be automatically replayed')
        self.assertEqual(cloud.request('POST', '/poll'), {'accepted': True})
        self.assertEqual(factory.call_count, 1)

    def test_rejection_and_invalid_payload_semantics_remain_unchanged(self):
        responses = iter([httpx.Response(401, json={'error': 'Device revoked'}),
                          httpx.Response(424, json={'error': 'Resend complete catalog evidence'}),
                          httpx.Response(200, json=[]), httpx.Response(200, text='not json')])
        self.mock_client(lambda _request: next(responses))
        cloud = self.cloud()
        for status, message in [(401, 'Device revoked'), (424, 'Resend complete catalog evidence'),
                                (503, 'Local data is safe'), (503, 'Local data is safe')]:
            with self.assertRaises(CloudError) as failure:
                cloud.request('POST', '/poll')
            self.assertEqual(failure.exception.status, status)
            self.assertIn(message, str(failure.exception))
        self.assertTrue(read_json(cloud.path)['revoked'])

    def test_closing_unused_connection_never_opens_a_socket(self):
        with patch('local_runner.cloud.httpx.Client') as factory:
            cloud = self.cloud()
            cloud.close()
            with self.assertRaises(CloudError):
                cloud.request('POST', '/poll')
            factory.assert_not_called()

    def test_app_lifespan_closes_cloud_after_stopping_discovery_even_if_start_fails(self):
        from fastapi.testclient import TestClient
        from local_runner.app import create_app
        @asynccontextmanager
        async def lifespan(_app):
            yield
        worker = SimpleNamespace(app=object(), store=object(), lifespan=lifespan,
                                 executions=SimpleNamespace(count=lambda: 0, jobs={}))
        for start_fails in (False, True):
            with self.subTest(start_fails=start_fails), \
                    patch.dict(os.environ, {'EXOPLANET_WORLD_WORKER_TOKEN': 'test-token'}), \
                    patch('local_runner.discovery.DiscoveryPool') as pool:
                if start_fails:
                    pool.return_value.start.side_effect = RuntimeError('Cannot start discovery')
                app = create_app(Path(self.temp.name), 'https://example.test', 8765, worker=worker)
                cloud = app.state.cloud
                with patch.object(cloud, 'sync_once'), patch.object(cloud, 'close', wraps=cloud.close) as close:
                    if start_fails:
                        with self.assertRaisesRegex(RuntimeError, 'Cannot start discovery'):
                            with TestClient(app):
                                pass
                    else:
                        with TestClient(app):
                            close.assert_not_called()
                    pool.return_value.stop.assert_called_once()
                    close.assert_called_once()
                    self.assertTrue(cloud._closed)


if __name__ == '__main__':
    unittest.main()
