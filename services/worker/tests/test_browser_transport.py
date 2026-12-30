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


@pytest.mark.parametrize('failure', [ConnectionError('offline'), 502, 503, 504])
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


def test_browser_gaia_queries_leave_room_for_failover_without_replaying_posts():
    from app import comparison_stars
    calls, js = transport([502, 200])
    with patch.dict('sys.modules', {'js': js}), patch.object(requests.sessions.Session, 'request'), \
         patch('urllib.request.urlopen'), patch.object(support.time, 'monotonic', return_value=100):
        support.install_transport('https://example.test')
        for url, status in zip(comparison_stars.GAIA, [502, 200]):
            result = requests.post(url, data={'REQUEST': 'doQuery'})
            assert result.status_code == status
    assert [call.timeout for call in calls] == [25000, 25000]
    assert all(call.method == 'POST' and call.data == 'REQUEST=doQuery' for call in calls)


def refused(method, replies, clock):
    calls, js = transport(replies)
    with patch.dict('sys.modules', {'js': js}), patch.object(requests.sessions.Session, 'request'), \
         patch('urllib.request.urlopen'), patch.object(support.time, 'monotonic', side_effect=clock), \
         patch.object(support.time, 'sleep') as sleep:
        support.install_transport('https://example.test')
        response = requests.request(method, 'https://naif.jpl.nasa.gov/pub/example.bsp', data='query=1' if method == 'POST' else None)
    return calls, response, [call.args[0] for call in sleep.call_args_list]


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_a_relay_refusal_waits_and_asks_again_whatever_the_method(method):
    #relay refuses first so posts repeat safely
    calls, response, waits = refused(method, [429, 429, 200], [100, 100, 100, 101, 101, 103, 103])
    assert response.status_code == 200 and response.content == b'exact upstream bytes'
    assert len(calls) == 3 and waits == [1, 2], 'each refusal waits a little longer'
    assert [call.method for call in calls] == [method] * 3
    assert [call.data for call in calls] == ['query=1' if method == 'POST' else None] * 3
    assert [call.timeout for call in calls] == [65000, 64000, 62000], 'the waits count against the one deadline'


def test_relay_refusals_end_after_a_few_tries_and_do_not_use_up_the_retry_for_a_failed_download():
    clock = [100] + [100, 100] * support.REFUSAL_RETRIES + [100]
    calls, response, waits = refused('GET', [429] * (support.REFUSAL_RETRIES + 1), clock)
    assert response.status_code == 429 and len(calls) == support.REFUSAL_RETRIES + 1
    assert waits == list(range(1, support.REFUSAL_RETRIES + 1))
    #gateway failure still gets one retry
    calls, response, waits = refused('GET', [429, 502, 200], [100, 100, 100, 101, 101])
    assert response.status_code == 200 and len(calls) == 3 and waits == [1]
    #waits stop at the deadline
    calls, response, waits = refused('GET', [429, 200], [100, 100, 164.5, 164.5])
    assert response.status_code == 200 and waits == [0.5]
