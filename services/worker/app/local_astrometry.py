"""disposable local astrometry solves with installed indexes"""
from __future__ import annotations

import codecs
import io
import math
import os
import re
import shutil
import signal
import subprocess
from .process_control import process_options, stop_process
import tempfile
import time
from collections import deque
from pathlib import Path
from threading import Event, Lock, Thread

import numpy as np
from astropy.io import fits
from astropy.wcs import NoConvergence, WCS


class LocalAstrometryError(ValueError):
    """only operator written messages leave adapter"""


def _has_index(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    for index in folder.glob("index-*.fits"):
        if index.is_file() and index.stat().st_size >= 2880:
            with index.open("rb") as handle:
                if handle.read(9) == b"SIMPLE  =":
                    return True
    return False


def index_folders() -> list[Path]:
    """configured folders holding real indexes"""
    #path separator joins added index sets
    value = os.environ.get("EXOPLANET_WORLD_ASTROMETRY_INDEX", "/opt/astrometry/data")
    found = []
    for part in value.split(os.pathsep):
        try:
            if part and _has_index(Path(part)) and Path(part).resolve() not in found:
                found.append(Path(part).resolve())
        except OSError:
            continue
    return found


def configuration() -> tuple[Path, Path] | None:
    configured = os.environ.get("EXOPLANET_WORLD_SOLVE_FIELD_EXE")
    executable = Path(configured or "/usr/bin/solve-field")
    if not configured and not executable.is_file():
        executable = Path(shutil.which("solve-field") or executable)
    try:
        if not executable.is_file() or not os.access(executable, os.X_OK):
            return None
        folders = index_folders()
        return (executable.resolve(), folders[0]) if folders else None
    except OSError:
        return None


def _finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _attempts(hints: dict, *, allow_blind=True) -> list[list[str]]:
    position, scale = [], []
    ra, dec, radius = (_finite(hints.get(key)) for key in ("center_ra", "center_dec", "radius"))
    if ra is not None and dec is not None and 0 <= ra < 360 and -90 <= dec <= 90:
        position = ["--ra", str(ra), "--dec", str(dec), "--radius",
                    str(radius if radius is not None and 0 < radius <= 180 else 2.)]
    units = hints.get("scale_units", "arcsecperpix")
    lower, upper = _finite(hints.get("scale_lower")), _finite(hints.get("scale_upper"))
    if lower is None or upper is None:
        estimate, error = _finite(hints.get("scale_est")), _finite(hints.get("scale_err", 25))
        if estimate is not None and estimate > 0 and error is not None and 0 < error < 100:
            lower, upper = estimate * (1 - error / 100), estimate * (1 + error / 100)
    if units in {"arcsecperpix", "degwidth", "arcminwidth"} and lower is not None and upper is not None and 0 < lower < upper:
        scale = ["--scale-units", units, "--scale-low", str(lower), "--scale-high", str(upper)]
    attempts = [position + scale]
    if scale:
        attempts.append(position)
    if position and (allow_blind or not scale):
        attempts.append([])
    return attempts


def _candidate_wcs(hints: dict, width: int, height: int) -> fits.Header | None:
    """header position as wcs to verify"""
    from .astrometry import HEADER_WCS_KEYS
    values = [_finite(hints.get(key)) for key in HEADER_WCS_KEYS]
    if any(value is None for value in values):
        return None
    ra, dec, x, y, cd11, cd12, cd21, cd22 = values
    scale = math.sqrt(abs(cd11 * cd22 - cd12 * cd21)) * 3600
    if not (0 <= ra < 360 and -90 <= dec <= 90 and abs(x) <= 10 * width and abs(y) <= 10 * height and 0 < scale < 1000):
        return None
    header = fits.Header()
    for key, value in (("WCSAXES", 2), ("CTYPE1", "RA---TAN"), ("CTYPE2", "DEC--TAN"), ("EQUINOX", 2000.0),
                       ("CRVAL1", ra), ("CRVAL2", dec), ("CRPIX1", x), ("CRPIX2", y),
                       ("CD1_1", cd11), ("CD1_2", cd12), ("CD2_1", cd21), ("CD2_2", cd22),
                       ("IMAGEW", width), ("IMAGEH", height)):
        header[key] = value
    return header


def _validated_wcs(path: Path, width: int, height: int) -> bytes:
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= 262_144:
            raise LocalAstrometryError("Local Astrometry.net returned no usable plate solution.")
        with fits.open(path, memmap=False) as hdul:
            header = hdul[0].header
            dimensions = (header.get("IMAGEW", header.get("NAXIS1")),
                          header.get("IMAGEH", header.get("NAXIS2")))
            if dimensions != (width, height):
                raise LocalAstrometryError("Local Astrometry.net returned a solution for different image dimensions.")
            #do not let wcslib repair singular matrix
            wcs = WCS(header, fix=False).celestial
        matrix = wcs.pixel_scale_matrix
        if not wcs.has_celestial or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-20:
            raise ValueError("Invalid celestial transform")
        if wcs.sip is not None:
            for coefficients in (wcs.sip.a, wcs.sip.b, wcs.sip.ap, wcs.sip.bp):
                if coefficients is not None and not np.isfinite(coefficients).all():
                    raise ValueError("Invalid distortion")
        points = np.array([(x, y) for x in (0, (width - 1) / 2, width - 1)
                           for y in (0, (height - 1) / 2, height - 1)])
        sky = wcs.all_pix2world(points, 0)
        recovered = wcs.all_world2pix(sky, 0, tolerance=1e-6, maxiter=50, quiet=False)
        if not np.isfinite(sky).all() or not np.isfinite(recovered).all() or not np.allclose(points, recovered, atol=.05, rtol=0):
            raise ValueError("Invalid sky geometry")
        #keep sip coefficients and drop other metadata
        solution = wcs.to_header(relax=True)
        solution["IMAGEW"], solution["IMAGEH"] = width, height
        buffer = io.BytesIO()
        fits.PrimaryHDU(header=solution).writeto(buffer)
        return buffer.getvalue()
    except LocalAstrometryError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, NoConvergence):
        raise LocalAstrometryError("Local Astrometry.net returned invalid sky coordinates.") from None


