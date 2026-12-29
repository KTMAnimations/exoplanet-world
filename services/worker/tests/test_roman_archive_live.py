"""Opt-in smoke test against public MAST. No credentials or retained files."""

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.roman import archive
from app.roman.archive import discover, download, download_receipt
from app.roman.wfi_timing import ExposureTiming


@unittest.skipUnless(
    os.environ.get("ROMAN_MAST_LIVE") == "1", "Set ROMAN_MAST_LIVE=1 for MAST"
)
class TestLiveRomanArchive(unittest.TestCase):
    def test_two_detector_exposures_in_both_page_directions(self):
        for newest in (True, False):
            audit = {}
            with self.subTest(newest=newest), patch.object(archive, "_PAGE", 1):
                products = discover(
                    1054,
                    visits=["0105402002001002003"],
                    kind="catalog",
                    start_utc="2026-09-29T20:13:59Z",
                    end_utc="2026-09-29T20:16:32Z",
                    target=(268.3115882, -29.2772771),
                    newest=newest,
                    limit=2,
                    audit=audit,
                )
                self.assertEqual(audit["search_pages"], 2)
                self.assertEqual(audit["overlap_datasets"], 1)
                self.assertEqual(
                    [p.dataset for p in products],
                    [
                        "r0105402002001002003_0001_wfi06_f146",
                        "r0105402002001002003_0002_wfi06_f146",
                    ],
                )

    def test_public_commissioning_pair_and_offline_replay(self):
        selection = {
            "visits": ["0105402002001002003"],
            "band": "F146",
            "detector": "WFI06",
            "target": (268.3115882, -29.2772771),
            "start_utc": "2026-09-29T20:13:59Z",
            "end_utc": "2026-09-29T20:15:21Z",
            "limit": 1,
        }
        images = discover(1054, kind="image", **selection)
        catalogs = discover(1054, kind="catalog", **selection)
        self.assertEqual(len(images), 1)
        self.assertEqual(len(catalogs), 1)
        image, catalog = images[0], catalogs[0]
        self.assertEqual(catalog.dataset, "r0105402002001002003_0001_wfi06_f146")
        self.assertEqual(image.dataset, catalog.dataset)
        self.assertEqual(image.timing_meta, catalog.timing_meta)
        timing = ExposureTiming.from_metadata(catalog.timing_meta)
        self.assertTrue(timing.has_barycentric_time)
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            path = download(catalog, cache, max_bytes=64 * 1024**2)
            receipt = download_receipt(path)
            with path.open("rb") as stream:
                sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
            self.assertEqual(receipt["sha256"], sha256)
            self.assertEqual(receipt["size"], catalog.size)
            self.assertEqual(
                download(catalog, cache, offline=True, expected_sha256=sha256), path
            )
