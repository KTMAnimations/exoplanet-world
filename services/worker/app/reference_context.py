"""Read-only reference identity shared by optional image aids.

The canonical review/selection contract remains unchanged. A reference tool may
inspect any reviewed frame, but never writes exclusions or EXOTIC settings.
"""
import hashlib
import json
from pathlib import Path

from astropy.io import fits

from .inspector import _science_files
from .color_camera import color_review


def review_revision(review: dict) -> str:
    # Advisory flags do not change the FITS/reference identity used by image aids.
    frames = [{key: value for key, value in frame.items() if key not in {"warning", "screening"}} for frame in review["frames"]]
    return hashlib.sha256(json.dumps(frames, sort_keys=True).encode()).hexdigest()


def _read_review(dataset: Path) -> dict:
    path = dataset.parent / "observation-review.json"
    if path.exists():
        return color_review(dataset, json.loads(path.read_text()))
    else:
        # Supports read-only diagnostics/tests before an inspection is cached.
        frames = []
        for file in sorted(_science_files(dataset)):
            header = fits.getheader(file)
            frames.append({"path": file.relative_to(dataset).as_posix(), "width": header.get("NAXIS1", 0),
                           "height": header.get("NAXIS2", 0), "error": None})
        return {"frames": frames}


def reference_context(dataset: Path, reference_file: str | None = None, revision: str | None = None,
                      *, review: dict | None = None) -> dict:
    # Reuse a checked request snapshot instead of parsing the entire night twice.
    review = _read_review(dataset) if review is None else review
    current = review_revision(review)
    if revision is not None and revision != current:
        raise ValueError("The observation review changed. Reload before selecting stars.")
    files = [frame["path"] for frame in review["frames"]]
    name = reference_file or (files[0] if files else "")
    if name not in files or Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("The reference image is not part of this observation.")
    frame = next(frame for frame in review["frames"] if frame["path"] == name)
    if frame.get("error"):
        raise ValueError("This reference frame has an image or timing error. Choose another retained frame.")
    source = (dataset / name).resolve()
    if dataset.resolve() not in source.parents or not source.is_file():
        raise ValueError("The reference FITS file is unavailable.")
    return {"files": files, "reference_file": name, "revision": current}
