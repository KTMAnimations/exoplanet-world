"""browser transports and serial adapters"""
from contextlib import contextmanager, nullcontext
import io
import json
import os
from pathlib import Path
import re
import time
import urllib.parse


@contextmanager
def browser_progress(root, on_trial=None):
    """watch native work without altering it"""
    from app import exotic_fitting
    import engine
    original_reporting = exotic_fitting.reporting_candidates

    def trial(done, total):
        if on_trial is not None:
            on_trial(done < total)
        engine.emit(progress=75 + round(8 * done / total), message=f"Testing photometry · {done} of {total} combinations")

    def reporting(original):
        return original_reporting(original, observer=trial)

    exotic_fitting.reporting_candidates = reporting
    try:
        yield
    finally:
        exotic_fitting.reporting_candidates = original_reporting
        if on_trial is not None:
            on_trial(False)


def njit(function=None, **_options):
    """run numpy body without numba"""
    return function if callable(function) else lambda function: function


@contextmanager
def serial_photometry(namespace, _entry):
    """reuse masks keep every trial"""
    from app.exotic_aperture_cache import cached_aperture_kernel
    from app.exotic_host_photometry import HostPhotometry, host_measure
    original = namespace.get("aperPhot")
    if original is None:
        yield
        return
    namespace["aperPhot"] = cached_aperture_kernel(original, caller_code=_entry.__code__ if _entry else None, batch_grid=True)
    if host_measure is not None and _entry is not None:
        namespace["aperPhot"] = HostPhotometry(original, _entry.__code__)
    try:
        yield
    finally:
        namespace["aperPhot"] = original


REFUSAL_RETRIES = 6
KERNELS = {f"https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/{name}.bsp" for name in ("de430", "de432s")}


