"""Native simultaneous field diagnostics and offline commissioning replay."""

from dataclasses import replace
import json
import os
from pathlib import Path

import numpy as np
import pytest

from app.roman import exposure_checks
from app.roman.coverage import summarize
from app.roman.models import LightCurve, Source

IMAGE = {"photometry": "native_forced_psf", "flux_unit": "DN/s"}
CATALOG = {
    "origin": "roman_detector_catalog",
    "photometry": "psf_flux",
    "flux_unit": "nJy",
}


def _grid(n=7, size=160, *, metadata=IMAGE, bands=None, detectors=None):
    bands = np.repeat("F146", n) if bands is None else np.asarray(bands)
    detectors = np.full(n, 6) if detectors is None else np.asarray(detectors)
    ids = np.array(
        [
            f"r0105401002001002003_{i + 1:04}_wfi{det:02}_{band.lower()}"
            for i, (det, band) in enumerate(zip(detectors, bands))
        ]
    )
    for i in range(size):
        # Stars of different brightness, with large filter and detector offsets.
        base = (
            (1000.0 + 20 * i)
            * np.where(bands == "F146", 1.0, 0.05)
            * np.where(detectors == 6, 1.0, 3.0)
        )
        yield LightCurve(
            Source(f"star-{i}"),
            2461313 + np.arange(n) / 240 + i * 0.01 / 86400,
            base,
            base * 0.01,
            bands,
            np.full(n, 60.0),
            np.zeros(n, np.uint32),
            "BJD_TDB",
            metadata=metadata,
            exposure_id=ids.copy(),
            extras={"detector": detectors.copy()},
        )


def _report(curves):
    result = summarize(curves)["exposure_checks"]
    assert len(result["examples"]) <= 20
    json.dumps(result, allow_nan=False)
    return result


def test_flagged_weight_is_per_star_not_per_measurement():
    curves = list(_grid(n=14))
    for i, c in enumerate(curves):
        c.flux[0] *= 0.55
        if i < 80:
            c.error[0] *= 0.05
        if i < 10:
            c.quality[1:3] = 1
        if 80 <= i < 100:
            c.quality[0] = 1
        if 100 <= i < 110:
            c.quality[1:] = 1
    report = _report(curves)
    assert report["flagged_ids"] == [curves[0].exposure_id[0]]
    (group,) = report["weight_by_field"]
    assert (group["band"], group["detector"]) == ("F146", "WFI06")
    assert group["both"] == 130
    assert group["only_flagged"] == 10
    assert group["majority_weight"] == 80
    assert group["majority_with_twelve_remaining"] == 70
    assert group["median_weight_fraction"] == pytest.approx(400 / 413)
    assert group["median_flagged_points"] == 1
    assert _report(reversed(curves))["weight_by_field"] == [group]


def test_flagged_weight_survives_extreme_errors_and_zero_overlap():
    curves = list(_grid(n=6))
    for i, c in enumerate(curves):
        c.flux[0] *= 0.5
        c.error[:] *= 1e-200 if i % 2 else 1e200
    (group,) = _report(curves)["weight_by_field"]
    assert group["median_weight_fraction"] == pytest.approx(1 / 6)
    for c in curves:
        c.quality[0] = 1
    (group,) = _report(curves)["weight_by_field"]
    assert group["both"] == group["only_flagged"] == group["majority_weight"] == 0
    assert group["median_weight_fraction"] is None


