"""Adversarial cache and ranking tests using isolated synthetic inputs."""
from copy import deepcopy
from dataclasses import asdict, replace
import json
from pathlib import Path

import cantera as ct
import h5py
import numpy as np
import pytest

from pyteck.respecth import backend_identity, recovery
from pyteck.respecth.case_reuse import engine_identity, reuse_successful_cases
from pyteck.respecth.evaluation import evaluate_results
from pyteck.respecth.models import CaseResult, RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.solvers import _save_history

DEMO = Path(__file__).resolve().parents[1] / "examples/respecth"
COMPLETION = {"requested": False, "passed": True, "method": "solver_completion"}


def record(case, path, predictions=None):
    count = len(case.mechanism.species)
    fractions = np.full((5, count), 1 / count)
    history = {"time": np.linspace(0, .01, 5), "temperature": np.full(5, 900.),
               "pressure": np.full(5, 101325.), "volume": np.ones(5),
               "mole_fractions": fractions, "mass_fractions": fractions, "concentrations": fractions}
    _save_history(path, history, case, COMPLETION)
    values = {t["key"]: 1. for t in case.targets} if predictions is None else predictions
    result = CaseResult(case.id, "success", values,
                        history_path=str(path), validation=COMPLETION.copy(),
                        metadata={"backend": "cantera", "cantera_version": ct.__version__})
    if hasattr(recovery, "seal_result"):
        result = recovery.seal_result(result, case)
    return result


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTECK_WORKSPACE", str(tmp_path))
    config = RunConfig.from_dict({"datasets": [str(DEMO / "synthetic-jsr.xml")],
        "mechanisms": [{"id": "gas", "path": str(DEMO / "mechanisms/h2o2.yaml")}],
        "output": str(tmp_path / "old"), "grid": {"enabled": False}}, tmp_path)
    experiments, cases, _ = prepare_run(config)
    result = record(cases[0], Path(config.output) / "case.h5")
    manifest = Path(config.output) / "manifest.json"
    manifest.write_text(json.dumps({"status": "completed", "config": config.to_dict(), "case_identity_engine": engine_identity(),
        "experiments": [asdict(e) for e in experiments], "cases": [asdict(c) for c in cases],
        "results": [asdict(result)]}), encoding="utf-8")
    request = replace(config, output=str(tmp_path / "new"), reuse_results=[config.output],
                      solver={"rtol": 2e-9})
    return request, experiments, cases, result, manifest


@pytest.mark.parametrize("damage", ["middle", "missing_time", "missing_target"])
def test_history_corruption(saved, damage):
    _, _, _, result, _ = saved
    if damage == "missing_target":
        result.predictions.clear()
    else:
        with h5py.File(result.history_path, "r+") as stream:
            if damage == "middle":
                stream["mole_fractions"][2, 0] += .001
            else:
                del stream["time"]
    assert not recovery.verified_history(asdict(result))


@pytest.mark.parametrize("difference", ["adapter", "backend_version", "missing_fingerprint",
                                       "cross_backend_model", "non_allowlisted", "criterion", "condition"])
def test_reject_relaxed_mismatch(saved, monkeypatch, difference):
    config, _, _, _, manifest = saved
    before = json.loads(manifest.read_text(encoding="utf-8"))
    if difference == "missing_fingerprint":
        before["results"][0]["metadata"].pop("cache_identity", None)
        manifest.write_text(json.dumps(before), encoding="utf-8")
    if difference == "adapter":
        original = backend_identity.file_hash

        def changed(path):
            return "a" * 64 if Path(path).name == "solvers.py" else original(path)

        monkeypatch.setattr(backend_identity, "file_hash", changed)
    if difference == "backend_version":
        before["results"][0]["metadata"]["cantera_version"] = "0.0.0"
        manifest.write_text(json.dumps(before), encoding="utf-8")
    _, cases, _ = prepare_run(config)
    if difference == "cross_backend_model":
        cases[0].config.update(backend="chemkin")
        cases[0].mechanism = replace(cases[0].mechanism, sha256="other-thermo")
    if difference == "non_allowlisted":
        cases[0].config["ignition_write_interval"] = 1e-5
    if difference == "criterion":
        cases[0].config["ignition_type"] = {"target": "OH*", "type": "max"}
    if difference == "condition":
        cases[0].condition = replace(cases[0].condition, pressure=200_000)
    originals = manifest.read_bytes(), Path(before["results"][0]["history_path"]).read_bytes()
    reusable = {}
    assert reuse_successful_cases(cases, config, reusable) == cases
    assert not reusable
    assert originals == (manifest.read_bytes(), Path(before["results"][0]["history_path"]).read_bytes())


def test_allowlisted_change_preserves_actual_settings(saved):
    config, _, originals, _, _ = saved
    _, cases, _ = prepare_run(config)
    reusable = {}
    matched = reuse_successful_cases(cases, config, reusable)
    assert matched[0].id == originals[0].id
    assert matched[0].config["rtol"] == originals[0].config["rtol"]
    assert matched[1].id == cases[1].id
    assert set(reusable) == {originals[0].id}


def test_explicit_failed_verification_is_retained(saved):
    _, experiments, cases, result, _ = saved
    failed = {"requested": True, "passed": False, "method": "independent"}
    result.status = "unverified"
    result.reason = "Numerical validation disabled or not passed"
    result.validation = failed
    with h5py.File(result.history_path, "r+") as stream:
        stream.attrs["validation"] = json.dumps(failed)
    assert recovery.completed_result(asdict(result)) == asdict(result)
    assert not recovery.verified_history(asdict(result))
    assert not evaluate_results(experiments, [result], cases=cases)["formal"]["ranking"]


