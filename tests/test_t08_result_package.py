import hashlib
import json
from pathlib import Path
import shutil
import stat
import warnings
import zipfile

import pytest

from pyteck.respecth.atomic_io import atomic_json
from pyteck.respecth.models import CaseResult, Condition, Mechanism, SimulationCase
from pyteck.respecth.reader import load_experiment
from tests.test_t06_contract import saved


@pytest.fixture
def saved_run(tmp_path):
    from dataclasses import asdict
    from pyteck.respecth.evaluation import evaluate_results

    source = tmp_path / "original"
    source.mkdir()
    (source / "inputs").mkdir()
    frozen = Path(__file__).resolve().parents[1] / "examples/respecth/synthetic-ignition.xml"
    experiment = load_experiment(frozen)
    shutil.copyfile(frozen, source / "inputs" / f"{experiment.id}.xml")
    series = experiment.observations[0]
    original_model = tmp_path / "original-model.yaml"
    original_model.write_text("model fixture", encoding="utf-8")
    mechanism = Mechanism("model", str(original_model), "gas",
                          hashlib.sha256(original_model.read_bytes()).hexdigest(), {}, [], False)
    criterion = {"target": "temperature", "type": "d/dt max"}
    experiment.ignition_type = criterion
    cases, results = [], []
    for i, (point, x, y) in enumerate(zip(series.point_indices, series.x, series.y)):
        target = dict(key=f"target-{i}", series_id=series.id, point_indices=[point], group_id=series.group_id, experimental=y,
                      units=series.units, quantity=series.quantity, property_id=series.property_id,
                      species=series.species)
        case = SimulationCase(f"case-{i}", experiment.id, series.group_id, [point],
                              "ignition", Condition("temperature", x, x, 101325, {}),
                              mechanism, {"ignition_type": criterion, "backend": "chemkin"}, [target])
        cases.append(case)
        results.append(CaseResult(case.id, "solver_failed" if i == 1 else "success",
                                  {} if i == 1 else {target["key"]: 2*y}, "numerical failure" if i == 1 else "",
                                  metadata={"backend": "chemkin", "backend_versions": {"chemkin": "252"},
                                            "ignition_criterion": criterion}))
    config = {"output": str(source), "scoring": {}, "figure": {}, "mechanisms": [
        {"id": mechanism.id, "path": mechanism.path}], "datasets": [str(frozen)]}
    atomic_json(source / "manifest.json", {"status": "completed", "config": config,
                                           "experiments": [asdict(experiment)],
                                           "cases": [asdict(c) for c in cases],
                                           "results": [asdict(r) for r in results]})
    atomic_json(source / "evaluation.json", evaluate_results([experiment], results, {}, cases))
    return source, original_model


def replace_zip(source, target, changes=(), extra=()):
    changes = dict(changes)
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w") as modified:
        for info in original.infolist():
            modified.writestr(info, changes.get(info.filename, original.read(info)))
        for name, content in extra:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                modified.writestr(name, content)


@pytest.mark.parametrize("bad_member", ["../outside", "/absolute", "C:/absolute",
                                       "inputs/a/../../outside", "Manifest.json",
                                       "manifest.json", "diagnostics/launch.exe", "link", "junction"])
def test_unsafe_entries_quarantined(saved_run, tmp_path, bad_member):
    from pyteck.respecth.result_package import export_result, inspect_result

    source, _ = saved_run
    good = tmp_path / "good.ptresult.zip"
    export_result(source, good, completeness="lightweight")
    bad = tmp_path / "bad.ptresult.zip"
    name = bad_member
    if bad_member in {"link", "junction"}:
        name = zipfile.ZipInfo("diagnostics/link")
        name.external_attr = ((stat.S_IFLNK | 0o777) << 16) if bad_member == "link" else 0x400
    replace_zip(good, bad, extra=[(name, b"unsafe")])
    assert inspect_result(bad)["status"] == "quarantined"
    assert not (tmp_path / "outside").exists()