@pytest.mark.parametrize(
    "metadata", [IMAGE, CATALOG, {**IMAGE, "photometry": "native_forced_scene"}]
)
def test_retention_and_flux_are_separate_and_the_original_summary_is_unchanged(
    metadata,
):
    curves = list(_grid(n=14, metadata=metadata))
    for i, c in enumerate(curves):
        if i < 40:
            c.quality[0] = 4
        elif i < 80:
            c.flux[0] *= -1
        else:
            c.flux[0] *= 0.5
        c.flux[1] *= 0.70 if i % 2 else 1.30
    saved = [(c.flux.copy(), c.error.copy(), c.quality.copy()) for c in curves]
    observed = summarize(iter(curves))
    report = observed.pop("exposure_checks")
    assert report["status"] == "measured" and report["assessed"] == 14
    assert report["flagged"] == 2 and report["ratios_assessed"] == 14
    examples = {row["exposure_id"]: row for row in report["examples"]}
    first, second = [examples[k] for k in curves[0].exposure_id[:2]]
    assert (
        first["sources"],
        first["valid"],
        first["positive"],
        first["comparisons"],
    ) == (160, 120, 80, 80)
    assert first["median_ratio"] == pytest.approx(0.5)
    assert first["positive_fraction"] == 0.5 and first["typical_positive_fraction"] == 1
    assert first["issues"] == [
        "Low positive-flux retention",
        "Many valid fluxes are nonpositive",
        "Shift in median flux ratio",
    ]
    assert second["issues"] == ["Excess field scatter"]
    assert second["median_ratio"] == pytest.approx(1)
    assert second["scatter_fraction"] == pytest.approx(0.30 * 1.4826022185)
    assert second["typical_scatter_fraction"] == 0
    assert second["excess_scatter_fraction"] == pytest.approx(
        second["scatter_fraction"]
    )
    assert observed == summarize(replace(c, metadata={}) for c in curves)
    for curve, original in zip(curves, saved):
        for current, prior in zip((curve.flux, curve.error, curve.quality), original):
            np.testing.assert_array_equal(current, prior)


def test_zero_positive_exposure_is_a_retention_issue_and_has_no_invented_reference_ratio():
    curves = list(_grid(n=5, metadata=CATALOG))
    for c in curves:
        c.quality[1] = 1
        c.flux[1] = np.nan
    report = _report(curves)
    assert report["status"] == "partial" and report["assessed"] == 5
    assert report["flagged"] == 1 and report["ratios_assessed"] == 0
    example = report["examples"][0]
    assert example["positive"] == example["valid"] == 0
    assert example["comparisons"] == 0 and example["reference_stars"] == len(curves)
    assert example["median_ratio"] is example["scatter_fraction"] is None
    assert example["issues"] == ["Low positive-flux retention"]


def test_only_other_positive_valid_exposures_set_the_flux_reference():
    curves = list(_grid(n=5))
    for c in curves:
        c.flux[:] *= [0.97, 0.99, 1.01, 1.03, 1.2]
    r = _report(curves)
    assert r["assessed"] == 5 and r["flagged"] == 1
    assert r["examples"][0]["median_ratio"] == pytest.approx(1.2)


def test_filtered_quality_is_absent_from_scatter_and_unstable_variables_cannot_set_the_ratio():
    curves = list(_grid(n=10))
    for i, c in enumerate(curves):
        if i < 30:
            c.error[:] = c.flux * 0.5
            c.flux[0] *= 100
        elif i < 60:
            c.flux[::2] *= 0.2
            c.flux[1::2] *= 2
        elif i < 80:
            c.quality[0] = 1
            c.flux[0] *= 50
        else:
            c.flux[0] *= 0.6
    result = _report(curves)
    assert result["flagged"] == 1
    issue = result["examples"][0]
    assert issue["comparisons"] == 80 and issue["median_ratio"] == pytest.approx(0.6)


def test_different_bands_and_detectors_have_separate_reference_populations():
    bands = np.repeat(["F146", "F087", "F146"], 7)
    detectors = np.repeat([6, 6, 7], 7)
    curves = list(_grid(n=21, bands=bands, detectors=detectors))
    assert _report(curves)["flagged"] == 0
    for c in curves:
        c.flux[13] *= 0.3
    result = _report(curves)
    assert result["assessed"] == 21 and result["flagged"] == 1
    e = result["examples"][0]
    assert e["band"] == "F087" and e["detector"] == "WFI06"
    assert e["median_ratio"] == pytest.approx(0.3)


