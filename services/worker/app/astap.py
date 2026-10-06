"""Server-side ASTAP adapter, adapted from TransitLab's PlateSolveService.

See THIRD_PARTY_NOTICES.md. Solve disposable, header-stripped pixels, never the
uploaded FITS file. ASTAP's executable and catalog are operator-installed.
"""
from __future__ import annotations

import io
import os
import subprocess
import tempfile
import time
from collections import deque
from pathlib import Path
from threading import Event, Lock, Thread

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales


class AstapError(ValueError):
    """Only safe, actionable errors may leave this adapter."""


def configuration() -> tuple[Path, Path] | None:
    executable = Path(os.environ.get("EXORELAY_ASTAP_EXE", "/opt/astap/astap_cli"))
    catalog = Path(os.environ.get("EXORELAY_ASTAP_CATALOG", "/opt/astap"))
    if not executable.is_file() or not os.access(executable, os.X_OK) or not catalog.is_dir():
        return None
    # ASTAP databases contain tiled .1476 or .290 files; a directory alone is
    # not evidence that an installed solver can run.
    if not any(catalog.glob("*.1476")) and not any(catalog.glob("*.290")):
        return None
    return executable, catalog


def solve(content: bytes, work_root: Path, width: int, height: int,
          hints: dict, event: Event, progress) -> bytes:
    config = configuration()
    if config is None:
        raise AstapError("ASTAP is unavailable on the server. Use Astrometry.net instead.")
    executable, catalog = config
    with tempfile.TemporaryDirectory(prefix=".astap-", dir=work_root) as temporary:
        directory = Path(temporary)
        image = directory / "reference.fits"
        image.write_bytes(content)
        scale = hints.get("scale_est")
        if not scale and hints.get("scale_lower") and hints.get("scale_upper"):
            scale = (hints["scale_lower"] + hints["scale_upper"]) / 2
        # ASTAP's -fov is image HEIGHT in degrees, and -ra is in hours.
        # https://www.hnsky.org/astap.htm#astap_command_line
        args = [str(executable.resolve()), "-f", str(image), "-d", str(catalog.resolve()),
                "-r", str(hints.get("radius", 180)), "-z", "0", "-fov",
                str(height * scale / 3600 if scale else 0), "-wcs"]
        if "center_ra" in hints and "center_dec" in hints:
            args += ["-ra", str(hints["center_ra"] / 15), "-spd", str(hints["center_dec"] + 90)]
        # No -update: uploaded pixels and headers must remain unchanged.
        environment = {**os.environ, "HOME": temporary, "XDG_CONFIG_HOME": temporary}
        lines: deque[str] = deque(maxlen=180)
        lock = Lock()

        def read_output(pipe):
            for line in iter(pipe.readline, ""):
                cleaned = line.replace(temporary, "[temporary image]").replace(str(catalog), "[star catalog]")
                cleaned = cleaned.replace(str(executable), "ASTAP").strip()[:1000]
                with lock:
                    lines.append(cleaned)

        def log():
            with lock:
                return "\n".join(lines)[-20_000:]

        if event.is_set():
            raise InterruptedError
        try:
            process = subprocess.Popen(args, cwd=temporary, env=environment, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, errors="replace")
        except OSError:
            raise AstapError("Could not start ASTAP on the server. Use Astrometry.net instead.") from None
        reader = Thread(target=read_output, args=(process.stdout,), daemon=True)
        reader.start()
        deadline = time.monotonic() + 120
        try:
            while process.poll() is None:
                if event.wait(.25):
                    raise InterruptedError
                if time.monotonic() >= deadline:
                    raise AstapError("ASTAP did not finish within two minutes.")
                progress(log())
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            reader.join(timeout=2)
            process.stdout.close()
        if event.is_set():
            raise InterruptedError
        output = log()
        progress(output)
        if process.returncode != 0:
            raise AstapError("ASTAP could not match this star field.")
        if "small image" in output.lower():
            raise AstapError("ASTAP reported that this image is too small for a reliable solution.")
        result = image.with_suffix(".wcs")
        if not result.is_file() or not 0 < result.stat().st_size <= 262_144:
            raise AstapError("ASTAP returned no usable plate solution.")
        try:
            header = fits.Header.fromfile(result)
            if "small image" in str(header.get("WARNING", "")).lower():
                raise AstapError("ASTAP reported that this image is too small for a reliable solution.")
            dimensions = (header.get("IMAGEW", header.get("NAXIS1")), header.get("IMAGEH", header.get("NAXIS2")))
            # Real ASTAP -wcs output is a header-only FITS with NAXIS=0 and
            # neither NAXIS1/2 nor IMAGEW/H. Its documented reference pixel is
            # always the image center, so validate that geometry instead.
            centered = np.allclose([header.get("CRPIX1", 0), header.get("CRPIX2", 0)],
                                   [(width + 1) / 2, (height + 1) / 2], atol=.01, rtol=0)
            if (any(value is not None for value in dimensions) and dimensions != (width, height)) \
                    or (dimensions == (None, None) and not centered):
                raise AstapError("ASTAP returned a solution for different image dimensions.")
            wcs = WCS(header).celestial
            scales = np.asarray(proj_plane_pixel_scales(wcs))
            matrix = wcs.pixel_scale_matrix
            if (not wcs.has_celestial or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-20
                    or not np.isfinite(scales).all() or (scales <= 0).any() or (scales > 1).any()):
                raise AstapError("ASTAP returned invalid sky coordinates.")
            center = wcs.pixel_to_world((width - 1) / 2, (height - 1) / 2)
            x, y = wcs.world_to_pixel(center)
            if not np.allclose([x, y], [(width - 1) / 2, (height - 1) / 2], atol=.01):
                raise AstapError("ASTAP returned invalid sky coordinates.")
            # Store only the solution, not another complete copy of the pixels.
            solution_header = wcs.to_header(relax=True)
            solution_header["IMAGEW"] = width
            solution_header["IMAGEH"] = height
            buffer = io.BytesIO()
            fits.PrimaryHDU(header=solution_header).writeto(buffer)
            return buffer.getvalue()
        except AstapError:
            raise
        except (OSError, ValueError, TypeError, AttributeError):
            raise AstapError("ASTAP returned an unreadable plate solution.") from None
