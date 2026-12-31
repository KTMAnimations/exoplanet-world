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


def test_early_gaia_request_overlaps_review_and_uses_the_same_foreground_query():
    from threading import Event
    from astropy.wcs import WCS
    from app import comparison_stars as stars
    from urllib.parse import parse_qs, urlsplit
    from unittest.mock import Mock
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.cdelt = [-.001, .001]
    wcs.wcs.crval = [18., -21.]
    wcs.wcs.crpix = [1200.5, 1200.5]
    js = Mock()
    with patch.dict('sys.modules', {'js': js}), patch.object(requests.sessions.Session, 'request'), \
            patch('urllib.request.urlopen'), patch('astropy.utils.data._try_url_open'), \
            patch.dict(stars._gaia_queries, clear=True), patch.dict(stars._gaia_failures, clear=True):
        support.install_transport('https://example.test')
        stars.warm_comparison_field(wcs, (2400, 2400))
        stars.warm_comparison_field(wcs, (2400, 2400))
        xhr = js.XMLHttpRequest.new.return_value
        method, url, asynchronous = xhr.open.call_args.args
        assert method == 'POST' and asynchronous and xhr.timeout == 25000
        assert urlsplit(url).path == '/api/browser/catalog'
        assert parse_qs(urlsplit(url).query) == {"url": [stars.GAIA[0]], "warm": ["1"]}
        xhr.send.assert_called_once()
        assert not stars._gaia_queries and not stars._gaia_failures
        center, radius = stars._comparison_field(wcs, 0, 2400, 2400)
        with patch.object(stars, "download", return_value=",".join(stars.GAIA_COLUMNS) + "\n") as read:
            assert stars.query_gaia(center, radius, Event()) == []
        assert read.call_args.args[0] == stars.GAIA[0]
        assert parse_qs(xhr.send.call_args.args[0]) == {k: [v] for k, v in read.call_args.kwargs["data"].items()}
        stars.warm_comparison_field(wcs, (2300, 2400))
        xhr.send.assert_called_once()
        xhr.readyState = 4
        stars.warm_comparison_field(wcs, (2300, 2400))
        assert xhr.send.call_count == 2


@pytest.mark.parametrize('browser', [False, True])
def test_kernel_stream_preserves_exact_bytes_and_headers_without_copying_the_entire_file(browser, monkeypatch):
    import json
    import sys
    import urllib.request
    from urllib.parse import parse_qs, urlsplit
    from astropy.utils import data as astropy_data
    address = 'https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp'
    payload = bytes(range(256)) * 3000 + b'\x00\xff'
    reads = []

    def subarray(start, stop):
        reads.append((start, stop))
        return SimpleNamespace(to_py=lambda: memoryview(payload)[start:stop])

    array = SimpleNamespace(byteLength=len(payload), subarray=subarray)

    def reply(message):
        if json.loads(message)['url'] != address:
            return json.dumps({'status': 200, 'headers': {}, 'data': 'YWJj'})
        return SimpleNamespace(metadata=json.dumps({'status': 200, 'headers': {'content-length': str(len(payload))}}),
                               data=array)

    class XHR:
        def open(self, method, relay, asynchronous):
            self.kernel = parse_qs(urlsplit(relay).query)['url'][0] == address

        def send(self, data):
            self.status = 200
            self.response = array if self.kernel else SimpleNamespace(to_py=lambda: b'abc')

        def getAllResponseHeaders(self):
            return f'Content-Length: {len(payload)}' if self.kernel else ''

    with patch.object(requests.sessions.Session, 'request'), patch('urllib.request.urlopen'), \
         patch.object(astropy_data, '_try_url_open'):
        if browser:
            js = SimpleNamespace(XMLHttpRequest=SimpleNamespace(new=XHR), Uint8Array=SimpleNamespace(new=lambda data: data))
            monkeypatch.setitem(sys.modules, 'js', js)
            support.install_transport('https://example.test')
        else:
            support.install_host_transport(reply)
        with urllib.request.urlopen(address) as source:
            assert source.getcode() == 200 and source.geturl() == address
            assert source.status == 200 and source.url == address
            assert int(source.info()['Content-Length']) == len(payload)
            assert not reads
            assert source.read(7) == payload[:7]
            assert reads == [(0, 256 * 1024)]
            assert source.read() == payload[7:]
            assert source.read(1) == b''
        assert source.closed
        assert requests.get(address).content == payload
        assert urllib.request.urlopen('https://example.test/ordinary').read() == b'abc'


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
    calls, js = transport([502, 503, 200])
    with patch.dict('sys.modules', {'js': js}), patch.object(requests.sessions.Session, 'request'), \
         patch('urllib.request.urlopen'), patch.object(support.time, 'monotonic', return_value=100):
        support.install_transport('https://example.test')
        for url, status in zip(comparison_stars.GAIA, [502, 503, 200], strict=True):
            result = requests.post(url, data={'REQUEST': 'doQuery'})
            assert result.status_code == status
    assert [call.timeout for call in calls] == [25000, 25000, 25000]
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