@pytest.mark.parametrize(
    "case",
    [
        "too_few",
        "too_short",
        "too_noisy",
        "untrusted_ids",
        "duplicate",
        "missing_ids",
        "wrong_filter",
        "mixed_origins",
        "mixed_clock",
        "signed",
        "repeated_sources",
    ],
)
def test_insufficient_or_incompatible_data_explain_the_limitation(case):
    curves = list(
        _grid(n=4 if case == "too_short" else 7, size=63 if case == "too_few" else 80)
    )
    if case == "too_noisy":
        for c in curves:
            c.error[:] = c.flux
    elif case == "untrusted_ids":
        curves = [replace(c, exposure_id=np.arange(7).astype(str)) for c in curves]
    elif case == "duplicate":
        for c in curves:
            c.exposure_id[1] = c.exposure_id[0]
    elif case == "missing_ids":
        curves = [replace(c, exposure_id=None) for c in curves]
    elif case == "wrong_filter":
        curves = [replace(c, band=np.repeat("F087", 7)) for c in curves]
    elif case == "mixed_origins":
        curves[0] = replace(curves[0], metadata=CATALOG)
    elif case == "mixed_clock":
        curves[0] = replace(curves[0], time_system="JD_UTC")
    elif case == "signed":
        curves = [replace(c, flux_kind="difference") for c in curves]
    elif case == "repeated_sources":
        curves.append(curves[0])
    result = _report(curves)
    assert result["status"] == "unavailable"
    assert result["assessed"] == result["flagged"] == 0
    assert result["limitations"] and result["examples"] == []


def test_ordinary_uploads_are_not_cohorts_even_with_real_looking_identifiers():
    for metadata in (
        {},
        {"origin": "uploaded", "photometry": "native_forced_psf"},
        {"origin": "merged", "photometry": "psf_flux"},
    ):
        assert "exposure_checks" not in summarize(_grid(metadata=metadata))


@pytest.mark.parametrize("case", ["midpoint", "duration", "detector", "utc"])
def test_exposure_identity_requires_consistent_metadata(case):
    curves = list(_grid())
    if case == "midpoint":
        curves[0].time[2] += 20 / 86400
    elif case == "duration":
        curves[0].exposure_s[2] += 0.1
    elif case == "detector":
        curves[0].extras["detector"][2] = 5
    elif case == "utc":
        for c in curves:
            c.extras["mid_mjd_utc"] = np.arange(7) / 240 + 61312
        curves[0].extras["mid_mjd_utc"][2] += 1 / 86400
    report = _report(curves)
    assert report["status"] == "partial" and report["unassessed"] == 1
    assert report["assessed"] == 6 and not report["flagged"]


def test_sampling_is_order_independent_with_sparse_coverage_and_bounded_examples(
    monkeypatch,
):
    monkeypatch.setattr(exposure_checks, "_MAX_SOURCES", 90)
    monkeypatch.setattr(exposure_checks, "_MAX_EXPOSURES", 12)
    curves = list(_grid(18, 130))
    bad = min(curves[0].exposure_id, key=exposure_checks._priority)
    for i, c in enumerate(curves):
        c.flux[c.exposure_id == bad] *= 0.4
        if i % 3 == 0:
            curves[i] = c.subset(c.exposure_id != c.exposure_id[i % 18])
    result = _report(iter(curves))
    assert result == _report(reversed(curves))
    assert result["status"] == "partial" and result["exposures_truncated"]
    assert result["sampled_sources"] == 90 and result["sampled_exposures"] == 12
    assert result["flagged"] == 1 and result["examples"][0]["exposure_id"] == bad


def test_worst_examples_are_bounded_and_scores_tie_by_identifier():
    curves = list(_grid(105, 80))
    for c in curves:
        c.flux[:25] *= 0.5
        c.flux[30] *= 0.1
    result = _report(curves)
    assert result["flagged"] == 26 and len(result["examples"]) == 20
    ids = [item["exposure_id"] for item in result["examples"]]
    assert ids == [curves[0].exposure_id[30], *curves[0].exposure_id[:19]]


def test_one_pass_and_interruptible_summary():
    class SourceStream:
        iterations = 0

        def __iter__(self):
            self.iterations += 1
            if self.iterations > 1:
                raise AssertionError("Input was consumed twice.")
            yield from _grid(size=80)

    stream = SourceStream()
    assert _report(stream)["assessed"] == 7
    calls = 0

    def cancel():
        nonlocal calls
        calls += 1
        if calls > 81:
            raise InterruptedError

    with pytest.raises(InterruptedError):
        summarize(_grid(size=80), cancel=cancel)