def test_import_dedup_and_single_attachment_damage(saved_run, tmp_path):
    from pyteck.respecth.result_package import export_result, import_result, inspect_result

    source, _ = saved_run
    good = tmp_path / "same.ptresult.zip"
    export_result(source, good, completeness="lightweight")
    result = inspect_result(good)
    assert result["capabilities"] == dict(can_view=True, can_score=True, can_plot=True,
                                          can_analyze=False, can_rerun=False)
    assert result["capability_reasons"]["can_analyze"]["code"] == "history_absent"
    target = tmp_path / "library"
    first, second = import_result(good, target), import_result(good, target)
    assert (first["result_id"], first["generation"]) == (second["result_id"], second["generation"])
    damaged = tmp_path / "another" / good.name
    damaged.parent.mkdir()
    xml = next(ref for ref in result["files"] if ref.endswith(".xml"))
    with zipfile.ZipFile(good) as package:
        contents = package.read(xml)
    replace_zip(good, damaged, changes=[(xml, b"!" + contents[1:])])
    health = inspect_result(damaged)
    assert health["status"] == "degraded"
    assert health["files"][xml]["status"] == "damaged"
    assert health["capabilities"]["can_view"]
    assert not health["capabilities"]["can_score"]
    assert inspect_result(good)["capabilities"]["can_score"]


def test_limits_and_manifest_quarantine(saved_run, tmp_path, monkeypatch):
    from pyteck.respecth import project_archive
    from pyteck.respecth.result_package import export_result, inspect_result

    source, _ = saved_run
    good = tmp_path / "good.ptresult.zip"
    export_result(source, good, completeness="lightweight")
    bad = tmp_path / "bad.ptresult.zip"
    replace_zip(good, bad, changes=[("manifest.json", b"{}")])
    assert inspect_result(bad)["status"] == "quarantined"
    monkeypatch.setattr(project_archive, "_MAX_TOTAL", 1)
    assert inspect_result(good)["status"] == "quarantined"


