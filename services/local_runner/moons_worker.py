"""Isolated numerical child. All network and lease decisions stay in the parent."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from .cloud import write_json


def main(path):
    from app.moons.engine import run
    from app.moons.store import canonical, CHECKPOINT_BYTES, RESULT_BYTES
    path = Path(path)
    job = json.loads(path.read_text())
    checkpoint = job.get('checkpoint')
    last = 0.
    stage = None
    latest = {}

    def emit(value):
        nonlocal checkpoint, last, latest, stage
        latest = {k: v for k, v in value.items() if k != 'checkpoint'}
        checkpoint = value.get('checkpoint', checkpoint)
        now = time.monotonic()
        if now - last >= .5 or stage != value.get('stage'):
            stage = value.get('stage')
            write_json(path.parent / 'progress.json', latest)
            if checkpoint:
                canonical(checkpoint, CHECKPOINT_BYTES)
                write_json(path.parent / 'checkpoint.json', checkpoint)
            last = now

    try:
        result = run(job['specification'], job['paths'], job['context'], checkpoint=checkpoint, emit=emit)
        if checkpoint:
            canonical(checkpoint, CHECKPOINT_BYTES)
            write_json(path.parent / 'checkpoint.json', checkpoint)
        canonical(result, RESULT_BYTES)
        write_json(path.parent / 'result.json', result)
    except Exception as error:
        write_json(path.parent / 'failure.json', {'error': str(error)[:1000]})
        raise


if __name__ == '__main__':
    main(sys.argv[1])