def test_offline_short_colour_exposures():
    directory = os.environ.get("ROMAN_TEST_EXTENDED_FIELD")
    if not directory:
        pytest.skip("Provide the optional extended rehearsal directory.")
    for mode, meta in (("image", IMAGE), ("catalog", CATALOG)):
        with np.load(
            Path(directory) / f"{mode}-F087-recovered.npz", allow_pickle=False
        ) as d:
            data = dict(d)
        ids = data["exposure_id"]

        def series():
            for i, sid in enumerate(data["source_id"]):
                yield LightCurve(
                    Source(str(sid)),
                    data["time"][i],
                    data["flux"][i],
                    data["error"][i],
                    np.repeat("F087", len(ids)),
                    data["exposure_s"][i],
                    data["quality"][i],
                    "BJD_TDB",
                    metadata=meta,
                    exposure_id=ids,
                )

        result = _report(series())
        assert result["assessed"] == 7 and result["flagged"] == 2
        examples = {r["exposure_id"]: r for r in result["examples"]}
        assert set(examples) == set(ids[:2])
        assert [examples[k]["positive"] for k in ids[:2]] == (
            [384, 517] if mode == "image" else [0, 49]
        )
        if mode == "image":
            assert all(e["scatter_fraction"] > 0.3 for e in result["examples"])
            assert all(e["typical_scatter_fraction"] < 0.04 for e in result["examples"])
        else:
            assert all(e["median_ratio"] is None for e in result["examples"])


@pytest.mark.parametrize(
    "environment", ["ROMAN_TEST_FIELD_F146_IMAGE", "ROMAN_TEST_FIELD_F146_CATALOG"]
)
def test_offline_original_image_and_catalog_pilots(environment):
    from app.roman.files import load_curve

    folder = os.environ.get(environment)
    if not folder:
        pytest.skip(f"Optional offline pilot directory {environment} is missing.")
    report = _report(load_curve(f) for f in (Path(folder) / "sources").glob("*/*.npz"))
    assert report["assessed"] == report["ratios_assessed"] == 35
    assert report["sampled_sources"] == 1000 and report["flagged"] == 0


def test_exact_reference_scatter_omits_each_epoch_including_its_effect_on_the_center():
    rng = np.random.default_rng(370)
    data = rng.uniform(0.01, 2, (50, 17))
    data[rng.random(data.shape) < 0.31] = np.nan
    data[0] = np.nan
    data[1, :] = 4.0
    data[2, :-1] = np.nan
    reference, _ = exposure_checks._leave_one_out(data)
    observed, support = exposure_checks._stability(data, reference)
    explicit = np.full_like(observed, np.nan)
    for i, values in enumerate(data):
        for j in range(len(values)):
            others = np.delete(values, j)
            others = others[np.isfinite(others)]
            if others.size:
                residual = np.abs(others - np.median(others))
                explicit[i, j] = np.median(residual)
                assert support[i, j] == np.count_nonzero(
                    residual <= 0.2 * np.median(others)
                )
    np.testing.assert_allclose(observed, explicit, atol=1e-14)


def test_shared_times_do_not_substitute_for_exposure_identity():
    curves = list(_grid(n=7, size=120))
    for c in curves[:60]:
        c.exposure_id[:] = np.char.replace(c.exposure_id, "0105401002", "0105401003")
    result = _report(curves)
    assert result["status"] == "unavailable"
    assert result["sampled_exposures"] == 14 and result["assessed"] == 0


def test_field_support_includes_valid_signed_flux_without_polluting_a_positive_reference():
    curves = list(_grid(n=7, size=100))
    for c in curves[:20]:
        c.flux[4] = -1
    result = _report(curves)
    example = result["examples"][0]
    assert example["valid_fraction"] == 1 and example["positive_fraction"] == 0.8
    assert example["issues"] == ["Many valid fluxes are nonpositive"]
    assert example["median_ratio"] == pytest.approx(1)
    assert example["comparisons"] == 80


def test_truncated_layouts_do_not_leak_evicted_sources_or_old_columns(monkeypatch):
    monkeypatch.setattr(exposure_checks, "_MAX_EXPOSURES", 10)
    monkeypatch.setattr(exposure_checks, "_MAX_SOURCES", 75)
    curves = list(_grid(n=18, size=100))
    retain = sorted(curves[0].exposure_id, key=exposure_checks._priority)[:10]
    for c in curves:
        c.flux[np.isin(c.exposure_id, retain)] = 1000
    # The first source initially populates columns subsequently replaced
    # with lower hash priorities. Absent entries must remain absent.
    curves[0] = curves[0].subset(~np.isin(curves[0].exposure_id, retain))
    first = _report(curves)
    assert first == _report(reversed(curves))
    assert first["status"] == "partial" and first["assessed"] == 10
    assert first["flagged"] == 0