def install_transport(origin):
    """sync worker http through cors relay"""
    import requests
    import urllib.request
    import js
    from app.nasa_snapshot import SAVED_URL

    def request(_session, method, url, **options):
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise requests.RequestException("Unsupported catalogue address")
        params = options.get("params")
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        method = method.upper()
        #nasa table served by this site
        address = origin + "/api/nasa-ps" if url == SAVED_URL else origin + "/api/browser/catalog?" + urllib.parse.urlencode({"url": url})
        if options.get("phoenix"):
            address += "&" + urllib.parse.urlencode({"phoenix": options["phoenix"]}, doseq=True)
        data = options.get("data")
        if isinstance(data, dict):
            data = urllib.parse.urlencode(data)
        host = urllib.parse.urlsplit(url).hostname
        #leave time for mirror failover
        gaia = method == "POST" and host in {"gea.esac.esa.int", "irsa.ipac.caltech.edu", "gaia.ari.uni-heidelberg.de"}
        deadline = time.monotonic() + (25 if gaia else 65)
        attempts = 2 if method == "GET" else 1
        attempt = refusals = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise requests.Timeout(f"Reference download from {host} timed out. Retry this observation.")
            xhr = js.XMLHttpRequest.new()
            xhr.open(method, address, False)
            xhr.responseType = "arraybuffer"
            #sync xhr timeout keeps retries bounded
            xhr.timeout = max(1, int(remaining * 1000))
            if data is not None:
                xhr.setRequestHeader("Content-Type", "application/x-www-form-urlencoded")
            try:
                xhr.send(data)
            except Exception as error:
                attempt += 1
                if attempt < attempts and time.monotonic() < deadline:
                    continue
                raise requests.ConnectionError(f"Reference download from {host} failed or timed out. Retry this observation.") from error
            if int(xhr.status) == 429 and refusals < REFUSAL_RETRIES:
                #relay refuses when downloads are open
                refusals += 1
                time.sleep(max(0, min(refusals, deadline - time.monotonic())))
                continue
            attempt += 1
            if int(xhr.status) not in (502, 503, 504) or attempt == attempts:
                break
        result = requests.Response()
        result.status_code = int(xhr.status)
        result.url = url
        result.encoding = "utf-8"
        for line in str(xhr.getAllResponseHeaders()).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                result.headers[key.strip()] = value.strip()
        kernel = method == "GET" and url in KERNELS
        if kernel and (result.status_code == 206 or "Content-Range" in result.headers):
            raise requests.RequestException("Incomplete kernel response.")
        contents = js.Uint8Array.new(xhr.response)
        if kernel and result.status_code == 200:
            result.raw = io.BufferedReader(_KernelReader(contents), buffer_size=256 * 1024)
        else:
            result._content = bytes(contents.to_py())
            result.raw = io.BytesIO(result._content)
            result._content_consumed = True
        return result

    preloaded = None

    def warm_gaia(endpoint, form):
        nonlocal preloaded
        encoded = urllib.parse.urlencode(form)
        if preloaded and (preloaded[0] == encoded or preloaded[1].readyState != 4):
            return
        #foreground still reads the validated response
        address = origin + "/api/browser/catalog?" + urllib.parse.urlencode({"url": endpoint, "warm": "1"})
        xhr = js.XMLHttpRequest.new()
        xhr.open("POST", address, True)
        xhr.timeout = 25_000
        xhr.setRequestHeader("Content-Type", "application/x-www-form-urlencoded")
        xhr.send(encoded)
        preloaded = encoded, xhr

    request.warm_gaia = warm_gaia
    request.phoenix_batches = True
    requests.sessions.Session.request = request
    previous_open = urllib.request.urlopen

    def urlopen(url, data=None, *args, **kwargs):
        address = url.full_url if isinstance(url, urllib.request.Request) else str(url)
        if not address.startswith(("http://", "https://")):
            return previous_open(url, data, *args, **kwargs)
        result = requests.request("POST" if data else "GET", address, data=data)
        if not result.ok:
            from urllib.error import HTTPError
            raise HTTPError(address, result.status_code, "Catalogue/model download failed", result.headers, None)
        return _reference_file(result)

    urllib.request.urlopen = urlopen
    #route astropy downloads through browser transport
    from astropy.utils import data as astropy_data
    astropy_data._try_url_open = lambda source_url, **_options: urlopen(source_url)


def install_serial_runtime(*, frame_preparation_only=False):
    """disable native accelerators in this worker"""
    from app import file_lock, storage
    import shutil
    #memfs has no hard links
    def link(source, destination, **_options):
        try:
            os.symlink(os.fspath(source), os.fspath(destination))
        except NotImplementedError:
            shutil.copyfile(source, destination)
    os.link = link
    file_lock.exclusive_file_lock = lambda _path: nullcontext()
    #memfs has no free disk stat
    storage.require_space = lambda *_args, **_kwargs: None
    if frame_preparation_only:
        return
    install_reduction_adapters()


def install_reduction_adapters():
    """configure serial photometry and alignment"""
    import sys
    from types import ModuleType
    #keep geometry reuse without process pools
    photometry = ModuleType("app.exotic_photometry")
    photometry.parallel_photometry = serial_photometry
    sys.modules[photometry.__name__] = photometry
    from app import exotic_process
    from app.exotic_alignment import accelerated_alignment
    #keep bounded median windows in wasm
    exotic_process.accelerated_alignment = lambda namespace: accelerated_alignment(namespace, workers=1)
    exotic_process.parallel_photometry = serial_photometry


def _reference_file(result):
    from email.message import Message
    response = result.raw
    response.status, response.url = result.status_code, result.url
    response.headers = Message()
    for key, value in result.headers.items():
        response.headers[key] = value
    response.info = lambda headers=response.headers: headers
    response.geturl = lambda url=response.url: url
    response.getcode = lambda status=response.status: status
    return response


