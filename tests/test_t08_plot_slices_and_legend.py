import json

import pytest

from pyteck.respecth import reporting
from pyteck.respecth.reader import load_experiment
from tests.test_t08_result_package import saved_run


def test_equal_legend_labels_keep_distinct_sources(saved_run):
    from dataclasses import replace

    run, _ = saved_run
    first = load_experiment(next((run / "inputs").glob("*.xml")))
    second = replace(first, id="another-input", path="another.xml")
    series = first.observations[0]
    fig, axis = reporting.plt.subplots()
    try:
        reporting._plot_series(axis, first, series, [], {}, {})
        reporting._plot_series(axis, second, series, [], {}, {})
        reporting._plot_series(axis, first, series, [], {}, {})
        labels = [label.get_text() for label in axis.get_legend().get_texts()]
        assert len(labels) == len(set(labels)) == 2
    finally:
        reporting.plt.close(fig)


def test_free_mode_checks_whole_union():
    from pyteck.respecth.plot_slices import validate_plot_union

    row = {"quantity": "ignition delay", "scan": "temperature", "unit": "us",
           "criterion": {"target": "temperature", "type": "d/dt max"}}
    same = {**row, "unit": "ms"}
    mismatch = {**row, "criterion": {"target": "OH*", "type": "max"}}
    validate_plot_union([row], [same], mode="free")
    with pytest.raises(ValueError, match="criterion"):
        validate_plot_union([row, same], [mismatch], mode="free")
    with pytest.raises(ValueError, match="(?i)unit"):
        validate_plot_union([row], [{**row, "unit": "cm/s"}], mode="free")


def test_numeric_slice_is_generation_bound_and_preserves_unknown_errors(saved_run, tmp_path):
    from pyteck.respecth.plot_slices import result_slice
    from pyteck.respecth.result_access import load_frozen_run

    source, _ = saved_run
    run = load_frozen_run(source)
    view = result_slice(run, "generation-1", pixel_width=20, window=[.4, 1.5])
    assert view["generation"] == "generation-1"
    points = [point for series in view["series"] for point in series["points"]]
    assert any(point["status"] == "solver_failed" and point["prediction"] is None for point in points)
    assert any(point["uncertainty"] is None for point in points)
    assert any(point["display"]["x"] == 1000 / point["original"]["x"] for point in points)
    assert all("key" in point["target"] for point in points)
    assert json.loads(json.dumps(view, allow_nan=False)) == view
    for invalid in ({"pixel_width": 100000}, {"series_ids": ["<script>"]},
                    {"series_ids": ["D:/native/history.h5"]}):
        with pytest.raises(ValueError):
            result_slice(run, "generation-1", **invalid)


def test_native_candidates_refuse_unknown_and_mixed_ignition_criteria():
    from tests.test_macro_physical_groups import experiment

    a, b, c = experiment("a"), experiment("b"), experiment("c")
    b.ignition_type = {"target": "OH*", "type": "max"}
    c.ignition_type = {}
    catalog = reporting.macro_set_catalog([a, b, c], [])
    keys = list(catalog)
    assert keys[1] not in reporting.macro_composite_candidates(catalog, keys[:1], mode="free")
    assert keys[2] not in reporting.macro_composite_candidates(catalog, keys[:1], mode="free")
    with pytest.raises(ValueError):
        reporting.macro_figure_groups([a, b, c], [], {"macro_composites": [{"mode": "free", "set_ids": keys}]})


def test_extrema_sampling_keeps_gap_boundaries():
    from pyteck.respecth.plot_slices import _extrema

    points = [{"i": number, "role": "scoring", "display": {"x": number,
               "prediction": None if number in {40, 41} else (99 if number == 20 else number / 100)}}
              for number in range(100)]
    selected = _extrema(points, 12)
    assert len(selected) <= 12
    assert {0, 20, 39, 40, 41, 42, 99} <= {point["i"] for point in selected}
