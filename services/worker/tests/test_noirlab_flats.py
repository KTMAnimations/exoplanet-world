"""recover only failed unpublished dome stacks"""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

import requests

from app import input_retention, noirlab as nl, noirlab_flats as flats
from app.browser_lco_inputs import directory_source
from app.executions import ReductionCancelled


class DomeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / str(uuid4())
        self.root.mkdir()
        self.cancelled = Event()
        self.calls = []
        self.night("y4kcam-2x2")

    def night(self, layout):
        fixtures = Path(__file__).parent / "fixtures" / "noirlab"
        self.headers = json.loads((fixtures / f"headers-{layout}.json").read_text())
        header = {**self.headers[0], **self.headers[1]}
        search = {"target": "WASP-4", "night": header["DTCALDAT"],
                  "instrument": header["DTINSTRU"], "telescope": header["DTTELESC"]}
        self.rows = []
        y4k = layout == "y4kcam-2x2"

        def group(role, label, count, exposure, hour):
            for index in range(count):
                self.rows.append({**header, **search, "caldat": search["night"], "proposal": header["DTPROPID"],
                                  "obs_type": role, "proc_type": "raw", "prod_type": "image", "OBJECT": label,
                                  "md5sum": f"{len(self.rows):032x}", "filesize": 32, "EXPTIME": exposure,
                                  "DATE-OBS": f"{search['night']}T{hour:02}:00:{index:02}", "release_date": "2012-01-01"})

        group("object", "WASP-4", 10, 8., 23)
        group("zero", "bias", 1, 0., 20)
        group("dflat", "dflat" if y4k else "", 7, 6. if y4k else 3., 22)
        group("dflat", "dflat" if y4k else "Dome Flat", 7, 9. if y4k else 3., 21)
        selected = [nl.entry(nl.frame(row)) for row in self.rows[:-7]]
        self.original = selected[-7:]
        self.failed = [{**item, "reason": nl.FLAT_EXPOSURE} for item in self.original[1:5]]
        self.manifest = {"id": nl.run_id(f["id"] for f in selected[:10]), "provider": "noirlab",
                         "layout": layout, "target": search["target"], "night": search["night"],
                         "start": selected[0]["observed_at"], "end": selected[9]["observed_at"], "darks": 0,
                         "query": search, "dataset_scope": f"{header['DTPROPID']}:{search['instrument']}",
                         "files": selected}
        (self.root / nl.MANIFEST).write_text(json.dumps(self.manifest))

    def night_rows(self, telescope, instrument, night):
        self.calls.append("listing")
        return self.rows

    def header(self, md5):
        self.assertEqual(md5, self.manifest["files"][0]["id"])
        return self.headers

    def candidates(self):
        return flats.alternatives(self.root, self.manifest, self.failed, self, self.cancelled)

    def test_y4kcam_prefers_complete_series_to_mixed_flat_labels(self):
        for index, row in enumerate(self.rows[-14:]):
            row.update(OBJECT="flat2x2i" if index < 5 else "flat2i" if index < 7 else "flati2",
                       EXPTIME=5., obs_type="flat")
        run = next(run for run in nl.group_runs(self.rows) if not run["import_error"])
        chosen = nl.calibration_for(run, self.rows[::-1])["flat"]
        self.assertEqual([item["md5"] for item in chosen], [row["md5sum"] for row in self.rows[-7:]])
        for change in ({"proposal": "other"}, {"OBJECT": "flatr2"}, {"EXPTIME": 10.},
                       {"DATE-OBS": "2009-10-28T21:45:00"}, {"release_date": "2099-01-01"}):
            with patch.dict(self.rows[-1], change):
                original = nl.calibration_for(run, self.rows)["flat"]
                self.assertEqual([item["md5"] for item in original], [row["md5sum"] for row in self.rows[-14:-7]])

    def test_y4kcam_retry_checks_flat_type_shutter_and_band(self):
        self.manifest["band"] = "I"
        (self.root / nl.MANIFEST).write_text(json.dumps(self.manifest))
        for row in self.rows[-7:]:
            row.update(OBJECT="flati2", obs_type="flat")
        candidates = self.candidates()
        self.assertEqual(len(candidates), 7)
        raw = copy.deepcopy(self.headers)
        raw[1].update(OBJECT="flati2", IMGTYPE="FLAT", OBSTYPE="FLAT", SHUTTER="OPEN", EXPTIME=9.)
        flats.validate_dome(raw, candidates[0])
        for change in ({"IMGTYPE": "OBJECT"}, {"SHUTTER": "CLOSED"}, {"CCDSUM": "1 1"}, {"FILTERID": "R"}):
            with patch.dict(raw[1], change), self.assertRaisesRegex(ValueError, "saturated or underexposed"):
                flats.validate_dome(raw, candidates[0])
        for label in ("flatr2", "flati1", "sky flat", "test flati2"):
            with patch.dict(self.rows[-1], OBJECT=label):
                self.assertFalse(self.candidates())
        self._run()
        saved = json.loads((self.root / nl.MANIFEST).read_text())
        nl.check_manifest(saved)
        with patch.dict(saved, band="R"), self.assertRaisesRegex(ValueError, "flat selection changed"):
            nl.check_manifest(saved)

    def test_requires_complete_public_same_program_dome_series(self):
        for layout in ("y4kcam-2x2", "soi-568"):
            self.night(layout)
            candidates = self.candidates()
            self.assertEqual([f["id"] for f in candidates], [row["md5sum"] for row in self.rows[-7:]])
            for change in ({"proposal": "other"}, {"caldat": "2010-01-02"}, {"OBJECT": "sky flat"},
                           {"release_date": "2099-01-01"}, {"EXPTIME": 13.}, {"DATE-OBS": "2009-10-28T21:45:00"}):
                with patch.dict(self.rows[-1], change):
                    self.assertFalse(self.candidates())
            with patch.dict(self.rows[0], {"filesize": 1000}):
                self.assertFalse(self.candidates())
            with patch.dict(self.manifest, {"darks": 1}):
                self.assertFalse(self.candidates())
            raw = copy.deepcopy(self.headers)
            for hdu in raw:
                hdu.update(OBJECT=candidates[0]["dome_label"], OBSTYPE="DFLAT", EXPTIME=candidates[0]["exposure"])
            flats.validate_dome(raw, candidates[0])
            for index, change in ((1, {"OBJECT": "sky flat"}), (1, {"EXPTIME": 10.}), (-1, {"GAIN": 900.}),
                                  (1, {"DTCALDAT": "2019-12-01"}), (-1, {"READMODE": "FAST"}), (1, {"FILTER": "blue"})):
                with patch.dict(raw[index], change), self.assertRaisesRegex(ValueError, "saturated or underexposed"):
                    flats.validate_dome(raw, candidates[0])

    def test_never_reselects_published_restored_or_damaged_inputs(self):
        for name in ("input-provenance.json", "input-restore-review.json", "observation-review.json", "dataset"):
            (self.root / name).touch()
            self.assertFalse(self.candidates())
            (self.root / name).unlink()
        with patch.dict(self.failed[0], {"reason": nl.CALIBRATION_DAMAGED}):
            self.assertFalse(self.candidates())
        input_retention.write(self.root / input_retention.MARKER, {"expired_at": 1000})
        self.assertFalse(self.candidates())
        self.assertFalse(self.calls)

    def _run(self, *, bad_alternate=False, changed_lamp=False, changed_bytes=False):
        original_bad = {r["id"] for r in self.failed}
        requests_seen = self.calls

        class Session(requests.Session):
            def get(self, url, **kwargs):
                identity = url.split("/")[-2]
                requests_seen.append(identity)
                result = requests.Response()
                result.status_code = 200
                result.raw = io.BytesIO(identity.encode())
                return result

        def header(item):
            return {"NLLAYOUT": self.manifest["layout"], "NAXIS1": 2028, "NAXIS2": 2032,
                    "CCDSUM": "2 2", "NLSRCSHA": hashlib.sha256(item["id"].encode()).hexdigest(),
                    "LAMP": "other" if changed_lamp and item["id"] == self.rows[-1]["md5sum"] else "dome"}

        def convert(data, item, *args, **kwargs):
            if item["id"] in original_bad or (bad_alternate and item["id"] == self.rows[-1]["md5sum"]):
                raise nl.UnusableFrame(nl.FLAT_EXPOSURE)
            altered = changed_bytes and item["id"] == self.rows[-1]["md5sum"]
            return (b"changed-" if altered else b"verified-") + data, header(item), None

        with patch.object(nl, "client", self), patch.object(nl.requests, "Session", Session), \
             patch("app.archive_downloads.download_workers", return_value=1), \
             patch.object(nl, "verify_checksums"), patch.object(nl, "_transcode_verified", side_effect=convert), \
             patch.object(nl, "_inspect_saved", side_effect=lambda data, item, *_: (header(item), None)):
            nl.import_archive(self.root, lambda *_: None, self.cancelled)

    def test_failed_replacement_does_not_switch_or_drop_originals(self):
        with self.assertRaisesRegex(ValueError, "saturated or underexposed"):
            self._run(bad_alternate=True)
        self.assertEqual(json.loads((self.root / nl.MANIFEST).read_text()), self.manifest)
        self.assertFalse((self.root / "dataset").exists())
        retained = self.root / (".noirlab-downloading-" + self.manifest["id"]) / "flats" / self.original[0]["filename"]
        self.assertEqual(retained.read_bytes(), b"verified-" + self.original[0]["id"].encode())
        self._run()
        self.assertEqual(self.calls.count(self.rows[-2]["md5sum"]), 1)

    def test_extra_storage_and_illumination_fail_before_switch(self):
        from app import lco_resources
        check = lco_resources.check_import_space

        def budget(root, count, *shape, **kwargs):
            if count > len(self.manifest["files"]):
                self.assertEqual(count, len(self.manifest["files"]) + 7)
                self.assertGreater(kwargs["written_bytes"], 0)
                raise ValueError("insufficient space")
            return check(root, count, *shape, **kwargs)

        with patch.object(lco_resources, "check_import_space", side_effect=budget):
            with self.assertRaisesRegex(ValueError, "insufficient space"):
                self._run()
        with self.assertRaisesRegex(ValueError, "saturated or underexposed"):
            self._run(changed_lamp=True)
        self.assertEqual(json.loads((self.root / nl.MANIFEST).read_text()), self.manifest)
        self.assertFalse((self.root / "dataset").exists())

    def test_restored_flat_must_match_both_pinned_checksums(self):
        self._run()
        saved = json.loads((self.root / nl.MANIFEST).read_text())
        self.assertGreater(input_retention.expire(self.root, idle=0), 0)
        with self.assertRaisesRegex(ValueError, "verified NOIRLab flat changed"):
            self._run(changed_bytes=True)
        self.assertEqual(json.loads((self.root / nl.MANIFEST).read_text()), saved)
        self.assertFalse((self.root / "dataset").exists())
        altered = copy.deepcopy(saved)
        altered["files"][-1]["dome_label"] = "sky flat"
        with self.assertRaisesRegex(ValueError, "verified NOIRLab flat selection changed"):
            nl.check_manifest(altered)

    def test_interrupted_swap_keeps_old_bytes_and_restores_exact_replacements(self):
        rename = Path.rename

        def interrupted(path, target):
            if target.name == path.name == "flats":
                raise OSError("interrupted move")
            return rename(path, target)

        with patch.object(Path, "rename", interrupted), self.assertRaisesRegex(OSError, "interrupted move"):
            self._run()
        self.assertFalse((self.root / "dataset").exists())
        saved = json.loads((self.root / nl.MANIFEST).read_text())
        self.assertEqual(saved["files"][:-7], self.manifest["files"][:-7])
        previous = saved["flat_replacement"]["original"]
        backup, = self.root.glob(".noirlab-downloading-*/previous")
        original = (backup / self.original[0]["filename"]).read_bytes()
        self.assertEqual(hashlib.sha256(original).hexdigest(), previous[0]["sha256"])
        self.assertEqual(sum("reason" in f for f in previous), 4)
        self.cancelled.set()
        with self.assertRaises(ReductionCancelled):
            self._run()
        self.cancelled.clear()
        self.calls.clear()
        self._run()
        descriptor = directory_source(self.root, provider="noirlab")
        self.assertEqual([f["sha256"] for f in descriptor["files"][-7:]], [f["flat_sha256"] for f in saved["files"][-7:]])
        self.assertEqual(self.calls, [f["id"] for f in self.manifest["files"][4:10]])
        self.assertEqual((backup / self.original[0]["filename"]).read_bytes(), original)
        self.assertGreater(input_retention.expire(self.root, idle=0), 0)
        self.calls.clear()
        self._run()
        self.assertNotIn("listing", self.calls)
        self.assertEqual(directory_source(self.root, provider="noirlab")["files"], descriptor["files"])
