import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from astropy.io import fits

from app import liverpool
from app.browser_lco_inputs import directory_source, input_file
from app.lco_downloads import DownloadCache
from app.liverpool_inputs import directory_members
from app.liverpool_metadata import FILTERS, filter_profile, validate_header, validate_selection, equipment_from_metadata, metadata
from app.observation_settings import settings_from_header
from app.exposure_timing import exposure_midpoint
from app.models import ReductionRequest


#public file with only needed header values
HEADER = {"TELESCOP": "Liverpool Telescope", "ORIGIN": "Liverpool JMU", "INSTRUME": "IO:O",
          "DETECTOR": "E2V CCD231-84-5-E24 S/N 08443-21-01", "OBJECT": "WASP-12", "PROPID": "PL19A22",
          "EXPID": "h_e_20190125_44_286_1_0", "DATE-OBS": "2019-01-26T04:16:42.679", "EXPTIME": 40.,
          "FILTER1": "SDSS-I", "FILTER2": "clear", "FILTER3": "clear", "CCDXBIN": 2, "CCDYBIN": 2,
          "NAXIS1": 2048, "NAXIS2": 2056, "PIXSCALE": .3037, "GAIN": 1.62, "READNOIS": 8.,
          "L1STATZE": 1, "L1STATTR": 1, "L1STATFL": 1, "L1ZERO": "DUMMY_AMP_HDU1",
          "L1FLAT": "h_SDSS-I-02_Clear-02_Clear-02_Clear_2.fits.20190123", "L1DATE": "2019-01-26 08:38:21 GMT"}
SEARCH = {"target": "WASP-12", "night": "2019-01-25", "instrument": "IO:O"}


def listing(count=12, *, token="1234", band="clear,sdss-i"):
    rows = []
    for index in range(count):
        name = f"h_e_20190125_44_{index + 1}_1_1"
        rows.append(f"<pre><a href='/archive/scratch/{token}/PL19A22/Pub/{name}.fits.gz'>{name}</a> IO:O 1 40.0 {band} 2019-01-26 04:16:{index:02d} WASP-12</pre>")
    return f"Search returned {count} frames" + "".join(rows)


