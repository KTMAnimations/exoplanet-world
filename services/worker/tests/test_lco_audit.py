"""public fits identities and exports across lco"""
import copy
import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
from types import SimpleNamespace
import zipfile

from astropy.io import fits
import numpy as np
from PIL import Image

from app.calibration import read_image
from app.inspector import refresh_review_settings, _image_header
from app.lco import frame_record, query, validate_image
from app.lco_equipment import setup_from_metadata, equipment_readiness
from app.local_results import export_bundle, import_bundle, worker_digest
from app.runner import _create_submission_package
from app.sequence_screening import measure_background, measure_background_pixels
from test_lco import image_data, raw_frame

FIXTURE = json.loads((Path(__file__).parent / "fixtures/lco-equipment-inventory.json").read_text())
REPORT = ("#TYPE=EXOPLANET\n#OBSCODE=TEST\n#EXOPLANET_NAME=WASP-52 b\n#DATE_TYPE=BJD_TDB\n"
          "#MEASUREMENT_TYPE=Rnflux\n#DELIM=,\n#FILTER=V\n"
          "2461320.1,1.0,0.01,1.1\n2461320.2,0.99,0.01,1.2\n")


class LcoAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cpt = copy.deepcopy(FIXTURE["cases"][0]["metadata"])

    def completed(self):
        output = self.root / "output"
        output.mkdir()
        (output / "AAVSO_WASP52.txt").write_text(REPORT)
        Image.new("RGB", (30, 20)).save(output / "FinalLightCurve_WASP52.png")
        Image.new("RGB", (30, 20)).save(output / "FOV_WASP52_LinearStretch.png")
        (output / "temp").mkdir()
        (output / "temp/FinalParams_WASP52.json").write_text('{"fitted":"native values"}')
        #saved curve matches report measurements
        (output / "temp/FinalLightCurve_WASP52.csv").write_text(
            "# time,phase,flux,uncertainty,transit,correction\n"
            "2461320.1,-0.05,1,0.01,1,1\n2461320.2,0,0.99,0.01,0.99,1\n")
        (self.root / "observing-setup.json").write_text(json.dumps(self.cpt))
        (self.root / "dataset").mkdir()
        (self.root / "dataset/lco-provenance.json").write_text(json.dumps({"id":"a"*64,"files":[
            {"id":123,"filename":"public.fits.fz","path":"science/public.fits.fz","bytes":12,
             "sha256":"b"*64,"url":"https://example.invalid/?token=secret-token"}]}))
        (self.root / "dataset/original.fits").write_bytes(b"original data never exported")
        (self.root / "reduction-selection.json").write_text(json.dumps({"planet_name":"WASP-52 b",
            "reference_frame":"science/public.fits.fz","target":[10,20],"comparisons":[[30,40]],
            "excluded_frames":[],"private":"secret-token","staged_frames":[{"source":"science/public.fits.fz",
            "input":"000000.fits","timing":{"source_key":"DATE-OBS","offset_seconds":15},
            "calibration":{"private_path":"/private/machine"}}]}))
        (self.root / "inits.json").write_text('{"private":"secret-token /private/machine"}')
        return output

    def test_public_qhy_sinistro_and_muscat_headers_match_documented_physical_detectors(self):
        for case in FIXTURE["cases"]:
            metadata = copy.deepcopy(case["metadata"])
            before = copy.deepcopy(metadata)
            with self.subTest(camera=metadata["lco"]["INSTRUME"]):
                setup = setup_from_metadata(metadata)
                for key, value in case["expected"].items():
                    self.assertEqual(setup[key], value)
                self.assertEqual(equipment_readiness(metadata)["status"], "automatic")
                self.assertLessEqual(len(setup["camera"]), 45)
                self.assertLessEqual(len(setup["equipment_name"]), 45)
                self.assertEqual(metadata, before)

    def test_legacy_readout_placeholder_keeps_automatic_submission_available(self):
        self.cpt["lco"]["CONFMODE"] = "N/A"
        self.assertEqual(equipment_readiness(self.cpt)["status"], "automatic")
        self.cpt["lco"]["CONFMODE"] = "N/A/fast"
        self.assertEqual(equipment_readiness(self.cpt)["status"], "manual")

    def test_immutable_equipment_issues_are_visible_before_exotic_and_editable_coordinates_still_require_review(self):
        self.cpt["latitude"] = None
        self.assertEqual(equipment_readiness(self.cpt)["status"], "automatic")
        with self.assertRaises(ValueError):
            setup_from_metadata(self.cpt)
        for change in ({"INSTRUME":"xx92"}, {"INSTRUME":"ep60"}, {"PIXSCALE":4.5}, {"GAIN":None}):
            metadata = copy.deepcopy(FIXTURE["cases"][0]["metadata"])
            metadata["lco"].update(change)
            self.assertEqual(equipment_readiness(metadata)["status"], "manual")
        (self.root / "observing-setup.json").write_text(json.dumps(metadata))
        review = {"settings_version":5,"settings":{"planet_name":"saved"},"frames":[]}
        refreshed = refresh_review_settings(self.root / "dataset", review)
        self.assertEqual(refreshed["submission_setup"]["status"], "manual")
        self.assertNotIn("submission_setup", review)
        self.assertEqual(refreshed["settings"], review["settings"])

    def test_missing_or_invalid_masks_and_misaligned_uncertainties_fail_import_and_pixel_reads(self):
        frame = frame_record(raw_frame(), query("HAT-P-32"))
        original = image_data(frame)
        for problem in ("missing", "wrong_shape", "floating_mask", "wrong_uncertainty"):
            with fits.open(io.BytesIO(original), memmap=False) as hdus:
                if problem == "missing":
                    del hdus["BPM"]
                elif problem == "wrong_shape":
                    hdus["BPM"] = fits.ImageHDU(np.zeros((3,4),dtype=np.uint8),name="BPM")
                elif problem == "floating_mask":
                    hdus["BPM"] = fits.ImageHDU(np.zeros((12,14),dtype=np.float32),name="BPM")
                else:
                    hdus["ERR"] = fits.ImageHDU(np.ones((3,4)),name="ERR")
                stream = io.BytesIO();hdus.writeto(stream)
            path=self.root / "original.fits.fz";path.write_bytes(stream.getvalue())
            with self.subTest(problem=problem):
                with self.assertRaisesRegex(ValueError,"mask|uncertainty"):
                    validate_image(stream.getvalue(),frame)
                with self.assertRaisesRegex(ValueError,"mask|uncertainty"):
                    read_image(path,calibrated=True)
                with self.assertRaisesRegex(ValueError,"mask|uncertainty"):
                    _image_header(path)

    def test_background_uses_masked_science_and_never_guesses_an_adu_unit(self):
        frame = frame_record(raw_frame(), query("HAT-P-32"))
        path=self.root/"source.fits.fz";path.write_bytes(image_data(frame))
        pixels,header=read_image(path,calibrated=True)
        self.assertTrue(np.array_equal(read_image(path,calibrated=False)[0],pixels,equal_nan=True))
        self.assertEqual(measure_background(path),measure_background_pixels(pixels,header))
        self.assertEqual(measure_background(path)["unit"],"image units")
        other=header.copy();other["BUNIT"]="electron"
        measured=measure_background_pixels(pixels,other)
        self.assertEqual(measured["unit"],"electron")
        self.assertNotEqual(measured["group"],measure_background(path)["group"])

    def test_completed_lco_download_is_portable_checksummed_and_rebuilds_without_fits(self):
        output=self.completed()
        original=(output/"AAVSO_WASP52.txt").read_bytes()
        for _ in range(2):
            _create_submission_package(output)
            with zipfile.ZipFile(self.root/"submission.zip") as archive:
                names=set(archive.namelist())
                self.assertTrue({"README.txt","manifest.json","observing-setup.json","equipment.json",
                                 "lco-provenance.json","selection.json","FinalParams_WASP52.json",
                                 "FinalLightCurve_WASP52.csv"}.issubset(names))
                self.assertFalse(any("dataset" in name or "inits" in name for name in names))
                equipment=json.loads(archive.read("equipment.json"))
                self.assertEqual(equipment["site_name"],"LCO CPT 0m4b")
                self.assertEqual(equipment["width"],"9576")
                manifest=json.loads(archive.read("manifest.json"))
                self.assertEqual(set(manifest["files"]),names-{"manifest.json"})
                for name,identity in manifest["files"].items():
                    data=archive.read(name)
                    self.assertEqual(identity,{"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest()})
                    self.assertNotIn(b"secret-token",data)
                    self.assertNotIn(b"/private/machine",data)
                self.assertEqual(archive.read("AAVSO_WASP52.txt"),original)
            (self.root/"dataset/original.fits").unlink(missing_ok=True)
        self.assertEqual((output/"AAVSO_WASP52.txt").read_bytes(),original)

    def test_unsupported_hardware_keeps_original_metadata_for_manual_submission(self):
        output=self.completed()
        self.cpt["lco"]["INSTRUME"]="xx92"
        (self.root/"observing-setup.json").write_text(json.dumps(self.cpt))
        _create_submission_package(output)
        with zipfile.ZipFile(self.root/"submission.zip") as archive:
            equipment=json.loads(archive.read("equipment.json"))
            self.assertEqual(equipment["status"],"manual")
            self.assertEqual(equipment["original_setup"]["lco"]["INSTRUME"],"xx92")

    def test_portable_lco_results_keep_provenance_without_transferring_originals(self):
        self.cpt["telescope"]="LCO CPT 0m4b"
        self.completed()
        job,attempt=str(uuid4()),str(uuid4())
        archive=self.root/"results.zip"
        metadata={"target":"WASP-52 b","telescope":"LCO CPT 0m4b","observed_at":"2026-08-24",
                  "frame_count":30,"initialization_path":""}
        export_bundle(self.root,archive,job_id=job,attempt=attempt,source_sha256="a"*64,metadata=metadata)
        with zipfile.ZipFile(archive) as bundle:
            self.assertIn("lco-provenance.json",bundle.namelist())
            self.assertNotIn("dataset/original.fits",bundle.namelist())
        destination=self.root/"server"
        with patch.dict(os.environ,{"EXOPLANET_WORLD_MIN_FREE_BYTES":"0"}):
            import_bundle(archive,destination,job_id=job,attempt=attempt,source_sha256="a"*64,observer_code="TEST")
        with zipfile.ZipFile(destination/"submission.zip") as bundle:
            self.assertEqual(json.loads(bundle.read("lco-provenance.json"))["files"][0]["id"],123)
            self.assertEqual(json.loads(bundle.read("equipment.json"))["site_name"],"LCO CPT 0m4b")

    def test_completed_package_refresh_changes_only_derived_artifacts_and_rejects_running_jobs(self):
        from fastapi import HTTPException
        from app import main
        from app.models import JobState
        job=uuid4()
        self.root=self.root/str(job);self.root.mkdir()
        output=self.completed()
        report=(output/"AAVSO_WASP52.txt").read_bytes()
        with patch.object(main,"store") as store, patch.object(main.executions,"active",return_value=False):
            store.path=self.root.parent/"jobs.sqlite3"
            store.get.return_value=SimpleNamespace(state=JobState.SUCCEEDED)
            main.refresh_package(job,None)
            self.assertTrue((self.root/"submission.zip").is_file())
            self.assertEqual((output/"AAVSO_WASP52.txt").read_bytes(),report)
            self.assertEqual(set(store.update.call_args.kwargs),{"artifacts"})
            previous=(self.root/"submission.zip").read_bytes()
            store.get.return_value=SimpleNamespace(state=JobState.RUNNING)
            with self.assertRaises(HTTPException) as failure:
                main.refresh_package(job,None)
            self.assertEqual(failure.exception.status_code,409)
            self.assertEqual((self.root/"submission.zip").read_bytes(),previous)

    def test_submission_and_receipt_checks_validate_and_restore_files_without_building_a_zip(self):
        from app import main, result_storage
        from app.models import JobState
        from fastapi import HTTPException
        job = uuid4()
        self.root = self.root / str(job)
        self.root.mkdir()
        output = self.completed()
        (output / "extra-table.csv").write_text("1,2,3\n" * 20000)
        expected = (output / "AAVSO_WASP52.txt").read_bytes()
        with patch.object(main, "store") as store, patch.object(main.executions, "active", return_value=False):
            store.path = self.root.parent / "jobs.sqlite3"
            store.get.return_value = SimpleNamespace(state=JobState.SUCCEEDED)
            for compact in (False, True):
                if compact:
                    self.assertIsNotNone(result_storage.compact_results(self.root))
                self.assertEqual(main.prepare_submission_files(job, None), {"ready": True})
                self.assertEqual((output / "AAVSO_WASP52.txt").read_bytes(), expected)
                self.assertFalse((self.root / "submission.zip").exists())
            store.update.assert_not_called()
            (output / "AAVSO_WASP52.txt").write_text("invalid")
            with self.assertRaises(HTTPException) as exc:
                main.prepare_submission_files(job, None)
            self.assertEqual(exc.exception.status_code, 422)

    def test_old_failed_alignment_blocks_submission_but_preserves_receipts_and_downloads(self):
        from app import main, result_storage
        from app.models import JobState
        from fastapi import HTTPException
        job = uuid4()
        self.root = self.root / str(job)
        self.root.mkdir()
        output = self.completed()
        (output / "temp/PlateStatus_WASP52.csv").write_text(
            "# filename,time,alignment_error\nframe1,2461320.1,True\nframe2,2461320.2,False\n")
        (output / "extra-table.csv").write_text("1,2,3\n" * 20000)
        self.assertIsNotNone(result_storage.compact_results(self.root))
        with patch.object(main, "store") as store, patch.object(main.executions, "active", return_value=False):
            store.path = self.root.parent / "jobs.sqlite3"
            store.get.return_value = SimpleNamespace(state=JobState.SUCCEEDED)
            with self.assertRaises(HTTPException) as exc:
                main.prepare_submission_files(job, None)
            self.assertEqual(exc.exception.status_code, 422)
            self.assertIn("1 measurement from images that failed to align", exc.exception.detail)
            self.assertLessEqual(len(exc.exception.detail), 200)
            self.assertEqual(main.prepare_submission_files(job, None, receipt_check=True), {"ready": True})
            self.assertGreater(main.refresh_package(job, None)["bytes"], 0)
            self.assertEqual((output / "AAVSO_WASP52.txt").read_text(), REPORT)

    def test_profile_data_changes_update_the_portable_worker_identity(self):
        source=self.root/"app";source.mkdir()
        (source/"worker.py").write_text("# unchanged code")
        for name in ("lco-instruments.json","lco-filters.json","planet-parameter-fields.json"):
            (source/name).write_text("{}")
        with patch("app.local_results.__file__",str(source/"local_results.py")):
            before=worker_digest()
            (source/"lco-instruments.json").write_text('{"updated":"physical detector"}')
            self.assertNotEqual(before,worker_digest())

    def test_inventory_guard_flags_new_families_without_rejecting_replacement_ids(self):
        path=Path(__file__).resolve().parents[3]/"scripts/audit-lco-instruments.py"
        spec=importlib.util.spec_from_file_location("lco_inventory_audit",path)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        result=module.audit(FIXTURE,["sq99","fa99","ep60","xy99"],
                            [*FIXTURE["public_imaging_types"],"1M0-SCICAM-NEW"])
        statuses={row["id"]:row["status"] for row in result["cameras"]}
        self.assertEqual([statuses[key] for key in ("sq99","fa99","ep60","xy99")],
                         ["automatic","automatic","review","unreviewed"])
        self.assertTrue(any("1M0-SCICAM-NEW" in issue for issue in result["issues"]))
        self.assertIn("Unreviewed camera: xy99",result["issues"])


if __name__=="__main__":
    unittest.main()