def _terminate_group(process):
    if os.name == "nt":
        stop_process(process, grace_seconds=.25)
        return
    #kill whole process group not parent
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=.25)
    except subprocess.TimeoutExpired:
        pass
    #sigkill group since child may ignore sigterm
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=2)


def solve(content: bytes, work_root: Path, width: int, height: int,
          hints: dict, event: Event, progress, *, timeout_seconds: float = 300, allow_blind: bool = True) -> bytes:
    config = configuration()
    if config is None:
        raise LocalAstrometryError("Local Astrometry.net is unavailable on the server.")
    budget = _finite(timeout_seconds)
    if budget is None or budget <= 0:
        raise LocalAstrometryError("Local Astrometry.net did not finish within its time limit.")
    deadline = time.monotonic() + budget
    executable, indexes = config
    folders = [indexes, *(folder for folder in index_folders() if folder != indexes)]
    if event.is_set():
        raise InterruptedError
    with tempfile.TemporaryDirectory(prefix=".local-astrometry-", dir=work_root) as temporary:
        directory = Path(temporary)
        image = directory / "reference.fits"
        try:
            with fits.open(io.BytesIO(content), memmap=False) as hdul:
                data = hdul[0].data
                if data is None or data.ndim != 2 or data.shape != (height, width):
                    raise ValueError("Invalid image dimensions")
                #never write names or credentials to image
                fits.PrimaryHDU(data=np.asarray(data, dtype=np.float32)).writeto(image)
        except (OSError, ValueError, TypeError):
            raise LocalAstrometryError("Local Astrometry.net could not read this reference image.") from None
        config_file = directory / "astrometry.cfg"
        if any(character in str(folder) for folder in folders for character in "\r\n"):
            raise LocalAstrometryError("Local Astrometry.net has an invalid index directory configuration.")
        #explicit config pins which indexes get searched
        config_file.write_text("".join(f"add_path {folder}\n" for folder in folders) + f"autoindex\ncpulimit {math.ceil(budget)}\n")
        environment = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
        environment.update(HOME=temporary, XDG_CONFIG_HOME=temporary, TMPDIR=temporary)
        lines: deque[str] = deque(maxlen=100)
        lock = Lock()

        def append(line):
            line = line.replace(temporary, "[temporary image]")
            for folder in folders:
                line = line.replace(str(folder), "[star indexes]")
            line = line.replace(str(executable), "solve-field").replace(str(work_root), "[work directory]")
            line = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", line)
            if re.search(r"(?i)apikey|api_key|authorization|cookie|password|\bsession\b", line):
                line = "[redacted]"
            with lock:
                lines.append(line[:1000])

        def log():
            with lock:
                return "\n".join(lines)[-20_000:]

        def read_output(pipe):
            decoder, pending = codecs.getincrementaldecoder("utf-8")("replace"), ""
            try:
                while chunk := os.read(pipe.fileno(), 4096):
                    pending += decoder.decode(chunk)
                    parts = pending.split("\n")
                    pending = parts.pop()
                    for line in parts:
                        append(line)
                    #cap unterminated lines from broken engine
                    if len(pending) > 2000:
                        append(pending[:1000])
                        pending = pending[-1000:]
                if pending:
                    append(pending + decoder.decode(b"", final=True))
            except (OSError, ValueError):
                return

        attempts = _attempts(hints, allow_blind=allow_blind)
        candidate = _candidate_wcs(hints, width, height)
        if candidate is not None:
            #test header position before searching
            fits.PrimaryHDU(header=candidate).writeto(directory / "header-position.wcs")
            attempts[0] = ["--verify", str(directory / "header-position.wcs"), *attempts[0]]
        timed_out = False
        for number, constraints in enumerate(attempts):
            if event.is_set():
                raise InterruptedError
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            #give position only searches more time
            if number == 0 and len(attempts) == 2 and constraints and "--scale-low" not in constraints:
                duration = min(120., remaining * .4)
            #busy server needs over 30s
            elif number == 0 and "--ra" in constraints and "--scale-low" in constraints:
                duration = min(90., remaining * .4)
            elif number and "--ra" in constraints:
                #keep the relaxed scale budget
                duration = min(30., remaining / 3)
            else:
                duration = remaining if number == len(attempts) - 1 else min(30., remaining / (len(attempts) - number + 1))
            attempt_deadline = min(deadline, time.monotonic() + duration)
            output = directory / f"attempt-{number}"
            output.mkdir()
            wcs, solved = output / "reference.wcs", output / "reference.solved"
            append(f"Local Astrometry.net attempt {number + 1} of {len(attempts)}" +
                   (" with scale/position hints." if constraints else " without scale or position restrictions."))
            progress(log())
            args = [str(executable), "--config", str(config_file), "--dir", str(output),
                    "--temp-dir", temporary, "--no-plots", "--no-verify", "--overwrite",
                    "--new-fits", "none", "--match", "none", "--rdls", "none", "--corr", "none",
                    "--index-xyls", "none", "--wcs", str(wcs), "--solved", str(solved),
                    "--tweak-order", "2", "--crpix-center", "--cpulimit", str(max(1, math.ceil(duration))),
                    *constraints, str(image)]
            try:
                process = subprocess.Popen(args, cwd=temporary, env=environment, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, **process_options())
            except OSError:
                raise LocalAstrometryError("Could not start local Astrometry.net on the server.") from None
            reader = Thread(target=read_output, args=(process.stdout,), daemon=True)
            reader.start()
            attempt_timeout = False
            try:
                last_progress = time.monotonic()
                while process.poll() is None:
                    if event.wait(min(.05, max(0, attempt_deadline - time.monotonic()))):
                        raise InterruptedError
                    if time.monotonic() >= attempt_deadline:
                        timed_out = attempt_timeout = True
                        break
                    if time.monotonic() - last_progress >= 1:
                        progress(log())
                        last_progress = time.monotonic()
            finally:
                _terminate_group(process)
                reader.join(timeout=1)
                process.stdout.close()
            if event.is_set():
                raise InterruptedError
            progress(log())
            timed_out = attempt_timeout
            if not attempt_timeout and process.returncode == 0 and solved.is_file() and solved.stat().st_size == 1 and solved.read_bytes() == b"\x01":
                return _validated_wcs(wcs, width, height)
        if timed_out:
            raise LocalAstrometryError("Local Astrometry.net did not finish within its time limit.")
        raise LocalAstrometryError("Local Astrometry.net could not match this star field.")
