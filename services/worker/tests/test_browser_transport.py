import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import requests
import pytest

spec = importlib.util.spec_from_file_location('transport_support', Path(__file__).parents[2] / 'browser_runner/browser_support.py')
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)


def transport(replies):
    calls = []
    class XHR:
        def __init__(self):
            calls.append(self)
            self.reply = replies[len(calls)-1]
        def open(self, method, address, asynchronous):
            self.method, self.address = method, address
            assert asynchronous is False
        def setRequestHeader(self, *_args):
            pass
        def send(self, data):
            self.data = data
            if isinstance(self.reply, Exception):
                raise self.reply
            self.status = self.reply
            self.response = b'exact upstream bytes'
        def getAllResponseHeaders(self):
            return 'Content-Type: application/octet-stream'
    js = SimpleNamespace(XMLHttpRequest=SimpleNamespace(new=XHR),
                         Uint8Array=SimpleNamespace(new=lambda data: SimpleNamespace(to_py=lambda: data)))
    return calls, js


@pytest.mark.parametrize('failure', [ConnectionError('offline'), 502, 503, 504, 429])
def test_browser_reference_get_retries_transient_failure_with_one_deadline(failure):
    calls, js = transport([failure, 200])
    with patch.dict('sys.modules', {'js': js}), patch.object(requests.sessions.Session, 'request'), \
         patch('urllib.request.urlopen'), patch.object(support.time, 'monotonic', side_effect=[100, 100, 110, 110]):
        support.install_transport('https://example.test')
        response = requests.get('https://naif.jpl.nasa.gov/pub/example.bsp')
    assert response.content == b'exact upstream bytes'
    assert len(calls) == 2
    assert calls[0].timeout == 65000 and calls[1].timeout == 55000


def test_browser_reference_post_never_replays_and_get_stops_at_deadline():
    for method, clock, count in [('POST', [100, 100], 1), ('GET', [100, 100, 166], 1)]:
        calls, js = transport([ConnectionError('offline')])
        with patch.dict('sys.modules', {'js': js}), patch.object(requests.sessions.Session, 'request'), \
             patch('urllib.request.urlopen'), patch.object(support.time, 'monotonic', side_effect=clock):
            support.install_transport('https://example.test')
            with pytest.raises(requests.ConnectionError, match='naif.jpl.nasa.gov.*timed out'):
                requests.request(method, 'https://naif.jpl.nasa.gov/pub/example.bsp')
        assert len(calls) == count
