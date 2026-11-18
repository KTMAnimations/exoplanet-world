"""Browser transports and serial adapters. Scientific functions stay upstream."""
from contextlib import contextmanager, nullcontext
import io
import json
import os
from pathlib import Path
import re
import time
import urllib.parse


@contextmanager
def browser_progress(root):
    """Observe native completed work; never alter samples, trials or fit bounds."""
    import sys
    from app import exotic_process, exotic_fitting
    import engine
    original_entry = exotic_process.guarded_entry
    original_reporting = exotic_fitting.reporting_candidates

    def reporting(original):
        return original_reporting(original, observer=lambda done, total:
            engine.emit(progress=75 + round(8 * done / total), message=f"Testing photometry · {done} of {total} combinations"))

    def entry(original):
        guarded = original_entry(original)
        status = guarded.__globals__["plateStatus"]
        set_filename = status.setCurrentFilename
        def tracking(filename):
            frame = sys._getframe(1)
            if "psf_data" in frame.f_locals and "i" in frame.f_locals and "inputfiles" in frame.f_locals:
                count, total = int(frame.f_locals["i"]) + 1, len(frame.f_locals["inputfiles"])
                engine.emit(progress=30 + round(45 * count / total), message=f"Registering frame {count} of {total}")
            return set_filename(filename)
        status.setCurrentFilename = tracking
        return guarded

    exotic_process.guarded_entry = entry
    exotic_fitting.reporting_candidates = reporting
    try:
        yield
    finally:
        exotic_process.guarded_entry = original_entry
        exotic_fitting.reporting_candidates = original_reporting


def njit(function=None, **_options):
    """Run the original NumPy body without Numba's optional native compiler."""
    return function if callable(function) else lambda function: function


@contextmanager
def serial_photometry(namespace, _entry):
    """Reuse exact masks while retaining every upstream pixel/background trial."""
    from app.exotic_aperture_cache import cached_aperture_kernel
    from app.exotic_host_photometry import HostPhotometry, host_measure
    original = namespace.get("aperPhot")
    if original is None:
        yield
        return
    namespace["aperPhot"] = cached_aperture_kernel(original, caller_code=_entry.__code__ if _entry else None)
    if host_measure is not None and _entry is not None:
        namespace["aperPhot"] = HostPhotometry(original, _entry.__code__)
    try:
        yield
    finally:
        namespace["aperPhot"] = original