def test_rankings_partition_ignition_criterion(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTECK_WORKSPACE", str(tmp_path))
    config = RunConfig.from_dict({"datasets": [str(DEMO / "synthetic-ignition.xml")],
        "mechanisms": [{"id": "gas", "path": str(DEMO / "mechanisms/h2o2.yaml")}],
        "output": str(tmp_path / "run"), "grid": {"enabled": False}}, tmp_path)
    experiments, cases, _ = prepare_run(config)
    alternatives = []
    for case in cases:
        base = replace(case, config={**case.config, "ignition_type": {"target": "OH*", "type": "max"},
                                     "ignition_substitution": {}})
        alternative = replace(base, id="dt-" + case.id, config={**base.config,
            "ignition_type": {"target": "temperature", "type": "d/dt max"},
            "ignition_substitution": {"original": base.config["ignition_type"], "reason": "OH* unavailable"}})
        alternatives.extend((base, alternative))
    results = [record(c, Path(config.output) / f"{c.id}.h5") for c in alternatives]
    report = evaluate_results(experiments, results, cases=alternatives)
    assert len(report["formal"]["boards"]) == 2
    assert {x["ignition_criterion"]["target"] for x in report["formal"]["boards"]} == {"OH*", "temperature"}
    notes = report["criterion_substitutions"]
    assert len(notes) == 1 and notes[0]["affected_points"] == len(cases)
    assert notes[0]["reason"] == "OH* unavailable"


def test_default_success_has_no_independent_verification(saved):
    from pyteck.respecth.reporting import summarize_run
    _, _, _, result, manifest = saved
    summary = summarize_run(json.loads(manifest.read_text(encoding="utf-8")))
    assert summary["successful_cases"] == 1
    assert summary["numerical_verification"] == {"not_run": 1}
    assert result.validation == COMPLETION



def test_explicit_unified_criterion_replans(tmp_path, monkeypatch):
    from pyteck.respecth.plan_service import compile_plan

    monkeypatch.setenv("PYTECK_WORKSPACE", str(tmp_path))
    config = RunConfig.from_dict({"datasets": [str(DEMO / "synthetic-ignition.xml")],
        "mechanisms": [{"id": "gas", "path": str(DEMO / "mechanisms/h2o2.yaml")}],
        "output": str(tmp_path / "run"), "grid": {"enabled": False}}, tmp_path)
    base = compile_plan(config, edit_seq=1, expected_revision=1)
    criterion = {"target": "temperature", "type": "d/dt max"}
    revised = compile_plan(replace(config, solver={**config.solver, "ignition_type": criterion}),
                           edit_seq=2, expected_revision=2)
    assert revised.plan_id != base.plan_id
    assert {task.case_id for task in base.tasks}.isdisjoint(
        task.case_id for task in revised.tasks)
    assert revised.tasks and all(task.action == "Q" for task in revised.tasks)
    assert all(task.effective_settings["ignition_type"] == criterion for task in revised.tasks)
    assert all(task.effective_settings["ignition_substitution"]["reason"] ==
               "Explicit criterion selected in the plan" for task in revised.tasks)


def test_saved_comparison_preserves_model_backend_version_and_source(saved, tmp_path):
    from pyteck.respecth.backend_identity import backend_fingerprint
    from pyteck.respecth.models import file_hash
    from pyteck.respecth.saved_runs import combine_saved_runs

    config, experiments, cases, _, _ = saved
    case = cases[0]
    sources = []
    for i, (backend, version) in enumerate((("cantera", ct.__version__),
                                            ("chemkin", "252"), ("chemkin", "261"))):
        directory = tmp_path / f"comparison-{i}"
        (directory / "inputs").mkdir(parents=True)
        experiment = experiments[0]
        (directory / "inputs" / f"{experiment.id}.xml").write_bytes(Path(experiment.path).read_bytes())
        settings = {**case.config, "backend": backend}
        mechanism = case.mechanism
        if backend == "chemkin":
            mechanism = replace(case.mechanism, sha256=f"synthetic-native-{i}")
            settings["_backend_runtime"] = {"package_version": "0.2.0", "chemkin_version": version}
        settings["_cache_backend"] = backend_fingerprint(settings)
        actual = replace(case, id=f"comparison-{i}", config=settings, mechanism=mechanism)
        metadata = {"backend": backend, "cantera_version": version} if backend == "cantera" else {
            "backend": backend, "package_version": "0.2.0", "chemkin_version": version}
        result = recovery.seal_result(CaseResult(actual.id, "success",
            {target["key"]: .01 for target in actual.targets}, validation=COMPLETION.copy(),
            metadata=metadata), actual, absent=True)
        (directory / "manifest.json").write_text(json.dumps({"config": {**config.to_dict(),
            "output": str(directory)}, "status": "completed", "experiments": [asdict(experiment)],
            "cases": [asdict(actual)], "results": [asdict(result)]}), encoding="utf-8")
        sources.append(directory)
    hashes = {path: file_hash(path) for source in sources for path in source.rglob("*") if path.is_file()}
    destination = tmp_path / "combined"
    combined = combine_saved_runs(sources, destination)
    evaluation = json.loads((destination / "evaluation.json").read_text(encoding="utf-8"))
    assert len(combined["saved_comparison"]["model_instances"]) == 3
    assert len(evaluation["formal"]["boards"]) == 3
    assert evaluation["formal"]["ranking"] == []
    assert all(len(board["ranking"]) == 1 for board in evaluation["formal"]["boards"])
    assert evaluation["common_success"]["purpose"] == "diagnostic"
    assert hashes == {path: file_hash(path) for path in hashes}
