"""T11 workload and frozen-layout export qualification without solver dispatch."""
import csv
from dataclasses import replace
import json
from pathlib import Path

import pytest

from pyteck.respecth import plan_service, reporting
from pyteck.respecth.models import CaseResult
from pyteck.respecth.plot_slices import result_slice
from pyteck.respecth.reader import load_experiment
from pyteck.respecth.scope_selector import selector_from_rows
from pyteck.respecth.workspace_entry import apply_config, write
from pyteck.respecth.workspace_protocol import WorkspaceError
from pyteck.respecth.workload import compare_grid_workload
from tests.test_t05c_draft_selection_read import _select, _service, workspace
from tests.test_t10_local_grid import EXAMPLES, _local_cfg, _write_pfr_xml

OFF = {"enabled": False}
LOCAL = {"enabled": True, "mode": "local"}
COUNT = {"enabled": True, "mode": "count"}


@pytest.fixture(autouse=True)
def prohibit_compute(monkeypatch):
    from pyteck.respecth.workspace_business import WorkspaceBusiness
    from pyteck.respecth.backends import environment

    def unexpected(*args, **kwargs):
        pytest.fail("T11 attempted to dispatch a solver or discover Chemkin")

    monkeypatch.setattr(WorkspaceBusiness, "_execute", unexpected)
    monkeypatch.setattr(environment, "doctor", unexpected)


def comparison(config, proposed):
    return compare_grid_workload(config, proposed, edit_seq=4, expected_revision=1, simulation_id="T11")


@pytest.mark.parametrize("count", [3, 30])
def test_sparse_dense_cost_and_scoring_denominator(tmp_path, count):
    xml = _write_pfr_xml(tmp_path / "data.xml", [800 + 10 * index for index in range(count)],
                         instruments=("A", "B"), species=("H2", "O2"))
    config = _local_cfg(tmp_path, str(xml), {**COUNT, "points": 100})
    receipt = comparison(config, replace(config, grid=LOCAL))
    assert receipt["before"] == {"T": 100, "H": 0, "F": 0, "B": 0, "Q": 100}
    assert receipt["after"]["Q"] == count * 2
    assert receipt["delta_q"] == count * 2 - 100
    assert receipt["required_observations"] == count * 4
    group, = receipt["groups"]
    assert group["before"]["added"] == 100 - count
    assert group["after"]["added"] == count
    assert group["after"]["audit"]["emitted"] == count
    assert group["after"]["audit"]["anchors"] == count
    assert group["after"]["audit"]["unused_budget"] == 0
    assert not Path(config.output).exists()


def test_documented_eight_group_count20_equivalent(tmp_path):
    # REVIEW.md frozen workload shape, without reading the original user workspace.
    observed = (25, 17, 14, 13, 13, 13, 16, 24)
    dense = (0, 3, 6, 7, 7, 7, 4, 0)
    datasets = [str(_write_pfr_xml(tmp_path / f"batch-{i}.xml",
                                   [800 + i * 100 + j * 5 for j in range(n)]))
                for i, n in enumerate(observed)]
    config = replace(_local_cfg(tmp_path, datasets[0], OFF), datasets=datasets)
    receipt = comparison(config, replace(config, grid={**COUNT, "points": 20}))
    by_name = {item["after"]["dataset"]: item["after"] for item in receipt["groups"]}
    assert [(by_name[f"batch-{i}.xml"]["points_before"], by_name[f"batch-{i}.xml"]["added"])
            for i in range(8)] == list(zip(observed, dense))
    assert (receipt["before"]["Q"], receipt["after"]["Q"], receipt["delta_q"]) == (135, 169, 34)
    assert receipt["required_observations"] == 135
    local = comparison(config, replace(config, grid=LOCAL))
    assert local["after"]["Q"] == 270
    assert not Path(config.output).exists()