class _KernelReader(io.RawIOBase):
    """copy kernel bytes a block at a time"""
    def __init__(self, data):
        self.data, self.offset = data, 0

    def readable(self):
        return True

    def readinto(self, buffer):
        count = min(len(buffer), self.data.byteLength - self.offset)
        if count:
            end = self.offset + count
            buffer[:count] = self.data.subarray(self.offset, end).to_py()
            self.offset = end
        return count

    def close(self):
        self.data = None
        super().close()


def install_host_transport(callback):
    """host downloads bytes wasm does the math"""
    import base64
    import requests
    import urllib.request

    def request(_session, method, url, **options):
        if options.get("params"):
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(options["params"])
        body = options.get("data")
        if isinstance(body, dict):
            body = urllib.parse.urlencode(body)
        try:
            payload = {"url": url, "method": method.upper(), "body": body}
            if options.get("phoenix"):
                payload["phoenix"] = options["phoenix"]
            reply = callback(json.dumps(payload))
            response = json.loads(reply if isinstance(reply, str) else reply.metadata)
        except Exception as error:
            host = urllib.parse.urlsplit(url).hostname or "reference service"
            reason = (str(error) or type(error).__name__).splitlines()[0][:300]
            raise requests.ConnectionError(f"Public reference download failed from {host}: {reason}") from error
        result = requests.Response()
        result.status_code, result.url = response["status"], url
        result.encoding = "utf-8"
        if isinstance(reply, str):
            result._content = base64.b64decode(response["data"], validate=True)
            result._content_consumed = True
            result.raw = io.BytesIO(result._content)
        else:
            result.raw = io.BufferedReader(_KernelReader(reply.data), buffer_size=256 * 1024)
        result.headers.update(response["headers"])
        return result

    request.phoenix_batches = True
    requests.sessions.Session.request = request
    previous = urllib.request.urlopen

    def urlopen(url, data=None, *args, **kwargs):
        address = url.full_url if isinstance(url, urllib.request.Request) else str(url)
        if not address.startswith(("http://", "https://")):
            return previous(url, data, *args, **kwargs)
        result = requests.request("POST" if data else "GET", address, data=data)
        if not result.ok:
            from urllib.error import HTTPError
            raise HTTPError(address, result.status_code, "Public reference download failed", result.headers, None)
        return _reference_file(result)

    urllib.request.urlopen = urlopen
    from astropy.utils import data as astropy_data
    astropy_data._try_url_open = lambda source_url, **_options: urlopen(source_url)