class LiverpoolTests(unittest.TestCase):
    def test_browser_staging_matches_real_fits_and_rechecks_changed_rise_sources(self):
        import weakref
        from app.inspector import prepare_observation
        from app.lco_inputs import native_lco_inputs
        from app.models import ReductionSelection
        from app.target_saturation import saturated_target_frames
        fixture = json.loads((Path(__file__).parent / "fixtures/rise-2013-header.json").read_text())
        header = fits.Header({k: v for k, v in fixture["header"].items() if not k.startswith("NAXIS")})
        settings = settings_from_header(header)[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = root / "dataset"
            (dataset / "science").mkdir(parents=True)
            selected, received = [], []
            for index in range(3):
                name = f"q_e_20130830_1_{5060+index}_1_1.fits" + (".gz" if index else "")
                source = dataset / "science" / name
                values = np.arange(513 * 513, dtype=np.int16).reshape(513, 513)
                product = fits.PrimaryHDU(values, header)
                product.header["BSCALE"] = .125
                product.header["BZERO"] = 5000.
                product.header["DATE-OBS"] = f"2013-08-31T02:04:{32+index*4}.170"
                product.writeto(source)
                selected.append({"id": index, "filename": name})
                received.append({"id": index, "path": "science/" + name, "bytes": source.stat().st_size,
                                 "sha256": hashlib.sha256(source.read_bytes()).hexdigest()})
            archive = dataset / "liverpool-provenance.json"
            archive.write_text(json.dumps({"id": "a" * 64, "files": received}))
            (root / "liverpool-source.json").write_text(json.dumps({"id": "a" * 64, "provider": "liverpool", "files": selected}))
            selection = ReductionSelection(reference_frame=received[0]["path"], target=(25, 30),
                comparisons=[(45, 42)], planet_name="WASP-3 b", **{key: settings[key] for key in
                ("pixel_binning", "filter_name", "filter_min_nm", "filter_max_nm", "latitude", "longitude", "elevation")})
            args = dict(archive=archive, dataset=dataset, output=root / "output", observer_code="TEST", selection=selection)
            prepare_observation(**args)
            staged = sorted((root / "science-input").glob("*.fits"))
            expected = [fits.getdata(path, header=True) for path in staged]
            configuration = (root / "reduction-selection.json").read_bytes()
            with patch("app.inspector.sys", SimpleNamespace(platform="emscripten")), \
                    patch("app.inspector.exposure_midpoint", wraps=exposure_midpoint) as midpoint, \
                    patch("app.calibration._image_header", side_effect=AssertionError("repeated science header")):
                prepare_observation(**args)
            self.assertEqual(midpoint.call_count, len(received))
            self.assertEqual((root / "reduction-selection.json").read_bytes(), configuration)
            self.assertEqual(len(staged), 3)
            empty = io.BytesIO()
            fits.PrimaryHDU().writeto(empty)
            self.assertTrue(all(path.read_bytes() == empty.getvalue() for path in staged))
            with patch("astropy.io.fits.open", side_effect=AssertionError("checked non-lco mask")):
                self.assertIsNone(saturated_target_frames(root))
            original_api = fits.open, fits.getdata, fits.getheader
            with native_lco_inputs(root):
                for path, (pixels, hdr) in zip(staged, expected):
                    with patch("app.lco_inputs._liverpool_pixels", side_effect=AssertionError("early pixel read")):
                        self.assertEqual(fits.getheader(path), hdr)
                        with fits.open(path) as hdus:
                            self.assertEqual(hdus[0].shape, pixels.shape)
                            self.assertEqual(hdus[0].header, hdr)
                    data, actual = fits.getdata(path, header=True)
                    self.assertEqual(data.tobytes(), pixels.tobytes())
                    self.assertEqual(actual, hdr)
                    data[:] = 1.
                    released = weakref.ref(data)
                    del data
                    self.assertIsNone(released())
                    with fits.open(path, memmap=False) as hdus:
                        self.assertEqual(hdus[0].data.tobytes(), pixels.tobytes())
                with fits.open(staged[-1]) as hdus:
                    raw = source.read_bytes()
                    source.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                    with self.assertRaisesRegex(ValueError, "integrity check"):
                        _ = hdus[0].data
                    self.assertNotIn("data", hdus[0].__dict__)
                    source.write_bytes(raw)
                    self.assertEqual(hdus[0].data.tobytes(), expected[-1][0].tobytes())
            self.assertEqual((fits.open, fits.getdata, fits.getheader), original_api)
            with native_lco_inputs(root):
                self.assertEqual(fits.getdata(staged[-1]).tobytes(), expected[-1][0].tobytes())

    def test_liverpool_staging_falls_back_outside_unchanged_archive_budget(self):
        from app.inspector import _stage_archive_input
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "dataset/science/h_e_20190125_44_286_1_1.fits.gz"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"original")
            destination = root / "science-input/000000.fits"
            destination.parent.mkdir()
            report = {"existing_calibration": True, "unchanged_pixels": True, "source_sha256": "a" * 64}
            entries = {}
            for changed, budget in (({}, 0), ({}, 2048), ({"applied": ["bias"]}, 65536),
                                    ({"unchanged_pixels": False}, 65536), ({"existing_calibration": False}, 65536)):
                self.assertFalse(_stage_archive_input(source, destination, {**report, **changed}, fits.Header(HEADER),
                                                       (2056, 2048), entries, budget))
                self.assertFalse(destination.exists())
                self.assertFalse(entries)

    def test_batched_liverpool_reads_preserve_pixel_bytes_and_limit_expansion(self):
        from app.lco_inputs import inflate_liverpool

        class Source(io.BytesIO):
            reads = 0

            def read(self, size=-1):
                self.reads += 1
                return super().read(size)

        rng = np.random.default_rng(174)
        raw = rng.bytes(1024**2) + bytes(5 * 1024**2)
        packed = gzip.compress(raw, compresslevel=1)
        source = Source(packed)
        with patch("gzip.GzipFile", side_effect=AssertionError("reopened single image")), \
                patch("app.lco_inputs.MAX_LIVERPOOL_FRAME_BYTES", len(raw)):
            self.assertEqual(inflate_liverpool(source).read(), raw)
        self.assertLessEqual(source.reads, 4)
        self.assertFalse(source.closed)
        with patch("app.lco_inputs.MAX_LIVERPOOL_FRAME_BYTES", len(raw) - 1):
            for body in (packed, gzip.compress(raw[:1000]) + gzip.compress(raw[1000:])):
                with self.assertRaisesRegex(ValueError, "supported size"):
                    inflate_liverpool(io.BytesIO(body))

    def test_liverpool_stream_fallback_preserves_members_and_rejects_bad_trailers(self):
        from app.lco_inputs import inflate_liverpool

        class Sequential(io.BytesIO):
            def seekable(self):
                return False

            def seek(self, *_args):
                raise AssertionError("cannot seek this input")

        first, last = gzip.compress(b"first"), gzip.compress(b"last")
        bad_checksum = first[:-8] + bytes([first[-8] ^ 1]) + first[-7:]
        for kind in (Sequential, io.BytesIO):
            for data, expected in ((first, b"first"), (first + b"\0" * 25, b"first"),
                                   (first + last, b"firstlast"), (first + b"\0" * 15 + last, b"firstlast")):
                self.assertEqual(inflate_liverpool(kind(data)).read(), expected)
            for data in (bad_checksum, first + b"garbage", first + bad_checksum):
                with self.assertRaises(gzip.BadGzipFile):
                    inflate_liverpool(kind(data))
            with self.assertRaises(EOFError):
                inflate_liverpool(kind(first[:-2]))
        source = io.BytesIO(b"skip" + first + last)
        source.seek(4)
        self.assertEqual(inflate_liverpool(source).read(), b"firstlast")

    def test_gzip_headers_do_not_read_pixels_and_decoding_stays_bounded(self):
        from app.calibration import read_image
        from app.lco_inputs import MAX_LIVERPOOL_FRAME_BYTES
        from app.inspector import _image_header
        self.assertEqual(MAX_LIVERPOOL_FRAME_BYTES, liverpool.MAX_FILE)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "dataset/science/h_e_20190125_44_286_1_1.fits.gz"
            path.parent.mkdir(parents=True)
            pixels = np.arange(512 * 512, dtype=np.uint16).reshape(512, 512)
            header = fits.Header({k: v for k, v in HEADER.items() if not k.startswith("NAXIS")})
            primary = fits.PrimaryHDU(pixels, header)
            primary.header["EXTEND"] = True
            primary.writeto(path)
            expected = _image_header(path)
            self.assertTrue(expected["EXTEND"])
            original = read_image(path)
            (root / "liverpool-source.json").write_text("{}")
            (root / "dataset/liverpool-provenance.json").write_text("{}")
            with patch("astropy.io.fits.open", side_effect=AssertionError("full image opened")):
                self.assertEqual(_image_header(path), expected)
            decoded, header = read_image(path)
            self.assertEqual(decoded.tobytes(), original[0].tobytes())
            self.assertEqual(header, original[1])
            with patch("app.lco_inputs.MAX_LIVERPOOL_FRAME_BYTES", 1000), self.assertRaisesRegex(ValueError, "supported size"):
                read_image(path)

    def test_browser_header_reuse_requires_verified_unchanged_file_and_returns_independent_copies(self):
        from app import inspector, file_integrity
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "dataset/science/h_e_20190125_44_286_1_1.fits.gz"
            path.parent.mkdir(parents=True)
            (root / "liverpool-source.json").write_text("{}")
            (root / "dataset/liverpool-provenance.json").write_text("{}")
            header = fits.Header({k: v for k, v in HEADER.items() if not k.startswith("NAXIS")})
            fits.writeto(path, np.ones((12, 12), dtype=np.int16), header)
            expected = inspector._image_header(path)
            size, digest = path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()
            with patch("app.inspector.sys", SimpleNamespace(platform="emscripten")), \
                    patch.dict(file_integrity.browser_verified, {}, clear=True) as verified, \
                    patch.dict(inspector._LIVERPOOL_HEADERS, {}, clear=True) as cache, \
                    patch.object(inspector, "_MAX_LIVERPOOL_HEADERS", 1), \
                    patch("gzip.GzipFile", wraps=gzip.GzipFile) as opened:
                self.assertEqual(inspector._image_header(path), expected)
                self.assertFalse(cache)
                key = str(path.resolve())
                verified[key] = size, digest
                first = inspector._image_header(path)
                first["FILTER1"] = "changed"
                self.assertEqual(inspector._image_header(path), expected)
                self.assertEqual(opened.call_count, 2)
                verified[key] = size, "b" * 64
                self.assertEqual(inspector._image_header(path), expected)
                self.assertEqual(opened.call_count, 3)
                replacement = root / "replacement"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
                self.assertEqual(inspector._image_header(path), expected)
                self.assertEqual(opened.call_count, 4)
                self.assertEqual(len(cache), 1)
                verified.clear()
                self.assertEqual(inspector._image_header(path), expected)
                self.assertEqual(opened.call_count, 5)

    def test_gzip_multi_extension_keeps_banzai_science_and_bad_pixel_mask(self):
        from app.calibration import read_image
        from app.inspector import _image_header, _liverpool_primary
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "dataset/science/h_e_20190125_44_286_1_1.fits.gz"
            path.parent.mkdir(parents=True)
            (root / "liverpool-source.json").write_text("{}")
            (root / "dataset/liverpool-provenance.json").write_text("{}")
            primary = fits.PrimaryHDU(np.zeros((12, 12)), fits.Header({"TELESCOP": "Liverpool Telescope", "ORIGIN": "Liverpool JMU"}))
            science = fits.ImageHDU(np.full((12, 12), 11.), name="SCI")
            science.header.update(ORIGIN="LCOGT", RLEVEL=91, L1IDBIAS="bias", L1IDFLAT="flat")
            mask = np.zeros((12, 12), dtype=np.uint8)
            mask[4, 5] = 1
            fits.HDUList([primary, science, fits.ImageHDU(mask, name="BPM")]).writeto(path)
            self.assertEqual(_image_header(path)["ORIGIN"], "LCOGT")
            data, header = read_image(path)
            self.assertEqual(header["ORIGIN"], "LCOGT")
            self.assertEqual(data[0, 0], 11.)
            self.assertTrue(np.isnan(data[4, 5]))
            raw = gzip.decompress(path.read_bytes())
            #last member mimics primary image size
            size = len(primary.header.tostring()) + primary.header.data_size_padded
            path.write_bytes(gzip.compress(raw[:-size]) + gzip.compress(raw[-size:]))
            self.assertIsNone(_liverpool_primary(path))
            self.assertEqual(_image_header(path)["ORIGIN"], "LCOGT")
            np.testing.assert_array_equal(read_image(path)[0], data)

    def test_gzip_large_and_invalid_headers_fall_back_to_standard_reader(self):
        from app.inspector import _image_header, _liverpool_primary
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "dataset/science/h_e_20190125_44_286_1_1.fits.gz"
            path.parent.mkdir(parents=True)
            (root / "liverpool-source.json").write_text("{}")
            (root / "dataset/liverpool-provenance.json").write_text("{}")
            header = fits.Header({"TELESCOP": "Liverpool Telescope", "ORIGIN": "Liverpool JMU"})
            for index in range(360):
                header.add_history(f"Calibration step {index}")
            header["FILTER1"] = "SDSS-I"
            fits.PrimaryHDU(np.zeros((16, 16)), header).writeto(path)
            self.assertIsNone(_liverpool_primary(path))
            self.assertEqual(_image_header(path)["HISTORY"][-1], "Calibration step 359")
            path.write_bytes(gzip.compress(b"No header"))
            self.assertIsNone(_liverpool_primary(path))
            with self.assertRaises((OSError, ValueError)):
                _image_header(path)

    def test_only_verified_unbinned_ioo_geometry_exceeds_regular_pixel_limit(self):
        from app.image_analysis import image_too_large
        header = {**HEADER, "NAXIS1": 4096, "NAXIS2": 4112, "CCDXBIN": 1, "CCDYBIN": 1, "PIXSCALE": .15185}
        self.assertFalse(image_too_large(4096, 4096))
        self.assertFalse(image_too_large(4096, 4112, header=header))
        for changed in ({"CCDXBIN": 2}, {"TELESCOP": "Other"}, {"L1STATFL": 0}, {"INSTRUME": "RISE"},
                        {"NAXIS1": 4097}, {"NAXIS2": 4097}, {"NAXIS1": 4112, "NAXIS2": 4096}):
            with self.subTest(changed=changed):
                bad = {**header, **changed}
                self.assertTrue(image_too_large(bad["NAXIS1"], bad["NAXIS2"], header=bad))

    def test_unbinned_frame_survives_review_and_stripped_browser_solve(self):
        from app.browser_plate_solve import _image
        from app.calibration import read_image
        from app.frame_checks import frame_warning
        from app.sequence_screening import measure_background_pixels
        from services.browser_runner import engine
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            name = "science/h_e_20190125_44_286_1_1.fits"
            source = root / "dataset" / name
            source.parent.mkdir(parents=True)
            header = {**HEADER, "CCDXBIN": 1, "CCDYBIN": 1, "PIXSCALE": .15185}
            fits.PrimaryHDU(np.full((4112, 4096), 701, dtype=np.uint16),
                            fits.Header({k: v for k, v in header.items() if not k.startswith("NAXIS")})).writeto(source)
            self.assertIn("same value", frame_warning(source))
            pixels, header = read_image(source, keep_uint16=True)
            self.assertEqual(measure_background_pixels(pixels, header)["background_adu"], 701.)
            with patch.object(engine, "_reference_image", return_value=({}, pixels, header)):
                exported = engine.export_solve(root, {"reference_file": name})
            content = Path(exported["path"]).read_bytes()
            for bad in ("science/other.fits", name.replace("h_e_", "q_e_"), "other/" + name):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    _image(content, reference_file=bad)
            with self.assertRaises(ValueError):
                _image(content)
            stripped, width, height = _image(content, reference_file=name)
            self.assertEqual((width, height), (4096, 4112))
            self.assertNotIn("TELESCOP", fits.getheader(io.BytesIO(stripped)))

    def test_browser_inspection_limits_the_exception_to_ioo_directory_inputs(self):
        from services.browser_runner import engine
        frame = {"path": "science/h_e_20190125_44_286_1_1.fits.gz", "width": 4096, "height": 4112}
        with tempfile.TemporaryDirectory() as temporary, patch.object(engine, "disk_backed", True), \
                patch.object(engine, "image_scale", return_value=.15185), \
                patch("app.runner.inspect_observation"), \
                patch("app.browser_lco_inputs.directory_source", return_value={"source_sha256": "a" * 64}):
            root = Path(temporary) / str(uuid4())
            (root / "dataset").mkdir(parents=True)
            (root / "liverpool-source.json").write_text("{}")
            (root / "dataset/liverpool-provenance.json").write_text("{}")
            review = root / "observation-review.json"
            review.write_text(json.dumps({"frames": [frame]}))
            self.assertEqual(engine.inspect(root, {"observerCode": "TEST"})["pixelScale"], .15185)
            for bad in ({"width": 4097}, {"height": 4113}, {"path": "science/not-liverpool.fits.gz"}):
                review.write_text(json.dumps({"frames": [{**frame, **bad}]}))
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "16.8 million"):
                    engine.inspect(root, {"observerCode": "TEST"})

    def test_query_rejects_urls_instruments_and_invalid_dates(self):
        self.assertEqual(liverpool.query(**SEARCH), SEARCH)
        for key, values in (("target", ["../x", "https://x", "", "x" * 81]),
                            ("night", ["2025-02-30", "2025-1-1", "1999-01-01"]), ("instrument", ["SPRAT", "RATCam"])):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    liverpool.query(**{**SEARCH, key: value})

    def test_public_final_imaging_only(self):
        url = "/archive/scratch/1234/PL19A22/Pub/h_e_20190125_44_1_1_1.fits.gz"
        self.assertTrue(liverpool.public_url(url)[0].startswith(liverpool.SOURCE))
        for host in ("telescope.ljmu.ac.uk", "telescope.livjm.ac.uk"):
            self.assertEqual(liverpool.public_url("https://" + host + url)[0], "https://" + host + url)
        for bad in [url.replace("Pub", "Priv"), url.replace("_1.fits", "_9.fits"), url.replace("_1.fits", "_0.fits"),
                    url.replace("h_e", "v_e"), "https://evil.test" + url, "//evil.test" + url, url + "?redirect=x", url + "#x",
                    "https://telescope.ljmu.ac.uk.evil.test" + url, "https://telescope.ljmu.ac.uk:8000" + url,
                    "http://telescope.ljmu.ac.uk" + url, "https://user@telescope.ljmu.ac.uk" + url]:
            with self.subTest(url=bad), self.assertRaises(ValueError):
                liverpool.public_url(bad)

    def test_uncompressed_archive_frames_keep_their_original_names_and_pixels(self):
        rows, capped = liverpool.parse_listing(listing().replace(".fits.gz", ".fits"), SEARCH)
        self.assertFalse(capped)
        self.assertTrue(all(row["filename"].endswith(".fits") for row in rows))
        frame = {**rows[0], "filename": "h_e_20190125_44_286_1_1.fits", "observed_at": "2019-01-26T04:16:42Z"}
        raw = io.BytesIO()
        fits.PrimaryHDU(np.zeros((2056, 2048), dtype=np.int16),
                        fits.Header({k: v for k, v in HEADER.items() if not k.startswith("NAXIS")})).writeto(raw)
        self.assertEqual(liverpool.validate_image(raw.getvalue(), frame)["EXPID"], HEADER["EXPID"])
        run = liverpool.group_runs(rows, SEARCH)[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            cache = DownloadCache(root, run, provider="liverpool")
            published = []
            for item in rows:
                digest = hashlib.sha256(raw.getvalue()).hexdigest()
                cache.write(item, raw.getvalue(), digest)
                published.append({**item, "path": "science/" + item["filename"], "bytes": len(raw.getvalue()), "sha256": digest})
            cache.publish({**run, "files": published})
            descriptor = directory_source(root, provider="liverpool")
            self.assertTrue(all(item["path"].endswith(".fits") for item in descriptor["files"]))

    def test_expiring_urls_do_not_change_identity_and_groups_do_not_merge(self):
        a, _ = liverpool.parse_listing(listing(), SEARCH)
        b, _ = liverpool.parse_listing(listing(token="999"), SEARCH)
        first = liverpool.group_runs(a, SEARCH)[0]
        self.assertEqual(first["id"], liverpool.group_runs(b, SEARCH)[0]["id"])
        self.assertIsNone(first["import_error"])
        for key, value in (("proposal", "OTHER"), ("filter", "clear,sdss-r"), ("exposure", 20.), ("target", "WASP-13")):
            changed = copy.deepcopy(a)
            changed[0][key] = value
            self.assertEqual(len(liverpool.group_runs(changed, SEARCH)), 2)
        self.assertNotEqual(first["id"], liverpool.group_runs(a[:-1], SEARCH)[0]["id"])
        self.assertTrue(liverpool.group_runs(a, SEARCH, truncated=True)[0]["import_error"])

    def test_select_screens_only_the_requested_sequence_without_poisoning_full_search(self):
        first, _ = liverpool.parse_listing(listing(), SEARCH)
        second, _ = liverpool.parse_listing(listing(band="clear,sdss-r").replace("_44_", "_45_"), SEARCH)
        selected = liverpool.group_runs(first, SEARCH)[0]["id"]
        archive = liverpool.Archive()
        with patch.object(archive, "scan", return_value=(first + second, False)) as scan, \
                patch("app.liverpool.header_error", return_value=(True, None)) as header, \
                patch.object(archive, "on_listing") as learn:
            listing_result = archive.listing(**SEARCH, selected=selected)
            self.assertEqual([run["id"] for run in listing_result["runs"]], [selected])
            self.assertEqual(archive.select(selected, SEARCH)["id"], selected)
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(header.call_count, 1)
            learn.assert_not_called()
            self.assertEqual(len(archive.listing(**SEARCH)["runs"]), 2)
            learn.assert_called_once()
            self.assertEqual(archive.select(selected, SEARCH)["id"], selected)
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(header.call_count, 2)

    def test_incomplete_duplicate_private_or_wrong_night_lists_fail(self):
        self.assertEqual(liverpool.parse_listing("The search criteria provided did not match any LT observations.", SEARCH), ([], False))
        for html in [listing().replace("12 frames", "13 frames"), listing().replace("_2_1_1", "_1_1_1"),
                     listing().replace("/Pub/", "/Priv/"), listing().replace("20190125", "20190124"),
                     "Service unavailable", listing().replace("IO:O 1", "SPRAT 1")]:
            with self.subTest(html=html[:80]), self.assertRaises(ValueError):
                liverpool.parse_listing(html, SEARCH)

    def test_archive_storage_outage_has_a_specific_provider_error(self):
        html = 'Failed to create user directory: /data/archive/scratch/123<BR>No space left on device (28, ENOSPC)'
        with self.assertRaisesRegex(liverpool.ArchiveUnavailable, "Liverpool's archive is out of temporary storage"):
            liverpool.parse_listing(html, SEARCH)

    def test_header_screen_reports_missing_calibration_before_import_and_ignores_unreadable_files(self):
        run = {"files": [{"filename": "h_e_20190125_1_1_1_1.fits", "url": "/x"}]}
        complete = fits.Header({"SIMPLE": True, "NAXIS": 2, **HEADER})
        self.assertEqual(liverpool.header_error(run, read=lambda _: complete), (True, None))
        unnamed = complete.copy()
        for key in ("L1ZERO", "L1FLAT", "L1DATE"):
            unnamed.remove(key, ignore_missing=True)
        self.assertEqual(liverpool.header_error(run, read=lambda _: unnamed),
                         (True, "Liverpool bias, trim or flat calibration is incomplete."))
        self.assertEqual(liverpool.header_error(run, read=lambda _: fits.Header()), (False, None))

        def unreachable(_):
            raise OSError("offline")
        self.assertEqual(liverpool.header_error(run, read=unreachable), (False, None))

    def test_header_is_read_from_the_start_of_a_compressed_frame(self):
        hdu = fits.PrimaryHDU(np.zeros((64, 64), dtype="float32"))
        hdu.header.update({key: value for key, value in HEADER.items() if not key.startswith("NAXIS")})
        buffer = io.BytesIO()
        hdu.writeto(buffer)
        packed = gzip.compress(buffer.getvalue())
        class Reply:
            status_code = 206
            raw = SimpleNamespace(stream=lambda size, decode_content: iter([packed[:900], packed[900:]]))
            headers = {"Content-Range": "bytes 0-262143/6017000"}
            def __enter__(self): return self
            def __exit__(self, *a): return None
        run = {"files": [{"filename": "h_e_20190125_1_1_1_1.fits.gz", "url": "https://telescope.livjm.ac.uk/archive/scratch/1234/h_e/Pub/h_e_20190125_1_1_1_1.fits.gz"}]}
        with patch("app.liverpool.public_url", return_value=("https://example.invalid/frame", "", "")), \
                patch("app.liverpool.requests.get", return_value=Reply()) as get:
            run["id"] = "b" * 64
            with patch.object(liverpool, "archive", liverpool.Archive()), patch("app.liverpool.time.monotonic", return_value=100.) as now:
                header = liverpool.read_header(run)
                self.assertEqual(liverpool.archive.first_image(run["id"]), (6_017_000, 64, 64))
                self.assertIsNone(liverpool.archive.first_image("a" * 64))
                now.return_value = 221.
                self.assertIsNone(liverpool.archive.first_image(run["id"]))
        self.assertEqual(get.call_args.kwargs["headers"], {"Range": f"bytes=0-{liverpool.HEADER_BYTES - 1}"})
        self.assertEqual(header["L1STATZE"], HEADER["L1STATZE"])

    def test_archive_permission_failure_identifies_download_preparation(self):
        html = 'Failed to create user directory: /data/archive/scratch/123<BR>Permission denied (13, EACCES)'
        with self.assertRaisesRegex(liverpool.ArchiveUnavailable, "could not prepare download links"):
            liverpool.parse_listing(html, SEARCH)

    def test_filter_site_equipment_and_exposure_midpoint(self):
        header = fits.Header(HEADER)
        validate_header(header)
        settings, sources, instrument = settings_from_header(header)
        self.assertEqual(instrument, "liverpool")
        self.assertEqual(settings["filter_name"], "Liverpool IO:O SDSS-I")
        self.assertEqual([settings["filter_min_nm"], settings["filter_max_nm"]], [695.694, 834.847])
        self.assertTrue(sources["filter_min_nm"]["url"].endswith("IOO_SDSS-I.txt"))
        self.assertEqual(settings["longitude"], -17.8792)
        self.assertEqual(settings["elevation"], 2363)
        timing = exposure_midpoint(header)
        self.assertEqual(timing.offset_seconds, 20.)
        self.assertEqual(timing.time.utc.isot, "2019-01-26T04:17:02.679")
        selection = SimpleNamespace(**settings)
        validate_selection(header, selection)
        setup = equipment_from_metadata({**metadata(header), **settings})
        self.assertEqual(setup["camera"], "IO:O e2v CCD 231-84")
        self.assertEqual(setup["gain"], "1.62")
        self.assertEqual(setup["equipment_name"], "Liverpool IO:O SDSS-I 2x2")
        selection.filter_min_nm = 690.
        with self.assertRaisesRegex(ValueError, "wavelength"):
            validate_selection(header, selection)

    def test_unverified_filters_hardware_calibration_and_short_exposures_stop(self):
        changes = [{"INSTRUME": "RISE", "FILTER1": "og515+kg5"}, {"FILTER1": "unknown"}, {"FILTER2": "ND1.5"},
                   {"FILTER3": "ND3"}, {"DATE-OBS": "2012-01-01"}, {"L1STATFL": -1}, {"L1ZERO": ""},
                   {"NAXIS2": 2048}, {"CCDYBIN": 1}, {"PIXSCALE": .6}, {"GAIN": float("nan")},
                   {"DETECTOR": "Fairchild"}, {"EXPTIME": 1.}, {"READNOIS": -1}]
        for changed in changes:
            with self.subTest(change=changed), self.assertRaises(ValueError):
                validate_header({**HEADER, **changed})
        self.assertIsNone(filter_profile({**HEADER, "FILTER2": "ND3"}))

    def test_sdss_z_response_includes_detector_and_window_and_preserves_other_filters(self):
        reference = Path(__file__).with_name("fixtures") / "ioo_filter_throughput_and_qe.txt.gz"
        original = gzip.decompress(reference.read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(), FILTERS["SDSS-Z"][2])
        values = np.loadtxt(io.BytesIO(original))
        wavelength = values[:, 0] / 10  #original angstrom table while exotic uses nm
        response = np.nan_to_num(values[:, 5] * values[:, 8] * values[:, 9] / 1e6)
        half = response.max() / 2
        inside = np.flatnonzero(response >= half)
        first, last = inside[0], inside[-1]
        lower = np.interp(half, response[first-1:first+1], wavelength[first-1:first+1])
        upper = np.interp(half, response[last:last+2][::-1], wavelength[last:last+2][::-1])
        np.testing.assert_allclose(FILTERS["SDSS-Z"][:2], [lower, upper], atol=.0005, rtol=0)
        fixture = json.loads((reference.parent / "ioo-z-header.json").read_text())
        header = fits.Header(fixture["header"])
        validate_header(header)
        settings, sources, _ = settings_from_header(header)
        self.assertEqual(settings["filter_name"], "Liverpool IO:O SDSS-Z")
        self.assertEqual((settings["filter_min_nm"], settings["filter_max_nm"]), (834.707, 938.448))
        self.assertIn("4659466.v1", sources["filter_min_nm"]["url"])
        validate_selection(header, SimpleNamespace(**settings))
        expected = [(313.795, 381.876), (402.818, 552.669), (552.946, 682.800),
                    (695.694, 834.847), (385.170, 480.406), (490.498, 577.064)]
        self.assertEqual([v[:2] for k, v in FILTERS.items() if k != "SDSS-Z"], expected)

    def test_catalog_alias_search_uses_documented_or_operator(self):
        with patch("app.liverpool.requests.post") as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [listing().encode()]
            rows, capped = liverpool.Archive().scan("IO:O", "2019-01-25", "2019-01-26", targets=["WASP-12", "WASP12"])
            self.assertEqual(len(rows), 12)
            self.assertFalse(capped)
            self.assertEqual(post.call_args.args[0], "https://telescope.ljmu.ac.uk/cgi-bin/lt_search")
            self.assertEqual(post.call_args.kwargs["data"]["targname"], "WASP-12|WASP12")
        for aliases in ([], ["WASP-12|anything"], ["https://example.test"], ["WASP-12"] * 65):
            with self.subTest(aliases=aliases), self.assertRaises(ValueError):
                liverpool.Archive().scan("IO:O", "2019-01-25", "2019-01-26", targets=aliases)

    def test_archive_source_cannot_mix_providers_or_skip_review(self):
        valid = dict(job_id="test-job", archive_path="test-job/input.zip", inspect_only=True,
                     liverpool_run="a" * 64, liverpool_query=SEARCH)
        ReductionRequest(**valid)
        for change in [{"inspect_only": False}, {"lco_run": "b" * 64}, {"microobservatory_run": "b" * 64},
                       {"liverpool_query": {**SEARCH, "url": "https://evil.test"}}, {"liverpool_run": None}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                ReductionRequest(**{**valid, **change})

    def test_native_download_resume_integrity_and_browser_transport(self):
        frames, _ = liverpool.parse_listing(listing(), SEARCH)
        run = liverpool.group_runs(frames, SEARCH)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            cache = DownloadCache(root, run, provider="liverpool")
            received = []
            for index, frame in enumerate(run["files"]):
                data = b"unchanged original " + str(index).encode()
                digest = hashlib.sha256(data).hexdigest()
                cache.write(frame, data, digest)
                received.append({**frame, "path": "science/" + frame["filename"], "bytes": len(data), "sha256": digest})
            resumed = DownloadCache(root, run, provider="liverpool")
            self.assertEqual(resumed.read_verified(run["files"][0], 1000)[0], b"unchanged original 0")
            resumed.publish({**run, "files": received})
            descriptor = directory_source(root, provider="liverpool")
            self.assertEqual(descriptor["kind"], "liverpool-directory")
            self.assertEqual(len(descriptor["files"]), 12)
            self.assertTrue(directory_members(root / "dataset/liverpool-provenance.json", root / "dataset"))
            original, record = input_file(root, 0, descriptor["source_sha256"], provider="liverpool")
            self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), record["sha256"])
            original.write_bytes(b"different original!")
            with self.assertRaises(ValueError):
                directory_members(root / "dataset/liverpool-provenance.json", root / "dataset")

    def test_imported_headers_only_skip_rereads_of_unchanged_verified_originals(self):
        from app import archive_inputs, inspector, main
        from app.models import JobState, ReductionStatus
        from app.store import JobStore
        run = liverpool.group_runs(liverpool.parse_listing(listing(), SEARCH)[0], SEARCH)[0]
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "EXOPLANET_WORLD_WORK_ROOT": directory, "EXOPLANET_WORLD_DATA_ROOT": directory}):
            job = str(uuid4())
            root = Path(directory) / job
            root.mkdir()
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            cache = DownloadCache(root, run, provider="liverpool")
            pixels = np.zeros((2056, 2048), dtype=np.int16)
            for frame in run["files"]:
                header = fits.Header({k: v for k, v in HEADER.items() if not k.startswith("NAXIS")})
                header["EXPID"] = frame["filename"].removesuffix("_1.fits.gz") + "_0"
                header["DATE-OBS"] = frame["observed_at"].rstrip("Z")
                stream = io.BytesIO()
                fits.writeto(stream, pixels, header)
                data = gzip.compress(stream.getvalue(), compresslevel=1)
                cache.write(frame, data, hashlib.sha256(data).hexdigest())
            store = JobStore()
            store.create(ReductionStatus(job_id=job, state=JobState.QUEUED, progress=1, message="Queued"))
            request = ReductionRequest(job_id=job, archive_path=f"{job}/input.zip", inspect_only=True)
            cards = len(liverpool.validate_image(data, frame))
            with patch.object(main, "store", store), patch.object(liverpool, "MAX_HEADER_CARDS", 11 * cards), \
                    patch("app.archive_downloads.download_workers", return_value=1), \
                    patch.object(liverpool.requests.Session, "get", side_effect=AssertionError("already saved")), \
                    patch.object(main, "inspect_observation", wraps=main.inspect_observation) as inspect, \
                    patch.object(inspector, "_image_header", wraps=inspector._image_header) as reread:
                main._inspect_job(request, Event())
                self.assertEqual(store.get(job).state, JobState.READY, store.get(job).error)
                checks = inspect.call_args.kwargs["raw_checks"]
                self.assertEqual(len(checks), 11)
                self.assertEqual([call.args[0].name for call in reread.call_args_list], [run["files"][-1]["filename"]])
            published = json.loads((root / "dataset/liverpool-provenance.json").read_text())
            self.assertEqual(published["gzip_primary_sha256"], archive_inputs.primary_receipt(published["files"]))
            self.assertNotEqual(published["gzip_primary_sha256"], archive_inputs.primary_receipt(reversed(published["files"])))
            review = root / "observation-review.json"
            expected = review.read_bytes()
            main.inspect_observation(request)
            self.assertEqual(review.read_bytes(), expected)
            path = root / "dataset" / "science" / run["files"][0]["filename"]
            original = path.read_bytes()
            replacement = root / "replacement"
            replacement.write_bytes(original)
            replacement.replace(path)
            with patch.object(inspector, "_image_header", wraps=inspector._image_header) as reread:
                main.inspect_observation(request, raw_checks=checks)
                self.assertCountEqual([call.args[0].name for call in reread.call_args_list],
                                      [path.name, run["files"][-1]["filename"]])
                self.assertEqual(review.read_bytes(), expected)
            path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "integrity check"):
                main.inspect_observation(request, raw_checks=checks)

    def test_browser_primary_receipt_requires_matching_manifest_original_and_open_file(self):
        from app import archive_inputs, file_integrity, inspector
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "dataset"
            image = dataset / "science" / "h_e_20190125_44_286_1_1.fits.gz"
            image.parent.mkdir(parents=True)
            fits.writeto(image, np.zeros((2056, 2048), dtype=np.int16),
                         fits.Header({k: v for k, v in HEADER.items() if not k.startswith("NAXIS")}))
            raw = image.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            frame = {"id": 1, "path": f"science/{image.name}", "sha256": digest, "bytes": len(raw)}
            source = {"id": "e" * 64, "provider": "liverpool", "files": [{"id": 1, "filename": image.name}]}
            (root / liverpool.MANIFEST).write_text(json.dumps(source))
            archive = dataset / "liverpool-provenance.json"
            provenance = {"id": source["id"], "files": [frame]}
            receipt = archive_inputs.primary_receipt([frame])
            options = dict(archive=archive, dataset=dataset, output=root / "output",
                           observer_code="TEST", build_initialization=False)
            archive.write_text(json.dumps(provenance))
            inspector.prepare_observation(**options)
            review = root / "observation-review.json"
            expected = review.read_bytes()
            with patch("app.inspector.sys", SimpleNamespace(platform="emscripten")), \
                    patch.dict(file_integrity.browser_verified, {}, clear=True) as verified, \
                    patch.dict(inspector._LIVERPOOL_HEADERS, {}, clear=True) as cache, \
                    patch.object(inspector, "re", wraps=inspector.re) as scans:
                def body_scanned():
                    return any(isinstance(call.args[0], bytes) for call in scans.search.call_args_list)

                for marker, known in ((None, True), ("f" * 64, True), (receipt, False), (receipt, True)):
                    if known:
                        verified[str(image.resolve())] = len(raw), digest
                    else:
                        verified.clear()
                    archive.write_text(json.dumps({**provenance, **({"gzip_primary_sha256": marker} if marker else {})}))
                    cache.clear()
                    scans.reset_mock()
                    inspector.prepare_observation(**options)
                    self.assertEqual(review.read_bytes(), expected)
                    self.assertEqual(body_scanned(), not (known and marker == receipt))
                keys = {}
                archive_inputs.directory_members(archive, dataset, verified_primary=keys)
                replacement = root / "replacement"
                replacement.write_bytes(raw)
                replacement.replace(image)
                cache.clear()
                scans.reset_mock()
                inspector._image_header(image, primary_receipt=keys[frame["path"]])
                self.assertTrue(body_scanned())

    def test_serial_interrupted_import_never_publishes_a_partial_sequence_and_retry_reuses_originals(self):
        frames, _ = liverpool.parse_listing(listing(), SEARCH)
        run = liverpool.group_runs(frames, SEARCH)[0]
        fetched = []
        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def get(self, url, **_):
                fetched.append(url)
                if len(fetched) == 4:
                    raise liverpool.requests.ConnectionError("interrupted")
                return self
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            with patch.object(liverpool.archive, "select", side_effect=AssertionError("Unexpected archive search")), patch.object(liverpool, "DOWNLOAD_ATTEMPTS", 1), patch.object(liverpool.requests, "Session", Session), \
                    patch.object(liverpool, "read_response", return_value=b"verified original"), \
                    patch.object(liverpool, "validate_image", return_value=HEADER), \
                    patch("app.lco_resources.check_import_space", return_value={"additional_disk_bytes": 0}), \
                    patch("app.storage.require_space"), patch("app.archive_downloads.download_workers", return_value=1):
                with self.assertRaisesRegex(ValueError, "Verified 3 of 12 frames"):
                    liverpool.import_archive(root, lambda *_: None, Event())
                self.assertFalse((root / "dataset").exists())
                self.assertEqual(len(list(root.glob(".liverpool-downloading-*/science/*"))), 3)
                liverpool.import_archive(root, lambda *_: None, Event())
                self.assertEqual(len(fetched), 13)  #twelve originals plus one failed request
                self.assertTrue(directory_members(root / "dataset/liverpool-provenance.json", root / "dataset"))

    def test_slow_second_frame_keeps_prefetch_indices_and_publishes_in_source_order(self):
        from app import browser_import
        from contextlib import nullcontext
        run = liverpool.group_runs(liverpool.parse_listing(listing(), SEARCH)[0], SEARCH)[0]
        files = run["files"]
        release = Event()
        admission = []

        def get(url, **_):
            if url == files[1]["url"]:
                self.assertTrue(release.wait(5))
            return nullcontext(url.rsplit("/", 1)[1].encode())

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))

            def progress(_percent, message):
                if message != "Downloading Liverpool FITS 11 of 12":
                    return
                self.assertFalse((root / "dataset").exists())
                status = browser_import.status(root, "running")
                self.assertFalse(status["complete"])
                self.assertEqual([row["index"] for row in status["files"]], [0, *range(2, 12)])
                path, row = browser_import.original(root, 2, run["id"])
                self.assertEqual(path.read_bytes(), files[2]["filename"].encode())
                self.assertEqual(row["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
                with self.assertRaisesRegex(ValueError, "not ready"):
                    browser_import.original(root, 1, run["id"])
                release.set()

            with patch.object(liverpool.requests.Session, "get", side_effect=get), \
                    patch.object(liverpool, "read_response", side_effect=lambda data, *_: data), \
                    patch.object(liverpool, "validate_image", return_value=HEADER), \
                    patch("app.archive_downloads.download_workers", return_value=4), \
                    patch("app.lco_resources.check_import_space", side_effect=lambda *_, **kw: admission.append(kw)):
                liverpool.import_archive(root, progress, Event())
            self.assertTrue(release.is_set())
            self.assertEqual([i["downloaded"] for i in admission], list(range(1, 13)))
            for before, after in zip(admission, admission[1:]):
                self.assertEqual(before["total_bytes"], after["written_bytes"])
            ready = browser_import.status(root, "ready")
            self.assertTrue(ready["complete"])
            self.assertEqual([row["path"] for row in ready["files"]], ["science/" + f["filename"] for f in files])
            self.assertTrue(directory_members(root / "dataset/liverpool-provenance.json", root / "dataset"))

    def test_expired_links_are_renewed_once_for_parallel_downloads(self):
        from threading import Barrier
        run = liverpool.group_runs(liverpool.parse_listing(listing(), SEARCH)[0], SEARCH)[0]
        fresh = liverpool.group_runs(liverpool.parse_listing(listing(token="5678"), SEARCH)[0], SEARCH)[0]
        expired = Barrier(4)
        first = run["files"][0]["url"]

        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def get(self, url, **_):
                if "/1234/" in url and url != first:
                    expired.wait(timeout=5)
                    raise liverpool.requests.HTTPError(response=SimpleNamespace(status_code=404))
                return self

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = json.dumps(run)
            (root / liverpool.MANIFEST).write_text(original)
            with patch.object(liverpool.archive, "select", return_value=fresh) as select, \
                    patch.object(liverpool.requests, "Session", Session), \
                    patch.object(liverpool, "read_response", return_value=b"original"), \
                    patch.object(liverpool, "validate_image", return_value=HEADER), \
                    patch("app.lco_resources.check_import_space"), patch("app.storage.require_space"), \
                    patch("app.archive_downloads.download_workers", return_value=4):
                liverpool.import_archive(root, lambda *_: None, Event())
            select.assert_called_once_with(run["id"], run["query"], fresh=True)
            self.assertEqual((root / liverpool.MANIFEST).read_text(), original)
            self.assertTrue(directory_members(root / "dataset/liverpool-provenance.json", root / "dataset"))

    def test_expired_link_cannot_switch_to_another_sequence_or_frame(self):
        files, _ = liverpool.parse_listing(listing(), SEARCH)
        run = liverpool.group_runs(files, SEARCH)[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            changed = {**run, "files": files[1:]}
            wrong_link = {**run, "files": [{**files[0], "url": files[1]["url"]}, *files[1:]]}
            for fresh, message in [(changed, "selected sequence"), (wrong_link, "selected frame"),
                                   (liverpool.ArchiveUnavailable("Liverpool search is unavailable."), "Verified 0 of 12")]:
                with self.subTest(message=message), \
                        patch.object(liverpool.requests.Session, "get", side_effect=liverpool.requests.HTTPError(response=SimpleNamespace(status_code=410))), \
                        patch.object(liverpool.archive, "select", side_effect=[fresh]), \
                        self.assertRaisesRegex(ValueError, message):
                    liverpool.import_archive(root, lambda *_: None, Event())
                self.assertFalse((root / "dataset").exists())

    def test_a_dropped_connection_is_retried_within_the_same_import(self):
        frames, _ = liverpool.parse_listing(listing(), SEARCH)
        run = liverpool.group_runs(frames, SEARCH)[0]
        fetched = []

        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def get(self, url, **_):
                fetched.append(url)
                if len(fetched) in (4, 5):
                    raise liverpool.requests.ConnectionError("interrupted")
                return self
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            with patch.object(liverpool.archive, "select", return_value=run), patch.object(liverpool.requests, "Session", Session), \
                    patch.object(liverpool, "DOWNLOAD_WAITS", (0, 0, 0)), \
                    patch.object(liverpool, "read_response", return_value=b"verified original"), \
                    patch.object(liverpool, "validate_image", return_value=HEADER), \
                    patch("app.lco_resources.check_import_space", return_value={"additional_disk_bytes": 0}), \
                    patch("app.storage.require_space"), patch("app.archive_downloads.download_workers", return_value=1):
                liverpool.import_archive(root, lambda *_: None, Event())
            self.assertEqual(len(fetched), len(run["files"]) + 2)
            self.assertTrue((root / "dataset/liverpool-provenance.json").is_file())

    def test_parallel_retry_reuses_validated_originals_and_publishes_only_the_complete_sequence(self):
        from collections import Counter
        frames, _ = liverpool.parse_listing(listing(), SEARCH)
        run = liverpool.group_runs(frames, SEARCH)[0]
        fetched, lock, failed = Counter(), Lock(), Event()
        broken = run["files"][5]["filename"]

        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def get(self, url, **_):
                name = url.rsplit("/", 1)[-1]
                with lock:
                    fetched[name] += 1
                    if name == broken and not failed.is_set():
                        failed.set()
                        raise liverpool.requests.ConnectionError("interrupted")
                return self

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / liverpool.MANIFEST).write_text(json.dumps(run))
            with patch.object(liverpool.archive, "select", return_value=run), patch.object(liverpool, "DOWNLOAD_ATTEMPTS", 1), patch.object(liverpool.requests, "Session", Session), \
                    patch.object(liverpool, "read_response", return_value=b"verified original"), \
                    patch.object(liverpool, "validate_image", return_value=HEADER), \
                    patch("app.lco_resources.check_import_space", return_value={"additional_disk_bytes":0}), \
                    patch("app.storage.require_space"), patch("app.archive_downloads.download_workers", return_value=4):
                with self.assertRaisesRegex(ValueError, "completed frames are saved"):
                    liverpool.import_archive(root, lambda *_: None, Event())
                self.assertFalse((root / "dataset").exists())
                verified = {path.name for path in root.glob(".liverpool-downloading-*/science/*")}
                self.assertGreater(len(verified), 0)
                before = fetched.copy()
                liverpool.import_archive(root, lambda *_: None, Event())
                self.assertTrue(all(fetched[name] == before[name] for name in verified))
                published = json.loads((root / "dataset/liverpool-provenance.json").read_text())
                self.assertEqual([frame["filename"] for frame in published["files"]], [frame["filename"] for frame in run["files"]])
                self.assertTrue(directory_members(root / "dataset/liverpool-provenance.json", root / "dataset"))

    def test_browser_solve_accepts_verified_pipeline_calibration_without_extra_flats(self):
        from app.calibration import calibrate_reference
        from app.reference_context import reference_context
        from services.browser_runner import engine
        rise = json.loads((Path(__file__).with_name("fixtures") / "rise-2013-header.json").read_text())["header"]
        for header, name, missing in [(HEADER, "h_e_20190125_44_286_1_1.fits", "L1STATFL"),
                                      (rise, "q_e_20130830_1_5060_1_1.fits.gz", "L1STATDA")]:
            with self.subTest(camera=header["INSTRUME"]), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                dataset = root / "dataset"
                source = dataset / "science" / name
                source.parent.mkdir(parents=True)
                pixels = np.full((header["NAXIS2"], header["NAXIS1"]), 731.25, dtype=np.float32)
                pixels[2, 3] = 1450.5
                metadata = fits.Header({k: v for k, v in header.items() if not k.startswith("NAXIS")})
                fits.writeto(source, pixels, metadata)
                original = hashlib.sha256(source.read_bytes()).digest()
                reference = reference_context(dataset, f"science/{name}")
                request = {**reference, "calibrated": True}
                exported = engine.export_solve(root, request)
                np.testing.assert_array_equal(fits.getdata(exported["path"]), pixels)
                path, report = calibrate_reference(dataset, reference)
                self.assertEqual(path, source)
                self.assertTrue(report["existing_calibration"])
                self.assertEqual(report["applied"], [])
                self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), original)
                metadata[missing] = 0
                fits.writeto(source, pixels, metadata, overwrite=True)
                with self.assertRaisesRegex(ValueError, "calibration is incomplete"):
                    engine.export_solve(root, request)

    def test_pipeline_calibration_preserves_every_float64_pixel(self):
        from app.calibration import _calibrate_stored
        data = np.array([[0., -5.125, 2.**40, np.nan]], dtype=np.float64)
        original = data.tobytes()
        inventory = {"warnings": []}
        result, review, masters = _calibrate_stored(None, data, HEADER, inventory, None)
        self.assertEqual(result.tobytes(), original)
        self.assertEqual(review["applied"], [])
        self.assertEqual(masters, {})

    def test_native_preview_does_not_wait_for_or_rescan_the_complete_sequence(self):
        from app.calibration import CalibrationSession, calibration_inventory
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = uuid4()
            dataset = root / str(job) / "dataset"
            dataset.mkdir(parents=True)
            (dataset / "liverpool-provenance.json").write_text("{}")
            (dataset.parent / "liverpool-source.json").write_text("{}")
            reference = {"reference_file": "science/original.fits.gz", "revision": "revision"}
            with patch.object(Path, "rglob", side_effect=AssertionError("Preview scanned every original")), \
                    patch("app.calibration._image_header", return_value=HEADER):
                session = CalibrationSession(dataset)
                self.assertEqual(session.files, [])
                self.assertEqual(calibration_inventory(dataset, reference)["counts"], {"bias": 0, "dark": 0, "flat": 0})
            with patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": str(root),
                                         "EXOPLANET_WORLD_DATA_ROOT": str(root / "data")}):
                from app import main
                with patch.object(main, "observation_review", return_value={"frames": [{"path": reference["reference_file"], "error": None}]}), \
                        patch.object(main, "reference_context", return_value=reference), \
                        patch.object(main.frame_preparation, "status", return_value={"frames": {}, "state": "running"}), \
                        patch.object(main, "calibrated_selection_preview", return_value={"pixels": [1.0]}) as preview:
                    response = main.get_frame(job, 0, None, view="calibrated")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(json.loads(response.body)["pixels"], [1.0])
                    preview.assert_called_once()

    def test_damaged_compressed_or_truncated_fits_images_fail_before_publication(self):
        frame = {"camera": "IO:O", "proposal": HEADER["PROPID"], "target": HEADER["OBJECT"],
                 "filename": "h_e_20190125_44_286_1_1.fits.gz", "exposure": 40.,
                 "observed_at": "2019-01-26T04:16:42Z", "filter": "clear,sdss-i"}
        header = fits.Header({key: value for key, value in HEADER.items() if not key.startswith("NAXIS")})
        image = fits.PrimaryHDU(np.zeros((2056, 2048), dtype=np.int16), header=header)
        output = io.BytesIO()
        image.writeto(output)
        raw = output.getvalue()
        single_images = set()
        self.assertEqual(liverpool.validate_image(gzip.compress(raw), frame, single_images=single_images)["EXPTIME"], 40.)
        self.assertEqual(single_images, {frame["filename"]})
        single_images.clear()
        split = gzip.compress(raw[:2880]) + gzip.compress(raw[2880:])
        self.assertEqual(liverpool.validate_image(split, frame, single_images=single_images)["EXPTIME"], 40.)
        self.assertFalse(single_images)
        for broken in (b"bad gzip", gzip.compress(b"bad FITS"), gzip.compress(raw[:-100_000])):
            with self.subTest(size=len(broken)), self.assertRaisesRegex(ValueError, "Liverpool returned"):
                liverpool.validate_image(broken, frame)

    def test_package_and_local_sync_keep_liverpool_provenance_without_lco_claims(self):
        from app.lco_package import supplemental_files, manifest
        from app.local_results import safe_result_path
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings, _, _ = settings_from_header(fits.Header(HEADER))
            (root / "observing-setup.json").write_text(json.dumps({**metadata(HEADER), **settings, "filter": settings["filter_name"]}))
            (root / "dataset").mkdir()
            (root / "dataset/liverpool-provenance.json").write_text(json.dumps({"id": "a" * 64, "files": []}))
            files = supplemental_files(root)
            self.assertEqual(json.loads(files["equipment.json"])["status"], "automatic")
            self.assertEqual(manifest(files)["provider"], "liverpool")
            self.assertIn("liverpool-provenance.json", files)
            self.assertNotIn("lco-provenance.json", files)
            self.assertNotIn(b"BANZAI", files["README.txt"])
            self.assertTrue(safe_result_path("liverpool-provenance.json"))
            self.assertFalse(safe_result_path("liverpool-source.json"))


if __name__ == "__main__":
    unittest.main()