def install_transport(origin):
    """Synchronous worker HTTP, through a bounded catalogue/model CORS relay.

    Only the worker blocks. The UI remains responsive. No observation file or
    user credentials are accepted by this relay. Native tests inject requests.
    """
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
        # NASA's saved table is served by this site itself, never relayed.
        address = origin + "/api/nasa-ps" if url == SAVED_URL else origin + "/api/browser/catalog?" + urllib.parse.urlencode({"url": url})
        data = options.get("data")
        if isinstance(data, dict):
            data = urllib.parse.urlencode(data)
        deadline = time.monotonic() + 65
        attempts = 2 if method == "GET" else 1
        host = urllib.parse.urlsplit(url).hostname
        for attempt in range(attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise requests.Timeout(f"Reference download from {host} timed out. Retry this observation.")
            xhr = js.XMLHttpRequest.new()
            xhr.open(method, address, False)
            xhr.responseType = "arraybuffer"
            # Synchronous XHR permits timeout inside a dedicated Worker. Keep
            # the entire retry sequence bounded, including response-body stalls.
            xhr.timeout = max(1, int(remaining * 1000))
            if data is not None:
                xhr.setRequestHeader("Content-Type", "application/x-www-form-urlencoded")
            try:
                xhr.send(data)
            except Exception as error:
                if attempt + 1 < attempts and time.monotonic() < deadline:
                    continue
                raise requests.ConnectionError(f"Reference download from {host} failed or timed out. Retry this observation.") from error
            if int(xhr.status) not in (429, 502, 503, 504) or attempt + 1 == attempts:
                break
        result = requests.Response()
        result.status_code = int(xhr.status)
        result.url = url
        result._content = bytes(js.Uint8Array.new(xhr.response).to_py())
        result.encoding = "utf-8"
        result.raw = io.BytesIO(result._content)
        for line in str(xhr.getAllResponseHeaders()).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                result.headers[key.strip()] = value.strip()
        result._content_consumed = True
        return result

    requests.sessions.Session.request = request
    previous_open = urllib.request.urlopen

    class Response(io.BytesIO):
        def __init__(self, result):
            super().__init__(result.content)
            from email.message import Message
            self.headers = Message()
            for key, value in result.headers.items():
                self.headers[key] = value
            self.status, self.url = result.status_code, result.url

        def info(self):
            return self.headers

        def geturl(self):
            return self.url

        def getcode(self):
            return self.status

    def urlopen(url, data=None, *args, **kwargs):
        address = url.full_url if isinstance(url, urllib.request.Request) else str(url)
        if not address.startswith(("http://", "https://")):
            return previous_open(url, data, *args, **kwargs)
        result = requests.request("POST" if data else "GET", address, data=data)
        if not result.ok:
            from urllib.error import HTTPError
            raise HTTPError(address, result.status_code, "Catalogue/model download failed", result.headers, None)
        return Response(result)

    urllib.request.urlopen = urlopen
    # Astropy deliberately creates its own urllib opener. Route its public-data
    # downloads through the same browser HTTPS transport rather than sockets.
    from astropy.utils import data as astropy_data
    astropy_data._try_url_open = lambda source_url, **_options: urlopen(source_url)


def install_serial_runtime(*, frame_preparation_only=False):
    """Disable only native process/thread accelerators in this isolated worker."""
    from app import file_lock, storage
    import shutil
    # MEMFS has symbolic links but no hard-link syscall. Calibration masters are
    # immutable content-addressed files; private cache aliases read identical
    # bytes without copying a large master into every frame's cache directory.
    def link(source, destination, **_options):
        try:
            os.symlink(os.fspath(source), os.fspath(destination))
        except NotImplementedError:
            shutil.copyfile(source, destination)
    os.link = link
    file_lock.exclusive_file_lock = lambda _path: nullcontext()
    # MEMFS has no OS free-disk statistic; JavaScript checks persistence.
    storage.require_space = lambda *_args, **_kwargs: None
    if frame_preparation_only:
        return
    install_reduction_adapters()


def install_reduction_adapters():
    """Configure EXOTIC's serial photometry and alignment in the fitting interpreter."""
    import sys
    from types import ModuleType
    # Keep geometry reuse when native process pools are unavailable. The
    # original EXOTIC arithmetic still runs serially for every trial.
    photometry = ModuleType("app.exotic_photometry")
    photometry.parallel_photometry = serial_photometry
    sys.modules[photometry.__name__] = photometry
    from app import exotic_process
    from app.exotic_alignment import accelerated_alignment
    # Keep bounded exact median windows in WASM too. Disabling the whole
    # adapter allocates ~800 MiB per 2048-square alignment fallback; only its
    # optional thread pool is incompatible with the shared serial runtime.
    exotic_process.accelerated_alignment = lambda namespace: accelerated_alignment(namespace, workers=1)
    exotic_process.parallel_photometry = serial_photometry


def install_host_transport(callback):
    """The native host downloads reference bytes; all numerical work stays WASM."""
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
            response = json.loads(callback(json.dumps({"url": url, "method": method.upper(), "body": body})))
        except Exception as error:
            host = urllib.parse.urlsplit(url).hostname or "reference service"
            reason = (str(error) or type(error).__name__).splitlines()[0][:300]
            raise requests.ConnectionError(f"Public reference download failed from {host}: {reason}") from error
        result = requests.Response()
        result.status_code, result.url = response["status"], url
        result._content = base64.b64decode(response["data"], validate=True)
        result._content_consumed = True
        result.encoding, result.raw = "utf-8", io.BytesIO(result._content)
        result.headers.update(response["headers"])
        return result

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
        response = io.BytesIO(result.content)
        from email.message import Message
        response.headers = Message()
        for key, value in result.headers.items():
            response.headers[key] = value
        response.info = lambda: response.headers
        response.geturl = lambda: address
        response.getcode = lambda: result.status_code
        return response

    urllib.request.urlopen = urlopen
    from astropy.utils import data as astropy_data
    astropy_data._try_url_open = lambda source_url, **_options: urlopen(source_url)


def install_phoenix_transport():
    """The observatory's HTTPS mirror serves the same PHOENIX FITS as FTP."""
    import requests
    import tqdm
    tqdm.tqdm.monitor_interval = 0
    import ldtk.client

    class PhoenixHTTPS:
        def __init__(self, host):
            if host != "phoenix.astro.physik.uni-goettingen.de":
                raise ValueError("Unrecognized spectral library")
            self.directory = ""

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
            response = requests.get("https://ftp.gwdg.de/pub/misc/phoenix/" + self.directory + "/" + suffix)
            response.raise_for_status()
            return response

        def nlst(self):
            from bs4 import BeautifulSoup
            page = BeautifulSoup(self._get().text, "html.parser")
            names = [urllib.parse.unquote(link.get("href", "")).rstrip("/").rsplit("/", 1)[-1]
                     for link in page.find_all("a")]
            return [name for name in names if re.fullmatch(r"Z[+-]\d\.\d|lte[\w.+-]+\.fits", name)]

        def retrbinary(self, command, callback):
            name = command.removeprefix("RETR ")
            if not re.fullmatch(r"lte[\w.+-]+\.fits", name):
                raise ValueError("Invalid spectral library file")
            callback(self._get(name).content)

        def close(self):
            return None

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
        # This interpreter only calibrates pixels and screens backgrounds. It
        # never converts exposure times or sky coordinates, so parsing the full
        # Earth-orientation table here adds startup work with no consumer. The
        # owning interpreter retains the pinned table for every scientific run.
        from astropy.utils import iers
        iers.conf.auto_download = False
