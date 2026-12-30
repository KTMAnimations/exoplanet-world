import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from astropy.io import fits

from app.exotic_alignment import registration_pair, registration_reference
from app.rise_registration import METHOD, _translation, field_warning, registration
from app.sequence_screening import VERSION, current_screening, measure_background_pixels, screen_sequence
from app.soi_registration import register
from app.star_reference import reduction_coordinates


HEADER = json.loads((Path(__file__).parent / "fixtures/rise-2013-header.json").read_text())["header"]
RISE = {**HEADER, "OBSID": "multiple", "RUNNUM": 1, "GROUPID": "transit", "WROTSKY": 55.5,
        "L1SEEING": 999., "L1SEESEC": 999., "SEEING": 999., "WCSMATCH": 0, "WCS_ERR": 3}
FIELD = np.array([[168.7, 224.8], [265., 418.7], [346., 349.6], [419.5, 222.8]])
OFFSET = np.array([2.1, 1.])


def render(points=(), sky=60000., seed=18):
    image = np.random.default_rng(seed).normal(sky, 15., (513, 513))
    yy, xx = np.mgrid[:513, :513]
    for x, y in points:
        image += 2200 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / 4.)
    return image


def test_missing_seeing_astrometry_and_stellar_profiles_are_all_required():
    empty = render()
    assert "Fewer than two stars" in field_warning(empty, RISE)
    for key, value in (("L1SEEING", 3), ("L1SEESEC", 3), ("SEEING", 0), ("WCSMATCH", 5),
                       ("WCS_ERR", 0), ("WCS_ERR", None), ("L1STATFL", 0), ("INSTRUME", "IO:O"),
                       ("ORIGIN", "another archive"), ("CCDXBIN", 1), ("TELESCOP", "other")):
        assert field_warning(empty, {**RISE, key: value}) is None
    assert field_warning(empty[:-1], RISE) is None
    assert field_warning(render(FIELD[:2]), RISE) is None
    empty[20, 20] = np.nan
    assert field_warning(empty, RISE) is None
    with patch("app.rise_registration._stars", side_effect=MemoryError):
        assert field_warning(render(), RISE) is None


def test_failed_twilight_profiles_cannot_set_the_brightness_baseline():
    bad = measure_background_pixels(render(), RISE)
    good = measure_background_pixels(render(FIELD, sky=110.), RISE)
    rows = {str(i): {**good, "star_signal_adu": 3000.} for i in range(8)}
    rows["bad"] = {**bad, "star_signal_adu": 35000.}
    rows["bad2"] = rows["bad"].copy()
    screened = screen_sequence(rows)
    assert [name for name, item in screened.items() if item["star_warning"]] == ["bad", "bad2"]
    assert screened["bad"]["background_group_count"] == 10
    assert screened["bad"]["sequence_warning"]
    assert screened["1"]["star_fraction"] == 1.
    assert "star_warning" not in rows["bad"]


@pytest.mark.parametrize("partial", [False, True])
def test_only_stale_rise_checks_need_refresh(partial):
    def current(row):
        saved = {"screening_version": VERSION}
        if partial:
            saved["_measurements"] = {"image": row}
        else:
            saved["frames"] = {"image": {"screening": row}}
        return current_screening(saved)

    checked = measure_background_pixels(render(), RISE)
    assert current(checked)
    checked.pop("rise_screening")
    assert not current(checked)
    checked["group"] = json.dumps([checked["group"], [[], ["bias", "dark", "flat"], False]])
    assert not current(checked)
    for other in ("IO:O", "SUNRISE"):
        assert current({**checked, "group": checked["group"].replace("RISE", other)})
    assert current({"group": "unknown"})
    assert current({"unavailable": "no background"})


