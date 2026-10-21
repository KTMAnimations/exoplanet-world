"""Package only the explicit, generated helper tree; never the checkout or runtime."""
from pathlib import Path
import sys
import zipfile

root, destination = (Path(value).resolve() for value in sys.argv[1:])
with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
    for source in sorted(root.rglob("*")):
        if source.is_file():
            if source.is_symlink() or source.name.startswith(".env") or "__pycache__" in source.parts:
                raise ValueError("Unexpected private or linked file in helper staging")
            bundle.write(source, (Path(root.name) / source.relative_to(root)).as_posix())
print(f"Built local helper ({destination.stat().st_size / 1024**2:.1f} MiB)")