def test_physical_groups_and_unselected_gap(tmp_path):
    xml = _write_pfr_xml(tmp_path / "data.xml", [800, 900, 1300, 800, 950],
                         pressures=[101325] * 3 + [202650] * 2)
    config = _local_cfg(tmp_path, str(xml), OFF)
    dataset = load_experiment(xml)
    from pyteck.respecth.scope_selector import row_ref
    selected = [row_ref(dataset, "dg1", index) for index in (0, 2, 3, 4)]
    config = replace(config, schema_version=2, selector=selector_from_rows([dataset], selected, ["A"]))
    receipt = comparison(config, replace(config, grid=LOCAL))
    group, = receipt["groups"]
    assert group["after"]["points_before"] == 4
    assert group["after"]["added"] == 2
    assert group["after"]["audit"]["reasons"]["selection_break"] == 1
    assert group["after"]["audit"]["physical_groups"] == 2
    plan = plan_service.compile_plan(replace(config, grid=LOCAL), edit_seq=4, expected_revision=1)
    added = [task for task in plan.tasks if task.role == "plotting"]
    assert {(task.condition_si["pressure"], task.condition_si["scan_value"]) for task in added} == {
        (202650, 837.5), (202650, 912.5)}
    assert all(set(task.anchor_rows) <= set(selected) for task in added)
    assert receipt["required_observations"] == 4


def test_audit_gap_and_shared_hfbq(tmp_path, monkeypatch):
    xml = _write_pfr_xml(tmp_path / "data.xml", [800, 900, 1300, 950],
                         pressures=[101325, 101325, 101325, -1])
    config = _local_cfg(tmp_path, str(xml), OFF)
    seen = set()

    def cache(task):
        assert task.case_id not in seen
        seen.add(task.case_id)
        x = task.condition_si["scan_value"]
        if x in {800, 900}:
            return plan_service.CacheRecord("H" if x == 800 else "F", "fixture", "", "fixture")
        return None

    monkeypatch.setattr(plan_service, "_cache_reader", lambda config: cache)
    receipt = comparison(config, replace(config, grid={**LOCAL, "max_gap": 200}))
    group, = receipt["groups"]
    assert group["after"]["audit"]["reasons"]["max_gap"] >= 1
    assert group["after"]["audit"]["unused_budget"] == 1
    assert receipt["before"] == {"T": 4, "H": 1, "F": 1, "B": 1, "Q": 1}
    assert receipt["after"] == {"T": 6, "H": 1, "F": 1, "B": 1, "Q": 3}
    assert receipt["required_observations"] == 4


def test_profile_workload_and_per_target_export(tmp_path):
    xml = EXAMPLES / "synthetic-burner-profile.xml"
    config = _local_cfg(tmp_path, str(xml), OFF)
    proposed = replace(config, grid=LOCAL)
    receipt = comparison(config, proposed)
    assert receipt["before"]["T"] == receipt["after"]["T"] == 1
    assert receipt["delta_q"] == 0
    assert any(item["after"]["added"] > 0 for item in receipt["groups"])
    plan = plan_service.compile_plan(proposed, edit_seq=4, expected_revision=1)
    case, = (task.case() for task in plan.tasks)
    observations = load_experiment(xml)
    plotting = [target for target in case.targets if target["role"] == "plotting"]
    values = {target["key"]: .001 + index * .00001 for index, target in enumerate(case.targets)}
    result = CaseResult(case.id, "success", values, metadata={"storage_mode":"absent"})
    paths = reporting.render_figures([observations], {"cases": [case], "results": [result]},
                                     {"output": str(tmp_path / "plots"), "formats": ["png", "pdf", "svg"], "_offline": True})
    assert {Path(path).suffix for path in paths} == {".png", ".pdf", ".svg"}
    sidecar = json.loads(Path(paths[0]).with_suffix(".points.json").read_text(encoding="utf-8"))
    assert sidecar["denominator"]["required_observations"] == receipt["required_observations"]
    curves = [curve for panel in sidecar["panels"] for curve in panel["series"]]
    by_target = {reference["target"]: (curve, index)
                 for curve in curves for index, references in enumerate(curve["point_references"])
                 for reference in references if reference["role"] == "plotting"}
    assert set(by_target) == {target["key"] for target in plotting}
    for target in plotting:
        curve, index = by_target[target["key"]]
        assert curve["roles"][index] == ["densified"]
        assert curve["units"]["x"] == "m"
        assert curve["display_x"][index] == target["coordinate"]
    with Path(paths[0]).with_suffix(".csv").open(encoding="utf-8-sig", newline="") as stream:
        csv_rows = list(csv.DictReader(stream))
    assert {row["角色"] for row in csv_rows} >= {"observed", "densified"}
    assert {row["目标键"] for row in csv_rows} >= set(by_target)


