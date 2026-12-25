"""archives keeping original fits verified"""
from __future__ import annotations

from pathlib import Path
import re

ROLE_FOLDERS = {"science": "science", "bias": "bias", "dark": "darks", "flat": "flats"}

PROVIDERS = {
    "lco": dict(
        label="LCO", manifest="lco-source.json", provenance="lco-provenance.json", kind="lco-directory",
        name=r"[A-Za-z0-9-]+-e91\.fits\.fz", ignore_case=True,
        #importer accepts only lco frame names
        download_name=r"[a-z0-9]+-[a-z0-9]+-\d{8}-\d+-e91\.fits\.fz",
        roles=("science",), calibrated=True, checksum_prefix=b"exoplanet-lco-directory-v1\n",
        #old imports published a zip
        legacy_archive="lco.zip"),
    "liverpool": dict(
        label="Liverpool", manifest="liverpool-source.json", provenance="liverpool-provenance.json",
        kind="liverpool-directory", name=r"[qh]_e_\d{8}_\d+_\d+_\d+_1\.fits(?:\.gz)?", ignore_case=False,
        roles=("science",), calibrated=True, checksum_prefix=b"exoplanet-liverpool-directory-v1\n"),
    "eso": dict(
        label="ESO", manifest="eso-source.json", provenance="eso-provenance.json", kind="eso-directory",
        name=r"SPECU[1-4]\.\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.\d{3}\.fits\.fz", ignore_case=False,
        roles=("science", "bias", "dark", "flat"), calibrated=False,
        checksum_prefix=b"exoplanet-eso-directory-v1\n"),
    "noirlab": dict(
        label="NOIRLab", manifest="noirlab-source.json", provenance="noirlab-provenance.json",
        kind="noirlab-directory", name=r"noirlab-[a-f0-9]{32}\.fits\.fz", ignore_case=False,
        roles=("science", "bias", "dark", "flat"), calibrated=False,
        checksum_prefix=b"exoplanet-noirlab-directory-v1\n"),
}

MANIFESTS = tuple(spec["manifest"] for spec in PROVIDERS.values())
PROVENANCE = tuple(spec["provenance"] for spec in PROVIDERS.values())


def provider_spec(provider: str) -> dict:
    if provider not in PROVIDERS:
        raise ValueError("Unsupported archive provider")
    return PROVIDERS[provider]


def provider_for_kind(kind: str) -> str:
    for provider, spec in PROVIDERS.items():
        if spec["kind"] == kind:
            return provider
    raise ValueError("Unsupported archive directory")


def filename_pattern(provider: str) -> re.Pattern:
    """frame names a directory may hold"""
    spec = provider_spec(provider)
    return re.compile(spec["name"], re.I if spec["ignore_case"] else 0)


def download_pattern(provider: str) -> re.Pattern:
    """frame names an import may stage"""
    spec = provider_spec(provider)
    return re.compile(spec.get("download_name", spec["name"]), re.I if spec["ignore_case"] else 0)


def role_folders(provider: str) -> tuple[str, ...]:
    return tuple(ROLE_FOLDERS[role] for role in provider_spec(provider)["roles"])


def frame_role(provider: str, frame: dict) -> str:
    """role of a selected frame"""
    role = frame.get("role", "science")
    if not isinstance(role, str) or role not in provider_spec(provider)["roles"]:
        raise ValueError("Invalid archive frame role.")
    return role


def frame_path(provider: str, frame: dict) -> str:
    """relative path of selected frame"""
    return f"{ROLE_FOLDERS[frame_role(provider, frame)]}/{frame['filename']}"


def provider_for_root(root: Path) -> str | None:
    """provider whose selection this job holds"""
    found = [provider for provider, spec in PROVIDERS.items()
             if (root / spec["manifest"]).is_file() and not (root / spec["manifest"]).is_symlink()]
    if len(found) > 1:
        raise ValueError("This observation has more than one archive selection.")
    return found[0] if found else None


def archive_dataset(dataset: Path) -> str | None:
    """provider of published dataset or none"""
    if dataset.name != "dataset" or dataset.is_symlink():
        return None
    provider = provider_for_root(dataset.parent)
    if provider is None:
        return None
    spec = PROVIDERS[provider]
    legacy = spec.get("legacy_archive")
    if (dataset / spec["provenance"]).is_file() or legacy and (dataset.parent / legacy).is_file():
        return provider
    return None


def calibrated_dataset(dataset: Path) -> bool:
    """archive of calibrated science frames only"""
    provider = archive_dataset(dataset)
    return bool(provider and PROVIDERS[provider]["calibrated"])


def calibration_files(dataset: Path) -> list[Path] | None:
    """frames in bias darks flats folders"""
    provider = archive_dataset(dataset)
    if provider is None:
        return None
    files = []
    for folder in role_folders(provider):
        directory = dataset / folder
        if folder != ROLE_FOLDERS["science"] and directory.is_dir() and not directory.is_symlink():
            files.extend(sorted(path for path in directory.rglob("*") if path.is_file()))
    return files


def import_archive(root: Path) -> Path | None:
    """archive path inspection verifies"""
    provider = provider_for_root(root)
    if provider is None:
        return None
    spec = PROVIDERS[provider]
    legacy = spec.get("legacy_archive")
    if legacy and (root / legacy).is_file():
        return root / legacy
    return root / "dataset" / spec["provenance"]


def staging_directory(name: str) -> bool:
    """server named import scratch folder"""
    providers = "|".join(map(re.escape, PROVIDERS))
    return re.fullmatch(rf"\.(?:{providers})-(?:downloading|checksums)-(?:[a-f0-9]{{64}}|[a-z0-9_]{{8}})", name) is not None