@pytest.mark.parametrize('mode', ['grouped', 'previous', 'short'])
def test_phoenix_transport_keeps_selected_models_and_handles_an_older_relay(tmp_path, mode, monkeypatch):
    import io
    import sys
    from urllib.parse import parse_qs, urlsplit
    from astropy.io import fits
    import ldtk.client as ldtk
    import numpy as np
    root = 'https://ftp.gwdg.de/pub/misc/phoenix/' + ldtk.edir_lowres_vis + '/'
    folders = ['Z-1.0', 'Z+0.5', 'Z-0.0']
    names = [f'lte0{temperature}-4.50-0.0.PHOENIX-ACES-AGSS-COND-SPECINT-2011.fits'
             for temperature in range(6000, 6500, 100)]
    models = [root + 'Z-0.0/' + name for name in names]
    resources = {root: ''.join(f'<a href="{folder}/">folder</a>' for folder in folders).encode()}
    for folder in folders:
        resources[root + folder + '/'] = ''.join(f'<a href="{name}">file</a>' for name in names).encode()
    for index, url in enumerate(models):
        output = io.BytesIO()
        fits.PrimaryHDU(np.full((2, 2), index)).writeto(output)
        resources[url] = output.getvalue()
    cached = tmp_path / 'Z-0.0' / names[1]
    cached.parent.mkdir()
    cached.write_bytes(resources[models[1]])
    groups = []

    class XHR:
        def open(self, method, address, asynchronous):
            assert method == 'GET' and asynchronous is False
            query = parse_qs(urlsplit(address).query)
            self.urls = query['url'] + query.get('phoenix', [])
            groups.append(self.urls)

        def send(self, data):
            assert data is None
            self.status = 200
            self.batch = len(self.urls) > 1 and mode != 'previous'
            if self.batch:
                self.response = b''.join(len(resources[url]).to_bytes(4, 'big') + resources[url] for url in self.urls)
                if mode == 'short':
                    self.response = self.response[:-1]
            else:
                self.response = resources[self.urls[0]]

        def getAllResponseHeaders(self):
            return f'X-Phoenix-Files: {len(self.urls)}' if self.batch else ''

    js = SimpleNamespace(XMLHttpRequest=SimpleNamespace(new=XHR),
                         Uint8Array=SimpleNamespace(new=lambda data: SimpleNamespace(to_py=lambda: data)))
    monkeypatch.setitem(sys.modules, 'js', js)
    with patch.object(requests.sessions.Session, 'request'), patch('urllib.request.urlopen'), patch.object(ldtk, 'FTP'), \
         patch.object(ldtk.Client, 'download_uncached_files', ldtk.Client.download_uncached_files):
        support.install_transport('https://example.test')
        support.install_phoenix_transport()
        support.install_phoenix_transport()
        limits = ((6000, 6400), (4.5, 4.5), (-0., -0.))
        if mode == 'short':
            with pytest.raises(ValueError, match='Incomplete PHOENIX'):
                ldtk.Client(limits=limits, cache=str(tmp_path))
            assert not list(tmp_path.glob('*.pkl'))
            return
        client = ldtk.Client(limits=limits, cache=str(tmp_path))
        assert client.not_cached == 4
        assert not client.download_uncached_files()
        assert [Path(path).read_bytes() for path in client.local_filenames] == [resources[url] for url in models]
        assert models[1] not in [url for group in groups for url in group]
        if mode == 'grouped':
            assert groups == [[root], [root + folder + '/' for folder in sorted(folders)],
                              [models[0], models[2], models[3]], [models[4]]]
        else:
            assert [len(group) for group in groups] == [1, 3, 1, 1, 1, 1, 1, 1]
            assert [group[0] for group in groups[-4:]] == [models[0], *models[2:]]
        groups.clear()
        assert not ldtk.Client(limits=limits, cache=str(tmp_path)).download_uncached_files()
        assert groups == []
