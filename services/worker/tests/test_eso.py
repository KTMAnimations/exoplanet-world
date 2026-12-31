import copy
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import BoundedSemaphore, Event, Lock
import time
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app import eso
from app.eso_metadata import FILTER_ERROR, RAW_SECTION
from app.executions import ReductionCancelled

FIXTURES = Path(__file__).with_name("fixtures") / "eso"
#recorded from eso tap on 2026-12-18
SCIENCE_ROWS = list(csv.DictReader((FIXTURES / "science-rows.csv").open()))
CALIBRATION_ROWS = list(csv.DictReader((FIXTURES / "calibration-rows.csv").open()))
HEADERS = json.loads((FIXTURES / "headers.json").read_text())["headers"]
NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
SEARCH = {"target": "WASP-163", "night": "2021-07-06", "instrument": "SPECULOOS3"}
RUN_FIELDS = {"id", "provider", "target", "host", "host_status", "status", "night", "telescope", "site", "camera", "filter",
              "exposure", "dataset_scope", "frames", "darks", "calibrated", "start", "end", "span_minutes", "airmass_min",
              "airmass_max", "seeing", "programme", "science_files", "files", "import_error", "query"}
COMPRESS = shutil.which("compress")
STRUCTURAL = {"SIMPLE", "BITPIX", "NAXIS", "NAXIS1", "NAXIS2", "EXTEND", "BZERO", "BSCALE", "CHECKSUM", "DATASUM"}


def rows(objects=("CH_WASP-163",)):
    return [dict(row) for row in SCIENCE_ROWS if row["object"] in objects]


def selection_rows(science=None, calibration=None):
    science = rows() if science is None else science
    calibration = CALIBRATION_ROWS if calibration is None else calibration
    return ([{**r, "dp_cat": "SCIENCE"} for r in science] +
            [{**r, "dp_cat": "CALIB"} for r in calibration])


def wasp163():
    return next(run for run in eso.group_runs(SCIENCE_ROWS, now=NOW) if run["host"] == "WASP-163")


def frame(dp_id, role, exposure, band="", estsize=3000):
    return {"id": dp_id, "role": role, "filename": eso.stored_name(dp_id), "url": eso.FILE + dp_id,
            "observed_at": eso.iso(eso.frame_time(dp_id)), "exposure": exposure, "filter": band, "estsize": estsize}


def selected():
    run = wasp163()
    with patch.object(eso, "tap", return_value=selection_rows()):
        return eso.archive.select(run["id"], SEARCH, now=NOW)


def synthetic_pixels():
    """overscan rows at bias around sloped sky"""
    rows_, columns = np.mgrid[0:2088, 0:2048]
    pixels = (1000 + (rows_ * 7 + columns * 3) % 2000).astype(np.uint16)
    pixels[:20] = 300
    pixels[-20:] = 299
    pixels[0, :3] = [0, 1, 65535]
    return pixels


def raw_fits(role="science", changes=None, pixels=None):
    hdu = fits.PrimaryHDU(data=synthetic_pixels() if pixels is None else pixels)
    for key, value in {**HEADERS[role], **(changes or {})}.items():
        if key not in STRUCTURAL:
            hdu.header["HIERARCH " + key if " " in key else key] = value
    buffer = io.BytesIO()
    hdu.writeto(buffer, checksum=True)
    return buffer.getvalue()


def compressed(raw):
    return subprocess.run([COMPRESS, "-c", "-f"], input=raw, capture_output=True, check=True).stdout


class IdentityTests(unittest.TestCase):
    def test_archive_labels_resolve_to_catalogue_hosts_and_planets(self):
        for label, target, host in (("CH_WASP-144B", "WASP-144 b", "WASP-144"), ("CH_WASP-144", "WASP-144", "WASP-144"),
                                    ("Ch_Wasp-163", "WASP-163", "WASP-163"), ("CH_HATS-24", "HATS-24", "HATS-24"),
                                    ("CH_HATS-69 B", "HATS-69 b", "HATS-69"), ("CH_TOI2445B", "TOI-2445 b", "TOI-2445"),
                                    ("CH_LP791-18BD", "LP 791-18", "LP 791-18"), ("CH_HATS-48 A", "HATS-48 A", "HATS-48 A"),
                                    ("CH_QATAR 2", "Qatar-2", "Qatar-2"), ("CH_LHS3844", "LHS 3844", "LHS 3844"),
                                    ("CH_TOI-6175.01", "TOI-6175.01", "TOI-6175")):
            with self.subTest(label=label):
                identity = eso.label_host(label)
                self.assertEqual((identity["target"], identity["host"]), (target, host))
                self.assertIn(identity["host_status"], {"confirmed", "candidate"})
        self.assertEqual(eso.label_host("CH_WASP-144B")["status"], "confirmed")
        self.assertEqual(eso.label_host("CH_TOI-6175.01")["status"], "candidate")

    def test_white_dwarfs_fields_supernovae_and_variables_are_not_hosts(self):
        for label in ("CH_WD138-332", "CH_WD1953-011", "CH_EM01_304147", "CH_EM0167135_B", "EM01_164141", "CH_SN2023DDH_I",
                      "RR CAE", "CH_RRCAE", "CH_NSVS14256825", "V471 TAU", "CH_G29-38", "CH_IC4329A", "CH_74444_R_1",
                      "CH_", "", None, 7, "CH_WASP-144 comparison"):
            with self.subTest(label=label):
                self.assertIsNone(eso.label_host(label))

    def test_night_is_the_utc_date_sixteen_hours_earlier(self):
        for moment, night in (("2021-07-07T16:00:00.000Z", "2021-07-07"), ("2021-07-07T23:59:59.999Z", "2021-07-07"),
                              ("2021-07-08T00:00:00.000Z", "2021-07-07"), ("2021-07-08T11:40:00.000Z", "2021-07-07"),
                              ("2021-07-08T15:59:59.999Z", "2021-07-07"), ("2021-07-08T16:00:00.000Z", "2021-07-08")):
            with self.subTest(moment=moment):
                self.assertEqual(eso.night_of(moment), night)
        self.assertEqual(eso.night_start("2021-07-07"), datetime(2021, 7, 7, 16, tzinfo=timezone.utc))

    def test_stored_names_follow_the_shared_pattern(self):
        self.assertEqual(eso.stored_name("SPECU3.2021-07-06T22:47:37.070"), "SPECU3.2021-07-06T22-47-37.070.fits.fz")
        for bad in ("SPECU5.2021-07-06T22:47:37.070", "SPECU3.2021-07-06T22:47:37", "../SPECU3.2021-07-06T22:47:37.070"):
            with self.subTest(dp_id=bad), self.assertRaises(ValueError):
                eso.stored_name(bad)


