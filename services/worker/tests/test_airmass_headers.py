import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
from astropy.io import fits

from app.airmass_headers import frozen_airmass_keys, frozen_airmass_note, without_keys
from app.inspector import prepare_observation
from app.models import ReductionSelection


def headers(values, key="AIRMASS", **extra):
    return [fits.Header({key: value, **{name: items[index] for name, items in extra.items()}})
            for index, value in enumerate(values)]


HOUR = [0, 1 / 48, 1 / 24]


class FrozenAirmassTests(unittest.TestCase):
    def test_one_airmass_for_a_long_sequence_is_omitted(self):
        self.assertEqual(frozen_airmass_keys(headers([1.0069] * 3), HOUR), ("AIRMASS",))

    def test_changing_airmass_is_kept(self):
        self.assertEqual(frozen_airmass_keys(headers([1.01, 1.02, 1.05]), HOUR), ())

    def test_short_sequences_are_left_alone(self):
        self.assertEqual(frozen_airmass_keys(headers([1.0] * 3), [0, 5 / 1440, 10 / 1440]), ())
        self.assertEqual(frozen_airmass_keys(headers([1.0] * 2), [0, 1 / 24]), ())

    def test_changing_altitude_behind_a_frozen_airmass_is_used(self):
        # EXOTIC reads TELALT once AIRMASS is absent.
        self.assertEqual(frozen_airmass_keys(headers([1.2] * 3, TELALT=[60., 55., 50.]), HOUR), ("AIRMASS",))

    def test_frozen_altitude_is_omitted_with_a_frozen_airmass(self):
        self.assertEqual(frozen_airmass_keys(headers([1.2] * 3, TELALT=[60.] * 3), HOUR), ("AIRMASS", "TELALT"))

    def test_frozen_altitude_is_ignored_while_airmass_varies(self):
        # EXOTIC never reads TELALT when AIRMASS is present.
        self.assertEqual(frozen_airmass_keys(headers([1.1, 1.2, 1.3], TELALT=[60.] * 3), HOUR), ())

    def test_frozen_altitude_alone_is_omitted(self):
        self.assertEqual(frozen_airmass_keys(headers([60.] * 3, key="TELALT"), HOUR), ("TELALT",))

    def test_missing_or_unreadable_values_are_left_for_exotic(self):
        partial = headers([1.0] * 3)
        del partial[1]["AIRMASS"]
        self.assertEqual(frozen_airmass_keys(partial, HOUR), ())
        self.assertEqual(frozen_airmass_keys(headers(["n/a"] * 3), HOUR), ())

    def test_omission_copies_the_header_and_records_history(self):
        original = fits.Header({"AIRMASS": 1.2, "EXPTIME": 15})
        result = without_keys(original, ("AIRMASS",))
        self.assertNotIn("AIRMASS", result)
        self.assertEqual(result["EXPTIME"], 15)
        self.assertEqual(original["AIRMASS"], 1.2)
        self.assertIn("AIRMASS", str(result["HISTORY"]))
        self.assertIs(without_keys(original, ()), original)
        self.assertEqual(frozen_airmass_note(()), "")


class StagedAirmassTests(unittest.TestCase):
    def stage(self, airmasses):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "observation.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                for index, airmass in enumerate(airmasses):
                    image = root / f"{index}.fits"
                    header = fits.Header({"OBJECT": "CoRoT-2", "TELESCOP": "Cecilia", "DATE-OBS": f"2019-08-23T04:{index * 20:02d}:33",
                                          "XBINNING": 2, "YBINNING": 2, "FILTER": "clear", "EXPTIME": 60, "AIRMASS": airmass})
                    fits.writeto(image, np.arange(12000, dtype=np.float32).reshape(100, 120) + index, header)
                    bundle.write(image, f"frames/f{index}.fits")
            selection = ReductionSelection(reference_frame="frames/f0.fits", target=[63, 48], comparisons=[[20, 35], [93, 70]],
                                           excluded_frames=[], planet_name="CoRoT-2 b", pixel_binning="2x2", filter_name="MObs CV",
                                           latitude=31.675467, longitude=-110.951376, elevation=1268)
            metadata = prepare_observation(archive=archive, dataset=root / "dataset", output=root / "output",
                                           observer_code="TEST", selection=selection)
            info = json.loads(Path(metadata.initialization_path).read_text())["user_info"]
            staged = [fits.getheader(path) for path in sorted(Path(info["Directory with FITS files"]).iterdir())]
            originals = [fits.getheader(root / "dataset" / f"frames/f{index}.fits")["AIRMASS"] for index in range(len(airmasses))]
            return info, staged, originals

    def test_frozen_airmass_never_reaches_exotic_and_the_report_says_so(self):
        info, staged, originals = self.stage([1.0069] * 3)
        self.assertTrue(all("AIRMASS" not in header for header in staged))
        self.assertIn("EXOTIC calculated airmass", info["Observing Notes"])
        self.assertEqual(originals, [1.0069] * 3)

    def test_recorded_airmass_reaches_exotic_unchanged(self):
        info, staged, _ = self.stage([1.05, 1.10, 1.20])
        self.assertEqual([header["AIRMASS"] for header in staged], [1.05, 1.10, 1.20])
        self.assertNotIn("airmass", info["Observing Notes"].lower())


if __name__ == "__main__":
    unittest.main()