def test_directory_partial_charts_and_same_name_different_content(saved_run, tmp_path):
    from pyteck.respecth.result_access import load_package_run
    from pyteck.respecth.result_package import export_result, inspect_result, import_result, is_package

    source, _ = saved_run
    marker = source / "manifest.json"
    raw = json.loads(marker.read_text(encoding="utf-8"))
    raw["results"].pop()
    raw["status"] = "interrupted"
    atomic_json(marker, raw)
    directory = tmp_path / "one" / "same"
    directory.parent.mkdir()
    head = export_result(source, directory)
    assert head["completeness"] == "partial"
    assert head["pending_cases"] == 1
    imported = import_result(directory, tmp_path / "library")
    _, _, _, results = load_package_run(imported["directory"], imported)
    assert sum(result.status == "pending_at_snapshot" for result in results) == 1
    media = source / "figures"
    media.mkdir()
    (media / "plot.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    other = tmp_path / "two" / directory.name
    other.parent.mkdir()
    chart = export_result(source, other, charts_only=True)
    assert chart["completeness"] == "partial"
    assert chart["capabilities"]["can_view"]
    assert not chart["capabilities"]["can_score"] and not chart["capabilities"]["can_plot"]
    assert chart["result_id"] != head["result_id"] and chart["generation"] != head["generation"]
    (other / "manifest.json").write_text("{}", encoding="utf-8")
    assert is_package(other)
    assert inspect_result(other)["status"] == "quarantined"
    assert inspect_result(directory)["generation"] == head["generation"]


def test_retained_history_bytes_and_corrupt_member_do_not_hide_forecasts(saved_run, tmp_path):
    import h5py
    from pyteck.respecth.result_package import export_result, inspect_result

    source, _ = saved_run
    path = source / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    row, case = manifest["results"][0], manifest["cases"][0]
    history = source / "sample.h5"
    with h5py.File(history, "w") as stream:
        stream.attrs["case_id"] = row["case_id"]
        stream.attrs["complete"] = True
        stream.create_dataset("temperature", data=[900., 1000.])
        stream.create_dataset("mole_fractions", data=[[.2], [.3]])
        stream.create_dataset("time", data=[0., .1])
    row["history_path"] = str(history)
    case["config"].update(_cache_backend={}, _cache_engine="engine",
                          _cache_xml="xml", _cache_software={"python": "version"})
    atomic_json(path, manifest)
    destination = tmp_path / "full.ptresult.zip"
    head = export_result(source, destination)
    ref = head["histories"][row["case_id"]]["file"]
    assert head["histories"][row["case_id"]]["level"] == "full"
    assert head["capabilities"]["can_analyze"]
    with zipfile.ZipFile(destination) as zipped:
        assert zipped.read(ref) == history.read_bytes()
        preserved = json.loads(zipped.read("run/plan.json"))["cases"][0]["config"]
    assert {key: value for key, value in preserved.items() if key.startswith("_cache_")} == {
        key: value for key, value in case["config"].items() if key.startswith("_cache_")}
    bad = tmp_path / "bad.ptresult.zip"
    replace_zip(destination, bad, changes=[(ref, b"short")])
    degraded = inspect_result(bad)
    assert not degraded["capabilities"]["can_analyze"]
    assert degraded["capabilities"]["can_score"] and degraded["capabilities"]["can_plot"]
    assert degraded["capability_reasons"]["can_analyze"]["code"] == "history_damaged"

def test_t06_six_bindings_and_scoring_survive_full_and_lightweight(saved, tmp_path):
    from pyteck.respecth.evaluation import evaluate_results
    from pyteck.respecth.result_access import derive_result
    from pyteck.respecth.result_package import export_result, import_result

    request, experiments, cases, result, original = saved
    case = cases[0]
    native = json.loads(original.read_text(encoding="utf-8"))
    native["cases"] = native["cases"][:1]
    atomic_json(original, native)
    source = original.parent
    (source / "inputs").mkdir(exist_ok=True)
    for exp in experiments:
        shutil.copyfile(exp.path, source / "inputs" / f"{exp.id}.xml")
    histories = Path(result.history_path).read_bytes()
    expected = evaluate_results(experiments, [result], {}, [case])
    for mode in ("complete", "lightweight"):
        target = tmp_path / (mode + ".ptresult.zip")
        head = export_result(source, target, completeness=mode)
        assert head["status"] == "ready"
        with zipfile.ZipFile(target) as package:
            original_config = native["cases"][0]["config"]
            config = json.loads(package.read("run/plan.json"))["cases"][0]["config"]
            outcome = json.loads(package.read("run/outcomes.json"))["results"][0]
            assert {name: config[name] for name in ("_cache_backend", "_cache_engine", "_cache_xml", "_cache_software")} == {
                name: original_config[name] for name in ("_cache_backend", "_cache_engine", "_cache_xml", "_cache_software")}
            for name in ("history_receipt", "cache_identity"):
                assert outcome["metadata"][name] == result.metadata[name]
            if mode == "complete":
                assert package.read(outcome["history_path"]) == histories
            else:
                assert outcome["history_path"] == ""
        imported = import_result(target, tmp_path / "isolated")
        copy = tmp_path / (mode + "-score")
        derive_result(imported["directory"], copy, "score", head=imported)
        assert json.loads((copy / "evaluation.json").read_text(encoding="utf-8")) == expected
    assert Path(result.history_path).read_bytes() == histories


def test_actual_directory_hardlink_is_rejected(saved_run, tmp_path):
    import os
    from pyteck.respecth.result_package import export_result, inspect_result

    source, _ = saved_run
    directory = tmp_path / "result.ptresult"
    export_result(source, directory, completeness="lightweight")
    linked = next((directory / "inputs").glob("*.xml"))
    try:
        os.link(linked, tmp_path / linked.name)
    except OSError as error:
        pytest.skip(f"File system cannot create links: {error}")
    assert inspect_result(directory)["status"] == "quarantined"