def install_phoenix_transport():
    """https mirror serves phoenix fits"""
    from contextvars import ContextVar
    import requests
    import tqdm
    tqdm.tqdm.monitor_interval = 0
    import ldtk.client
    if getattr(ldtk.client.Client.download_uncached_files, "phoenix_batches", False):
        return
    origin = "https://ftp.gwdg.de/pub/misc/phoenix/"
    library = ldtk.client.edir_lowres_vis
    planned = ContextVar("phoenix_spectra", default={})

    def groups(urls):
        return {urls[i]: urls[i + 1:i + 3] for i in range(0, len(urls) - 1, 3)}

    original = ldtk.client.Client.download_uncached_files

    def download(client, force=False):
        #only prefetch spectra selected by ldtk
        if client.edir != library or not (force or client.not_cached):
            return original(client, force=force)
        urls = [f"{origin}{library}/{item._zstr}/{item.name}" for item in client.files if force or not item.local_exists]
        token = planned.set(groups(urls))
        try:
            return original(client, force=force)
        finally:
            planned.reset(token)

    class PhoenixHTTPS:
        def __init__(self, host):
            if host != "phoenix.astro.physik.uni-goettingen.de":
                raise ValueError("Unrecognized spectral library")
            self.directory = ""
            self.groups = planned.get()
            self.pending = {}

        def login(self):
            return None

        def cwd(self, path):
            if path == "..":
                self.directory = self.directory.rsplit("/", 1)[0]
            elif path.startswith(("SpecInt", "v3.0")):
                self.directory = path.strip("/")
            elif re.fullmatch(r"Z[+-]\d\.\d", path):
                self.directory += "/" + path
            else:
                raise ValueError("Invalid spectral library directory")

        def _get(self, suffix=""):
            url = origin + self.directory + "/" + suffix
            if url in self.pending:
                return self.pending.pop(url)
            transport = requests.sessions.Session.request
            more = self.groups.get(url) if getattr(transport, "phoenix_batches", False) else None
            response = requests.get(url, phoenix=more) if more else requests.get(url)
            response.raise_for_status()
            if response.status_code != 200 or not response.content or "Content-Range" in response.headers:
                raise ValueError("Incomplete PHOENIX response.")
            if not more:
                return response.content
            count = response.headers.get("x-phoenix-files")
            if count is None and response.content[0] != 0:
                #older relays serve the first file
                transport.phoenix_batches = False
                return response.content
            if count != str(len(more) + 1):
                raise ValueError("Unexpected PHOENIX batch size.")
            offset = 0
            files = {}
            for address in [url, *more]:
                size = int.from_bytes(response.content[offset:offset + 4], "big")
                offset += 4
                if not 0 < size <= 512_000 or offset + size > len(response.content):
                    raise ValueError("Incomplete PHOENIX model.")
                files[address] = response.content[offset:offset + size]
                offset += size
            if offset != len(response.content):
                raise ValueError("Unexpected PHOENIX data.")
            self.pending = files
            return self.pending.pop(url)

        def nlst(self):
            from bs4 import BeautifulSoup
            page = BeautifulSoup(self._get().decode("utf-8"), "html.parser")
            names = [urllib.parse.unquote(link.get("href", "")).rstrip("/").rsplit("/", 1)[-1]
                     for link in page.find_all("a")]
            names = [name for name in names if re.fullmatch(r"Z[+-]\d\.\d|lte[\w.+-]+\.fits", name)]
            if not names:
                raise ValueError("Incomplete PHOENIX listing.")
            if self.directory == library:
                self.groups = groups([f"{origin}{library}/{name}/" for name in sorted(names) if name.startswith("Z")])
            return names

        def retrbinary(self, command, callback):
            name = command.removeprefix("RETR ")
            if not re.fullmatch(r"lte[\w.+-]+\.fits", name):
                raise ValueError("Invalid spectral library file")
            contents = self._get(name)
            if not contents.startswith(b"SIMPLE  =") or len(contents) % 2880:
                raise ValueError("Incomplete PHOENIX spectrum.")
            callback(contents)

        def close(self):
            return None

    download.phoenix_batches = True
    ldtk.client.Client.download_uncached_files = download
    ldtk.client.FTP = PhoenixHTTPS


def initialize(origin=None, *, frame_preparation_only=False, defer_fit=False, progress=None):
    import sys
    if sys.platform == 'emscripten':
        from browser_storage import install_pyodide_files
        install_pyodide_files()
    os.environ.update(MPLBACKEND="Agg", EXOPLANET_WORLD_DATA_ROOT="/observations", EXOPLANET_WORLD_WORK_ROOT="/observations",
                      EXOPLANET_WORLD_MIN_FREE_BYTES="0")
    Path("/observations").mkdir(exist_ok=True)
    if origin:
        install_transport(origin)
    install_serial_runtime(frame_preparation_only=frame_preparation_only or defer_fit)
    if not frame_preparation_only:
        if not defer_fit:
            if progress:
                progress(1, "Loading spectral library")
            install_phoenix_transport()
        if progress:
            progress(1 if defer_fit else 2, "Loading timing tables")
        from app.science_protocol import configure
        configure()
        if progress:
            progress(2 if defer_fit else 3, "Starting frame registration")
    else:
        #skip time and coordinate parsing here
        from astropy.utils import iers
        iers.conf.auto_download = False