def test_browser_rechecks_legacy_measurements_without_changing_saved_inputs(tmp_path):
    from app.browser_frame_preparation import Preparation
    from app.reference_context import review_revision
    from services.browser_runner import engine

    dataset = tmp_path / "dataset"
    (dataset / "science").mkdir(parents=True)
    header = fits.Header({k: v for k, v in RISE.items() if not k.startswith("NAXIS")})
    frames = []
    for index, pixels in enumerate((render(), render(FIELD))):
        name = f"science/{index}.fits"
        fits.writeto(dataset / name, pixels, header)
        frames.append({"path": name, "name": name, "width": 513, "height": 513, "error": None,
                       "warning": None, "observed_at": None})
    review = {"frames": frames}
    revision = review_revision(review)
    (tmp_path / "observation-review.json").write_text(json.dumps(review))
    (tmp_path / "reduction-selection.json").write_text('{"target":[169,225]}')
    originals = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    checkpoint = tmp_path / "frame-preparation.json"
    prepared = Preparation(tmp_path, revision)
    assert "first_rise_failed" not in prepared.plan()["status"]
    for i in range(2):
        result = prepared.measure(i, playback=False)
        status = prepared.commit(result, incremental=True)
        saved = json.loads(checkpoint.read_text())
        assert "_measurements" not in status
        assert "first_rise_failed" not in saved
        if not i:
            assert status["first_rise_failed"]
            assert prepared.commit(result)["first_rise_failed"]
            resumed = Preparation(tmp_path, revision)
            assert resumed.plan()["status"]["first_rise_failed"]
            for previous in (None, "", {"rise_warning": "obsolete"}):
                resumed.payload["_measurements"]["science/0.fits"] = previous
                assert "first_rise_failed" not in resumed.status()
        else:
            assert "first_rise_failed" not in status
        row = saved["_measurements"]["science/0.fits"] if i == 0 else saved["frames"]["science/0.fits"]["screening"]
        assert row["rise_warning"]
        row.pop("rise_screening")
        row.pop("rise_warning")
        checkpoint.write_text(json.dumps(saved))
        assert Preparation(tmp_path, revision).plan()["remaining"] == [0, 1]
        assert engine.observation_review(tmp_path)["frame_preparation"]["state"] == "queued"
    refreshed = engine.prepare_frames(tmp_path, incremental=True)
    assert refreshed["state"] == "succeeded"
    assert refreshed["frames"]["science/0.fits"]["screening"]["star_warning"]
    assert refreshed["frames"]["science/1.fits"]["screening"]["star_warning"] is None
    assert Preparation(tmp_path, revision).plan()["remaining"] == []
    for p, data in originals.items():
        assert p.read_bytes() == data


def test_held_out_target_and_three_independent_stars_are_required():
    target, comparisons = FIELD[0], FIELD[1:]
    moved = FIELD + OFFSET
    held = moved.copy()
    held[0, 0] += .3
    transform, report = _translation(FIELD, held, target, comparisons)
    np.testing.assert_allclose(transform(FIELD), moved, atol=1e-10)
    assert report["target_residual_pixels"] == pytest.approx(.3)
    assert report["matched_anchors"] == 3
    assert _translation(FIELD, moved[1:], target, comparisons) is None
    assert _translation(FIELD, moved[:-1], target, comparisons) is None
    assert _translation(FIELD, moved, target + 6, comparisons) is None
    assert _translation(FIELD, moved, target, [[10, 10]]) is None
    assert _translation(FIELD, moved + 20, target, comparisons) is None
    for index in range(4):
        perturbed = moved.copy()
        perturbed[index] += [1.2, 0]
        assert _translation(FIELD, perturbed, target, comparisons) is None
    assert _translation(np.vstack([FIELD, FIELD[2] + 2]), moved, target, comparisons) is None
    assert _translation(FIELD, np.vstack([moved, moved[2] + 2]), target, comparisons) is None
    for field in (np.array([[40., 40.], [100., 100.], [210., 210.], [310., 310.]]), FIELD / 6):
        assert _translation(field, field + OFFSET, field[0], field[1:]) is None


def test_compact_translation_rejects_spikes_and_mismatched_runs():
    image, current = render(FIELD), render(FIELD + OFFSET)
    args = FIELD[0], FIELD[1:]
    assert registration(image, current, RISE, RISE, *args) is not None
    for key in ("GROUPID", "WROTSKY", "RUNNUM", "OBSID", "PROPID", "PIXSCALE", "EXPTIME", "INSTRUME"):
        assert registration(image, current, RISE, {**RISE, key: "other"}, *args) is None
    spikes = render()
    for x, y in FIELD + OFFSET:
        spikes[round(y), round(x)] = 95000
    assert registration(image, spikes, RISE, RISE, *args) is None


def test_original_alignment_kept_and_failed_mapping_never_guessed(tmp_path):
    selection = SimpleNamespace(reference_frame="reference.fits", target=FIELD[0], comparisons=FIELD[1:])
    first = {"path": "first.fits", "width": 513, "height": 513}
    header = fits.Header({key: value for key, value in RISE.items() if not key.startswith("NAXIS")})
    for name, pixels in (("first.fits", render(FIELD + OFFSET)), ("reference.fits", render(FIELD))):
        fits.writeto(tmp_path / name, pixels, header)
    original = {p: p.read_bytes() for p in tmp_path.iterdir()}
    report = {}
    with patch("astroalign.find_transform", return_value=(lambda p: p + OFFSET, None)), patch(
            "app.rise_registration.registration", side_effect=AssertionError):
        reduction_coordinates(tmp_path, selection, first, registration=report)
        assert "method" not in report
    with patch("astroalign.find_transform", side_effect=ValueError("no triangles")):
        target, comparisons = reduction_coordinates(tmp_path, selection, first, registration=report)
        np.testing.assert_allclose([target, *comparisons], FIELD + OFFSET, atol=.1)
        assert report["method"] == METHOD
        assert report["retained_comparison_indices"] == [0, 1, 2]
        selection.target = [50, 50]
        with pytest.raises(ValueError, match="Could not align"):
            reduction_coordinates(tmp_path, selection, first)
    for file, raw in original.items():
        assert file.read_bytes() == raw