class ListingTests(unittest.TestCase):
    def test_real_sequence_has_the_listing_fields_and_complete_frame_entries(self):
        runs = eso.group_runs(SCIENCE_ROWS, now=NOW)
        run = wasp163()
        self.assertEqual(set(run), RUN_FIELDS)
        self.assertRegex(run["id"], r"^[a-f0-9]{64}$")
        self.assertEqual((run["provider"], run["target"], run["night"], run["camera"], run["telescope"], run["site"]),
                         ("eso", "WASP-163", "2021-07-06", "SPECULOOS3", "SPECULOOS-South Ganymede", "Paranal"))
        self.assertEqual((run["filter"], run["exposure"], run["frames"], run["programme"], run["dataset_scope"]),
                         ("r'", 10.0, 14, "0107.A-9009(C)", "0107.A-9009(C)"))
        self.assertEqual((run["start"], run["end"], run["span_minutes"]), ("2021-07-06T22:47:37.070Z", "2021-07-06T22:54:23.210Z", 6.8))
        self.assertEqual((run["darks"], run["calibrated"], run["seeing"], run["import_error"]), (0, False, None, None))
        self.assertTrue(1.8 < run["airmass_min"] < run["airmass_max"] < 2.)  #airmass of the first frame
        self.assertEqual(run["query"], SEARCH)
        self.assertEqual(run["science_files"], [f["filename"] for f in run["files"]])
        for entry in run["files"]:
            self.assertEqual(set(entry), eso.ENTRY_KEYS)
            self.assertRegex(entry["filename"], eso.NAME.pattern)
            self.assertEqual(entry["url"], eso.FILE + entry["id"])
            self.assertEqual(entry["role"], "science")
        self.assertEqual(run["files"][0]["estsize"], 5986)
        self.assertFalse(any(r["host"] in ("WD138-332", "G29-38") for r in runs))
        singles = {r["target"]: r["import_error"] for r in runs if r["frames"] == 1}
        self.assertEqual(singles, {"HATS-69 b": eso.FEW, "LP 791-18": eso.FEW})
        self.assertEqual(eso.group_runs(list(reversed(SCIENCE_ROWS)), now=NOW), runs)

    def test_a_sequence_across_utc_midnight_is_one_night(self):
        run = next(run for run in eso.group_runs(SCIENCE_ROWS, now=NOW) if run["host"] == "WASP-157")
        self.assertEqual((run["night"], run["frames"]), ("2021-07-07", 12))
        self.assertTrue(run["start"].startswith("2021-07-07T23:") and run["end"].startswith("2021-07-08T00:"))

    def test_sequences_split_by_camera_filter_exposure_programme_and_night(self):
        base = rows()
        changed = []
        for index, row in enumerate(base):
            row = dict(row)
            if index % 2:
                row["exposure"] = "12.0"
            changed.append(row)
        self.assertEqual(sorted(r["frames"] for r in eso.group_runs(changed, now=NOW)), [7, 7])
        self.assertEqual(len(eso.group_runs([{**row, "prog_id": "0108.A-9009(C)"} if i < 5 else row
                                             for i, row in enumerate(base)], now=NOW)), 2)
        moved = [{**row, "dp_id": row["dp_id"].replace("SPECU3", "SPECU1"), "instrument": "SPECULOOS1"} if i < 5 else row
                 for i, row in enumerate(base)]
        cameras = {r["camera"]: r for r in eso.group_runs(moved, now=NOW)}
        self.assertEqual((cameras["SPECULOOS1"]["telescope"], cameras["SPECULOOS1"]["import_error"]),
                         ("SPECULOOS-South Io", eso.FEW))
        unverified = eso.group_runs([{**row, "filter_path": "Exo"} for row in base], now=NOW)[0]
        self.assertEqual(unverified["import_error"], FILTER_ERROR)
        self.assertEqual(eso.group_runs([{**row, "object": "CH_WASP-163B"} for row in base], now=NOW)[0]["target"], "WASP-163 b")

    def test_private_frames_are_not_listed_and_identity_tracks_the_frame_list(self):
        run = wasp163()
        hidden = [{**row, "release_date": "2027-01-01T00:00:00Z"} if i == 3 else row for i, row in enumerate(rows())]
        partial = eso.group_runs(hidden, now=NOW)[0]
        self.assertEqual(partial["frames"], 13)
        self.assertNotEqual(partial["id"], run["id"])
        self.assertEqual(eso.group_runs([{**row, "release_date": ""} for row in rows()], now=NOW), [])
        self.assertEqual(eso.sequence_id(run["files"]), run["id"])
        self.assertEqual(eso.sequence_id(list(reversed(run["files"])) + [frame("SPECU3.2021-07-07T11:02:49.310", "bias", 0.)]),
                         run["id"])
        with patch.object(eso, "MAX_FRAMES", 12):
            self.assertEqual(eso.group_runs(rows(), now=NOW)[0]["import_error"], eso.TOO_MANY)

    def test_malformed_archive_rows_fail_instead_of_being_guessed(self):
        good = rows()[0]
        for change in ({"dp_id": "SPECU3.2021-07-06 22:47:37.070"}, {"instrument": "SPECULOOS1"}, {"mjd_obs": "59401.96"},
                       {"exposure": "nan"}, {"exposure": "ten"}, {"access_estsize": "-1"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                eso.group_runs([{**good, **change}], now=NOW)


class Response:
    def __init__(self, status=200, body=b"", headers=None, delay=0):
        self.status_code, self.body, self.delay = status, body, delay
        self.headers = {"Content-Length": str(len(body))} if headers is None else headers

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise eso.requests.HTTPError(response=self)

    def iter_content(self, size):
        if self.delay:
            time.sleep(self.delay)
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]


class TapTests(unittest.TestCase):
    def test_csv_rows_and_service_failures(self):
        body = "dp_id,object\nSPECU3.2021-07-06T22:47:37.070,CH_WASP-163\n".encode()
        with patch.object(eso.requests, "get", return_value=Response(body=body)) as get:
            self.assertEqual(eso.tap("SELECT dp_id, object FROM dbo.raw", 10),
                             [{"dp_id": "SPECU3.2021-07-06T22:47:37.070", "object": "CH_WASP-163"}])
        params = get.call_args.kwargs["params"]
        self.assertEqual((params["REQUEST"], params["LANG"], params["FORMAT"], params["MAXREC"]), ("doQuery", "ADQL", "csv", "10"))
        for reply, error in ((Response(503), eso.ArchiveUnavailable), (Response(429), eso.ArchiveUnavailable),
                             (eso.requests.ConnectionError("reset"), eso.ArchiveUnavailable),
                             (eso.requests.Timeout("slow"), eso.ArchiveUnavailable),
                             (Response(body=b"<VOTABLE><INFO name='QUERY_STATUS' value='ERROR'/></VOTABLE>"), eso.ArchiveUnavailable),
                             (Response(body=b"dp_id,object\nSPECU3.x\n"), eso.ArchiveUnavailable),
                             (Response(body=b""), eso.ArchiveUnavailable)):
            with self.subTest(reply=reply), patch.object(eso.requests, "get", side_effect=[reply] if isinstance(reply, Exception) else None,
                                                         return_value=reply), self.assertRaises(error):
                eso.tap("SELECT dp_id, object FROM dbo.raw", 10)
        with patch.object(eso.requests, "get", return_value=Response(400, b"<VOTABLE/>")), self.assertRaises(ValueError) as caught:
            eso.tap("SELECT bogus FROM dbo.raw", 10)
        self.assertNotIsInstance(caught.exception, eso.ArchiveUnavailable)
        with patch.object(eso.requests, "get", return_value=Response(body=body)), self.assertRaisesRegex(ValueError, "more rows"):
            eso.tap("SELECT dp_id, object FROM dbo.raw", 1)
        with self.assertRaises(ValueError):
            eso.tap("SELECT 1", 0)


class CalibrationTests(unittest.TestCase):
    def test_at_most_seven_of_each_kind_nearest_and_from_the_same_night(self):
        run = wasp163()
        with patch.object(eso, "tap", return_value=CALIBRATION_ROWS) as tap:
            files = eso.calibration_for(run, now=NOW)
        query = tap.call_args.args[0]
        self.assertIn("instrument = 'SPECULOOS3' AND dp_cat = 'CALIB'", query)
        counts = {role: [f for f in files if f["role"] == role] for role in ("bias", "dark", "flat")}
        self.assertEqual({role: len(group) for role, group in counts.items()}, {"bias": 7, "dark": 7, "flat": 7})
        middle = eso.parse_time(run["start"]) + (eso.parse_time(run["end"]) - eso.parse_time(run["start"])) / 2
        distance = lambda entry: abs((eso.parse_time(entry["observed_at"]) - middle).total_seconds())
        available = [eso.frame_entry(row, "bias") for row in CALIBRATION_ROWS if row["dp_type"] == "BIAS"]
        self.assertEqual(sorted(f["id"] for f in counts["bias"]), sorted(e["id"] for e in sorted(available, key=distance)[:7]))
        #same night wins then nearest exposure
        self.assertTrue(all(eso.night_of(f["observed_at"]) == "2021-07-06" and f["exposure"] == 15. for f in counts["dark"]))
        self.assertTrue(all(f["filter"] == "r'" for f in counts["flat"]))
        self.assertTrue(all(f["filter"] == "" for f in counts["bias"] + counts["dark"]))
        self.assertEqual([f["role"] for f in files], ["bias"] * 7 + ["dark"] * 7 + ["flat"] * 7)
        for entry in files:
            self.assertEqual(set(entry), eso.ENTRY_KEYS)
            self.assertRegex(entry["filename"], eso.NAME.pattern)

    def test_a_missing_kind_or_private_calibration_stops_the_selection(self):
        run = wasp163()
        for missing in ("BIAS", "DARK", "FLAT"):
            with self.subTest(missing=missing), patch.object(eso, "tap", return_value=[r for r in CALIBRATION_ROWS if r["dp_type"] != missing]), \
                    self.assertRaisesRegex(ValueError, "^SPECULOOS bias, dark or flat frames are missing for this night.$"):
                eso.calibration_for(run, now=NOW)
        other_filter = [r for r in CALIBRATION_ROWS if r["filter_path"] != "r'"]
        private = [{**r, "release_date": "2027-01-01T00:00:00Z"} if r["dp_type"] == "FLAT" else r for r in CALIBRATION_ROWS]
        for calibration in (other_filter, private):
            with patch.object(eso, "tap", return_value=calibration), self.assertRaisesRegex(ValueError, "missing for this night"):
                eso.calibration_for(run, now=NOW)

    def test_select_requeries_the_night_and_attaches_calibration(self):
        run = wasp163()
        with patch.object(eso, "tap", return_value=selection_rows()) as tap:
            chosen = eso.archive.select(run["id"], SEARCH, now=NOW)
        tap.assert_called_once()
        night_query, limit = tap.call_args.args
        self.assertEqual(limit, 2 * eso.NIGHT_ROWS)
        self.assertIn("instrument = 'SPECULOOS3' AND mjd_obs >= 59400.666667 AND mjd_obs < 59403.666667", night_query)
        self.assertIn("(dp_cat = 'CALIB' OR (dp_cat = 'SCIENCE' AND mjd_obs >= 59401.656667 AND mjd_obs < 59402.676667))", night_query)
        with patch.object(eso, "tap", return_value=CALIBRATION_ROWS):
            self.assertEqual(chosen["files"], run["files"] + eso.calibration_for(run, now=NOW))
        self.assertEqual(chosen["id"], run["id"])
        self.assertEqual(chosen["science_files"], run["science_files"])
        self.assertEqual(len(chosen["files"]), 14 + 21)
        self.assertEqual(chosen["darks"], 7)
        self.assertEqual(chosen["rice_tile_rows"], 128)
        self.assertEqual(eso.sequence_id(chosen["files"]), run["id"])
        self.assertEqual(eso.download_plan(chosen), chosen["files"])
        for night_rows, message in ((rows()[1:], eso.CHANGED),
                                    ([{**r, "release_date": "2027-01-01T00:00:00Z"} if i == 0 else r for i, r in enumerate(rows())], eso.CHANGED),
                                    ([{**r, "filter_path": "Exo"} for r in rows()], eso.CHANGED)):
            with self.subTest(message=message), patch.object(eso, "tap", return_value=selection_rows(night_rows)), \
                    self.assertRaisesRegex(ValueError, message):
                eso.archive.select(run["id"], SEARCH, now=NOW)
        unverified = eso.group_runs([{**r, "filter_path": "Exo"} for r in rows()], now=NOW)[0]
        with patch.object(eso, "tap", return_value=selection_rows([{**r, "filter_path": "Exo"} for r in rows()])), \
                self.assertRaisesRegex(ValueError, FILTER_ERROR):
            eso.archive.select(unverified["id"], SEARCH, now=NOW)
        for run_id, search in (("x" * 64, SEARCH), (run["id"], {**SEARCH, "instrument": "SPECULOOS5"}),
                               (run["id"], {**SEARCH, "night": "2021-02-30"})):
            with self.subTest(search=search), patch.object(eso, "tap", side_effect=AssertionError("no search")), \
                    self.assertRaises(ValueError):
                eso.archive.select(run_id, search, now=NOW)

    def test_combined_search_retains_both_limits_and_checks_every_selection(self):
        run = wasp163()
        mixed, expected = selection_rows(), selected()
        with patch.object(eso, "tap", side_effect=[mixed[::2] + mixed[1::2], selection_rows(calibration=[])]) as tap:
            self.assertEqual(eso.archive.select(run["id"], SEARCH, now=NOW), expected)
            with self.assertRaisesRegex(ValueError, "missing for this night"):
                eso.archive.select(run["id"], SEARCH, now=NOW)
            self.assertEqual(tap.call_count, 2)
        for row in (mixed[0], mixed[-1]):
            with patch.object(eso, "NIGHT_ROWS", 2), patch.object(eso, "tap", return_value=[row, row]), \
                    self.assertRaisesRegex(ValueError, "more rows"):
                eso.archive.select(run["id"], SEARCH, now=NOW)
        for row in (rows()[0], {**mixed[0], "dp_cat": "UNKNOWN"}, {**mixed[-1], "instrument": "SPECULOOS2"}):
            with patch.object(eso, "tap", return_value=mixed + [row]), self.assertRaises(eso.ArchiveUnavailable):
                eso.archive.select(run["id"], SEARCH, now=NOW)


class DatasumTests(unittest.TestCase):
    def test_matches_astropy_across_blocks_carries_and_padding(self):
        shape = (137, 208)
        for pixels in (np.zeros(shape, dtype=np.int16), np.full(shape, -1, dtype=np.int16),
                       np.random.default_rng(23).integers(0, 65536, size=shape, dtype=np.uint16)):
            with self.subTest(first=pixels[0, 0]):
                buffer = io.BytesIO()
                fits.PrimaryHDU(data=pixels).writeto(buffer, checksum=True)
                raw = buffer.getvalue()
                with fits.open(io.BytesIO(raw), do_not_scale_image_data=True) as hdus:
                    header = hdus[0].header.copy()
                    layout = hdus[0].fileinfo()
                    self.assertEqual(hdus[0].verify_datasum(), 1)
                self.assertTrue(eso._valid_datasum(raw, layout, header))
                self.assertTrue(eso._valid_datasum(raw + b"trailing", layout, header))
                self.assertFalse(eso._valid_datasum(raw[:-1], layout, header))
                self.assertFalse(eso._valid_datasum(raw, layout, {}))
                self.assertFalse(eso._valid_datasum(raw, layout, {"DATASUM": "bad"}))
                for index in (layout["datLoc"], layout["datLoc"] + 2880, -1):
                    damaged = bytearray(raw)
                    damaged[index] ^= 1
                    with fits.open(io.BytesIO(damaged), do_not_scale_image_data=True) as hdus:
                        self.assertEqual(hdus[0].verify_datasum(), 0)
                    self.assertFalse(eso._valid_datasum(damaged, layout, header))


@unittest.skipIf(COMPRESS is None or eso.GZIP is None, "Synthetic .Z files need the Unix compress tool and gzip.")
class TranscodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.science = compressed(raw_fits())
        cls.science_frame = frame("SPECU3.2021-07-06T22:47:37.070", "science", 10., "r'", 5986)

    def transcode(self, data=None, expected=None, **options):
        options.setdefault("host", "WASP-163")
        options.setdefault("programme", "0107.A-9009(C)")
        return eso.transcode(self.science if data is None else data, expected or self.science_frame, **options)

    def test_all_signed_values_survive_unsigned_conversion(self):
        pixels = np.zeros(eso.RAW_SHAPE[::-1], dtype=np.uint16)
        pixels[20:52] = np.arange(65536, dtype=np.uint16).reshape(32, 2048)
        stored, _ = self.transcode(compressed(raw_fits(pixels=pixels)))
        with fits.open(io.BytesIO(stored), memmap=False) as hdus:
            np.testing.assert_array_equal(hdus[1].data, pixels[20:2068])

    def test_overscan_rows_are_removed_and_pixels_survive_losslessly(self):
        stored, header = self.transcode()
        self.assertEqual(stored, self.transcode()[0])  #same originals give same bytes
        expected = synthetic_pixels()[20:2068]
        with fits.open(io.BytesIO(stored), memmap=False) as hdus:
            self.assertIsInstance(hdus[1], fits.CompImageHDU)
            pixels = hdus[1].data
            self.assertEqual(pixels.dtype, np.uint16)
            self.assertTrue(np.array_equal(pixels, expected))
            self.assertGreater(np.median(pixels[0]), 900)
            self.assertGreater(np.median(pixels[-1]), 900)
        with fits.open(io.BytesIO(stored), memmap=False, do_not_scale_image_data=True) as hdus:
            self.assertEqual(hdus[1].data.dtype.kind, "i")
            self.assertTrue(np.array_equal(hdus[1].data.astype(np.int32) + 32768, expected))
        with fits.open(io.BytesIO(stored), memmap=False, disable_image_compression=True) as hdus:
            self.assertEqual((hdus[1].header["ZCMPTYPE"], hdus[1].header["ZBITPIX"], hdus[1].header["BZERO"]), ("RICE_1", 16, 32768))
            self.assertNotIn("ZQUANTIZ", hdus[1].header)
        self.assertEqual((header["NAXIS1"], header["NAXIS2"], header["IMAGEH"]), (2048, 2048, 2048))
        self.assertAlmostEqual(header["CRPIX2"], HEADERS["science"]["CRPIX2"] - 20, places=9)
        self.assertEqual(header["CRPIX1"], HEADERS["science"]["CRPIX1"])
        self.assertEqual(header["RAWSEC"], RAW_SECTION)
        self.assertEqual(header["SRCSHA"], hashlib.sha256(self.science).hexdigest())
        self.assertEqual(header["ARCFILE"], "SPECU3.2021-07-06T22:47:37.070.fits")
        self.assertNotIn("DATASUM", header)
        self.assertTrue(any("overscan" in str(card) for card in header["HISTORY"]))
        self.assertEqual(eso.stored_header(stored, self.science_frame, host="WASP-163")[1], header["SRCSHA"])

    def test_large_rice_tiles_preserve_pixel_values_headers_and_inspection(self):
        legacy, original, before = self.transcode(tile_rows=None, inspect=True)
        current, header, after = self.transcode(inspect=True)
        self.assertEqual((header, after), (original, before))
        self.assertEqual(self.transcode(tile_rows=None)[0], legacy)
        for data, height in ((legacy, 1), (current, 128)):
            with fits.open(io.BytesIO(data), memmap=False, disable_image_compression=True) as hdus:
                self.assertEqual((hdus[1].header["ZTILE1"], hdus[1].header["ZTILE2"]), (2048, height))
        with fits.open(io.BytesIO(legacy), memmap=False) as a, fits.open(io.BytesIO(current), memmap=False) as b:
            self.assertEqual(a[1].data.dtype, b[1].data.dtype)
            np.testing.assert_array_equal(a[1].data, b[1].data)
            np.testing.assert_array_equal(a[1].section[125:131, 10:15], b[1].section[125:131, 10:15])

    def test_inline_inspection_matches_reopening_stored_science(self):
        from app.frame_checks import frame_warning
        from app.inspector import _image_header
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / self.science_frame["filename"]
            stored, header, warning = self.transcode(inspect=True)
            self.assertEqual(stored, self.transcode()[0])
            path.write_bytes(stored)
            self.assertEqual(header, _image_header(path))
            self.assertEqual(warning, frame_warning(path))

    def test_retried_import_checks_follow_file_identity_and_preserve_review(self):
        from app import inspector
        stored = self.transcode(inspect=True)
        manifest = selected()
        missing = manifest["files"][1]["id"]
        Session.plan, Session.calls = {missing: [Response(503)] * eso.DOWNLOAD_ATTEMPTS}, []
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / eso.MANIFEST).write_text(json.dumps(manifest))
            with patch.object(eso.requests, "Session", Session), patch.object(eso, "transcode", return_value=stored), \
                    patch.object(eso, "DOWNLOAD_WAITS", (0, 0, 0)), \
                    patch("app.archive_downloads.download_workers", return_value=1), \
                    patch("app.lco_resources.check_import_space", return_value={}):
                with self.assertRaisesRegex(ValueError, "Verified 1 of 35"):
                    eso.import_archive(root, lambda *_: None, Event())
                checks = eso.import_archive(root, lambda *_: None, Event())
                self.assertEqual(Session.calls.count(manifest["files"][0]["url"]), 1)
            dataset = root / "dataset"
            self.assertEqual(len(checks), len(list((dataset / "science").iterdir())))
            options = dict(archive=dataset / eso.PROVENANCE, dataset=dataset, output=root / "output",
                           observer_code="TEST", build_initialization=False)
            expected = inspector.prepare_observation(**options)
            review = root / "observation-review.json"
            original = review.read_bytes()
            with patch.object(inspector, "_image_header", wraps=inspector._image_header) as read, \
                    patch.object(inspector, "frame_warning", wraps=inspector.frame_warning) as pixels:
                self.assertEqual(inspector.prepare_observation(**options, raw_checks=checks), expected)
                self.assertEqual(review.read_bytes(), original)
                read.assert_not_called()
                pixels.assert_not_called()
                image = next((dataset / "science").iterdir())
                replacement = root / "replacement"
                replacement.write_bytes(stored[0])
                replacement.replace(image)
                self.assertEqual(inspector.prepare_observation(**options, raw_checks=checks), expected)
                read.assert_called_once_with(image)
                pixels.assert_called_once_with(image)
                image.write_bytes(stored[0][:-1] + bytes([stored[0][-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "integrity check"):
                    inspector.prepare_observation(**options, raw_checks=checks)

    def test_calibration_frames_get_the_identical_trim(self):
        for role, dp_id, exposure, band in (("bias", "SPECU3.2021-07-15T11:02:49.310", 0., ""),
                                            ("dark", "SPECU3.2021-07-15T11:13:23.360", 60., ""),
                                            ("flat", "SPECU3.2021-07-15T11:00:12.010", 11.86, "r'")):
            with self.subTest(role=role):
                stored, header = eso.transcode(compressed(raw_fits(role)), frame(dp_id, role, exposure, band))
                self.assertEqual((header["NAXIS2"], header["CRPIX2"], header["RAWSEC"]), (2048, -19., RAW_SECTION))
                with fits.open(io.BytesIO(stored), memmap=False) as hdus:
                    self.assertTrue(np.array_equal(hdus[1].data, synthetic_pixels()[20:2068]))

    def test_damaged_or_mismatched_downloads_are_rejected(self):
        raw = raw_fits()
        corrupted = bytearray(raw)
        corrupted[-5000] ^= 0xFF  #pixel byte changed so datasum fails
        for data in (b"SIMPLE  =", self.science[:len(self.science) // 2], compressed(bytes(corrupted)),
                     compressed(raw[:2880 * 4])):
            with self.subTest(size=len(data)), self.assertRaises(eso.DamagedImage):
                self.transcode(data)
        for expected, options in (({**self.science_frame, "id": "SPECU3.2021-07-06T22:47:57.190"}, {}),
                                  ({**self.science_frame, "exposure": 12.}, {}),
                                  ({**self.science_frame, "filter": "g'"}, {}),
                                  ({**self.science_frame, "observed_at": "2021-07-06T22:47:39.070Z"}, {}),
                                  ({**self.science_frame, "role": "flat"}, {}),
                                  (None, {"host": "WASP-144"}), (None, {"programme": "0108.A-9009(C)"})):
            with self.subTest(options=options, expected=expected), self.assertRaises(ValueError) as caught:
                self.transcode(expected=expected, **options)
            self.assertNotIsInstance(caught.exception, eso.DamagedImage)
        with patch.object(eso, "MAX_UNPACKED", 1024 * 1024), self.assertRaisesRegex(eso.DamagedImage, "supported size"):
            self.transcode()
        wide = compressed(raw_fits(pixels=np.zeros((2048, 2048), dtype=np.uint16)))
        with self.assertRaisesRegex(ValueError, "geometry"):
            self.transcode(wide)


class FakeCache:
    stores = {}

    def __init__(self, root, manifest, *, provider):
        assert provider == "eso"
        self.root, self.saved = root, FakeCache.stores.setdefault(str(root), {})
        self.verified = {}
        self.written_bytes = sum(len(data) for data, _ in self.saved.values())

    def read_verified(self, frame, limit):
        saved = self.saved.get(frame["filename"])
        if saved:
            self.verified[eso.FOLDERS[frame["role"]] + "/" + frame["filename"]] = (frame["id"], saved[1])
        return saved

    def write(self, frame, data, digest):
        assert hashlib.sha256(data).hexdigest() == digest
        self.saved[frame["filename"]] = (data, digest)
        self.verified[eso.FOLDERS[frame["role"]] + "/" + frame["filename"]] = (frame["id"], digest)
        self.written_bytes += len(data)

    def publish(self, provenance):
        (self.root / "dataset").mkdir()
        (self.root / "dataset" / eso.PROVENANCE).write_text(json.dumps(provenance))


def fake_header(frame, rows_=2048):
    return {"INSTRUME": "SPECULOOS3", "TELESCOP": "SPECULOOS-GANYMEDE", "XBINNING": 1, "YBINNING": 1,
            "NAXIS1": 2048, "NAXIS2": rows_, "RAWSEC": RAW_SECTION, "ARCFILE": frame["id"] + ".fits"}


def fake_transcode(data, expected, *, host=None, programme=None, inspect=False, tile_rows=None):
    assert data == b"Z:" + expected["id"].encode() and host == "WASP-163" and programme == "0107.A-9009(C)"
    assert inspect
    return b"stored:" + data, {**fake_header(expected), "SRCSHA": hashlib.sha256(data).hexdigest()}, None


def fake_stored_header(data, expected, *, host=None, programme=None):
    original = data.removeprefix(b"stored:")
    return fake_header(expected), hashlib.sha256(original).hexdigest()


class Session:
    plan, calls, lock = {}, [], Lock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def get(self, url, **options):
        assert options["stream"] and not options["allow_redirects"]
        with Session.lock:
            Session.calls.append(url)
            outcomes = Session.plan.get(url.rsplit("/", 1)[1], [])
            outcome = outcomes.pop(0) if outcomes else None
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, Response):
            return outcome
        return Response(body=b"Z:" + url.rsplit("/", 1)[1].encode())


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = selected()
        (self.root / eso.MANIFEST).write_text(json.dumps(self.manifest))
        FakeCache.stores, Session.plan, Session.calls = {}, {}, []
        self.messages = []
        for target in (patch("app.lco_downloads.DownloadCache", FakeCache), patch.object(eso.requests, "Session", Session),
                       patch.object(eso, "transcode", side_effect=fake_transcode),
                       patch.object(eso, "stored_header", side_effect=fake_stored_header),
                       patch.object(eso, "DOWNLOAD_WAITS", (0, 0, 0)),
                       patch("app.lco_resources.check_import_space", return_value={}),
                       patch("app.archive_downloads.download_workers", return_value=1)):
            target.start()
        self.addCleanup(patch.stopall)

    def run_import(self, cancelled=None):
        return eso.import_archive(self.root, lambda percent, message: self.messages.append((percent, message)), cancelled or Event())

    def published(self):
        return json.loads((self.root / "dataset" / eso.PROVENANCE).read_text())

    def test_frames_are_imported_in_manifest_order_with_provenance(self):
        self.run_import()
        files = self.manifest["files"]
        self.assertEqual(Session.calls, [f["url"] for f in files])
        provenance = self.published()
        self.assertEqual(provenance["rice_tile_rows"], 128)
        self.assertEqual(provenance["id"], self.manifest["id"])
        self.assertEqual(provenance["acknowledgement"], "Based on observations collected at the European Southern "
                                                        "Observatory under ESO programme 0107.A-9009(C).")
        self.assertNotIn("url", json.dumps(provenance["files"]))
        folders = {"science": "science", "bias": "bias", "dark": "darks", "flat": "flats"}
        for entry, original in zip(provenance["files"], files):
            downloaded = b"Z:" + original["id"].encode()
            self.assertEqual(entry, {**{k: v for k, v in original.items() if k != "url"},
                                     "path": folders[original["role"]] + "/" + original["filename"],
                                     "bytes": len(b"stored:" + downloaded),
                                     "sha256": hashlib.sha256(b"stored:" + downloaded).hexdigest(),
                                     "source_sha256": hashlib.sha256(downloaded).hexdigest(),
                                     "transform": "ESO .Z decompressed; overscan rows trimmed; lossless RICE"})
        texts = [message for _, message in self.messages]
        self.assertEqual(texts[0], "Downloading ESO FITS 0 of 35")
        self.assertEqual(texts[-1], "Downloading ESO FITS 35 of 35")
        self.assertEqual(self.messages[-1][0], 15)
        self.run_import()  #already published so skip
        self.assertEqual(len(Session.calls), 35)

    def test_dropped_connections_and_server_errors_are_retried(self):
        name = self.manifest["files"][4]["id"]
        Session.plan = {name: [eso.requests.ConnectionError("reset"), Response(503),
                               Response(body=b"Z:" + name.encode(), headers={"Content-Length": "99"})]}
        self.run_import()
        self.assertEqual(Session.calls.count(eso.FILE + name), 4)
        self.assertIn("Retrying ESO FITS 4 of 35", [message for _, message in self.messages])
        self.assertTrue((self.root / "dataset" / eso.PROVENANCE).is_file())

    def test_a_failed_import_publishes_nothing_and_a_retry_reuses_saved_frames(self):
        name = self.manifest["files"][4]["id"]
        Session.plan = {name: [eso.requests.ConnectionError("reset")] * eso.DOWNLOAD_ATTEMPTS}
        with self.assertRaisesRegex(ValueError, r"^ESO could not deliver the next FITS frame\. Verified 4 of 35 frames\. Retry"):
            self.run_import()
        self.assertFalse((self.root / "dataset").exists())
        Session.calls = []
        self.run_import()
        self.assertEqual(Session.calls, [f["url"] for f in self.manifest["files"][4:]])
        self.assertEqual([f["id"] for f in self.published()["files"]], [f["id"] for f in self.manifest["files"]])
        self.assertIn("Checking saved ESO FITS 1 of 35", [message for _, message in self.messages])

    def test_restart_leaves_saved_frames_for_full_inspection(self):
        name = self.manifest["files"][1]["id"]
        Session.plan = {name: [Response(503)] * eso.DOWNLOAD_ATTEMPTS}
        with self.assertRaisesRegex(ValueError, "Verified 1 of 35"):
            self.run_import()
        with patch.dict("app.archive_downloads._retry_warnings", clear=True):
            checks = self.run_import()
        self.assertNotIn(self.manifest["files"][0]["id"], checks)
        self.assertIn(name, checks)

    def test_slow_frame_does_not_block_saving_later_frames(self):
        files, release = self.manifest["files"], Event()
        missing = files[1]

        class Stalled(Session):
            def get(self, url, **options):
                if url == missing["url"] and not release.wait(3):
                    raise AssertionError("later frames did not finish")
                return super().get(url, **options)

        def progress(percent, message):
            if message == "Downloading ESO FITS 34 of 35":
                self.assertFalse((self.root / "dataset").exists())
                release.set()

        Session.plan = {missing["id"]: [Response(503) for _ in range(eso.DOWNLOAD_ATTEMPTS)]}
        with patch.object(eso.requests, "Session", Stalled), patch("app.archive_downloads.download_workers", return_value=2):
            with self.assertRaisesRegex(ValueError, "Verified 34 of 35"):
                eso.import_archive(self.root, progress, Event())
        self.assertFalse((self.root / "dataset").exists())
        Session.calls = []
        self.run_import()
        self.assertEqual(Session.calls, [missing["url"]])
        self.assertEqual([f["id"] for f in self.published()["files"]], [f["id"] for f in files])

    def test_withdrawn_frames_and_mismatched_downloads_stop_without_retrying(self):
        name = self.manifest["files"][2]["id"]
        Session.plan = {name: [Response(404)]}
        with self.assertRaisesRegex(ValueError, "no longer public"):
            self.run_import()
        self.assertEqual(Session.calls.count(eso.FILE + name), 1)
        with patch.object(eso, "transcode", side_effect=ValueError("An ESO image does not match the selected sequence.")), \
                self.assertRaisesRegex(ValueError, "does not match"):
            self.run_import()
        self.assertFalse((self.root / "dataset").exists())

    def test_a_damaged_download_is_fetched_again(self):
        failures = []

        def damaged_once(data, expected, **options):
            if expected["role"] == "flat" and not failures:
                failures.append(expected["id"])
                raise eso.DamagedImage("ESO returned a damaged image. Retry the import.")
            return fake_transcode(data, expected, **options)

        with patch.object(eso, "transcode", side_effect=damaged_once):
            self.run_import()
        self.assertEqual(Session.calls.count(eso.FILE + failures[0]), 2)

    def test_cancellation_stops_before_publication(self):
        cancelled = Event()

        def progress(percent, message):
            if message.startswith("Downloading ESO FITS 3 "):
                cancelled.set()

        with self.assertRaises(ReductionCancelled):
            eso.import_archive(self.root, progress, cancelled)
        self.assertFalse((self.root / "dataset").exists())
        self.assertLessEqual(len(FakeCache.stores[str(self.root)]), 4)

    def test_a_waiting_import_can_be_cancelled(self):
        cancelled = Event()
        with eso._import_turn(self.root.resolve(), lambda *_: None, Event()):
            with self.assertRaises(ReductionCancelled):
                eso.import_archive(self.root, lambda _, message: cancelled.set(), cancelled)
        self.assertEqual(Session.calls, [])

    def test_second_sequence_waits_when_memory_is_low(self):
        cancelled = Event()
        with patch("app.lco_resources.available_memory", return_value=4 * 1024**3), \
                eso._import_turn(self.root / "other", lambda *_: None, Event()):
            with self.assertRaises(ReductionCancelled):
                eso.import_archive(self.root, lambda *_: cancelled.set(), cancelled)
        self.assertEqual(Session.calls, [])
        self.run_import()
        self.assertEqual(len(Session.calls), len(self.manifest["files"]))

    def test_mixed_detector_configurations_are_rejected(self):
        def mixed(data, expected, **options):
            stored, header, warning = fake_transcode(data, expected, **options)
            return stored, {**header, "NAXIS2": 2088} if expected["role"] == "dark" else header, warning

        with patch.object(eso, "transcode", side_effect=mixed), self.assertRaisesRegex(ValueError, "mixes detector configurations"):
            self.run_import()
        self.assertFalse((self.root / "dataset").exists())

    def test_parallel_downloads_respect_the_shared_limit(self):
        active, peak, lock = [0], [0], Lock()

        class Slow(Response):
            def iter_content(self, size):
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(.02)
                with lock:
                    active[0] -= 1
                yield self.body

        class SlowSession(Session):
            def get(self, url, **options):
                Session.calls.append(url)
                return Slow(body=b"Z:" + url.rsplit("/", 1)[1].encode())

        self.assertEqual(eso.DOWNLOADS._initial_value, 5)
        with patch.object(eso.requests, "Session", SlowSession), patch.object(eso, "DOWNLOADS", BoundedSemaphore(2)), \
                patch("app.archive_downloads.download_workers", return_value=4):
            self.run_import()
        self.assertEqual(peak[0], 2)
        self.assertEqual([f["id"] for f in self.published()["files"]], [f["id"] for f in self.manifest["files"]])

    def test_two_conversions_overlap_five_transfers_with_five_sessions(self):
        first = self.manifest["files"][0]
        ready, release, lock = Event(), Event(), Lock()
        opened, closed, active, held = [], [], set(), set()
        converting = 0

        def signal():
            if converting == 2 and len(active) == 5:
                ready.set()

        class Tracked(Session):
            def __enter__(self):
                opened.append(self)
                return self

            def __exit__(self, *_):
                assert self not in active
                closed.append(self)

            def get(self, url, **options):
                with lock:
                    assert self not in active
                    active.add(self)
                    if url != first["url"]:
                        assert first["filename"] in next(iter(FakeCache.stores.values()))
                        if len(held) < 2:
                            held.add(url)
                    block = url != first["url"] and url not in held
                    signal()
                try:
                    if block and not release.wait(5):
                        raise AssertionError("Transfer did not resume")
                    return super().get(url, **options)
                finally:
                    with lock:
                        active.remove(self)

        def convert(data, frame, **options):
            nonlocal converting
            with lock:
                converting += 1
                self.assertLessEqual(converting, 2)
                signal()
            try:
                if frame["url"] in held and not release.wait(5):
                    raise AssertionError("Conversion did not resume")
                return fake_transcode(data, frame, **options)
            finally:
                with lock:
                    converting -= 1

        with patch.object(eso.requests, "Session", Tracked), patch.object(eso, "transcode", convert), \
                patch("app.archive_downloads.download_workers", return_value=4), \
                patch("app.lco_resources.available_memory", return_value=7 * 1024**3), ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.run_import)
            try:
                self.assertTrue(ready.wait(3))
                self.assertFalse((self.root / "dataset").exists())
            finally:
                release.set()
            result.result(timeout=3)
        self.assertEqual(len(opened), 5)
        self.assertCountEqual(closed, opened)
        self.assertCountEqual(Session.calls, [f["url"] for f in self.manifest["files"]])
        self.assertEqual([f["id"] for f in self.published()["files"]], [f["id"] for f in self.manifest["files"]])

    def test_cancelled_before_conversion_releases_the_http_session(self):
        cancelled, closed = Event(), Event()
        read = eso.read_response

        class Tracked(Session):
            def __exit__(self, *_):
                closed.set()

        def cancel_after_transfer(*args):
            data = read(*args)
            cancelled.set()
            return data

        with patch.object(eso.requests, "Session", Tracked), patch.object(eso, "read_response", cancel_after_transfer), \
                patch.object(eso, "transcode") as convert, self.assertRaises(ReductionCancelled):
            eso.import_archive(self.root, lambda *_: None, cancelled)
        self.assertTrue(closed.is_set())
        self.assertEqual(len(Session.calls), 1)
        convert.assert_not_called()
        self.assertFalse((self.root / "dataset").exists())

    def test_another_observer_finishes_while_a_frame_is_stalled(self):
        stalled, resume, lock = Event(), Event(), Lock()
        first = self.manifest["files"][1]["url"]
        active = peak = 0

        class SlowSession(Session):
            def get(self, url, **options):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                    block = url == first and not stalled.is_set()
                    if block:
                        stalled.set()
                try:
                    if block and not resume.wait(6):
                        raise AssertionError("second import did not finish")
                    time.sleep(.005)
                    return super().get(url, **options)
                finally:
                    with lock:
                        active -= 1

        with tempfile.TemporaryDirectory() as directory, patch.object(eso.requests, "Session", SlowSession), \
                patch("app.archive_downloads.download_workers", return_value=4), \
                patch("app.lco_resources.available_memory", return_value=8 * 1024**3), ThreadPoolExecutor(2) as pool:
            other = Path(directory)
            (other / eso.MANIFEST).write_text(json.dumps(self.manifest))
            earlier = pool.submit(self.run_import)
            try:
                self.assertTrue(stalled.wait(3))
                later = pool.submit(eso.import_archive, other, lambda *_: None, Event())
                later.result(timeout=3)
                self.assertFalse((self.root / "dataset").exists())
                self.assertTrue((other / "dataset" / eso.PROVENANCE).is_file())
            finally:
                resume.set()
            earlier.result(timeout=3)
            self.assertLessEqual(peak, 5)
            self.assertGreater(peak, 1)
            self.assertEqual(self.published()["files"], json.loads((other / "dataset" / eso.PROVENANCE).read_text())["files"])

    def test_restored_legacy_imports_use_original_row_tiles(self):
        del self.manifest["rice_tile_rows"]
        (self.root / eso.MANIFEST).write_text(json.dumps(self.manifest))
        with patch.object(eso, "transcode", side_effect=fake_transcode) as transcode:
            self.run_import()
        self.assertEqual(transcode.call_count, len(self.manifest["files"]))
        self.assertTrue(all(c.kwargs["tile_rows"] is None for c in transcode.call_args_list))
        self.assertNotIn("rice_tile_rows", self.published())

    def test_tampered_manifests_are_rejected_before_any_download(self):
        files = self.manifest["files"]
        variants = [
            *({**self.manifest, "rice_tile_rows": value} for value in (None, 1, 64, 128., "128", True)),
            {**self.manifest, "files": files[1:]},
            {**self.manifest, "files": [{**files[0], "url": "https://example.org/x"}, *files[1:]]},
            {**self.manifest, "files": [{**files[0], "filename": "../x.fits.fz"}, *files[1:]]},
            {**self.manifest, "files": [{**files[0], "extra": 1}, *files[1:]]},
            {**self.manifest, "files": [*files[:14], *[{**f, "role": "bias"} for f in files[14:]]]},
            {**self.manifest, "files": [*files, *files[-1:]]},
            {**self.manifest, "files": [*files[:-1], {**files[-1], "filter": "I+z"}]},
            {**self.manifest, "provider": "liverpool"},
            {**self.manifest, "camera": "SPECULOOS1"},
            {**self.manifest, "programme": "not a programme"},
        ]
        for variant in variants:
            with self.subTest(variant=variant.get("provider")), self.assertRaises(ValueError):
                (self.root / eso.MANIFEST).write_text(json.dumps(variant))
                self.run_import()
        self.assertEqual(Session.calls, [])
        self.assertEqual(eso.download_plan(copy.deepcopy(self.manifest)), files)


if __name__ == "__main__":
    unittest.main()



class StoredDatasetTests(unittest.TestCase):
    """import read back like browser does"""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = selected()
        (self.root / eso.MANIFEST).write_text(json.dumps(self.manifest))
        Session.plan, Session.calls = {}, []
        for target in (patch.object(eso.requests, "Session", Session),
                       patch.object(eso, "transcode", side_effect=fake_transcode),
                       patch.object(eso, "stored_header", side_effect=fake_stored_header),
                       patch("app.lco_resources.check_import_space", return_value={}),
                       patch("app.archive_downloads.download_workers", return_value=1)):
            target.start()
        self.addCleanup(patch.stopall)

    def test_published_dataset_is_a_verified_raw_archive_directory(self):
        from app.archive_inputs import directory_members
        from app.archive_providers import archive_dataset, calibrated_dataset, calibration_files
        from app.browser_lco_inputs import directory_source, input_file
        eso.import_archive(self.root, lambda *_: None, Event())
        dataset = self.root / "dataset"
        self.assertEqual((archive_dataset(dataset), calibrated_dataset(dataset)), ("eso", False))
        self.assertEqual(sorted(path.name for path in dataset.iterdir() if path.is_dir()), ["bias", "darks", "flats", "science"])
        self.assertEqual(len(calibration_files(dataset)), sum(f["role"] != "science" for f in self.manifest["files"]))
        source = directory_source(self.root, provider="eso")
        self.assertEqual(source["kind"], "eso-directory")
        folders = {"science": "science", "bias": "bias", "dark": "darks", "flat": "flats"}
        self.assertEqual([record["path"].split("/")[0] for record in source["files"]],
                         [folders[f["role"]] for f in self.manifest["files"]])
        flat = next(record for record in source["files"] if record["path"].startswith("flats/"))
        path, _ = input_file(self.root, flat["index"], source["source_sha256"], provider="eso")
        self.assertTrue(path.read_bytes().startswith(b"stored:"))
        self.assertTrue(directory_members(dataset / eso.PROVENANCE, dataset))
        dark = next(f for f in self.manifest["files"] if f["role"] == "dark")
        (dataset / "darks" / dark["filename"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            directory_members(dataset / eso.PROVENANCE, dataset)
