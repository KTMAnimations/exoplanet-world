"""Private, disposable Astrometry.net CLI solves using operator-installed indexes.

The CLI and indexes are system dependencies, outside application releases. No
network service, uploaded header, confidence threshold or source-count limit is
used here. See https://astrometry.net/doc/readme.html for the CLI contract.
"""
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
    """Only credential-free, operator-written messages leave this adapter."""


def configuration() -> tuple[Path, Path] | None:
    configured = os.environ.get("EXOPLANET_WORLD_SOLVE_FIELD_EXE", os.environ.get("EXORELAY_SOLVE_FIELD_EXE"))
    executable = Path(configured or "/usr/bin/solve-field")
    if not configured and not executable.is_file():
        executable = Path(shutil.which("solve-field") or executable)
    indexes = Path(os.environ.get("EXOPLANET_WORLD_ASTROMETRY_INDEX", os.environ.get("EXORELAY_ASTROMETRY_INDEX", "/opt/astrometry/data")))
    try:
        if not executable.is_file() or not os.access(executable, os.X_OK) or not indexes.is_dir():
            return None
        for index in indexes.glob("index-*.fits"):
            if index.is_file() and index.stat().st_size >= 2880:
                with index.open("rb") as handle:
                    if handle.read(9) == b"SIMPLE  =":
                        return executable.resolve(), indexes.resolve()
    except OSError:
        return None
    return None


def _finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _attempts(hints: dict) -> list[list[str]]:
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
    if position:
        attempts.append([])
    return attempts


def _candidate_wcs(hints: dict, width: int, height: int) -> fits.Header | None:
    """A frame's own header position as a WCS for solve-field to verify against the stars, or None."""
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
            # Do not let WCSLIB repair a singular solver matrix into a plausible
            # transform; malformed output must never count as a match.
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
        # Astropy's relaxed header retains SIP distortion coefficients; discard
        # other solver metadata and never store another copy of image pixels.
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
    # solve-field invokes astrometry-engine and image converters. Terminating
    # only the parent can leave those processes running with the pipe open.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=.25)
    except subprocess.TimeoutExpired:
        pass
    # Kill the group even when its leader exited: a child may ignore SIGTERM.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=2)


def solve(content: bytes, work_root: Path, width: int, height: int,
          hints: dict, event: Event, progress, *, timeout_seconds: float = 300) -> bytes:
    config = configuration()
    if config is None:
        raise LocalAstrometryError("Local Astrometry.net is unavailable on the server.")
    budget = _finite(timeout_seconds)
    if budget is None or budget <= 0:
        raise LocalAstrometryError("Local Astrometry.net did not finish within its time limit.")
    deadline = time.monotonic() + budget
    executable, indexes = config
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
                # Defense in depth: callers also strip headers, but this adapter
                # never writes names, credentials, location or existing WCS.
                fits.PrimaryHDU(data=np.asarray(data, dtype=np.float32)).writeto(image)
        except (OSError, ValueError, TypeError):
            raise LocalAstrometryError("Local Astrometry.net could not read this reference image.") from None
        config_file = directory / "astrometry.cfg"
        if any(character in str(indexes) for character in "\r\n"):
            raise LocalAstrometryError("Local Astrometry.net has an invalid index directory configuration.")
        # An explicit backend config prevents unrelated system indexes/policies
        # from silently changing which data are searched. Load indexes serially
        # instead of requiring all of them to fit in server memory.
        config_file.write_text(f"add_path {indexes}\nautoindex\ncpulimit {math.ceil(budget)}\n")
        environment = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
        environment.update(HOME=temporary, XDG_CONFIG_HOME=temporary, TMPDIR=temporary)
        lines: deque[str] = deque(maxlen=100)
        lock = Lock()

        def append(line):
            line = line.replace(temporary, "[temporary image]").replace(str(indexes), "[star indexes]")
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
                    # Bound a malicious or broken engine's unterminated line.
                    if len(pending) > 2000:
                        append(pending[:1000])
                        pending = pending[-1000:]
                if pending:
                    append(pending + decoder.decode(b"", final=True))
            except (OSError, ValueError):
                return

        attempts = _attempts(hints)
        candidate = _candidate_wcs(hints, width, height)
        if candidate is not None:
            # Test the position the frame's header gives before searching for one. solve-field
            # accepts it on the same star-match odds as a pattern match; a wrong one scores zero.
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
            # A sky position without image scale still has to test many index
            # sizes. Give it time to finish, while retaining most of the budget
            # for an unconstrained search if the pointing hint is wrong.
            if number == 0 and len(attempts) == 2 and constraints and "--scale-low" not in constraints:
                duration = min(120., remaining * .4)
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