def test_preview_sampling_and_full_ignition_figure_keep_denominator_and_failures(tmp_path):
    xml = EXAMPLES / "synthetic-ignition.xml"
    dataset = load_experiment(xml)
    config = _local_cfg(tmp_path, str(xml), {**COUNT, "points": 45})
    plan = plan_service.compile_plan(config, edit_seq=1, expected_revision=0)
    cases = [task.case() for task in plan.tasks]
    failed = cases[1].id
    results = [CaseResult(case.id, "solver_failed" if case.id == failed else "success",
                                {} if case.id == failed else {target["key"]: .001 for target in case.targets},
                                reason="fixture timeout" if case.id == failed else "",
                                metadata={"storage_mode":"absent"})
               for case in cases]
    slice_data = result_slice(({}, [dataset], cases, results), "generation-test", pixel_width=16)
    assert any(series["sampling"]["displayed"] < series["sampling"]["total"] for series in slice_data["series"])
    paths = reporting.render_figures([dataset], {"cases": cases, "results": results},
                                     {"output": str(tmp_path / "ignition"), "_generation":"generation-test", "_offline":True})
    for path in paths:
        data = json.loads(Path(path).with_suffix(".points.json").read_text(encoding="utf-8"))
        assert data["denominator"] == slice_data["denominator"]
        curves = data["panels"][0]["series"]
        prediction, = [curve for curve in curves if curve["identity"]["role"] == "prediction"]
        assert len(prediction["display_x"]) == len(cases)
        assert prediction["units"]["x"] == "K⁻¹" and prediction["units"]["y"] == "us"
        assert prediction["identity"]["criterion"] == slice_data["series"][0]["identity"]["criterion"]
        failed_index, = [index for index, refs in enumerate(prediction["point_references"])
                         if any(ref["case_id"] == failed for ref in refs)]
        assert prediction["display_y"][failed_index] is None
        assert prediction["status"][failed_index] == ["solver_failed"]
        assert prediction["failure_reason"][failed_index] == ["fixture timeout"]


def test_grid_config_rpc_roundtrip_and_stale_bindings(workspace):
    root, config = workspace
    _write_pfr_xml(Path(config["datasets"][0]), [800, 900, 1300])
    _select(config, [0, 1, 2], ["m"])
    with _service(root) as client:
        initial = apply_config(client, config, simulation_id="B")
        ids = dict(simulation_id="B", expected_revision=initial["expected_revision"])
        change = {"mechanism_id": None, "options": LOCAL}
        def read(method, receipt, **extra):
            return client.call(method, **ids, payload={"draft_ref": receipt["draft_ref"],
                                                        "edit_seq": receipt["edit_seq"], **extra})
        def apply(receipt, seq, edit):
            exp = load_experiment(config["datasets"][0])
            return write(client, "draft.apply", **ids,
                         payload={"edit_seq": seq, "draft":{"base_ref": receipt["draft_ref"],
                             "mechanism_ids":["m"],"rows":[{"input_id":exp.id,"sha256":exp.sha256,
                             "group_id":"dg1","point_index":i} for i in (0,1,2)],"settings":{"grid_change":edit}}})
        assert read("grid.settings", initial)["global_grid"] == OFF
        receipt = apply(initial, initial["edit_seq"] + 1, change)
        preview = read("grid.preview", receipt, change={"mechanism_id":"m", "options":{**COUNT, "points":20}})
        assert preview["before"]["Q"] < preview["after"]["Q"]
        assert read("grid.settings", receipt)["global_grid"] == LOCAL
        with pytest.raises(WorkspaceError):
            read("grid.settings", initial)
        with pytest.raises(WorkspaceError):
            apply(receipt, receipt["edit_seq"], change)
        with pytest.raises(WorkspaceError):
            apply(receipt, receipt["edit_seq"]+1, {"mechanism_id":"m","options":{**LOCAL,"radius_fraction":.75}})
        override = apply(receipt, receipt["edit_seq"]+1, {"mechanism_id":"m","options":OFF})
        assert read("grid.settings", override)["mechanisms"][0] == {"id":"m","grid":{**LOCAL,**OFF}}
        restored = apply(override, override["edit_seq"]+1, {"mechanism_id":"m","options":None})
        settings = read("grid.settings", restored)
        assert settings["global_grid"] == LOCAL
        assert settings["mechanisms"][0] == {"id":"m","grid":None}
        assert not (root / "results" / "run").exists()

