import tempfile
import unittest
from pathlib import Path

from app.frame_exclusions import load_exclusions, save_exclusions


class FrameExclusionsTests(unittest.TestCase):
    def test_persistence_restore_and_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            review = {"frames": [{"path": "a.fits"}, {"path": "b.fits"}]}
            original = root / "a.fits"
            original.write_bytes(b"unchanged")
            self.assertEqual(save_exclusions(root, review, "first", ["b.fits", "b.fits"]), ["b.fits"])
            self.assertEqual(load_exclusions(root, review, "first"), ["b.fits"])
            self.assertEqual(load_exclusions(root, review, "new"), [])
            for paths in [["unknown"], ["a.fits", "b.fits"]]:
                with self.assertRaises(ValueError):
                    save_exclusions(root, review, "first", paths)
                self.assertEqual(load_exclusions(root, review, "first"), ["b.fits"])
            save_exclusions(root, review, "first", [])
            self.assertEqual(load_exclusions(root, review, "first"), [])
            self.assertEqual(original.read_bytes(), b"unchanged")
            (root / "frame-exclusions.json").write_text("broken")
            self.assertEqual(load_exclusions(root, review, "first"), [])
