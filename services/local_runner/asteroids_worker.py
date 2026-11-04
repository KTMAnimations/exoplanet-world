"""Isolated numerical child for one automatic asteroid field.

It runs the same adapter as the browser worker (`app.asteroids.browser_pixels`):
unchanged pixel detection, registration checks, motion linking and rendering on
checksum-verified staged inputs. Network, leases and catalog requests stay in
the parent. Phases are files in the private scratch directory:

  job.json        packet, written by the parent
  progress.json   latest stage message
  analyzed.json   number of moving tracklets; the parent then fetches catalog checks
  checks.json     known-object checks (one entry per exposure), written by the parent
  submission.json result for the website
  failure.json    {'kind': 'field' | 'version' | 'transient', 'message', 'manifest'}
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from .cloud import read_json, write_json

CHECK_WAIT_SECONDS = 15 * 60


def classify(error):
    """Pixel-gate outcomes are properties of the field; anything else may pass on retry."""
    from app.asteroids.archive import ArchiveError
    message = str(error)[:500] or type(error).__name__
    if isinstance(error, ArchiveError):
        if 'Scientific source version' in message: return 'version', message
        if 'checksum' in message.lower(): return 'transient', message
        return 'field', message
    if isinstance(error, ImportError): return 'runtime', message
    if isinstance(error, MemoryError): return 'transient', 'This computer ran out of memory for the field'
    # Inputs are checksum-verified, so an unreadable FITS file is the archive's, not this computer's.
    if isinstance(error, OSError) and error.errno is None and 'FITS' in message: return 'field', message
    return 'transient', message


def main(directory):
    directory = Path(directory)
    job = read_json(directory / 'job.json')
    started = time.monotonic()
    try:
        from app.asteroids import browser_pixels
        last = 0.

        def progress(message):
            nonlocal last
            if time.monotonic() - last >= .25:
                write_json(directory / 'progress.json', {'message': str(message)[:200]})
                last = time.monotonic()

        packet = json.dumps(job['packet'])
        measured = json.loads(browser_pixels.analyze(packet, directory / 'inputs', progress))
        analysis = time.monotonic() - started
        write_json(directory / 'analyzed.json', {**measured, 'analysis_seconds': analysis})
        checks = []
        if measured['tracks']:
            deadline = time.monotonic() + CHECK_WAIT_SECONDS
            while not (directory / 'checks.json').exists():
                if time.monotonic() > deadline: raise TimeoutError('Known-object checks did not arrive')
                time.sleep(.1)
            checks = read_json(directory / 'checks.json')
        write_json(directory / 'submission.json', json.loads(browser_pixels.finalize(json.dumps(checks))))
    except Exception as error:
        kind, message = classify(error)
        manifest = read_json(directory / 'inputs' / 'result' / 'field-manifest.json')
        write_json(directory / 'failure.json', {'kind': kind, 'message': message, 'manifest': manifest})
        raise


if __name__ == '__main__':
    main(sys.argv[1])
