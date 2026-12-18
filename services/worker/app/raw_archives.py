"""Archives that serve raw frames with their own bias, dark and flat frames.

Each provider module (``eso``, ``noirlab``) exposes ``query(**fields)``, a
singleton ``archive`` with ``listing`` and ``select``, ``MANIFEST`` and
``import_archive(root, progress, cancelled)``. Its ``<provider>_recent`` module
keeps the background index the archive tab lists.
"""
from importlib import import_module
from pathlib import Path

PROVIDERS = ("eso", "noirlab")
MANIFESTS = {provider: f"{provider}-source.json" for provider in PROVIDERS}


def module(provider: str):
    if provider not in PROVIDERS:
        raise ValueError("This archive is not available.")
    return import_module(f".{provider}", __package__)


def recent(provider: str):
    if provider not in PROVIDERS:
        raise ValueError("This archive is not available.")
    return import_module(f".{provider}_recent", __package__)


def query(provider: str, fields: dict) -> dict:
    return module(provider).query(**fields)


def listing(provider: str, fields: dict, selected: str = "") -> dict:
    archive = module(provider).archive
    search = query(provider, fields)
    if selected:
        return {"runs": [archive.select(selected, search)], "truncated": False}
    result = archive.listing(target=search["target"], night=search["night"])
    same = lambda run: all(run["query"].get(key) == search[key] for key in ("instrument", "telescope") if key in search)
    return {**result, "runs": [run for run in result["runs"] if same(run)]}


def select(provider: str, run_id: str, fields: dict) -> dict:
    return module(provider).archive.select(run_id, query(provider, fields))


def import_archive(root: Path, progress, cancelled=None) -> None:
    for provider, manifest in MANIFESTS.items():
        if (root / manifest).is_file():
            module(provider).import_archive(root, progress, cancelled)


def close() -> None:
    """Stop background indexes that were started; never import one just to stop it."""
    import sys
    for provider in PROVIDERS:
        loaded = sys.modules.get(f"{__package__}.{provider}_recent")
        if loaded is not None:
            loaded.close()
