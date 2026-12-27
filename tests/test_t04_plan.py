"""T04 regressions using disposable synthetic inputs."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from pyteck.respecth.models import RunConfig
from pyteck.respecth.reader import load_experiment


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "respecth"


@pytest.fixture
def project(tmp_path):
    for name in ("synthetic-jsr.xml", "synthetic-burner-profile.xml", "synthetic-time-profile.xml"):
        shutil.copyfile(EXAMPLES / name, tmp_path / name)
    for name in ("h2o2.yaml", "gri30.yaml"):
        shutil.copyfile(EXAMPLES / "mechanisms" / name, tmp_path / name)
    return tmp_path


def config(root, name="synthetic-jsr.xml", rows=None, **options):
    data = dict(datasets=[name], output="active", mechanisms=[
        {"id": "A", "path": "h2o2.yaml"}, {"id": "B", "path": "gri30.yaml"}], **options)
    if rows is not None:
        data.update(schema_version=2, selector={
            "mechanisms": ["A"], "datasets": [{
                "path": name, "sha256": load_experiment(root / name).sha256, "groups": rows,
            }],
        })
    return RunConfig.from_dict(data, root)


def test_v2_config_roundtrip_and_v1_no_selector(project):
    selected = config(project, rows={"dg1": [1]})
    assert RunConfig.from_dict(selected.to_dict(), project) == selected
    legacy = config(project)
    assert "selector" not in legacy.to_dict()
    with pytest.raises(ValueError, match="schema_version"):
        RunConfig.from_dict({**legacy.to_dict(), "schema_version": 3}, project)
    with pytest.raises(ValueError, match="selector"):
        RunConfig.from_dict({**legacy.to_dict(), "schema_version": 2}, project)


def test_reader_parses_supplied_bytes_after_source_replacement(project):
    from pyteck.respecth.reader import parse_experiment

    path = project / "synthetic-jsr.xml"
    payload = path.read_bytes()
    expected = load_experiment(path)
    path.write_text("replacement", encoding="utf-8")
    assert parse_experiment(path, payload) == expected


def modify_jsr(project):
    path = project / "synthetic-jsr.xml"
    root = ET.parse(path).getroot()
    common = root.find("commonProperties")
    common.remove(next(p for p in common if p.get("name") == "pressure"))
    group = root.find("dataGroup")
    group.insert(1, ET.Element("property", id="P", name="pressure", units="atm"))
    for p in list(group.findall("dataPoint")):
        group.remove(p)
    for t, pressure, value in [(700, 1, ".1"), (800, 1, ".13"), (1000, 1, ".2"),
                               (700, 1, ".3"), (700, 2, ".4"), (800, 2, "bad")]:
        p = ET.SubElement(group, "dataPoint")
        for key, field in (("T_column", t), ("P", pressure), ("obs0", value), ("obs1", ".01")):
            ET.SubElement(p, key).text = str(field)
    for prop, instrument in zip(group.findall("property")[-2:], ("FTIR", "microGC")):
        prop.set("instrument", instrument)
        prop.find("speciesLink").set("preferredKey", "H2")
    ET.ElementTree(root).write(path, encoding="utf-8")


def test_tree_and_selected_rows_before_densification(project, monkeypatch):
    from pyteck.respecth.plan_service import compile_plan
    from pyteck.respecth.scope_selector import build_tree

    modify_jsr(project)
    experiment = load_experiment(project / "synthetic-jsr.xml")
    tree = build_tree(experiment)
    low, high = tree.children[0].children
    assert [row.row.point_index for row in low.children] == [0, 1, 2, 3]
    assert [row.row.point_index for row in high.children] == [4, 5]
    assert low.children[0].property_ids == ("obs0", "obs1")
    selection = tree.toggle(frozenset(), True)
    selection = low.children[1].toggle(selection, False)
    assert tree.state(selection) == "mixed"
    assert low.children[1].state(selection) == "unchecked"
    assert high.state(selection) == "checked"
    active = project / "active"
    active.mkdir()
    sentinel = active / "existing"
    sentinel.write_bytes(b"keep")
    writes = []
    original_open = Path.open

    def monitor_open(path, mode="r", *args, **kwargs):
        if path.is_relative_to(active) and set(mode).intersection("wax+"):
            writes.append(str(path))
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", monitor_open)
    plan = compile_plan(config(project, rows={"dg1": [0, 2, 3, 4, 5]},
                               grid={"enabled": True, "mode": "count", "points": 4}),
                        edit_seq=7, expected_revision=12)
    manifest = plan.to_dict()
    assert manifest["totals"] == dict(selected_rows=5, observations=10, dense_coordinates=0,
                                      T=4, H=0, F=0, B=1, Q=3)
    merged = next(t for t in manifest["tasks"] if len(t["source_rows"]) == 2)
    assert [r["point_index"] for r in merged["source_rows"]] == [0, 3]
    assert {t["property_id"]: t["point_indices"] for t in merged["targets"]} == {
        "obs0": [0, 3], "obs1": [0, 3]}
    assert all(r["point_index"] != 1 for t in manifest["tasks"] for r in t["source_rows"])
    assert list(active.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"keep"
    assert len({t["case_id"] for t in manifest["tasks"]}) == len(manifest["tasks"])
    from pyteck.respecth.plan_service import CacheRecord

    eligible = [t["case_id"] for t in manifest["tasks"] if t["action"] == "Q"]
    cache = {eligible[0]: CacheRecord("H", "synthetic-verified-hit", evidence="offline-stub"),
             eligible[1]: CacheRecord("F", "synthetic-retained-failure", "Fixture failure")}
    audited = compile_plan(config(project, rows={"dg1": [0, 2, 3, 4, 5]},
                                  grid={"enabled": True, "mode": "count", "points": 4}),
                           edit_seq=7, expected_revision=12, cache_lookup=lambda task: cache.get(task.case_id))
    audit = audited.to_dict()
    assert audit["totals"] == {**manifest["totals"], "H": 1, "F": 1, "Q": 1}
    assert audited.difference(plan)["groups"][0]["Q"] == -2
    assert list(active.iterdir()) == [sentinel]
    selected = {(r["input_id"], r["group_id"], r["point_index"])
                for t in manifest["tasks"] for r in t["source_rows"]}
    keys = [t["task_id"] for t in audit["tasks"]]
    audit["proof"] = {
        "partition": sum(audit["totals"][state] for state in ("H", "F", "B", "Q")) == len(keys),
        "outside_scope": sum((t["experiment_id"], target["group_id"], i) not in selected
                             for t in audit["tasks"] for target in t["targets"] for i in target["point_indices"]),
        "duplicates": len(keys) - len(set(keys)),
        "active_write_opens": len(writes),
        "active_files_before": {"existing": sentinel.read_bytes().hex()},
        "active_files_after": {p.name: p.read_bytes().hex() for p in active.iterdir()},
    }
    assert audit["proof"]["outside_scope"] == audit["proof"]["duplicates"] == audit["proof"]["active_write_opens"] == 0
    assert audit["proof"]["active_files_before"] == audit["proof"]["active_files_after"] == {"existing": "6b656570"}
    (project / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")


def test_burner_boundary_survives_row_selection_and_bad_boundary_blocks(project):
    from pyteck.respecth.plan_service import compile_plan

    name = "synthetic-burner-profile.xml"
    args = dict(edit_seq=0, expected_revision=0)
    plan = compile_plan(config(project, name, {"species": [1]}), **args).to_dict()
    task, = plan["tasks"]
    assert task["effective_settings"]["temperature_profile"]["distance"] == [
        0., .001, .003, .006, .01]
    assert [r["point_index"] for r in task["source_rows"]] == [1]
    assert task["targets"][0]["point_indices"] == [1]
    bad_profile = {"distance": [0, 0.01], "temperature": [300, -100]}
    blocked = compile_plan(config(project, name, {"species": [1]},
                                  solver={"temperature_profile": bad_profile}), **args).to_dict()
    assert blocked["totals"]["B"] == 1
    assert "Invalid distance or temperature" in blocked["tasks"][0]["reason"]


def test_missing_continuation_predecessor_and_independent_recovery(project):
    from pyteck.respecth.plan_service import compile_plan

    modify_jsr(project)
    args = dict(edit_seq=0, expected_revision=0)
    partial = compile_plan(config(project, rows={"dg1": [2]},
                                  solver={"initialization": "continuation"}), **args).to_dict()
    task, = partial["tasks"]
    assert task["action"] == "B"
    assert task["missing_predecessor"][0]["point_index"] == 1
    assert [r["point_index"] for r in task["source_rows"]] == [2]
    independent = compile_plan(config(project, rows={"dg1": [2]}), **args).to_dict()
    assert independent["totals"]["Q"] == 1


def test_stale_revision_and_cache_shrink(project):
    from pyteck.respecth.plan_service import CacheRecord, PlanConflict, PlanService

    selected = config(project, rows={"dg1": [0, 1]})
    cache = {}
    service = PlanService(cache_lookup=lambda task: cache.get(task.case_id))
    service.apply(selected, edit_seq=0, revision=10)
    plan = service.preview()
    service.apply(selected, edit_seq=0, revision=11)
    with pytest.raises(PlanConflict) as conflict:
        service.submit(plan.request("revision"))
    assert conflict.value.status == 409
    assert conflict.value.code == "RevisionConflict"
    service.apply(selected, edit_seq=1, revision=12)
    with pytest.raises(PlanConflict, match="PlanStale"):
        service.submit(plan.request("old-edit"))
    assert service.submissions == ()
    plan = service.preview()
    first = plan.tasks[0]
    cache[first.case_id] = CacheRecord("H", "validated-cache")
    receipt = service.submit(plan.request("cache-grew"))
    assert [t.task_id for t in receipt.solve_tasks] == [plan.tasks[1].task_id]
    assert receipt.cache_hits_added == (first.task_id,)
    assert receipt.plan.to_dict()["totals"]["H"] == 1
    service.apply(selected, edit_seq=2, revision=13)
    assert service.submit(plan.request("cache-grew")) is receipt
    assert len(service.submissions) == 1


def test_v1_scope_explicit_empty_v2_and_changed_xml(project):
    from pyteck.respecth.plan_service import PlanConflict, PlanService, compile_plan
    from pyteck.respecth.scope_selector import SelectorMismatch

    legacy = compile_plan(config(project), edit_seq=0, expected_revision=0)
    assert {task.mechanism_id for task in legacy.tasks} == {"A", "B"}
    empty = compile_plan(config(project, rows={}), edit_seq=0, expected_revision=0)
    assert empty.tasks == ()
    selected = config(project, rows={"dg1": [0]})
    service = PlanService()
    service.apply(selected, edit_seq=1, revision=5)
    plan = service.preview()
    path = project / "synthetic-jsr.xml"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(PlanConflict) as stale:
        service.submit(plan.request("changed-input"))
    assert stale.value.code == "PlanStale"
    assert stale.value.differences[0]["path"] == str(path)
    assert service.submissions == ()
    with pytest.raises(SelectorMismatch, match="SHA-256"):
        service.preview()


def test_dense_anchors_stay_with_selected_rows_and_pressure(project):
    from pyteck.respecth.plan_service import compile_plan
    from pyteck.respecth.scope_selector import build_tree, selector_from_rows

    modify_jsr(project)
    selected = config(project, rows={"dg1": [0, 1, 3]},
                      grid={"enabled": True, "mode": "count", "points": 4})
    experiment = load_experiment(project / "synthetic-jsr.xml")
    tree = build_tree(experiment)
    reversed_view = tuple(reversed(tree.children[0].children[0].children))
    selected_refs = frozenset(node.row for node in reversed_view if node.row.point_index in {0, 1, 3})
    assert selector_from_rows([experiment], selected_refs, ["A"]) == selected.selector
    plan = compile_plan(selected, edit_seq=1, expected_revision=0).to_dict()
    plots = [task for task in plan["tasks"] if task["role"] == "plotting"]
    assert len(plots) == plan["totals"]["dense_coordinates"] == 2
    for task in plots:
        assert 700 < task["condition_si"]["temperature"] < 800
        assert task["condition_si"]["pressure"] == 101325
        assert {row["point_index"] for row in task["anchor_rows"]} <= {0, 1, 3}
        assert task["source_rows"] == []
        for target in task["targets"]:
            assert target["point_indices"] == []
            assert {row["point_index"] for row in target["anchor_rows"]} <= {0, 1, 3}


def test_cross_group_profile_counts_one_trajectory(project):
    from pyteck.respecth.plan_service import compile_plan

    name = "synthetic-burner-profile.xml"
    path = project / name
    tree = ET.parse(path)
    duplicate = deepcopy(tree.getroot().find("dataGroup"))
    duplicate.set("id", "other-instrument")
    duplicate.findall("property")[1].set("instrument", "microGC")
    tree.getroot().append(duplicate)
    tree.write(path, encoding="utf-8")
    selected = config(project, name, {"species": [0, 1], "other-instrument": [1],
                                      "temperature": [0, 3]},
                      grid={"enabled": True, "mode": "count", "points": 3})
    plan = compile_plan(selected, edit_seq=2, expected_revision=9)
    task, = plan.tasks
    assert plan.to_dict()["totals"] == dict(selected_rows=5, observations=3, dense_coordinates=1,
                                           T=1, H=0, F=0, B=0, Q=1)
    assert {row.group_id for row in task.source_rows} == {"species", "other-instrument"}
    assert task.effective_settings["temperature_profile"]["temperature"] == [300, 800, 1600, 1800, 1800]
    exported = task.targets[0]
    exported["point_indices"].clear()
    assert task.targets[0]["point_indices"] == [0]
    assert not (project / "active").exists()


def test_selected_continuation_chains_stay_in_groups_and_roles(project):
    from pyteck.respecth.plan_service import compile_plan

    modify_jsr(project)
    path = project / "synthetic-jsr.xml"
    tree = ET.parse(path)
    group = deepcopy(tree.getroot().find("dataGroup"))
    group.set("id", "second")
    tree.getroot().append(group)
    tree.write(path, encoding="utf-8")
    plan = compile_plan(config(project, rows={"dg1": [0, 1, 2], "second": [0, 1, 2]},
                               solver={"initialization": "continuation"},
                               grid={"enabled": True, "mode": "count", "points": 6}),
                        edit_seq=0, expected_revision=0)
    visited = {}
    for task in plan.tasks:
        case = task.case()
        if task.predecessor:
            prior = visited[task.predecessor]
            assert prior.role == task.role
            assert prior.case().group_id == case.group_id
            assert prior.case_id == case.predecessor
            assert prior.condition_si["scan_value"] < task.condition_si["scan_value"]
        visited[task.task_id] = task
    assert len(visited) == 12
    assert sum(task.predecessor is None for task in plan.tasks) == 4
    assert plan.to_dict()["totals"]["B"] == 0


def test_mechanism_dependency_and_xml_use_only_frozen_bytes(project, monkeypatch):
    import pyteck.respecth.plan_inputs as inputs
    from pyteck.respecth.plan_service import PlanConflict, PlanService

    dependency = project / "h2o2.yaml"
    root = project / "external.yaml"
    root.write_text(
        "phases:\n- name: gas\n  thermo: ideal-gas\n  kinetics: gas\n"
        "  elements: [O, H, Ar, N]\n  species: [{h2o2.yaml/species: all}]\n"
        "  reactions: [h2o2.yaml/reactions]\n  state: {T: 300, P: 1 atm}\n", encoding="utf-8")
    selected = config(project, rows={"dg1": [0]})
    selected.mechanisms[0]["path"] = str(root)
    source = project / "synthetic-jsr.xml"
    original_read = inputs.FrozenFile.read
    source_reads = []

    def capture(path):
        if str(path) == str(source):
            source_reads.append(path)
        return original_read(path)

    original_prepare = inputs.prepare_mechanism

    def mutate_sources(*args, **kwargs):
        dependency.write_bytes(b"replaced YAML")
        source.write_bytes(b"replaced XML")
        return original_prepare(*args, **kwargs)

    monkeypatch.setattr(inputs.FrozenFile, "read", capture)
    monkeypatch.setattr(inputs, "prepare_mechanism", mutate_sources)
    service = PlanService()
    service.apply(selected, edit_seq=0, revision=0)
    plan = service.preview()
    task, = plan.tasks
    assert task.action == "Q"
    assert source_reads == [str(source)]
    assert {Path(item.path).name for item in plan.inputs.files} == {
        "h2o2.yaml", "external.yaml", "synthetic-jsr.xml"}
    assert {item.path for item in plan.artifacts} == {task.case().mechanism.path}
    assert b"phases:" in plan.artifacts[0].payload
    with pytest.raises(PlanConflict) as rejected:
        service.submit(plan.request("source-drift"))
    assert rejected.value.code == "PlanStale"
    assert {item["path"] for item in rejected.value.differences} == {str(dependency), str(source)}
    assert service.submissions == ()


def test_stale_versions_scope_expansion_and_cache_loss(project, monkeypatch):
    from pyteck.respecth import plan_service as plans

    service = plans.PlanService()
    selected = config(project, rows={"dg1": [0]})
    service.apply(selected, edit_seq=0, revision=0)
    plan = service.preview()
    with monkeypatch.context() as patch:
        patch.setattr(plans.ct, "__version__", "changed")
        with pytest.raises(plans.PlanConflict) as stale:
            service.submit(plan.request("runtime"))
    assert stale.value.code == "PlanStale"
    assert any(item["field"] == "runtime.cantera" for item in stale.value.differences)
    expanded = config(project, rows={"dg1": [0, 1]})
    service.apply(expanded, edit_seq=1, revision=1)
    with pytest.raises(plans.PlanConflict) as stale:
        service.submit(plan.request("expanded"))
    assert stale.value.code == "PlanStale"
    assert any(item["field"].startswith("config.selector.") for item in stale.value.differences)
    assert service.submissions == ()

    cache = {plan.tasks[0].case_id: plans.CacheRecord("H", "origin")}
    service = plans.PlanService(cache_lookup=lambda task: cache.get(task.case_id))
    service.apply(selected, edit_seq=0, revision=0)
    hit = service.preview()
    assert hit.tasks[0].action == "H"
    cache.clear()
    with pytest.raises(plans.PlanConflict) as stale:
        service.submit(hit.request("cache-loss"))
    assert stale.value.code == "PlanStale"
    assert service.submissions == ()


def test_same_plan_atomic_acceptance(project):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from pyteck.respecth.plan_service import PlanConflict, PlanService

    service = PlanService()
    service.apply(config(project, rows={"dg1": [0]}), edit_seq=1, revision=1)
    plan = service.preview()
    barrier = Barrier(2)

    def attempt(key):
        barrier.wait(timeout=10)
        try:
            return service.submit(plan.request(key))
        except PlanConflict as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, ["first", "second"]))
    assert len(service.submissions) == 1
    receipt, = service.submissions
    assert len(receipt.solve_tasks) == 1
    rejected, = [result for result in results if isinstance(result, PlanConflict)]
    assert rejected.to_dict()["code"] == "PlanStale"
    assert any(result is receipt for result in results)


def test_on_disk_exact_cache_revalidated_at_submit(project):
    from dataclasses import asdict

    from tests.test_t06_contract import record

    from pyteck.respecth.plan_service import PlanConflict, PlanService

    selected = config(project, rows={"dg1": [0]})
    service = PlanService()
    service.apply(selected, edit_seq=0, revision=0)
    plan = service.preview()
    task, = plan.tasks
    directory = project / "active" / "cache"
    directory.mkdir(parents=True)
    history = directory / "history.h5"
    result = record(task.case(), history, {target["key"]: .1 for target in task.targets})
    result_path = directory / f"{task.case_id}.json"
    result_path.write_text(json.dumps(asdict(result)), encoding="utf-8")
    with_hit = service.preview()
    assert with_hit.tasks[0].cache_origin == str(result_path)
    assert with_hit.tasks[0].action == "H"
    receipt = service.submit(plan.request("disk-cache-hit"))
    assert receipt.cache_hits_added == (task.task_id,)
    assert not receipt.solve_tasks

    history.unlink()
    with pytest.raises(PlanConflict) as rejected:
        service.submit(with_hit.request("disk-cache-lost"))
    assert rejected.value.code == "PlanStale"
    assert len(service.submissions) == 1


def test_selector_stale_indices_do_not_fall_back_to_full_scope(project):
    from pyteck.respecth.plan_service import compile_plan
    from pyteck.respecth.scope_selector import SelectorMismatch

    for groups, message in (({"missing-dg": [0]}, "dataGroup"), ({"dg1": [99]}, "rows")):
        with pytest.raises(SelectorMismatch, match=message):
            compile_plan(config(project, rows=groups), edit_seq=0, expected_revision=0)
    assert not (project / "active").exists()


def test_input_changed_during_submit_recheck_is_rejected(project):
    from pyteck.respecth.plan_service import PlanConflict, PlanService

    source = project / "synthetic-jsr.xml"
    change_during_lookup = False

    def lookup(task):
        if change_during_lookup:
            source.write_bytes(source.read_bytes() + b"\n")
        return None

    service = PlanService(cache_lookup=lookup)
    service.apply(config(project, rows={"dg1": [0]}), edit_seq=0, revision=0)
    plan = service.preview()
    change_during_lookup = True
    with pytest.raises(PlanConflict) as rejected:
        service.submit(plan.request("late-file-change"))
    assert rejected.value.code == "PlanStale"
    assert rejected.value.differences[0]["path"] == str(source)
    assert service.submissions == ()



