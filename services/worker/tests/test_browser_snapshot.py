import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from services.browser_runner import engine

SKIPPED = {"source", "dataset", "science-input", "preview-calibration", "calibration-input", "previews", "previous-attempts"}


def walk_everything(root, destination):
    """The previous snapshot: list the whole observation, then drop what is never archived."""
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if path.is_file() and relative.parts[0] not in SKIPPED:
                archive.write(path, relative.as_posix())


class BrowserSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "observation"
        files = [
            "observation-review.json", "frame-preparation.json", ".browser-disk-workspace-v1",
            # Names that sort between a folder and its contents when compared as plain text.
            "reference/solution.json", "reference/nested/chart.json", "reference.json", "reference-aids/markers.json",
            "output/result.json", "dataset.json", "previews.json",
            "source/input.zip", "dataset/science/000.fits", "dataset/science/001.fits", "science-input/000.fits",
            "calibration-input/dark.fits", "preview-calibration/abc/report.json", "preview-calibration/display/abc.json.gz",
            "previews/prepared/identity/000.json.gz", "previous-attempts/1/output/result.json",
        ]
        for index, name in enumerate(files):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{index}: {name}")
        (self.root / "empty").mkdir()
        (self.root / "linked").symlink_to(self.root / "dataset", target_is_directory=True)

    def tearDown(self):
        self.temporary.cleanup()

    def test_snapshot_archives_the_same_entries_in_the_same_order(self):
        expected, actual = Path(self.temporary.name) / "expected.zip", Path(self.temporary.name) / "actual.zip"
        walk_everything(self.root, expected)
        engine.snapshot(self.root, actual)
        with zipfile.ZipFile(expected) as before, zipfile.ZipFile(actual) as after:
            self.assertEqual(after.namelist(), before.namelist())
            self.assertIn("reference/nested/chart.json", after.namelist())
            self.assertFalse(any(name.split("/")[0] in SKIPPED | {"linked"} for name in after.namelist()))
            for name in before.namelist():
                self.assertEqual(after.read(name), before.read(name))
        self.assertEqual(actual.read_bytes(), expected.read_bytes())

    def test_snapshot_does_not_list_originals_prepared_images_or_previews(self):
        listed = []
        walk = Path.rglob

        def record(path, pattern):
            listed.append(path.relative_to(self.root).as_posix())
            return walk(path, pattern)

        with patch.object(Path, "rglob", autospec=True, side_effect=record):
            engine.snapshot(self.root, Path(self.temporary.name) / "actual.zip")
        self.assertEqual(sorted(listed), ["empty", "output", "reference", "reference-aids"])


if __name__ == "__main__":
    unittest.main()