def test_only_private_recovered_images_enable_exotic_translation():
    source = registration_reference(render(FIELD))
    images = registration_pair((render(FIELD + OFFSET), source))
    native = lambda *_: "ordinary"
    args = *FIELD[0], FIELD[1:]
    assert register(native, images, "name", RISE, RISE, *args) == "ordinary"
    marked = {**RISE, "EWRISERG": METHOD}
    transform = register(native, images, "name", marked, RISE, *args)
    np.testing.assert_allclose(transform(FIELD), FIELD + OFFSET, atol=.1)
    np.testing.assert_allclose(transform(FIELD[0])[0], FIELD[0] + OFFSET, atol=.1)
    assert register(native, images, "name", marked, {**RISE, "WROTSKY": 10}, *args) == "ordinary"
    empty = registration_pair((render(), source))
    assert register(native, empty, "name", marked, RISE, *args) == "ordinary"


def test_comparison_tracking_recovers_only_verified_failures(tmp_path):
    from app.comparison_diagnostics import diagnose, aperture_measurement
    from app.rise_registration import _stars

    request = SimpleNamespace(reference_file="ref", target=FIELD[0], comparisons=FIELD[1:])
    source, destination = render(FIELD), render(FIELD + OFFSET)
    images = {"ref": (source, RISE), "ordinary": (destination, RISE), "tracked": (destination, RISE),
              "clipped": (destination, {**RISE, "SATURATE": 61000}),
              "mismatch": (destination, {**RISE, "GROUPID": "other"}),
              "missing": (render(FIELD[1:] + OFFSET), RISE), "other": (destination, {**RISE, "INSTRUME": "IO:O"})}
    frames = [{"path": name} for name in images]
    outcomes = [(lambda points: points + OFFSET, None)] + [ValueError("no triangles")] * 5
    with patch("app.comparison_diagnostics.read_identification_image", side_effect=lambda path: images[path.name]), patch(
            "app.alignment_reference.ReferenceAlignment.find", side_effect=outcomes), patch(
            "app.rise_registration._stars", wraps=_stars) as detect:
        result = diagnose(tmp_path, request, frames, Event(), lambda *_: None)
    assert detect.call_count == 4
    assert source.flags.writeable
    assert result["alignment_failures"] == 3
    ref, ordinary, tracked, clipped, *missing = result["points"]
    assert "registration" not in ref and "registration" not in ordinary
    assert ordinary["stars"] == [aperture_measurement(destination, point, radius)
                                 for point, radius in zip(FIELD[1:] + OFFSET, result["aperture_radii"])]
    for entry in (tracked, clipped):
        assert entry["registration"]["method"] == METHOD
        assert entry["registration"]["matched_anchors"] == 3
        np.testing.assert_allclose(entry["registration"]["translation_pixels"], OFFSET, atol=.1)
    assert all(star["saturated"] is True for star in clipped["stars"])
    assert all(star["saturated"] is None for star in tracked["stars"])
    assert all("registration" not in entry and entry["stars"][0]["error"] == "Field tracking unavailable: ValueError"
               for entry in missing)
    json.dumps(result, allow_nan=False)


def test_comparison_cache_requires_matching_tracking_stars(tmp_path):
    from app.comparison_diagnostics import cache_key, diagnostics, subset_result
    from app.comparison_stars import tracking_identity
    from app.models import ComparisonDiagnosticsRequest
    from app.reference_context import review_revision

    dataset = tmp_path / "dataset"
    dataset.mkdir()
    header = fits.Header({key: value for key, value in RISE.items() if not key.startswith("NAXIS")})
    fits.writeto(dataset / "ref.fits", render(FIELD), header)
    fits.writeto(dataset / "other.fits", render(FIELD))
    review = {"frames": [{"path": name, "width": 513, "height": 513, "error": None}
                         for name in ("ref.fits", "other.fits")], "color_review_version": 1}
    (tmp_path / "observation-review.json").write_text(json.dumps(review))
    request = ComparisonDiagnosticsRequest(reference_file="ref.fits", revision=review_revision(review),
                                           target=(169, 225), comparisons=[(265, 419), (346, 350), (419, 223)])
    path, frames, identity = diagnostics.context(dataset, request)
    assert tracking_identity(dataset, "other.fits", 513, 513) == {}
    assert identity["rise_tracking"] == METHOD
    legacy = {key: value for key, value in identity.items() if key != "rise_tracking"}
    assert path.name != f"plate-solve-diagnostics-{cache_key(legacy)}.json"
    saved = {"state": "solving", "request": identity}
    assert subset_result(saved, legacy, frames) is None
    assert subset_result(saved, {**identity, "target": [170, 225]}, frames) is None
    assert subset_result(saved, {**identity, "comparisons": identity["comparisons"][1:]}, frames) is None
    assert subset_result(saved, {**identity, "excluded_frames": ["other.fits"]}, frames[:1]) is not None
