import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app import removal


def settle(path: Path, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return not path.exists()


class RemovalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)

    def observation(self) -> Path:
        root = self.work / str(uuid4())
        (root / "dataset").mkdir(parents=True)
        (root / "dataset" / "frame.fits").write_bytes(b"frame")
        (root / "input.zip").write_bytes(b"archive")
        return root

    def test_the_folder_is_gone_from_its_place_before_any_file_is_removed(self):
        root, kept = self.observation(), self.observation()
        removed = []
        with patch.object(removal, "_later", side_effect=removed.append):
            removal.remove(root)
        # Nothing has been unlinked yet, and the observation is already unreachable under its id.
        self.assertFalse(root.exists())
        self.assertEqual(len(removed), 1)
        held = removed[0]
        self.assertEqual(held.parent, self.work / removal.HOLDING)
        self.assertTrue(held.name.startswith(root.name + "-"))
        self.assertEqual((held / "dataset" / "frame.fits").read_bytes(), b"frame")
        self.assertTrue((kept / "input.zip").is_file(), "Another observation is untouched")

    def test_the_files_are_removed_in_the_background_and_other_observations_are_kept(self):
        root, kept = self.observation(), self.observation()
        removal.remove(root)
        self.assertFalse(root.exists())
        holding = self.work / removal.HOLDING
        for _ in range(500):
            if not any(holding.iterdir()):
                break
            time.sleep(0.01)
        self.assertEqual(list(holding.iterdir()), [])
        self.assertEqual((kept / "dataset" / "frame.fits").read_bytes(), b"frame")

    def test_several_observations_can_be_removed_without_waiting_for_one_another(self):
        roots = [self.observation() for _ in range(6)]
        for root in roots:
            removal.remove(root)
            self.assertFalse(root.exists())
        holding = self.work / removal.HOLDING
        for _ in range(500):
            if not any(holding.iterdir()):
                break
            time.sleep(0.01)
        self.assertEqual(list(holding.iterdir()), [])

    def test_a_folder_left_by_a_restart_is_removed_at_startup_and_nothing_else_is(self):
        kept = self.observation()
        left = self.work / removal.HOLDING / f"{uuid4()}-abandoned"
        (left / "dataset").mkdir(parents=True)
        (left / "dataset" / "frame.fits").write_bytes(b"frame")
        (self.work / "jobs.sqlite3").write_bytes(b"store")
        self.assertEqual(removal.sweep(self.work), 1)
        self.assertTrue(settle(left))
        self.assertTrue((kept / "input.zip").is_file())
        self.assertEqual((self.work / "jobs.sqlite3").read_bytes(), b"store")
        self.assertEqual(removal.sweep(self.work), 0)
        self.assertEqual(removal.sweep(self.work / "missing"), 0)

    def test_a_link_is_unlinked_and_its_target_is_never_followed(self):
        target = self.observation()
        link = self.work / str(uuid4())
        os.symlink(target, link)
        removal.remove(link)
        self.assertFalse(link.is_symlink())
        self.assertEqual((target / "input.zip").read_bytes(), b"archive")
        # A holding folder that is itself a link is not swept.
        elsewhere = self.work / "elsewhere"
        (elsewhere / "precious").mkdir(parents=True)
        other = self.work / "other-root"
        other.mkdir()
        os.symlink(elsewhere, other / removal.HOLDING)
        self.assertEqual(removal.sweep(other), 0)
        self.assertTrue((elsewhere / "precious").is_dir())

    def test_without_a_rename_the_folder_is_removed_in_place(self):
        root = self.observation()
        with patch.object(Path, "rename", side_effect=OSError("cross-device")):
            removal.remove(root)
        self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
